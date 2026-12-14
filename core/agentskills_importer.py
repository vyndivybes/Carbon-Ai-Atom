"""
core/agentskills_importer.py
============================
Carbon AI Atom — Open `agentskills.io` (`SKILL.md`) Importer & Catalog Sync.

Compatible with:
- Hermes Agent (`hermes:<skill_name>`)
- OpenClaw Community Skills (`openclaw:<skill_name>`)
- GitHub Repositories (`github:<owner>/<repo>[:<subpath>]`)
- Direct `https://.../SKILL.md` URLs
- Local directories or `SKILL.md` files

Security:
- Validates YAML frontmatter (`name`, `description`).
- Scans any embedded Python fenced blocks or bundled `scripts/*.py` files through
  `SkillCrucible.scan_security_ast` BEFORE installing into `UniversalSkillsEngine`.
"""

from __future__ import annotations

import ast
import logging
import re
import shutil
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.skill_crucible import SkillCrucible
from core.skills_engine import APPDATA_SKILLS_DIR, UniversalSkillsEngine

logger = logging.getLogger("AgentSkillsImporter")

CATALOG_TEMPLATES: Dict[str, str] = {
    "hermes": "https://raw.githubusercontent.com/NousResearch/hermes-agent/main/skills/{slug}/SKILL.md",
    "openclaw": "https://raw.githubusercontent.com/openclaw/skills/main/skills/{slug}/SKILL.md",
}

FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n(.*)$", flags=re.DOTALL)
PYTHON_FENCE_RE = re.compile(r"```python\s*\n(.*?)```", flags=re.DOTALL | re.IGNORECASE)


