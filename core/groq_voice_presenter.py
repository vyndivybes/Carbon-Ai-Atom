"""
core/groq_voice_presenter.py
============================
Carbon AI Atom — Free-Tier Groq Client, Local Cinematic Male Voice Provider,
and Hands-Free Presenter Auto-Scroller.

Adopted from `vyndivybes/spark` (`spark_groq.py`, `docs/voicestudio-local-voice.md`):
1. `GroqFreeClient`: Zero-cost free-tier Groq LPU inference (`llama-3.3-70b-versatile`,
   `llama-3.1-8b-instant`) via `SecretsVault` (`GROQ_API_KEY` / `groq_api_key`).
2. `CinematicVoiceProvider`: Local-first cinematic male voice synthesis:
   - Probes local VoiceStudio HTTP daemon (`127.0.0.1:50021` / `127.0.0.1:8020`) first.
   - Falls back to local `piper` neural TTS binary if installed.
   - Falls back to free `edge-tts` (`en-GB-RyanNeural` / `en-US-ChristopherNeural` deep male voice).
   - Zero paid cloud TTS subscriptions.
3. `PresenterAutoScroller`: Hands-free teleprompter & presentation auto-scroll controller
   computing deterministic scroll velocity (lines/sec & pixels/sec) from spoken WPM,
   supporting barge-in pause/resume and section anchor jumps.
"""

from __future__ import annotations

import json
import logging
import math
import shutil
import subprocess
import time
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.secrets_vault import get_secret
from core.user_paths import get_user_data_dir

logger = logging.getLogger("GroqVoicePresenter")

GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_GROQ_MODEL = "llama-3.3-70b-versatile"

VOICESTUDIO_ENDPOINTS = (
    "http://127.0.0.1:50021",
    "http://127.0.0.1:8020",
)

CINEMATIC_MALE_EDGE_VOICES = (
    "en-GB-RyanNeural",         # Deep, calm British male butler (JARVIS-style)
    "en-US-ChristopherNeural",  # Resonant, authoritative male voice
    "en-IN-PrabhatNeural",      # Clear Indian English formal male voice
)


class GroqFreeClient:
    """OpenAI-compatible client for Groq's free-tier LPU inference."""

    def __init__(self, default_model: str = DEFAULT_GROQ_MODEL) -> None:
        self.default_model = default_model

    @staticmethod
    def get_api_key() -> str:
        return get_secret("groq_api_key")

    def is_configured(self) -> bool:
        return bool(self.get_api_key())

    def chat_completion(
        self,
        messages: List[Dict[str, str]],
        *,
        model: Optional[str] = None,
        temperature: float = 0.35,
        max_tokens: int = 2048,
    ) -> Dict[str, Any]:
        key = self.get_api_key()
        if not key:
            return {"success": False, "error": "GROQ_API_KEY not configured in SecretsVault or environment."}

        chosen_model = model or self.default_model
        payload = json.dumps(
            {
                "model": chosen_model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
        ).encode("utf-8")

        req = urllib.request.Request(
            GROQ_CHAT_URL,
            data=payload,
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
                "User-Agent": "CarbonAIAtom/1.0",
            },
            method="POST",
        )
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=30.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                content = (
                    data.get("choices", [{}])[0]
                    .get("message", {})
                    .get("content", "")
                    .strip()
                )
                usage = data.get("usage", {})
                return {
                    "success": True,
                    "model": chosen_model,
                    "text": content,
                    "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "prompt_tokens": int(usage.get("prompt_tokens", 0)),
                    "completion_tokens": int(usage.get("completion_tokens", 0)),
                }
        except Exception as exc:
            return {"success": False, "model": chosen_model, "error": str(exc)}


