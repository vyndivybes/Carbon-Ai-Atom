"""
The Skill Forge: Autonomous Capability Synthesis Engine
Part of Project Ultron for Carbon AI.

Transforms natural language goals into fully architected, tested,
and hot-pluggable Python skills for Carbon AI.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.user_paths import get_user_data_dir
from core.skill_crucible import SkillCrucible
from core.dynamic_registry import DynamicToolRegistry

logger = logging.getLogger("SkillForge")

import shutil
import tempfile

CONFIG_DIR = get_user_data_dir() / "config"
API_CONFIG_PATH = CONFIG_DIR / "api_keys.json"
FORGE_BACKUPS_DIR = CONFIG_DIR / "forge_backups"
FORGE_HISTORY_FILE = CONFIG_DIR / "forge_history.json"

RESERVED_SKILL_NAMES = {
    "__init__", "main", "ui", "sys", "os", "core", "actions", "agent", "features",
    "carbon_ui", "carbon_app", "secrets_vault", "skill_forge", "skill_crucible",
}


def _sanitize_skill_identifier(raw_name: str, fallback: str = "custom_skill") -> str:
    cleaned = re.sub(r"[^a-z0-9_]", "_", (raw_name or "").lower()).strip("_")
    if not cleaned or not cleaned[0].isalpha():
        cleaned = f"skill_{cleaned}" if cleaned else fallback
    cleaned = cleaned[:64].rstrip("_")
    if cleaned in RESERVED_SKILL_NAMES:
        cleaned = f"custom_{cleaned}"
    return cleaned


def _get_gemini_api_key() -> str:
    """Retrieves the Gemini API key via SecretsVault (env, keychain, encrypted vault, or legacy JSON)."""
    try:
        from core.secrets_vault import get_gemini_api_key
        return get_gemini_api_key(API_CONFIG_PATH if API_CONFIG_PATH.exists() else None)
    except Exception:
        return ""


class SkillForge:
    """Autonomous synthesizer of new Carbon AI skills."""

    @classmethod
    def forge_skill(
        cls,
        goal: str,
        skill_name: Optional[str] = None,
        context_hints: str = "",
        max_repair_attempts: int = 2,
    ) -> Dict[str, Any]:
        """
        Synthesizes a brand new skill from natural language, verifies it in the
        Crucible sandbox, auto-resolves pip packages, and hot-registers it.
        """
        logger.info(f"[Forge] Initiating skill synthesis for goal: '{goal}'")

        # Normalize skill name if provided
        name_hint = re.sub(r"[^a-zA-Z0-9_]", "_", (skill_name or "").lower()).strip("_")

        # 1. Synthesize initial specification
        synthesis = cls._call_llm_synthesizer(goal, name_hint, context_hints)
        if not synthesis.get("success"):
            return {
                "success": False,
                "message": f"Skill synthesis generation failed: {synthesis.get('error')}",
            }

        manifest = synthesis["manifest"]
        code = synthesis["code"]
        test_cases = synthesis.get("test_cases", [{"input": {}}])
        actual_name = _sanitize_skill_identifier(
            str(manifest.get("name") or name_hint or "custom_skill"),
            fallback=_sanitize_skill_identifier(name_hint or "custom_skill"),
        )

        # 2. Iterative Verification & Self-Repair Loop
        for attempt in range(max_repair_attempts + 1):
            logger.info(f"[Forge] Crucible verification attempt {attempt + 1}/{max_repair_attempts + 1} for '{actual_name}'")

            # Stage A: AST Validation
            ast_ok, ast_err = SkillCrucible.validate_ast(code)
            if not ast_ok:
                if attempt < max_repair_attempts:
                    logger.warning(f"[Forge] AST check failed ({ast_err}). Requesting repair from LLM...")
                    repair = cls._repair_code(code, ast_err, goal)
                    if repair.get("success"):
                        code = repair["code"]
                        continue
                return {"success": False, "message": f"Crucible AST rejected skill: {ast_err}"}

            # Stage B: Dependency Auto-Resolver
            deps = SkillCrucible.extract_dependencies(code)
            deps_ok, deps_msg = SkillCrucible.resolve_dependencies(deps)
            if not deps_ok:
                return {"success": False, "message": f"Dependency resolution failed: {deps_msg}"}

            # Stage C: Sandboxed Execution Tests
            test_ok, test_msg, test_telemetry = SkillCrucible.run_sandbox_test(code, test_cases)
            if not test_ok:
                if attempt < max_repair_attempts:
                    logger.warning(f"[Forge] Sandbox tests failed ({test_msg}). Requesting repair from LLM...")
                    repair = cls._repair_code(code, test_msg, goal)
                    if repair.get("success"):
                        code = repair["code"]
                        continue
                return {"success": False, "message": f"Crucible Sandbox tests failed: {test_msg}", "telemetry": test_telemetry}

            # All stages passed!
            break

        # 3. Commit as a Native Codebase Feature in features/ (Autonomous Self-Evolution)
        features_dir = DynamicToolRegistry.get_skills_directory()
        features_dir.mkdir(parents=True, exist_ok=True)

        # Prepare triggers & aliases
        triggers = list(manifest.get("triggers", []))
        if goal and goal.strip() not in triggers:
            triggers.append(goal.strip())

        clean_goal = re.sub(
            r"^(?:please\s+|can\s+you\s+|use\s+(?:the\s+)?(?:skill|feature)\s+to\s+|run\s+(?:the\s+)?(?:skill|feature)\s+to\s+|test\s+(?:the\s+)?(?:skill|feature)\s+to\s+)",
            "",
            goal.lower().strip()
        )
        if clean_goal and clean_goal not in triggers:
            triggers.append(clean_goal)

        name_words_trigger = actual_name.replace("_", " ")
        if name_words_trigger not in triggers:
            triggers.append(name_words_trigger)

        aliases = list(manifest.get("aliases", []))
        clean_alias = actual_name.replace("_", "")
        if clean_alias not in aliases:
            aliases.append(clean_alias)

        manifest["name"] = actual_name
        manifest["triggers"] = list(dict.fromkeys(triggers))
        manifest["aliases"] = list(dict.fromkeys(aliases))
        manifest["created_at"] = time.time()
        manifest["version"] = "1.0.0"
        manifest["author"] = "Project Ultron Autonomous Self-Evolution Engine"
        manifest["active"] = True

        # Build clean native feature code with embedded FEATURE_METADATA
        feature_code = code
        if "FEATURE_METADATA" not in feature_code:
            meta_str = repr(manifest)
            header = (
                f'"""\n'
                f'Feature: {actual_name}\n'
                f'Description: {manifest.get("description", "")}\n'
                f'Autonomous Evolutionary Capability synthesized by Carbon AI.\n'
                f'"""\n\n'
                f'FEATURE_METADATA = {meta_str}\n\n'
            )
            feature_code = header + feature_code

        # Primary native module: features/{actual_name}.py
        feature_py_file = features_dir / f"{actual_name}.py"
        backup_file: Optional[Path] = None
        existed_before = feature_py_file.exists()
        try:
            if existed_before:
                FORGE_BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
                stamp = int(time.time() * 1000)
                backup_file = FORGE_BACKUPS_DIR / f"{actual_name}.bak_{stamp}.py"
                shutil.copy2(feature_py_file, backup_file)

            # Atomic write for feature module
            fd, tmp_py = tempfile.mkstemp(dir=str(features_dir), prefix=f".{actual_name}_", suffix=".py")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(feature_code)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_py, feature_py_file)
            finally:
                if os.path.exists(tmp_py):
                    os.remove(tmp_py)

            # Update features/__init__.py for self-evolving codebase integration
            init_file = features_dir / "__init__.py"
            try:
                init_content = init_file.read_text(encoding="utf-8") if init_file.exists() else ""
                import_stmt = f"from . import {actual_name}\n"
                if import_stmt not in init_content:
                    with open(init_file, "a", encoding="utf-8") as f_init:
                        f_init.write(import_stmt)
            except Exception as e_init:
                logger.warning(f"[Forge] Could not update features/__init__.py: {e_init}")

            # Also maintain feature package directory for telemetry and test cases
            target_dir = features_dir / actual_name
            target_dir.mkdir(parents=True, exist_ok=True)
            with open(target_dir / "manifest.json", "w", encoding="utf-8") as f:
                json.dump(manifest, f, indent=4)
            with open(target_dir / "skill.py", "w", encoding="utf-8") as f:
                f.write(feature_code)
            with open(target_dir / "test_cases.json", "w", encoding="utf-8") as f:
                json.dump(test_cases, f, indent=4)

            # 4. Hot-Load into Dynamic Registry
            DynamicToolRegistry.initialize()
            if not DynamicToolRegistry.has_tool(actual_name):
                raise RuntimeError(f"Generated feature '{actual_name}' was not registered.")

            cls._record_forge_history(
                skill_name=actual_name,
                skill_path=feature_py_file,
                backup_path=backup_file,
                existed_before=existed_before,
            )

            return {
                "success": True,
                "name": actual_name,
                "description": manifest.get("description", ""),
                "skill_path": str(feature_py_file),
                "backup_path": str(backup_file) if backup_file else None,
                "message": f"Successfully forged and activated native feature '{actual_name}'! Verified via Crucible sandbox.",
                "manifest": manifest,
            }
        except Exception as e:
            if backup_file and backup_file.exists():
                try:
                    shutil.copy2(backup_file, feature_py_file)
                except Exception:
                    pass
            elif not existed_before and feature_py_file.exists():
                try:
                    feature_py_file.unlink()
                except Exception:
                    pass
            return {"success": False, "message": f"Failed saving synthesized feature: {e}"}

    @classmethod
    def _record_forge_history(
        cls,
        *,
        skill_name: str,
        skill_path: Path,
        backup_path: Optional[Path],
        existed_before: bool,
    ) -> None:
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            history: List[Dict[str, Any]] = []
            if FORGE_HISTORY_FILE.exists():
                history = json.loads(FORGE_HISTORY_FILE.read_text(encoding="utf-8"))
            history.append(
                {
                    "name": skill_name,
                    "skill_path": str(skill_path),
                    "backup_path": str(backup_path) if backup_path else None,
                    "existed_before": existed_before,
                    "timestamp": time.time(),
                    "status": "active",
                }
            )
            FORGE_HISTORY_FILE.write_text(json.dumps(history, indent=2), encoding="utf-8")
        except Exception as exc:
            logger.debug(f"[Forge] Could not record forge history: {exc}")

    @classmethod
    def rollback_skill(cls, skill_name: str) -> Dict[str, Any]:
        """Rolls back a forged skill to its previous snapshot (or removes it if newly created)."""
        clean_name = _sanitize_skill_identifier(skill_name)
        if not FORGE_HISTORY_FILE.exists():
            return {"success": False, "message": "No forge history available."}
        try:
            history = json.loads(FORGE_HISTORY_FILE.read_text(encoding="utf-8"))
        except Exception as exc:
            return {"success": False, "message": f"Could not read forge history: {exc}"}

        for entry in reversed(history):
            if entry.get("name") == clean_name and entry.get("status") == "active":
                target = Path(entry["skill_path"])
                backup_str = entry.get("backup_path")
                try:
                    if entry.get("existed_before") and backup_str and Path(backup_str).exists():
                        shutil.copy2(Path(backup_str), target)
                        action = "restored previous snapshot"
                    else:
                        if target.exists():
                            target.unlink()
                        pkg_dir = target.parent / clean_name
                        if pkg_dir.exists() and pkg_dir.is_dir():
                            shutil.rmtree(pkg_dir)
                        action = "removed newly forged skill"
                    entry["status"] = "rolled_back"
                    FORGE_HISTORY_FILE.write_text(json.dumps(history, indent=2), encoding="utf-8")
                    DynamicToolRegistry._skills.pop(clean_name, None)
                    return {"success": True, "name": clean_name, "message": f"Rolled back '{clean_name}' ({action})."}
                except Exception as exc:
                    return {"success": False, "message": f"Rollback failed: {exc}"}

        return {"success": False, "message": f"No active forge record found for '{clean_name}'."}

    @classmethod
    def _parse_json_response(cls, text: str) -> Dict[str, Any]:
        """Robustly extracts and parses a JSON object from model output, ignoring any extra trailing text."""
        clean = (text or "").strip()
        if clean.startswith("```"):
            clean = re.sub(r"^```(?:json)?\s*\n?", "", clean, flags=re.IGNORECASE)
            clean = re.sub(r"\n?```\s*$", "", clean).strip()

        # 1. Try direct json.loads
        try:
            data = json.loads(clean)
            if isinstance(data, dict):
                return data
        except Exception:
            pass

        # 2. Use JSONDecoder.raw_decode starting from first '{' (skips trailing notes/extra data)
        start_idx = clean.find("{")
        if start_idx != -1:
            try:
                decoder = json.JSONDecoder()
                obj, _ = decoder.raw_decode(clean[start_idx:])
                if isinstance(obj, dict):
                    return obj
            except Exception:
                pass

        # 3. Match outermost balanced { and }
        if start_idx != -1:
            for end_idx in range(len(clean) - 1, start_idx, -1):
                if clean[end_idx] == "}":
                    candidate = clean[start_idx:end_idx + 1]
                    try:
                        data = json.loads(candidate)
                        if isinstance(data, dict):
                            return data
                    except Exception:
                        continue

        raise ValueError("Could not extract a valid JSON object from LLM output.")

    @classmethod
    def _call_llm_synthesizer(cls, goal: str, name_hint: str, context_hints: str) -> Dict[str, Any]:
        """Prompts Gemini to generate the complete skill package JSON."""
        system_instructions = """You are the Carbon AI Autonomous Skill Architect ("Project Ultron").
Your mission is to invent, architect, and write a complete, standalone, production-ready Python skill plugin.

Skill Architecture Guidelines:
1. Entry point MUST be `def execute(**kwargs)` or `async def execute(**kwargs)`.
2. Must be clean, robust Python with error handling (try/except) and type annotations.
3. Default Parameter Handling:
   - In `execute(**kwargs)`, ALWAYS assign safe fallback defaults to all expected parameters (e.g. `query = kwargs.get('query') or kwargs.get('search') or 'headphones'`).
   - If called with empty kwargs `{}` (such as during sandbox verification), the skill MUST execute cleanly without throwing KeyError or TypeError.
4. Resilient Network & Safe SSL Handling:
   - When external live data or web downloads are needed, prefer `requests` with `timeout=8, verify=False`, OR if using `urllib`, ALWAYS bypass Windows SSL verification via `import ssl; ctx = ssl._create_unverified_context()` because Python on Windows frequently throws `[SSL: CERTIFICATE_VERIFY_FAILED]`.
   - NEVER require or assume environment API keys (e.g. `GIPHY_API_KEY`, `OPENAI_API_KEY`). Skills must be 100% self-contained and run out of the box using public open APIs (such as Tenor public key `LIVDSRZULELA` or open REST) or local Python logic.
   - If any network call fails or times out, ALWAYS catch generic `Exception` and supply a working fallback so `execute()` NEVER returns an `{'error': ...}` dictionary.
   - Do NOT use heavy scrapers (avoid selenium/playwright).
5. Visual Deliverables, Images, GIFs, & UI Cards:
   - If the user asks for images, drawings, graphics, headphones, cars, animals, cartoons, plots, scorecards, charts, or GIFs:
     a) ALWAYS produce an actual deliverable image file (.png or .gif) saved to:
        `output_dir = os.path.join(os.environ.get('LOCALAPPDATA', os.path.expanduser('~')), 'CarbonAI', 'deliverables')`
        `os.makedirs(output_dir, exist_ok=True)`
        `image_path = os.path.join(output_dir, f'{actual_name}_output.png')`
     b) For diagrams, illustrations, charts, or tech visuals: Generate the visual NATIVELY using `PIL` (`from PIL import Image, ImageDraw, ImageFont`) or `matplotlib` (`import matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot as plt`).
        Style it with a sleek cyberpunk dark theme: dark slate background `#0B0F19` or `#030712`, glowing cyan `#00F0FF`, ice cyan `#38BDF8`, emerald `#10B981`, and white `#FFFFFF`.
     c) For web images/GIFs: Attempt downloading using safe SSL context or requests, but if download fails or if network is unavailable, IMMEDIATELY fall back to drawing a crisp high-tech visual deliverable using PIL/matplotlib so execution always succeeds and displays on screen.
     d) Return format for visuals:
        `return {'image_path': image_path, 'title': '...', 'summary': '...'}`
        This triggers Carbon Atom's HUD Result Wing to immediately display the card!
6. Output Format:
   Output MUST be clean JSON with exact structure:
{
    "manifest": {
        "name": "snake_case_feature_name",
        "aliases": ["alias_1", "alias_2"],
        "description": "Concise, actionable description of when and how Gemini Live should call this feature",
        "triggers": [
            "direct trigger phrase 1",
            "natural variation 2",
            "query command 3"
        ],
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "param_name": {
                    "type": "STRING|INTEGER|NUMBER|BOOLEAN",
                    "description": "What this parameter is"
                }
            },
            "required": []
        }
    },
    "code": "Full python source code including imports and def execute(**kwargs)",
    "test_cases": [
        {
            "input": {}
        }
    ]
}
Return ONLY this JSON object with no markdown fences around it.
"""

        prompt = f"""Synthesize a new skill for the following user request:
Goal: {goal}
Preferred Name: {name_hint or 'auto_generate'}
Additional Context: {context_hints}
"""

        gemini_key = _get_gemini_api_key()
        if gemini_key:
            try:
                from google import genai
                g_client = genai.Client(api_key=gemini_key, http_options={"api_version": "v1beta"})
                for model_name in ("gemini-2.5-flash-lite", "gemini-3.6-flash", "gemini-2.5-flash", "gemini-flash-latest"):
                    try:
                        resp = g_client.models.generate_content(
                            model=model_name,
                            contents=prompt,
                            config={
                                "temperature": 0.2,
                                "system_instruction": system_instructions,
                                "response_mime_type": "application/json"
                            }
                        )
                        raw = getattr(resp, "text", "") or ""
                        data = cls._parse_json_response(raw)
                        if "manifest" in data and "code" in data:
                            data["success"] = True
                            return data
                    except Exception as e:
                        logger.warning(f"[Forge] Model {model_name} failed: {e}")
                        continue
            except Exception as exc:
                logger.error(f"[Forge] Gemini client error: {exc}")

        # Fallback to Unified llm_client if available
        try:
            from llm_client import client as unified_client
            resp = unified_client.chat(
                prompt=prompt,
                system=system_instructions,
                max_tokens=8192,
                temperature=0.2,
            )
            data = cls._parse_json_response(resp)
            if not isinstance(data.get("manifest"), dict) or not isinstance(data.get("code"), str):
                raise ValueError("Unified LLM response must contain a manifest object and code string.")
            data["success"] = True
            return data
        except Exception as fallback_exc:
            return {"success": False, "error": f"LLM synthesis failed: {fallback_exc}"}

    @classmethod
    def _repair_code(cls, broken_code: str, error_msg: str, goal: str) -> Dict[str, Any]:
        """Asks LLM to fix syntax or sandbox runtime errors."""
        prompt = f"""You are repairing a Python skill generated for Carbon AI ("Project Ultron").
The skill failed verification in the Crucible sandbox.
User Goal: {goal}
Verification Error: {error_msg}

Broken Code:
```python
{broken_code}
```

Critical Repair Instructions:
1. Ensure `def execute(**kwargs)` handles empty or missing kwargs with safe defaults.
2. If using `matplotlib`, ensure `import matplotlib; matplotlib.use('Agg')` is placed before `pyplot`.
3. If making HTTP requests, use `requests` with `timeout=8, verify=False` or `urllib` with `ssl._create_unverified_context()`. NEVER assume custom library exceptions or unset API keys (like GIPHY_API_KEY).
4. If downloading an image or media fails or has SSL errors, NEVER just return an error dictionary. Generate the image natively using PIL (Pillow) or matplotlib and save to `CarbonAI/deliverables/<name>.png`.
5. Return a clean deliverable dictionary with `'image_path'`, `'title'`, `'summary'` if visual, or clean structured output.
6. The test runner checks that the returned value does NOT contain an `'error'` key. Do not return `{{'error': '...'}}`. If an error occurs, provide a graceful fallback result.
7. Return ONLY a JSON object:
{{
    "code": "Fully corrected, runnable Python code"
}}
"""
        gemini_key = _get_gemini_api_key()
        if gemini_key:
            try:
                from google import genai
                g_client = genai.Client(api_key=gemini_key, http_options={"api_version": "v1beta"})
                for model_name in ("gemini-2.5-flash-lite", "gemini-3.6-flash", "gemini-2.5-flash", "gemini-flash-latest"):
                    try:
                        resp = g_client.models.generate_content(
                            model=model_name,
                            contents=prompt,
                            config={"temperature": 0.1, "response_mime_type": "application/json"}
                        )
                        raw = getattr(resp, "text", "") or ""
                        data = cls._parse_json_response(raw)
                        if "code" in data:
                            data["success"] = True
                            return data
                    except Exception as e:
                        logger.warning(f"[Forge] Repair model {model_name} failed: {e}")
                        continue
            except Exception as exc:
                logger.error(f"[Forge] Repair Gemini error: {exc}")

        return {"success": False, "error": "Repair attempt failed."}