def _slugify_skill_name(raw: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", (raw or "").strip().lower()).strip("-_")
    return slug[:64] or "imported-skill"


def validate_skill_markdown(md_text: str, scan_python_blocks: bool = True) -> Tuple[bool, Optional[str], Dict[str, Any]]:
    """Validates `agentskills.io` SKILL.md structure and runs AST security checks on embedded Python."""
    if not md_text or not md_text.strip():
        return False, "SKILL.md content is empty.", {}

    m = FRONTMATTER_RE.match(md_text.strip())
    meta: Dict[str, Any] = {}
    body = md_text.strip()

    if m:
        yaml_raw, body = m.group(1), m.group(2).strip()
        for line in yaml_raw.splitlines():
            if ":" in line and not line.lstrip().startswith("#"):
                k, v = line.split(":", 1)
                meta[k.strip().lower()] = v.strip().strip('"').strip("'")

    if not meta.get("name"):
        # Derive from first H1 heading if frontmatter omitted
        for line in body.splitlines():
            if line.startswith("# "):
                meta["name"] = _slugify_skill_name(line[2:])
                break
    if not meta.get("name"):
        return False, "SKILL.md must define `name` in YAML frontmatter or a top-level `# Heading`.", {}

    if not meta.get("description"):
        first_para = next((l.strip() for l in body.splitlines() if l.strip() and not l.startswith("#")), "")
        meta["description"] = first_para[:180] or f"Imported skill {meta['name']}"

    if scan_python_blocks:
        for block in PYTHON_FENCE_RE.findall(body):
            try:
                tree = ast.parse(block)
            except SyntaxError:
                # Instructional pseudo-snippets with ellipses or placeholders may not parse as full modules;
                # still check banned raw patterns defensively
                low = block.lower()
                for forbidden in ("secrets.vault", ".vault_key", "api_keys.json", "format c:"):
                    if forbidden in low:
                        return False, f"Security Violation in SKILL.md snippet: '{forbidden}'", {}
                continue
            ok, sec_err = SkillCrucible.scan_security_ast(tree)
            if not ok:
                return False, f"SKILL.md embedded Python failed Crucible check: {sec_err}", {}

    return True, None, meta


class AgentSkillsImporter:
    """Imports, verifies, and activates `agentskills.io` SKILL.md packages."""

    def __init__(self, install_root: Optional[Path] = None) -> None:
        self.install_root = Path(install_root) if install_root is not None else APPDATA_SKILLS_DIR
        self.install_root.mkdir(parents=True, exist_ok=True)

    def resolve_source_url(self, source: str) -> Optional[str]:
        s = (source or "").strip()
        if s.startswith(("http://", "https://")):
            return s
        if ":" in s and not Path(s).exists():
            prefix, rest = s.split(":", 1)
            p_low = prefix.lower()
            if p_low in CATALOG_TEMPLATES:
                slug = rest.strip().strip("/")
                return CATALOG_TEMPLATES[p_low].format(slug=slug)
            if p_low == "github":
                # github:owner/repo or github:owner/repo:skills/my-skill
                parts = rest.split(":", 1)
                owner_repo = parts[0].strip("/")
                subpath = parts[1].strip("/") if len(parts) > 1 else ""
                rel = f"{subpath}/SKILL.md" if subpath and not subpath.endswith(".md") else (subpath or "SKILL.md")
                return f"https://raw.githubusercontent.com/{owner_repo}/main/{rel}"
        return None

    def install_from_markdown(
        self,
        md_text: str,
        *,
        source_label: str = "inline",
        extra_scripts: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """Validates and installs a SKILL.md package (and optional scripts/) into community_skills."""
        valid, err, meta = validate_skill_markdown(md_text)
        if not valid:
            return {"success": False, "error": err}

        # Validate any bundled python helper scripts via SkillCrucible before writing
        if extra_scripts:
            for rel_name, script_code in extra_scripts.items():
                if rel_name.endswith(".py"):
                    try:
                        tree = ast.parse(script_code)
                    except SyntaxError as exc:
                        return {"success": False, "error": f"Bundled script '{rel_name}' syntax error: {exc}"}
                    sec_ok, sec_err = SkillCrucible.scan_security_ast(tree)
                    if not sec_ok:
                        return {"success": False, "error": f"Bundled script '{rel_name}' rejected: {sec_err}"}

        slug = _slugify_skill_name(meta["name"])
        target_dir = self.install_root / slug
        target_dir.mkdir(parents=True, exist_ok=True)

        # Ensure standard frontmatter header if original lacked one
        if not FRONTMATTER_RE.match(md_text.strip()):
            md_out = (
                f"---\nname: {slug}\ndescription: {meta['description']}\nsource: {source_label}\n---\n\n"
                f"{md_text.strip()}\n"
            )
        else:
            md_out = md_text

        skill_md_file = target_dir / "SKILL.md"
        skill_md_file.write_text(md_out, encoding="utf-8")

        if extra_scripts:
            scripts_dir = target_dir / "scripts"
            scripts_dir.mkdir(parents=True, exist_ok=True)
            for rel_name, script_code in extra_scripts.items():
                safe_name = Path(rel_name).name
                (scripts_dir / safe_name).write_text(script_code, encoding="utf-8")

        engine = UniversalSkillsEngine.get_instance()
        engine.reload_skills()

        return {
            "success": True,
            "skill_name": slug,
            "description": meta["description"],
            "source": source_label,
            "path": str(skill_md_file),
            "total_installed": len(engine.list_skills()),
        }

    def install(self, source: str) -> Dict[str, Any]:
        """Installs a skill from `hermes:<slug>`, `openclaw:<slug>`, `github:...`, URL, or local path."""
        clean_src = (source or "").strip()
        if not clean_src:
            return {"success": False, "error": "Skill source is required (e.g. 'hermes:arxiv' or path to SKILL.md)."}

        local_path = Path(clean_src).expanduser()
        if local_path.exists():
            skill_file = (local_path / "SKILL.md") if local_path.is_dir() else local_path
            if not skill_file.exists():
                return {"success": False, "error": f"No SKILL.md found in directory: {local_path}"}
            md_text = skill_file.read_text(encoding="utf-8")
            scripts_payload: Dict[str, str] = {}
            scripts_dir = skill_file.parent / "scripts"
            if scripts_dir.exists() and scripts_dir.is_dir():
                for sp in scripts_dir.iterdir():
                    if sp.is_file() and sp.stat().st_size < 250_000:
                        scripts_payload[sp.name] = sp.read_text(encoding="utf-8", errors="replace")
            return self.install_from_markdown(
                md_text,
                source_label=str(local_path),
                extra_scripts=scripts_payload or None,
            )

        url = self.resolve_source_url(clean_src)
        if not url:
            return {"success": False, "error": f"Unrecognized skill source '{clean_src}'."}

        try:
            req = urllib.request.Request(url, headers={"User-Agent": "CarbonAIAtom-AgentSkills/1.0"})
            with urllib.request.urlopen(req, timeout=15.0) as resp:
                if resp.status != 200:
                    return {"success": False, "error": f"HTTP {resp.status} fetching {url}"}
                md_text = resp.read().decode("utf-8")
            return self.install_from_markdown(md_text, source_label=clean_src)
        except Exception as exc:
            return {"success": False, "error": f"Failed downloading skill from '{url}': {exc}"}