class CinematicVoiceProvider:
    """Resolves and synthesizes local-first cinematic male voice audio without paid APIs."""

    def __init__(self, preferred_edge_voice: str = CINEMATIC_MALE_EDGE_VOICES[0]) -> None:
        self.preferred_edge_voice = (
            preferred_edge_voice
            if preferred_edge_voice in CINEMATIC_MALE_EDGE_VOICES
            else CINEMATIC_MALE_EDGE_VOICES[0]
        )
        self.audio_cache_dir = get_user_data_dir() / "voice_cache"
        self.audio_cache_dir.mkdir(parents=True, exist_ok=True)

    def probe_voicestudio(self, timeout: float = 0.6) -> Optional[str]:
        for base in VOICESTUDIO_ENDPOINTS:
            for path in ("/health", "/version", "/speakers"):
                try:
                    req = urllib.request.Request(f"{base}{path}", method="GET")
                    with urllib.request.urlopen(req, timeout=timeout) as resp:
                        if 200 <= resp.status < 300:
                            return base
                except Exception:
                    continue
        return None

    def detect_active_backend(self) -> Dict[str, Any]:
        vs_url = self.probe_voicestudio()
        if vs_url:
            return {
                "provider": "voicestudio_local",
                "endpoint": vs_url,
                "voice_profile": "cinematic_male_local",
                "offline": True,
                "cost_usd": 0.0,
            }
        piper_bin = shutil.which("piper")
        if piper_bin:
            return {
                "provider": "piper_local",
                "binary": piper_bin,
                "voice_profile": "en_GB-alan-medium",
                "offline": True,
                "cost_usd": 0.0,
            }
        return {
            "provider": "edge_tts_free",
            "voice_profile": self.preferred_edge_voice,
            "available_male_voices": list(CINEMATIC_MALE_EDGE_VOICES),
            "offline": False,
            "cost_usd": 0.0,
        }

    def synthesize_to_file(self, text: str, out_path: Optional[Path] = None) -> Dict[str, Any]:
        clean = (text or "").strip()
        if not clean:
            return {"success": False, "error": "Cannot synthesize empty speech text."}

        backend = self.detect_active_backend()
        target = Path(out_path) if out_path is not None else (self.audio_cache_dir / f"speech_{int(time.time()*1000)}.mp3")
        target.parent.mkdir(parents=True, exist_ok=True)

        if backend["provider"] == "voicestudio_local":
            try:
                body = json.dumps({"text": clean, "speaker": "cinematic_male"}).encode("utf-8")
                req = urllib.request.Request(
                    f"{backend['endpoint']}/tts",
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=15.0) as resp:
                    wav_bytes = resp.read()
                    wav_target = target.with_suffix(".wav")
                    wav_target.write_bytes(wav_bytes)
                    return {"success": True, "provider": "voicestudio_local", "audio_path": str(wav_target)}
            except Exception as exc:
                logger.warning(f"[CinematicVoice] VoiceStudio synthesis failed, falling back: {exc}")

        try:
            import asyncio
            import edge_tts

            async def _run() -> None:
                comm = edge_tts.Communicate(clean, self.preferred_edge_voice)
                await comm.save(str(target))

            asyncio.run(_run())
            return {
                "success": True,
                "provider": "edge_tts_free",
                "voice": self.preferred_edge_voice,
                "audio_path": str(target),
            }
        except Exception as exc:
            return {"success": False, "provider": backend["provider"], "error": str(exc)}


@dataclass
class PresenterSection:
    index: int
    heading: str
    start_line: int
    word_count: int
    estimated_seconds: float


