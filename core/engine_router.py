"""
core/engine_router.py
=====================
Carbon AI Atom — Hardware-Aware Local-First Inference Router & Intelligence-Per-Watt Telemetry.

Inspired by Stanford OpenJarvis:
- Auto-detects GPU vendor (NVIDIA, AMD ROCm, Apple Silicon Metal, CPU), VRAM, and system RAM
  to recommend the optimal local model tier and inference runtime.
- Unifies local inference engines (Ollama, vLLM, SGLang, llama.cpp, LM Studio, MLX, Exo)
  and cloud fallbacks (Gemini, OpenRouter) behind a single swappable router.
- Routes locally by default when a local runtime is healthy and the turn does not require
  cloud-only capabilities (live native audio, ultra-long context, or unserved vision).
- Tracks energy (Watts / Joules), tokens/sec, latency, FLOPs estimate, tokens-per-Joule
  ("Intelligence Per Watt"), and USD cost per call.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import psutil

from core.user_paths import get_user_data_dir

logger = logging.getLogger("EngineRouter")

LOCAL_BACKEND_SPECS: Dict[str, Dict[str, Any]] = {
    "ollama": {
        "base_url": "http://127.0.0.1:11434",
        "chat_url": "http://127.0.0.1:11434/v1/chat/completions",
        "health_url": "http://127.0.0.1:11434/api/tags",
        "default_model": "qwen2.5:7b",
    },
    "llamacpp": {
        "base_url": "http://127.0.0.1:8080",
        "chat_url": "http://127.0.0.1:8080/v1/chat/completions",
        "health_url": "http://127.0.0.1:8080/health",
        "default_model": "local-gguf",
    },
    "vllm": {
        "base_url": "http://127.0.0.1:8000",
        "chat_url": "http://127.0.0.1:8000/v1/chat/completions",
        "health_url": "http://127.0.0.1:8000/v1/models",
        "default_model": "Qwen/Qwen2.5-7B-Instruct",
    },
    "sglang": {
        "base_url": "http://127.0.0.1:30000",
        "chat_url": "http://127.0.0.1:30000/v1/chat/completions",
        "health_url": "http://127.0.0.1:30000/v1/models",
        "default_model": "Qwen/Qwen2.5-7B-Instruct",
    },
    "lmstudio": {
        "base_url": "http://127.0.0.1:1234",
        "chat_url": "http://127.0.0.1:1234/v1/chat/completions",
        "health_url": "http://127.0.0.1:1234/v1/models",
        "default_model": "local-model",
    },
    "mlx": {
        "base_url": "http://127.0.0.1:8081",
        "chat_url": "http://127.0.0.1:8081/v1/chat/completions",
        "health_url": "http://127.0.0.1:8081/v1/models",
        "default_model": "mlx-community/Qwen2.5-7B-Instruct-4bit",
    },
    "exo": {
        "base_url": "http://127.0.0.1:52415",
        "chat_url": "http://127.0.0.1:52415/v1/chat/completions",
        "health_url": "http://127.0.0.1:52415/v1/models",
        "default_model": "llama-3.2-3b",
    },
}

# Approximate USD per 1M tokens (blended input+output) for cloud cost accounting
CLOUD_COST_PER_1M_USD: Dict[str, float] = {
    "groq": 0.0,  # Free-tier LPU allocation
    "gemini": 0.30,
    "openrouter": 0.25,
}


@dataclass
class HardwareProfile:
    os_name: str
    arch: str
    cpu_cores_physical: int
    cpu_cores_logical: int
    ram_total_gb: float
    ram_available_gb: float
    gpu_vendor: str  # "nvidia" | "amd" | "apple_silicon" | "none"
    gpu_name: str
    vram_gb: float
    recommended_tier: str  # "1B-3B" | "7B-8B" | "14B-32B" | "70B+"
    recommended_model: str
    recommended_engine: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class InferenceRecord:
    timestamp: float
    backend: str
    model: str
    locality: str  # "local" | "cloud"
    reason: str
    latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    tokens_per_sec: float
    avg_watts: float
    energy_joules: float
    tokens_per_joule: float
    estimated_gflops: float
    cost_usd: float
    success: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def format_badge(self) -> str:
        loc_icon = "⚡ Local" if self.locality == "local" else "☁️ Cloud"
        return (
            f"{loc_icon} {self.backend} ({self.model}) · "
            f"{self.latency_ms:.0f}ms · {self.tokens_per_sec:.1f} tok/s · "
            f"{self.avg_watts:.1f}W ({self.energy_joules:.2f}J) · ${self.cost_usd:.5f}"
        )


def _probe_nvidia_gpu() -> Optional[Tuple[str, float, Optional[float]]]:
    """Returns (gpu_name, vram_gb, power_watts) from nvidia-smi if available."""
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,power.draw",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
        ).strip()
        if not out:
            return None
        first = out.splitlines()[0]
        parts = [p.strip() for p in first.split(",")]
        name = parts[0] if parts else "NVIDIA GPU"
        vram_mb = float(parts[1]) if len(parts) > 1 and parts[1] not in ("[N/A]", "") else 0.0
        watts: Optional[float] = None
        if len(parts) > 2 and parts[2] not in ("[N/A]", ""):
            try:
                watts = float(parts[2])
            except ValueError:
                watts = None
        return name, round(vram_mb / 1024.0, 2), watts
    except Exception:
        return None


def _probe_amd_gpu() -> Optional[Tuple[str, float]]:
    try:
        out = subprocess.check_output(
            ["rocm-smi", "--showmeminfo", "vram", "--json"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
        )
        data = json.loads(out)
        for card_key, info in data.items():
            if isinstance(info, dict):
                total_b = float(info.get("VRAM Total Memory (B)", 0) or 0)
                if total_b > 0:
                    return f"AMD ROCm ({card_key})", round(total_b / (1024 ** 3), 2)
    except Exception:
        pass
    return None


def detect_hardware_profile() -> HardwareProfile:
    vm = psutil.virtual_memory()
    ram_total = round(vm.total / (1024 ** 3), 2)
    ram_avail = round(vm.available / (1024 ** 3), 2)
    sys_name = platform.system()
    arch = platform.machine().lower()

    gpu_vendor = "none"
    gpu_name = "CPU Only"
    vram_gb = 0.0

    nv = _probe_nvidia_gpu()
    if nv is not None:
        gpu_vendor = "nvidia"
        gpu_name, vram_gb, _ = nv
    elif sys_name == "Darwin" and ("arm" in arch or "aarch64" in arch):
        gpu_vendor = "apple_silicon"
        gpu_name = "Apple Silicon Unified GPU"
        # Unified memory allows ~70% allocation to Metal MLX/Ollama
        vram_gb = round(ram_total * 0.7, 2)
    else:
        amd = _probe_amd_gpu()
        if amd is not None:
            gpu_vendor = "amd"
            gpu_name, vram_gb = amd

    effective_mem = vram_gb if vram_gb >= 4.0 else ram_total * 0.55

    if effective_mem >= 42.0:
        tier, model = "70B+", "llama3.3:70b"
    elif effective_mem >= 14.0:
        tier, model = "14B-32B", "qwen2.5:14b"
    elif effective_mem >= 6.5:
        tier, model = "7B-8B", "qwen2.5:7b"
    else:
        tier, model = "1B-3B", "qwen2.5:3b"

    if gpu_vendor == "apple_silicon":
        rec_engine = "mlx"
    elif gpu_vendor in ("nvidia", "amd") and vram_gb >= 12.0:
        rec_engine = "ollama"
    else:
        rec_engine = "ollama"

    return HardwareProfile(
        os_name=sys_name,
        arch=arch,
        cpu_cores_physical=psutil.cpu_count(logical=False) or 1,
        cpu_cores_logical=psutil.cpu_count(logical=True) or 1,
        ram_total_gb=ram_total,
        ram_available_gb=ram_avail,
        gpu_vendor=gpu_vendor,
        gpu_name=gpu_name,
        vram_gb=vram_gb,
        recommended_tier=tier,
        recommended_model=model,
        recommended_engine=rec_engine,
    )


class PowerMeter:
    """Samples live GPU/CPU power draw (Watts) to compute Joules per inference."""

    _RAPL_PATH = Path("/sys/class/powercap/intel-rapl:0/energy_uj")

    @classmethod
    def read_rapl_uj(cls) -> Optional[int]:
        try:
            if cls._RAPL_PATH.exists():
                return int(cls._RAPL_PATH.read_text(encoding="utf-8").strip())
        except Exception:
            pass
        return None

    @classmethod
    def estimate_instant_watts(cls) -> float:
        nv = _probe_nvidia_gpu()
        if nv is not None and nv[2] is not None and nv[2] > 0:
            return round(nv[2], 2)
        # Software TDP estimate from active CPU utilization (15W idle + up to 45W load)
        try:
            cpu_pct = psutil.cpu_percent(interval=None) or 18.0
        except Exception:
            cpu_pct = 18.0
        return round(14.0 + (cpu_pct / 100.0) * 42.0, 2)


class TelemetryLedger:
    """Persists and summarizes Intelligence-Per-Watt, latency, FLOPs, and cost metrics."""

    def __init__(self, ledger_path: Optional[Path] = None) -> None:
        base = get_user_data_dir() / "telemetry"
        base.mkdir(parents=True, exist_ok=True)
        self.ledger_path = Path(ledger_path) if ledger_path is not None else (base / "inference_telemetry.jsonl")

    def record(self, rec: InferenceRecord) -> None:
        try:
            self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.ledger_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec.to_dict()) + "\n")
        except Exception as exc:
            logger.debug(f"[TelemetryLedger] Could not persist record: {exc}")

    def load_recent(self, limit: int = 100) -> List[Dict[str, Any]]:
        if not self.ledger_path.exists():
            return []
        try:
            lines = self.ledger_path.read_text(encoding="utf-8").splitlines()
            out = []
            for line in lines[-limit:]:
                if line.strip():
                    out.append(json.loads(line))
            return out
        except Exception:
            return []

    def summarize(self, limit: int = 200) -> Dict[str, Any]:
        rows = self.load_recent(limit=limit)
        if not rows:
            return {
                "total_calls": 0,
                "local_ratio": 0.0,
                "avg_latency_ms": 0.0,
                "avg_tokens_per_sec": 0.0,
                "total_energy_joules": 0.0,
                "avg_tokens_per_joule": 0.0,
                "total_cost_usd": 0.0,
            }
        n = len(rows)
        local_n = sum(1 for r in rows if r.get("locality") == "local")
        total_j = sum(float(r.get("energy_joules", 0.0)) for r in rows)
        total_toks = sum(int(r.get("completion_tokens", 0)) for r in rows)
        return {
            "total_calls": n,
            "local_calls": local_n,
            "cloud_calls": n - local_n,
            "local_ratio": round(local_n / n, 3),
            "avg_latency_ms": round(sum(float(r.get("latency_ms", 0)) for r in rows) / n, 1),
            "avg_tokens_per_sec": round(sum(float(r.get("tokens_per_sec", 0)) for r in rows) / n, 2),
            "total_energy_joules": round(total_j, 3),
            "avg_tokens_per_joule": round(total_toks / max(total_j, 0.001), 3),
            "total_cost_usd": round(sum(float(r.get("cost_usd", 0.0)) for r in rows), 6),
        }


@dataclass
class RouteDecision:
    backend: str
    model: str
    locality: str  # "local" | "cloud"
    reason: str
    endpoint: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class EngineRouter:
    """Hardware-aware local-first inference router across 7 local engines + 2 cloud fallbacks."""

    _instance: Optional[EngineRouter] = None

    def __init__(self, ledger_path: Optional[Path] = None) -> None:
        self.hardware = detect_hardware_profile()
        self.ledger = TelemetryLedger(ledger_path=ledger_path)
        self._health_cache: Dict[str, Tuple[bool, List[str], float]] = {}

    @classmethod
    def get_instance(cls) -> EngineRouter:
        if cls._instance is None:
            cls._instance = EngineRouter()
        return cls._instance

    def probe_local_backend(self, name: str, timeout: float = 0.8) -> Tuple[bool, List[str]]:
        spec = LOCAL_BACKEND_SPECS.get(name)
        if not spec:
            return False, []
        now = time.time()
        cached = self._health_cache.get(name)
        if cached and (now - cached[2]) < 15.0:
            return cached[0], cached[1]

        models: List[str] = []
        ok = False
        try:
            req = urllib.request.Request(spec["health_url"], method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if 200 <= resp.status < 300:
                    ok = True
                    raw = resp.read().decode("utf-8", errors="ignore")
                    if raw.strip().startswith("{"):
                        payload = json.loads(raw)
                        if "models" in payload and isinstance(payload["models"], list):
                            models = [str(m.get("name", "")) for m in payload["models"] if isinstance(m, dict)]
                        elif "data" in payload and isinstance(payload["data"], list):
                            models = [str(m.get("id", "")) for m in payload["data"] if isinstance(m, dict)]
        except Exception:
            ok = False

        self._health_cache[name] = (ok, models, now)
        return ok, models

    def discover_healthy_local_backends(self) -> Dict[str, List[str]]:
        ordered = [self.hardware.recommended_engine] + [
            k for k in LOCAL_BACKEND_SPECS if k != self.hardware.recommended_engine
        ]
        healthy: Dict[str, List[str]] = {}
        for name in ordered:
            ok, models = self.probe_local_backend(name)
            if ok:
                healthy[name] = models
        return healthy

    def select_route(
        self,
        prompt: str,
        *,
        requires_vision: bool = False,
        requires_live_audio: bool = False,
        privacy_sensitive: bool = False,
        prefer_local: bool = True,
        healthy_local_override: Optional[Dict[str, List[str]]] = None,
    ) -> RouteDecision:
        """Selects the optimal local or cloud backend for a query."""
        est_tokens = max(1, len(prompt or "") // 4)
        healthy = (
            healthy_local_override
            if healthy_local_override is not None
            else self.discover_healthy_local_backends()
        )

        if requires_live_audio:
            return RouteDecision(
                backend="gemini",
                model="gemini-2.5-flash-native-audio-latest",
                locality="cloud",
                reason="Live bidirectional native audio requires Gemini Live API.",
            )

        if requires_vision and not privacy_sensitive:
            return RouteDecision(
                backend="gemini",
                model="gemini-2.5-flash",
                locality="cloud",
                reason="Multimodal screen/camera vision routed to Gemini 2.5 Flash.",
            )

        if prefer_local and healthy and (est_tokens <= 12000 or privacy_sensitive):
            backend = next(iter(healthy.keys()))
            installed_models = [m for m in healthy[backend] if m]
            chosen_model = (
                self.hardware.recommended_model
                if self.hardware.recommended_model in installed_models
                else (installed_models[0] if installed_models else LOCAL_BACKEND_SPECS[backend]["default_model"])
            )
            return RouteDecision(
                backend=backend,
                model=chosen_model,
                locality="local",
                reason=(
                    "Privacy-sensitive turn kept on-device."
                    if privacy_sensitive
                    else f"Local-first route ({self.hardware.recommended_tier} tier)."
                ),
                endpoint=LOCAL_BACKEND_SPECS[backend]["chat_url"],
            )

        # Cloud fallback (Groq free-tier first if configured, then Gemini, then OpenRouter)
        from core.secrets_vault import get_secret

        if get_secret("groq_api_key") and est_tokens <= 8000:
            return RouteDecision(
                backend="groq",
                model="llama-3.3-70b-versatile",
                locality="cloud",
                reason="Free-tier Groq LPU fallback ($0.00 cost).",
                endpoint="https://api.groq.com/openai/v1/chat/completions",
            )
        if get_secret("gemini_api_key"):
            return RouteDecision(
                backend="gemini",
                model="gemini-2.5-flash",
                locality="cloud",
                reason="No local engine online or long-context escalation; falling back to Gemini.",
            )
        return RouteDecision(
            backend="openrouter",
            model="openrouter/auto",
            locality="cloud",
            reason="Cloud fallback via OpenRouter.",
        )

    def generate(
        self,
        prompt: str,
        *,
        system_prompt: str = "",
        requires_vision: bool = False,
        privacy_sensitive: bool = False,
        prefer_local: bool = True,
        temperature: float = 0.4,
    ) -> Dict[str, Any]:
        """Executes inference on the selected backend and records Intelligence-Per-Watt telemetry."""
        decision = self.select_route(
            prompt,
            requires_vision=requires_vision,
            privacy_sensitive=privacy_sensitive,
            prefer_local=prefer_local,
        )

        rapl_start = PowerMeter.read_rapl_uj()
        watts_before = PowerMeter.estimate_instant_watts()
        t0 = time.perf_counter()
        text = ""
        ok = True

        try:
            if decision.locality == "local":
                messages = []
                if system_prompt:
                    messages.append({"role": "system", "content": system_prompt})
                messages.append({"role": "user", "content": prompt})
                body = json.dumps(
                    {"model": decision.model, "messages": messages, "temperature": temperature}
                ).encode("utf-8")
                req = urllib.request.Request(
                    decision.endpoint,
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=60.0) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                    text = (
                        payload.get("choices", [{}])[0]
                        .get("message", {})
                        .get("content", "")
                        .strip()
                    )
            elif decision.backend == "groq":
                from core.groq_voice_presenter import GroqFreeClient

                msgs = []
                if system_prompt:
                    msgs.append({"role": "system", "content": system_prompt})
                msgs.append({"role": "user", "content": prompt})
                groq_res = GroqFreeClient(default_model=decision.model).chat_completion(
                    msgs, temperature=temperature
                )
                if not groq_res.get("success"):
                    raise RuntimeError(groq_res.get("error", "Groq error"))
                text = str(groq_res.get("text", "")).strip()
            elif decision.backend == "gemini":
                from google import genai
                from google.genai import types as genai_types
                from core.secrets_vault import get_gemini_api_key

                client = genai.Client(api_key=get_gemini_api_key())
                cfg = genai_types.GenerateContentConfig(
                    system_instruction=system_prompt or None,
                    temperature=temperature,
                )
                resp = client.models.generate_content(
                    model=decision.model,
                    contents=prompt,
                    config=cfg,
                )
                text = (resp.text or "").strip()
            else:
                from or_client import client as or_client

                msgs = []
                if system_prompt:
                    msgs.append({"role": "system", "content": system_prompt})
                msgs.append({"role": "user", "content": prompt})
                text = (or_client.chat_completion(msgs) or "").strip()
        except Exception as exc:
            ok = False
            text = f"Inference error on {decision.backend}: {exc}"

        dt = max(0.001, time.perf_counter() - t0)
        rapl_end = PowerMeter.read_rapl_uj()
        watts_after = PowerMeter.estimate_instant_watts()
        avg_watts = round((watts_before + watts_after) / 2.0, 2)

        if rapl_start is not None and rapl_end is not None and rapl_end >= rapl_start:
            energy_joules = round((rapl_end - rapl_start) / 1_000_000.0, 4)
            avg_watts = round(energy_joules / dt, 2)
        else:
            energy_joules = round(avg_watts * dt, 4)

        p_toks = max(1, len(prompt) // 4)
        c_toks = max(1, len(text) // 4) if ok and text else 0
        tok_s = round(c_toks / dt, 2)
        tok_j = round(c_toks / max(energy_joules, 0.0001), 3)

        # Approx 2 * params * tokens FLOPs (assume ~7B active params => 14 GFLOPs/token)
        est_gflops = round((p_toks + c_toks) * 14.0, 1)
        cost_usd = (
            0.0
            if decision.locality == "local"
            else round(((p_toks + c_toks) / 1_000_000.0) * CLOUD_COST_PER_1M_USD.get(decision.backend, 0.30), 6)
        )

        record = InferenceRecord(
            timestamp=time.time(),
            backend=decision.backend,
            model=decision.model,
            locality=decision.locality,
            reason=decision.reason,
            latency_ms=round(dt * 1000.0, 1),
            prompt_tokens=p_toks,
            completion_tokens=c_toks,
            tokens_per_sec=tok_s,
            avg_watts=avg_watts,
            energy_joules=energy_joules,
            tokens_per_joule=tok_j,
            estimated_gflops=est_gflops,
            cost_usd=cost_usd,
            success=ok,
        )
        self.ledger.record(record)
        return {
            "success": ok,
            "text": text,
            "route": decision.to_dict(),
            "telemetry": record.to_dict(),
            "badge": record.format_badge(),
        }
