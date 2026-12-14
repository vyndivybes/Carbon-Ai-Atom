"""
core/secrets_vault.py - Hardened credential & API key storage for Carbon AI Atom.

Resolution hierarchy (highest priority first):
1. Process environment variables (e.g. GEMINI_API_KEY, OPENROUTER_API_KEY)
2. OS Keychain via `keyring` (Windows Credential Locker, macOS Keychain, Linux SecretService)
3. Fernet-encrypted local vault (`<user_data>/config/secrets.vault` with 0600 key `<user_data>/config/.vault_key`)
4. Legacy plaintext `api_keys.json` fallback (automatically imported into the encrypted vault on read)
"""

from __future__ import annotations

import json
import logging
import os
import stat
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from cryptography.fernet import Fernet, InvalidToken

from core.user_paths import get_user_data_dir

logger = logging.getLogger("SecretsVault")

SERVICE_NAME = "CarbonAIAtom"

ENV_VAR_ALIASES: Dict[str, tuple[str, ...]] = {
    "gemini_api_key": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "groq_api_key": ("GROQ_API_KEY",),
    "openrouter_api_key": ("OPENROUTER_API_KEY",),
    "anthropic_api_key": ("ANTHROPIC_API_KEY",),
    "openai_api_key": ("OPENAI_API_KEY",),
    "weather_api_key": ("WEATHER_API_KEY", "OPENWEATHER_API_KEY"),
    "discord_bot_token": ("DISCORD_BOT_TOKEN",),
}


def _config_dir(config_dir: Optional[Path] = None) -> Path:
    d = Path(config_dir) if config_dir is not None else (get_user_data_dir() / "config")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _restrict_file_permissions(path: Path) -> None:
    """Restricts file permissions to owner read/write (0600) on POSIX."""
    if os.name != "nt" and path.exists():
        try:
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass


def _atomic_write_bytes(target: Path, payload: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".tmp_vault_")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, target)
        _restrict_file_permissions(target)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.remove(tmp_name)
            except OSError:
                pass