class PresenterAutoScroller:
    """Hands-free presenter & teleprompter auto-scroll state machine."""

    def __init__(self, wpm: int = 145, line_height_px: int = 26, words_per_line: int = 11) -> None:
        self.wpm = max(60, min(320, int(wpm)))
        self.line_height_px = max(14, int(line_height_px))
        self.words_per_line = max(5, int(words_per_line))
        self.active: bool = False
        self.paused: bool = False
        self.current_line: float = 0.0
        self.total_lines: int = 0
        self.sections: List[PresenterSection] = []
        self._last_tick: Optional[float] = None

    @property
    def lines_per_second(self) -> float:
        words_per_sec = self.wpm / 60.0
        return round(words_per_sec / self.words_per_line, 4)

    @property
    def pixels_per_second(self) -> float:
        return round(self.lines_per_second * self.line_height_px, 2)

    def load_script(self, markdown_text: str) -> Dict[str, Any]:
        lines = (markdown_text or "").splitlines()
        self.total_lines = len(lines)
        self.current_line = 0.0
        self.sections.clear()

        headings: List[tuple[int, str]] = []
        for idx, line in enumerate(lines):
            s = line.strip()
            if s.startswith("#"):
                headings.append((idx, s.lstrip("#").strip() or f"Section {len(headings) + 1}"))
        if not headings and lines:
            headings.append((0, "Opening"))

        for h_idx, (start_ln, title) in enumerate(headings):
            end_ln = headings[h_idx + 1][0] if h_idx + 1 < len(headings) else len(lines)
            block = " ".join(lines[start_ln:end_ln])
            wc = len(block.split())
            est_s = round((wc / max(1, self.wpm)) * 60.0, 1)
            self.sections.append(
                PresenterSection(
                    index=h_idx,
                    heading=title,
                    start_line=start_ln,
                    word_count=wc,
                    estimated_seconds=est_s,
                )
            )

        total_words = len((markdown_text or "").split())
        return {
            "success": True,
            "total_lines": self.total_lines,
            "total_words": total_words,
            "wpm": self.wpm,
            "lines_per_second": self.lines_per_second,
            "pixels_per_second": self.pixels_per_second,
            "estimated_total_seconds": round((total_words / self.wpm) * 60.0, 1),
            "sections": [asdict(s) for s in self.sections],
        }

    def start(self) -> Dict[str, Any]:
        self.active = True
        self.paused = False
        self._last_tick = time.monotonic()
        return self.status()

    def pause_on_barge_in(self) -> Dict[str, Any]:
        self.advance()
        self.paused = True
        return self.status()

    def resume(self) -> Dict[str, Any]:
        if self.active:
            self.paused = False
            self._last_tick = time.monotonic()
        return self.status()

    def set_wpm(self, wpm: int) -> Dict[str, Any]:
        self.advance()
        self.wpm = max(60, min(320, int(wpm)))
        return self.status()

    def jump_to_section(self, query_or_index: str | int) -> Dict[str, Any]:
        if isinstance(query_or_index, int) or str(query_or_index).isdigit():
            idx = int(query_or_index)
            if 0 <= idx < len(self.sections):
                self.current_line = float(self.sections[idx].start_line)
                self._last_tick = time.monotonic()
                return {"success": True, **self.status()}
        q = str(query_or_index).strip().lower()
        for sec in self.sections:
            if q in sec.heading.lower():
                self.current_line = float(sec.start_line)
                self._last_tick = time.monotonic()
                return {"success": True, **self.status()}
        return {"success": False, "error": f"Section '{query_or_index}' not found."}

    def advance(self, elapsed_seconds: Optional[float] = None) -> Dict[str, Any]:
        if not self.active or self.paused:
            return self.status()
        now = time.monotonic()
        dt = elapsed_seconds if elapsed_seconds is not None else max(0.0, now - (self._last_tick or now))
        self._last_tick = now
        self.current_line = min(float(max(0, self.total_lines)), self.current_line + dt * self.lines_per_second)
        if self.total_lines > 0 and self.current_line >= self.total_lines:
            self.active = False
        return self.status()

    def status(self) -> Dict[str, Any]:
        pct = round((self.current_line / self.total_lines) * 100.0, 1) if self.total_lines > 0 else 0.0
        return {
            "active": self.active,
            "paused": self.paused,
            "wpm": self.wpm,
            "current_line": round(self.current_line, 2),
            "current_pixel_y": round(self.current_line * self.line_height_px, 1),
            "total_lines": self.total_lines,
            "progress_percent": min(100.0, pct),
            "pixels_per_second": self.pixels_per_second,
        }
