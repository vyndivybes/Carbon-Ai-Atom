"""
Unit tests for Carbon AI Atom Security & Self-Evolution Hardening:
1. SecretsVault (Fernet encryption at rest, 0600 permissions, env precedence, legacy migration & scrubbing)
2. SkillCrucible AST Guardrails (blocking eval/exec/__import__, shell=True, os.system, banned imports, secret paths)
3. SkillForge Identifier Sanitization & Atomic Rollback Snapshots
4. AutoHealEngine Protected Core Files, Patch AST Guardrails, Atomic Commit & SHA-256 Verified Rollback
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from unittest.mock import patch

import pytest

from actions.auto_heal_engine import AutoHealEngine, SafetySandbox, TracebackAnalyzer
from core.dynamic_registry import DynamicToolRegistry
from core.secrets_vault import SecretsVault
from core.skill_crucible import SkillCrucible
from core.skill_forge import SkillForge, _sanitize_skill_identifier


def test_secrets_vault_encryption_permissions_and_migration(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    legacy_file = cfg_dir / "api_keys.json"
    legacy_file.write_text(
        json.dumps({"gemini_api_key": "AIza_LEGACY_SECRET_123", "openrouter_api_key": "sk-or-legacy"}),
        encoding="utf-8",
    )

    vault = SecretsVault(config_dir=cfg_dir, legacy_paths=[legacy_file], use_keyring=False)

    # Auto-migrates legacy plaintext into encrypted secrets.vault on first read
    assert vault.get_secret("gemini_api_key") == "AIza_LEGACY_SECRET_123"
    assert vault.vault_path.exists()
    assert vault.key_path.exists()

    # Ciphertext on disk must NOT contain plaintext secret bytes
    raw_ciphertext = vault.vault_path.read_bytes()
    assert b"AIza_LEGACY_SECRET_123" not in raw_ciphertext
    assert b"sk-or-legacy" not in raw_ciphertext

    if os.name != "nt":
        assert stat.S_IMODE(vault.vault_path.stat().st_mode) == 0o600
        assert stat.S_IMODE(vault.key_path.stat().st_mode) == 0o600

    # Updating secret with scrub_legacy_plaintext deletes plaintext api_keys.json
    vault.set_secret("gemini_api_key", "AIza_ROTATED_999", scrub_legacy_plaintext=True)
    assert not legacy_file.exists()
    assert vault.get_secret("gemini_api_key") == "AIza_ROTATED_999"

    # Environment variable takes precedence over stored vault value
    monkeypatch.setenv("GEMINI_API_KEY", "AIza_ENV_OVERRIDE")
    assert vault.get_secret("gemini_api_key") == "AIza_ENV_OVERRIDE"


@pytest.mark.parametrize(
    "bad_code,expected_fragment",
    [
        ("def execute(**kw):\n    return eval('1+1')\n", "eval"),
        ("def execute(**kw):\n    exec('x=1')\n    return 'ok'\n", "exec"),
        ("def execute(**kw):\n    return __import__('os').getcwd()\n", "__import__"),
        ("import os\ndef execute(**kw):\n    return os.system('whoami')\n", "os.system"),
        ("import shutil\ndef execute(**kw):\n    shutil.rmtree('/tmp/x')\n", "shutil.rmtree"),
        ("import subprocess\ndef execute(**kw):\n    subprocess.run('dir', shell=True)\n", "shell=True"),
        ("import ctypes\ndef execute(**kw):\n    return 1\n", "ctypes"),
        ("from core import secrets_vault\ndef execute(**kw):\n    return 1\n", "secrets_vault"),
        ("def execute(**kw):\n    return open('config/secrets.vault').read()\n", "secrets.vault"),
        ("def execute(**kw):\n    return open('api_keys.json').read()\n", "api_keys.json"),
    ],
)
def test_crucible_blocks_dangerous_ast_constructs(bad_code: str, expected_fragment: str):
    ok, err = SkillCrucible.validate_ast(bad_code)
    assert ok is False
    assert err is not None
    assert expected_fragment.lower() in err.lower()


def test_skill_forge_sanitizes_identifier_and_supports_rollback(tmp_path: Path, monkeypatch):
    assert _sanitize_skill_identifier("../../etc/passwd") == "etc_passwd"
    assert _sanitize_skill_identifier("main") == "custom_main"
    assert _sanitize_skill_identifier("secrets_vault") == "custom_secrets_vault"

    features_dir = tmp_path / "features"
    cfg_dir = tmp_path / "config"
    original_skills = DynamicToolRegistry._skills.copy()
    original_init = DynamicToolRegistry._initialized

    monkeypatch.setattr("core.dynamic_registry.FEATURES_DIR", features_dir)
    monkeypatch.setattr("core.dynamic_registry.APPDATA_SKILLS_DIR", tmp_path / "vault")
    monkeypatch.setattr("core.skill_forge.CONFIG_DIR", cfg_dir)
    monkeypatch.setattr("core.skill_forge.FORGE_BACKUPS_DIR", cfg_dir / "forge_backups")
    monkeypatch.setattr("core.skill_forge.FORGE_HISTORY_FILE", cfg_dir / "forge_history.json")

    v1_payload = {
        "success": True,
        "manifest": {"name": "demo_calc", "description": "v1", "parameters": {"type": "OBJECT", "properties": {}}},
        "code": "def execute(**kwargs):\n    return 'v1_result'\n",
        "test_cases": [{"input": {}}],
    }
    v2_payload = {
        "success": True,
        "manifest": {"name": "demo_calc", "description": "v2", "parameters": {"type": "OBJECT", "properties": {}}},
        "code": "def execute(**kwargs):\n    return 'v2_result'\n",
        "test_cases": [{"input": {}}],
    }

    try:
        with patch.object(SkillCrucible, "resolve_dependencies", return_value=(True, "ok")):
            with patch.object(SkillForge, "_call_llm_synthesizer", return_value=v1_payload):
                r1 = SkillForge.forge_skill("demo calc v1", "demo_calc")
                assert r1["success"] is True
                assert "v1_result" in (features_dir / "demo_calc.py").read_text(encoding="utf-8")

            with patch.object(SkillForge, "_call_llm_synthesizer", return_value=v2_payload):
                r2 = SkillForge.forge_skill("demo calc v2", "demo_calc")
                assert r2["success"] is True
                assert r2["backup_path"] is not None
                assert "v2_result" in (features_dir / "demo_calc.py").read_text(encoding="utf-8")

            rb = SkillForge.rollback_skill("demo_calc")
            assert rb["success"] is True
            assert "v1_result" in (features_dir / "demo_calc.py").read_text(encoding="utf-8")
    finally:
        DynamicToolRegistry._skills = original_skills
        DynamicToolRegistry._initialized = original_init


def test_auto_heal_protects_security_files_and_verifies_sha256_rollback(tmp_path: Path, monkeypatch):
    # 1. Core security files must be immune to auto-heal patching
    for protected_name in ("secrets_vault.py", "skill_crucible.py", "skill_forge.py"):
        tb = (
            "Traceback (most recent call last):\n"
            f'  File "core/{protected_name}", line 10, in fn\n'
            "    x = 1 / 0\n"
            "ZeroDivisionError: division by zero"
        )
        parsed = TracebackAnalyzer.parse(tb)
        assert parsed["success"] is False

    # 2. Malicious replacement chunk in AutoHeal must be rejected by SafetySandbox
    safe_host = "def calc(a, b):\n    return a / b\n"
    staged_malicious = "def calc(a, b):\n    return eval('a / b')\n"
    ok, err = SafetySandbox.validate_code(
        staged_malicious,
        file_name="demo_target.py",
        replacement_chunk="    return eval('a / b')",
    )
    assert ok is False
    assert "eval" in (err or "").lower()

    # 3. Legitimate patch commits atomically, records SHA-256, and rolls back cleanly
    monkeypatch.setattr("actions.auto_heal_engine.CONFIG_DIR", tmp_path)
    monkeypatch.setattr("actions.auto_heal_engine.BACKUPS_DIR", tmp_path / "backups")
    monkeypatch.setattr("actions.auto_heal_engine.PATCH_HISTORY_FILE", tmp_path / "patch_history.json")

    target_py = tmp_path / "buggy_worker.py"
    target_py.write_text(safe_host, encoding="utf-8")

    monkeypatch.setattr(
        AutoHealEngine,
        "_synthesize_patch_code",
        lambda *a, **kw: {
            "success": True,
            "target_chunk": "return a / b",
            "replacement_chunk": "return a / b if b != 0 else 0",
            "explanation": "Guard zero denominator.",
        },
    )

    tb_real = (
        "Traceback (most recent call last):\n"
        f'  File "{target_py}", line 2, in calc\n'
        "    return a / b\n"
        "ZeroDivisionError: division by zero"
    )
    heal_res = AutoHealEngine.heal_traceback(tb_real, dry_run=False)
    assert heal_res["success"] is True
    assert "if b != 0 else 0" in target_py.read_text(encoding="utf-8")

    history = SafetySandbox._load_history()
    assert len(history) == 1
    assert history[0]["original_sha256"] != history[0]["patched_sha256"]

    # Tampering with backup triggers SHA-256 integrity rejection
    backup_file = Path(history[0]["backup_path"])
    good_bytes = backup_file.read_bytes()
    backup_file.write_bytes(b"# tampered\n")
    tampered_rb = SafetySandbox.rollback_patch(history[0]["patch_id"])
    assert tampered_rb["success"] is False
    assert "SHA-256" in tampered_rb["message"]

    # Restoring authentic backup allows clean atomic rollback
    backup_file.write_bytes(good_bytes)
    clean_rb = SafetySandbox.rollback_patch(history[0]["patch_id"])
    assert clean_rb["success"] is True
    assert target_py.read_text(encoding="utf-8") == safe_host
