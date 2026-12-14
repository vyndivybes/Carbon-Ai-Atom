"""
core/doctor.py
==============
`carbon doctor` — End-to-End Environment, Hardware, Engine & Security Diagnostics
for Carbon AI Atom (inspired by OpenJarvis `jarvis doctor`).

Can be invoked:
- CLI: `python main.py doctor` or `python -m core.doctor`
- Voice / Tool: `carbon_doctor` action
"""

from __future__ import annotations

import json
import platform
import shutil
import sys
from dataclasses import asdict, dataclass
from typing import Any, Dict, List

from core.engine_router import EngineRouter, detect_hardware_profile
from core.knowledge_galaxy import KnowledgeGalaxyEngine
from core.secrets_vault import get_secret, get_vault
from core.skills_engine import UniversalSkillsEngine


@dataclass
class DoctorCheck:
    name: str
    status: str  # "ok" | "warn" | "fail"
    detail: str
    fix: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def run_carbon_doctor(probe_network_engines: bool = True) -> Dict[str, Any]:
    """Runs all readiness & health checks and returns structured report + formatted summary."""
    checks: List[DoctorCheck] = []

    # 1. Python & OS Runtime
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    py_ok = (3, 11) <= sys.version_info[:2] < (3, 14)
    checks.append(
        DoctorCheck(
            name="python_runtime",
            status="ok" if py_ok else "warn",
            detail=f"Python {py_ver} on {platform.system()} ({platform.machine()})",
            fix="" if py_ok else "Use Python 3.11 or 3.12 for full native wheel compatibility.",
        )
    )

    # 2. Hardware Accelerator & Recommended Local Model Tier
    hw = detect_hardware_profile()
    checks.append(
        DoctorCheck(
            name="hardware_accelerator",
            status="ok",
            detail=(
                f"{hw.gpu_name} | VRAM: {hw.vram_gb} GB | RAM: {hw.ram_available_gb}/{hw.ram_total_gb} GB | "
                f"Recommended Local Tier: {hw.recommended_tier} ({hw.recommended_model} via {hw.recommended_engine})"
            ),
        )
    )

    # 3. Encrypted Secrets Vault & Cloud Credentials
    vault = get_vault()
    has_gemini = bool(get_secret("gemini_api_key"))
    has_or = bool(get_secret("openrouter_api_key"))
    vault_encrypted = vault.vault_path.exists()
    checks.append(
        DoctorCheck(
            name="secrets_vault",
            status="ok" if (has_gemini or has_or) else "warn",
            detail=(
                f"Fernet Vault: {'active' if vault_encrypted else 'standby'} | "
                f"Gemini Key: {'configured' if has_gemini else 'missing'} | "
                f"OpenRouter Key: {'configured' if has_or else 'missing'}"
            ),
            fix="" if (has_gemini or has_or) else "Set GEMINI_API_KEY or configure keys in Carbon Settings.",
        )
    )

    # 4. Local Inference Engines (Ollama / vLLM / llama.cpp / MLX / LM Studio)
    router = EngineRouter.get_instance()
    healthy_local = router.discover_healthy_local_backends() if probe_network_engines else {}
    ollama_bin = shutil.which("ollama")
    if healthy_local:
        engines_str = ", ".join(f"{k} ({len(v)} models)" for k, v in healthy_local.items())
        checks.append(DoctorCheck(name="local_engines", status="ok", detail=f"Online: {engines_str}"))
    else:
        checks.append(
            DoctorCheck(
                name="local_engines",
                status="warn",
                detail=f"No local engine daemon responding (ollama binary: {'installed' if ollama_bin else 'not found'}).",
                fix=f"Install Ollama and run `ollama pull {hw.recommended_model}` for $0 offline local-first AI.",
            )
        )

    # 5. PyQt6 & WebEngine 3D HUD Readiness
    try:
        import PyQt6.QtWidgets  # noqa: F401
        import PyQt6.QtWebEngineWidgets  # noqa: F401
        checks.append(DoctorCheck(name="gui_webengine", status="ok", detail="PyQt6 + QtWebEngine 3D WebGL ready."))
    except Exception as exc:
        checks.append(
            DoctorCheck(
                name="gui_webengine",
                status="fail",
                detail=f"GUI import error: {exc}",
                fix="Run `pip install PyQt6 PyQt6-WebEngine`.",
            )
        )

    # 6. Audio I/O Stack
    try:
        import sounddevice as sd
        devs = sd.query_devices()
        checks.append(DoctorCheck(name="audio_stack", status="ok", detail=f"PortAudio ready ({len(devs)} audio devices detected)."))
    except Exception as exc:
        checks.append(
            DoctorCheck(
                name="audio_stack",
                status="warn",
                detail=f"Audio device query unavailable: {exc}",
                fix="Ensure PortAudio / system microphone drivers are active.",
            )
        )

    # 7. Vision & Hand-Gesture Tracking
    try:
        import cv2  # noqa: F401
        import mediapipe  # noqa: F401
        checks.append(DoctorCheck(name="vision_gestures", status="ok", detail="OpenCV + MediaPipe H.O.L.O. hand tracking ready."))
    except Exception as exc:
        checks.append(
            DoctorCheck(
                name="vision_gestures",
                status="warn",
                detail=f"Vision stack partial: {exc}",
                fix="Run `pip install opencv-python mediapipe`.",
            )
        )

    # 8. 3D Knowledge Galaxy & Skills Catalog
    galaxy = KnowledgeGalaxyEngine.get_instance().build_graph()
    skills_count = len(UniversalSkillsEngine.get_instance().list_skills())
    checks.append(
        DoctorCheck(
            name="knowledge_and_skills",
            status="ok",
            detail=(
                f"Knowledge Galaxy: {galaxy['node_count']} stars, {galaxy['link_count']} links | "
                f"Installed SKILL.md packs: {skills_count}"
            ),
        )
    )

    # 9. Energy & Cost Telemetry Summary
    telem = router.ledger.summarize()
    checks.append(
        DoctorCheck(
            name="telemetry_ledger",
            status="ok",
            detail=(
                f"Recorded calls: {telem['total_calls']} (local ratio: {int(telem['local_ratio']*100)}%) | "
                f"Energy: {telem['total_energy_joules']} J | Spend: ${telem['total_cost_usd']:.4f}"
            ),
        )
    )

    icons = {"ok": "✅", "warn": "⚠️", "fail": "❌"}
    lines = ["⚛ CARBON AI ATOM — SYSTEM DOCTOR REPORT", "=" * 46]
    for c in checks:
        lines.append(f"{icons.get(c.status, '•')} [{c.name}] {c.detail}")
        if c.fix:
            lines.append(f"    ↳ Fix: {c.fix}")

    overall_ok = all(c.status != "fail" for c in checks)
    return {
        "success": overall_ok,
        "hardware": hw.to_dict(),
        "checks": [c.to_dict() for c in checks],
        "telemetry": telem,
        "formatted": "\n".join(lines),
    }


if __name__ == "__main__":
    report = run_carbon_doctor()
    print(report["formatted"])
    if "--json" in sys.argv:
        print(json.dumps(report, indent=2))
    sys.exit(0 if report["success"] else 1)