class SecretsVault:
    """Encrypted credential vault with optional OS keychain integration."""

    def __init__(
        self,
        config_dir: Optional[Path] = None,
        legacy_paths: Optional[Iterable[Path]] = None,
        use_keyring: bool = True,
    ) -> None:
        self.config_dir = _config_dir(config_dir)
        self.vault_path = self.config_dir / "secrets.vault"
        self.key_path = self.config_dir / ".vault_key"
        self.default_legacy_path = self.config_dir / "api_keys.json"
        repo_legacy = Path(__file__).resolve().parent.parent / "config" / "api_keys.json"
        if legacy_paths is not None:
            self.legacy_paths = [Path(p) for p in legacy_paths]
        else:
            self.legacy_paths = [self.default_legacy_path, repo_legacy]
        self.use_keyring = use_keyring

    def _get_fernet(self) -> Fernet:
        if self.key_path.exists():
            key = self.key_path.read_bytes().strip()
        else:
            key = Fernet.generate_key()
            _atomic_write_bytes(self.key_path, key)
        return Fernet(key)

    def _keyring_get(self, key: str) -> Optional[str]:
        if not self.use_keyring:
            return None
        try:
            import keyring
            from keyring.backends.fail import Keyring as FailKeyring

            backend = keyring.get_keyring()
            if isinstance(backend, FailKeyring):
                return None
            val = keyring.get_password(SERVICE_NAME, key)
            return val.strip() if isinstance(val, str) and val.strip() else None
        except Exception:
            return None

    def _keyring_set(self, key: str, value: str) -> bool:
        if not self.use_keyring:
            return False
        try:
            import keyring
            from keyring.backends.fail import Keyring as FailKeyring

            backend = keyring.get_keyring()
            if isinstance(backend, FailKeyring):
                return False
            keyring.set_password(SERVICE_NAME, key, value)
            return True
        except Exception:
            return False

    def _keyring_delete(self, key: str) -> None:
        if not self.use_keyring:
            return
        try:
            import keyring
            keyring.delete_password(SERVICE_NAME, key)
        except Exception:
            pass

    def _read_encrypted_vault(self) -> Dict[str, Any]:
        if not self.vault_path.exists():
            return {}
        try:
            token = self.vault_path.read_bytes()
            raw = self._get_fernet().decrypt(token)
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except (InvalidToken, ValueError, OSError) as exc:
            logger.warning(f"[SecretsVault] Could not decrypt vault: {exc}")
            return {}

    def _write_encrypted_vault(self, data: Dict[str, Any]) -> None:
        raw = json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
        token = self._get_fernet().encrypt(raw)
        _atomic_write_bytes(self.vault_path, token)

    def _read_legacy_plaintext(self) -> Dict[str, Any]:
        merged: Dict[str, Any] = {}
        for path in reversed(self.legacy_paths):
            if path.exists():
                try:
                    loaded = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        for k, v in loaded.items():
                            if v not in (None, ""):
                                merged[k] = v
                except Exception:
                    continue
        return merged

    def load_all(self) -> Dict[str, Any]:
        """Loads merged secrets from legacy plaintext (auto-migrating) + encrypted vault."""
        vault_data = self._read_encrypted_vault()
        legacy_data = self._read_legacy_plaintext()
        migrated = False
        for k, v in legacy_data.items():
            if k not in vault_data and v not in (None, ""):
                vault_data[k] = v
                migrated = True
        if migrated:
            try:
                self._write_encrypted_vault(vault_data)
            except Exception as exc:
                logger.debug(f"[SecretsVault] Legacy auto-import skipped: {exc}")
        return vault_data

    def save_many(self, updates: Dict[str, Any], *, scrub_legacy_plaintext: bool = False) -> None:
        """Persists secret key/value pairs to OS keychain (if available) and encrypted vault."""
        current = self.load_all()
        for k, v in updates.items():
            if v is None:
                current.pop(k, None)
                self._keyring_delete(k)
            else:
                current[k] = v
                if isinstance(v, str) and v.strip():
                    self._keyring_set(k, v.strip())
        self._write_encrypted_vault(current)

        if scrub_legacy_plaintext:
            for path in self.legacy_paths:
                if path.exists():
                    try:
                        path.unlink()
                    except OSError:
                        pass

    def get_secret(self, key: str, default: str = "") -> str:
        """Resolves a secret via env vars -> OS keychain -> encrypted vault -> legacy JSON."""
        for env_name in ENV_VAR_ALIASES.get(key, (key.upper(),)):
            env_val = os.environ.get(env_name, "").strip()
            if env_val:
                return env_val

        kr_val = self._keyring_get(key)
        if kr_val:
            return kr_val

        data = self.load_all()
        val = data.get(key, default)
        return str(val).strip() if val is not None else default

    def set_secret(self, key: str, value: str, *, scrub_legacy_plaintext: bool = False) -> None:
        self.save_many({key: value}, scrub_legacy_plaintext=scrub_legacy_plaintext)

    def delete_secret(self, key: str) -> None:
        self.save_many({key: None})


_DEFAULT_VAULT: Optional[SecretsVault] = None


def get_vault() -> SecretsVault:
    global _DEFAULT_VAULT
    if _DEFAULT_VAULT is None:
        _DEFAULT_VAULT = SecretsVault()
    return _DEFAULT_VAULT


def get_secret(key: str, default: str = "") -> str:
    return get_vault().get_secret(key, default=default)


def set_secret(key: str, value: str, *, scrub_legacy_plaintext: bool = False) -> None:
    get_vault().set_secret(key, value, scrub_legacy_plaintext=scrub_legacy_plaintext)


def get_gemini_api_key(fallback_path: Optional[Path] = None) -> str:
    """Unified Gemini API key lookup supporting custom test config paths and the encrypted vault."""
    if fallback_path is not None and Path(fallback_path).exists():
        try:
            data = json.loads(Path(fallback_path).read_text(encoding="utf-8"))
            key = str(data.get("gemini_api_key", "")).strip()
            if key:
                return key
        except Exception:
            pass
    key = get_secret("gemini_api_key")
    if not key:
        raise FileNotFoundError(
            "Gemini API key is not configured in environment, OS keychain, secrets.vault, or api_keys.json."
        )
    return key
