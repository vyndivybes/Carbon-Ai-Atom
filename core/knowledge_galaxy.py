"""
core/knowledge_galaxy.py
========================
Carbon AI Atom — 3D Knowledge Galaxy & H.O.L.O. Spatial Model Engine.

Combines Zubair-style 3D Second-Brain Knowledge Galaxy capabilities with Carbon's
MemoryCortex and mid-air H.O.L.O. hand-gesture 3D exploded-view model deck:
- Indexes any Markdown / Obsidian / Notion folder (`[[wikilinks]]`, `[links](note.md)`, `#tags`)
  alongside Carbon's episodic `MemoryCortex` facts into a 3D constellation graph.
- Supports live voice/text note capture ("remember that...") that writes Markdown into
  `captures/` and spawns a new 3D star node in real time.
- Ranks note & memory citations with TF-IDF + link-centrality boost and returns a
  `fly_to_node_id` so the 3D WebGL camera dives straight to the cited source star.
- Manages 3D H.O.L.O. multi-part models (procedural assemblies + `.glb` files in `props/`)
  for two-hand pinch/rotate and mid-air exploded-view shard dissection.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.user_paths import get_user_data_dir

logger = logging.getLogger("KnowledgeGalaxy")

WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]+)?\]\]")
MDLINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+\.md)\)")
HASHTAG_RE = re.compile(r"(?:^|\s)#([a-zA-Z][a-zA-Z0-9_-]{1,32})")
TOKEN_RE = re.compile(r"[a-zA-Z0-9_]{2,}")

STOPWORDS = {
    "the", "and", "for", "that", "this", "with", "from", "what", "when", "where",
    "which", "who", "how", "are", "was", "were", "been", "have", "has", "had",
    "not", "but", "you", "your", "our", "about", "into", "over", "under", "can",
    "will", "just", "than", "then", "also", "its", "they", "them", "their",
}

CLUSTER_PALETTE = [
    "#00e5ff",  # Electric Ice Cyan
    "#38bdf8",  # Sky Blue
    "#a855f7",  # Quantum Violet
    "#34d399",  # Emerald
    "#f59e0b",  # Amber Gold
    "#f472b6",  # Rose Neon
    "#60a5fa",  # Cobalt
    "#2dd4bf",  # Teal
]

BUILTIN_HOLO_MODELS: List[Dict[str, Any]] = [
    {
        "id": "carbon_6_atom",
        "name": "Carbon-6 Atomic Lattice Core",
        "kind": "procedural",
        "shards": 19,
        "description": "6-proton/6-neutron nucleus + hexagonal graphene core + 6 valence electron orbitals.",
    },
    {
        "id": "command_capsule",
        "name": "Orbital Command Module",
        "kind": "procedural",
        "shards": 14,
        "description": "Ablative heat shield, crew pressure vessel, docking ring, RCS thrusters & avionics bay.",
    },
    {
        "id": "quantum_turbine",
        "name": "Arc Reactor & Cryo Turbine",
        "kind": "procedural",
        "shards": 16,
        "description": "Magnetic containment torus, stator blades, rotor shaft, and plasma injectors.",
    },
]


@dataclass
class GalaxyNode:
    id: str
    title: str
    cluster: str
    kind: str  # "note" | "capture" | "memory"
    x: float
    y: float
    z: float
    color: str
    degree: int = 0
    tags: List[str] = field(default_factory=list)
    excerpt: str = ""
    rel_path: str = ""
    updated_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class GalaxyLink:
    source: str
    target: str
    kind: str = "wikilink"  # "wikilink" | "mdlink" | "tag" | "cluster"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", text.strip().lower()).strip("-")
    return slug[:64] or "untitled"


def _deterministic_unit_vec(seed_key: str) -> Tuple[float, float, float]:
    digest = hashlib.sha256(seed_key.encode("utf-8")).digest()
    u = int.from_bytes(digest[:4], "big") / 0xFFFFFFFF
    v = int.from_bytes(digest[4:8], "big") / 0xFFFFFFFF
    theta = 2.0 * math.pi * u
    phi = math.acos(2.0 * v - 1.0)
    return (
        math.sin(phi) * math.cos(theta),
        math.sin(phi) * math.sin(theta),
        math.cos(phi),
    )


class KnowledgeGalaxyEngine:
    """Indexes Markdown vaults + Carbon MemoryCortex into a queryable 3D Knowledge Galaxy."""

    _instance: Optional[KnowledgeGalaxyEngine] = None

    def __init__(
        self,
        vault_dir: Optional[Path] = None,
        props_dir: Optional[Path] = None,
        include_memories: bool = True,
    ) -> None:
        base_data = get_user_data_dir() / "knowledge_vault"
        self.vault_dir = Path(vault_dir) if vault_dir is not None else base_data
        self.captures_dir = self.vault_dir / "captures"
        self.props_dir = Path(props_dir) if props_dir is not None else (self.vault_dir / "props")
        self.include_memories = include_memories

        self.vault_dir.mkdir(parents=True, exist_ok=True)
        self.captures_dir.mkdir(parents=True, exist_ok=True)
        self.props_dir.mkdir(parents=True, exist_ok=True)

        self._nodes: Dict[str, GalaxyNode] = {}
        self._node_bodies: Dict[str, str] = {}
        self._links: List[GalaxyLink] = []
        self._ensure_starter_notes()

    @classmethod
    def get_instance(cls) -> KnowledgeGalaxyEngine:
        if cls._instance is None:
            cls._instance = KnowledgeGalaxyEngine()
        return cls._instance

    def _ensure_starter_notes(self) -> None:
        """Seeds a minimal starter constellation if the vault is completely empty."""
        md_files = [p for p in self.vault_dir.rglob("*.md") if not p.name.startswith(".")]
        if md_files:
            return
        starters = {
            "Carbon-Atom-Core.md": (
                "# Carbon AI Atom Core\n\n"
                "Carbon AI Atom unifies [[Local-First-Engines]], [[Holo-Gesture-Deck]], and [[Security-Vault]].\n"
                "#architecture #carbon #core\n"
            ),
            "Local-First-Engines.md": (
                "# Local-First Inference Engines\n\n"
                "Hardware-aware routing selects Ollama, vLLM, or llama.cpp locally before escalating to cloud.\n"
                "Connected to [[Carbon-Atom-Core]]. #localai #telemetry\n"
            ),
            "Holo-Gesture-Deck.md": (
                "# H.O.L.O. Spatial Gesture Deck\n\n"
                "Pinch to rotate 3D models and stretch with two hands to trigger exploded-view shard inspection.\n"
                "Linked to [[Carbon-Atom-Core]]. #gestures #webgl\n"
            ),
            "Security-Vault.md": (
                "# Encrypted Secrets Vault & Crucible\n\n"
                "Credentials live in OS Keychain + Fernet `secrets.vault`; self-evolved code passes AST Crucible checks.\n"
                "Linked to [[Carbon-Atom-Core]]. #security #ultron\n"
            ),
        }
        for fname, body in starters.items():
            (self.vault_dir / fname).write_text(body, encoding="utf-8")

    def set_vault_directory(self, path: Path | str) -> Dict[str, Any]:
        target = Path(path).expanduser().resolve()
        if not target.exists() or not target.is_dir():
            return {"success": False, "error": f"Vault directory does not exist: {target}"}
        self.vault_dir = target
        self.captures_dir = self.vault_dir / "captures"
        self.captures_dir.mkdir(parents=True, exist_ok=True)
        return self.build_graph()

    def build_graph(self) -> Dict[str, Any]:
        """Scans all Markdown notes (and optional MemoryCortex facts) into 3D nodes and links."""
        self._nodes.clear()
        self._node_bodies.clear()
        self._links.clear()

        md_files = sorted(
            p for p in self.vault_dir.rglob("*.md")
            if p.is_file() and not any(part.startswith(".") for part in p.relative_to(self.vault_dir).parts)
        )

        raw_records: List[Dict[str, Any]] = []
        stem_to_id: Dict[str, str] = {}

        for md_path in md_files:
            rel = md_path.relative_to(self.vault_dir)
            rel_posix = rel.as_posix()
            cluster = rel.parts[0] if len(rel.parts) > 1 else "root"
            kind = "capture" if cluster == "captures" else "note"
            node_id = f"note:{_slugify(rel_posix[:-3])}"
            try:
                text = md_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue

            title = md_path.stem.replace("-", " ").replace("_", " ")
            for line in text.splitlines():
                s = line.strip()
                if s.startswith("# "):
                    title = s[2:].strip()
                    break

            wikilinks = [m.strip() for m in WIKILINK_RE.findall(text) if m.strip()]
            mdlinks = [Path(target).stem for _, target in MDLINK_RE.findall(text)]
            tags = sorted({t.lower() for t in HASHTAG_RE.findall(text)})
            clean_excerpt = re.sub(r"\s+", " ", re.sub(r"[#*`>\[\]]", "", text)).strip()[:240]

            stem_to_id[md_path.stem.lower()] = node_id
            stem_to_id[_slugify(md_path.stem)] = node_id
            stem_to_id[title.lower()] = node_id

            raw_records.append(
                {
                    "id": node_id,
                    "title": title,
                    "cluster": cluster,
                    "kind": kind,
                    "tags": tags,
                    "excerpt": clean_excerpt,
                    "body": text,
                    "rel_path": rel_posix,
                    "updated_at": md_path.stat().st_mtime,
                    "out_targets": wikilinks + mdlinks,
                }
            )

        # Pull top episodic memories from MemoryCortex as a 'memories' constellation
        if self.include_memories:
            try:
                from core.memory_cortex import get_memory_cortex

                cortex = get_memory_cortex()
                mem_rows = cortex.list_all(limit=40) if hasattr(cortex, "list_all") else cortex.recall("user project preference system", top_k=25)
                for row in mem_rows or []:
                    m_id = f"mem:{row.get('id', hashlib.md5(str(row.get('content', '')).encode()).hexdigest()[:8])}"
                    content = str(row.get("content", "")).strip()
                    if not content:
                        continue
                    cat = str(row.get("category", "memory")).lower()
                    raw_records.append(
                        {
                            "id": m_id,
                            "title": content[:48] + ("..." if len(content) > 48 else ""),
                            "cluster": f"memory:{cat}",
                            "kind": "memory",
                            "tags": [cat, "memory"],
                            "excerpt": content[:240],
                            "body": content,
                            "rel_path": "",
                            "updated_at": float(row.get("updated_at") or time.time()),
                            "out_targets": [],
                        }
                    )
            except Exception as exc:
                logger.debug(f"[KnowledgeGalaxy] MemoryCortex integration skipped: {exc}")

        clusters = sorted({r["cluster"] for r in raw_records}) or ["root"]
        cluster_centers: Dict[str, Tuple[float, float, float]] = {}
        cluster_colors: Dict[str, str] = {}
        for idx, cname in enumerate(clusters):
            cx, cy, cz = _deterministic_unit_vec(f"cluster::{cname}")
            radius = 18.0 if cname != "root" else 4.0
            cluster_centers[cname] = (cx * radius, cy * radius, cz * radius)
            cluster_colors[cname] = CLUSTER_PALETTE[idx % len(CLUSTER_PALETTE)]

        # Build nodes positioned around their constellation center
        for rec in raw_records:
            cname = rec["cluster"]
            cx, cy, cz = cluster_centers[cname]
            ox, oy, oz = _deterministic_unit_vec(rec["id"])
            spread = 9.5
            node = GalaxyNode(
                id=rec["id"],
                title=rec["title"],
                cluster=cname,
                kind=rec["kind"],
                x=round(cx + ox * spread, 3),
                y=round(cy + oy * spread, 3),
                z=round(cz + oz * spread, 3),
                color=cluster_colors[cname],
                tags=rec["tags"],
                excerpt=rec["excerpt"],
                rel_path=rec["rel_path"],
                updated_at=rec["updated_at"],
            )
            self._nodes[node.id] = node
            self._node_bodies[node.id] = rec["body"]

        # Build explicit wikilink / markdown edges
        seen_edges: set[Tuple[str, str]] = set()
        for rec in raw_records:
            src_id = rec["id"]
            for target_raw in rec["out_targets"]:
                key_candidates = [target_raw.lower(), _slugify(target_raw), Path(target_raw).stem.lower()]
                dst_id = next((stem_to_id[k] for k in key_candidates if k in stem_to_id), None)
                if dst_id and dst_id != src_id:
                    pair = (min(src_id, dst_id), max(src_id, dst_id))
                    if pair not in seen_edges:
                        seen_edges.add(pair)
                        self._links.append(GalaxyLink(source=src_id, target=dst_id, kind="wikilink"))

        # Connect shared-tag constellations lightly so unlinked folders still form a navigable galaxy
        tag_buckets: Dict[str, List[str]] = {}
        for node in self._nodes.values():
            for t in node.tags:
                tag_buckets.setdefault(t, []).append(node.id)
        for tag, ids in tag_buckets.items():
            for i in range(min(len(ids) - 1, 6)):
                a, b = ids[i], ids[i + 1]
                pair = (min(a, b), max(a, b))
                if a != b and pair not in seen_edges:
                    seen_edges.add(pair)
                    self._links.append(GalaxyLink(source=a, target=b, kind="tag"))

        # Compute node degrees
        for link in self._links:
            if link.source in self._nodes:
                self._nodes[link.source].degree += 1
            if link.target in self._nodes:
                self._nodes[link.target].degree += 1

        return self.to_payload()

    def to_payload(self) -> Dict[str, Any]:
        if not self._nodes:
            self.build_graph()
        return {
            "success": True,
            "vault_dir": str(self.vault_dir),
            "node_count": len(self._nodes),
            "link_count": len(self._links),
            "clusters": sorted({n.cluster for n in self._nodes.values()}),
            "nodes": [n.to_dict() for n in self._nodes.values()],
            "links": [l.to_dict() for l in self._links],
            "holo_models": self.list_holo_models(),
        }

    def capture_note(
        self,
        content: str,
        title: Optional[str] = None,
        tags: Optional[List[str]] = None,
        links: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Writes a new Markdown note into `captures/` and spawns its 3D star node."""
        clean_content = (content or "").strip()
        if not clean_content:
            return {"success": False, "error": "Note content cannot be empty."}

        derived_title = (title or "").strip()
        if not derived_title:
            words = clean_content.split()[:7]
            derived_title = " ".join(words).rstrip(".,;:") or "Captured Thought"

        slug = _slugify(derived_title)
        stamp = int(time.time())
        file_path = self.captures_dir / f"{slug}-{stamp}.md"

        tag_list = sorted({re.sub(r"[^a-zA-Z0-9_-]", "", t).lower() for t in (tags or ["capture"]) if t})
        tag_line = " ".join(f"#{t}" for t in tag_list)
        link_line = " ".join(f"[[{l}]]" for l in (links or []) if l)

        md_body = f"# {derived_title}\n\n{clean_content}\n"
        if link_line:
            md_body += f"\nRelated: {link_line}\n"
        if tag_line:
            md_body += f"\n{tag_line}\n"

        file_path.write_text(md_body, encoding="utf-8")
        graph = self.build_graph()
        new_id = f"note:{_slugify(file_path.relative_to(self.vault_dir).as_posix()[:-3])}"
        spawned_node = self._nodes.get(new_id)

        return {
            "success": True,
            "node_id": new_id,
            "node": spawned_node.to_dict() if spawned_node else None,
            "file_path": str(file_path),
            "total_nodes": graph["node_count"],
        }

    def get_note_content(self, node_id: str) -> Dict[str, Any]:
        """Safely retrieves full Markdown content for a star node (path-traversal guarded)."""
        if not self._nodes:
            self.build_graph()
        node = self._nodes.get(node_id)
        if not node:
            return {"success": False, "error": f"Node '{node_id}' not found."}
        if node.rel_path:
            candidate = (self.vault_dir / node.rel_path).resolve()
            if not str(candidate).startswith(str(self.vault_dir.resolve())):
                return {"success": False, "error": "Path traversal blocked."}
        return {
            "success": True,
            "node": node.to_dict(),
            "content": self._node_bodies.get(node_id, node.excerpt),
        }

    def query_galaxy(self, query: str, top_k: int = 5) -> Dict[str, Any]:
        """Ranks stars against a natural-language query and returns citations + fly_to_node_id."""
        if not self._nodes:
            self.build_graph()

        q_tokens = [t.lower() for t in TOKEN_RE.findall(query or "") if t.lower() not in STOPWORDS]
        if not q_tokens:
            q_tokens = [t.lower() for t in TOKEN_RE.findall(query or "")]

        N = max(1, len(self._nodes))
        doc_tokens: Dict[str, Counter] = {}
        df: Counter = Counter()

        for nid, node in self._nodes.items():
            full_text = f"{node.title} {' '.join(node.tags)} {self._node_bodies.get(nid, '')}"
            toks = [t.lower() for t in TOKEN_RE.findall(full_text)]
            counts = Counter(toks)
            doc_tokens[nid] = counts
            for unique_tok in counts:
                df[unique_tok] += 1

        scored: List[Tuple[float, GalaxyNode]] = []
        q_low = (query or "").strip().lower()
        for nid, node in self._nodes.items():
            counts = doc_tokens[nid]
            score = 0.0
            for qt in q_tokens:
                tf = counts.get(qt, 0)
                if tf > 0:
                    idf = math.log(1.0 + N / (1.0 + df.get(qt, 0)))
                    score += (1.0 + math.log(tf)) * idf
                if qt in node.title.lower():
                    score += 2.5
                if qt in node.tags:
                    score += 2.0
            if q_low and q_low in node.title.lower():
                score += 4.0
            if score > 0:
                score += min(1.2, node.degree * 0.15)
                scored.append((round(score, 4), node))

        scored.sort(key=lambda item: item[0], reverse=True)
        hits = [
            {
                "node_id": node.id,
                "title": node.title,
                "cluster": node.cluster,
                "kind": node.kind,
                "score": score,
                "excerpt": node.excerpt,
                "rel_path": node.rel_path,
                "coords": {"x": node.x, "y": node.y, "z": node.z},
            }
            for score, node in scored[: max(1, top_k)]
        ]
        fly_to = hits[0]["node_id"] if hits else None
        return {
            "success": True,
            "query": query,
            "fly_to_node_id": fly_to,
            "results": hits,
        }

    def list_holo_models(self) -> List[Dict[str, Any]]:
        """Lists built-in 3D procedural assemblies + any user `.glb` / `.gltf` models in `props/`."""
        models = [dict(m) for m in BUILTIN_HOLO_MODELS]
        if self.props_dir.exists():
            for glb in sorted(self.props_dir.glob("*.gl*")):
                if glb.suffix.lower() in {".glb", ".gltf"}:
                    models.append(
                        {
                            "id": f"glb:{_slugify(glb.stem)}",
                            "name": glb.stem.replace("-", " ").replace("_", " ").title(),
                            "kind": "glb",
                            "file_url": glb.resolve().as_uri(),
                            "file_path": str(glb.resolve()),
                            "shards": 12,
                            "description": f"Custom 3D mesh ({glb.name}) — stretch with two hands to explode shards.",
                        }
                    )
        return models
