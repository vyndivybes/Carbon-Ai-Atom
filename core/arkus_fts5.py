"""
core/arkus_fts5.py
==================
Carbon AI Atom — ARKUS SQLite FTS5 Document Index, Graphiti-Style Bi-Temporal Knowledge Graph,
and VAYU / VAOS Governed Snapshot Publisher.

Adopted from `vyndivybes/spark` (`arkus_knowledge_base.py`, `spark_graphiti_mcp.py`, `spark_vayu_data.py`):
- Real SQLite FTS5 (`porter unicode61`) full-text search with BM25 ranking across `.md`, `.txt`,
  `.json`, `.csv`, `.py`, `.pdf`, and `.docx` documents.
- Strict `register` isolation (`personal` vs `business` / `vaos` / `vyndi`).
- Bi-temporal entity-relation graph (`valid_from`, `valid_until`, `recorded_at`) so superseded
  business/engineering facts retain full historical auditability.
- VAYU / VAOS JSON snapshot publisher with SHA-256 manifest digest that strictly excludes
  `personal` register items unless explicitly requested for personal export.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.governance import VALID_REGISTERS
from core.user_paths import get_user_data_dir

logger = logging.getLogger("ArkusFTS5")

TRIPLE_ARROW_RE = re.compile(
    r"([A-Z][A-Za-z0-9_\- ]{1,42})\s*(?:->|=>|::)\s*([a-zA-Z_][A-Za-z0-9_\- ]{1,32})\s*(?:->|=>|::)\s*([^\n.;]{2,64})"
)
KV_FACT_RE = re.compile(r"^\s*[-*]?\s*\*\*([A-Za-z0-9_\- /]{2,40})\*\*\s*:\s*([^\n]{2,120})$", re.MULTILINE)


def _extract_text_from_file(file_path: Path) -> str:
    suffix = file_path.suffix.lower()
    if suffix in {".md", ".txt", ".py", ".json", ".csv", ".yaml", ".yml", ".toml", ".html"}:
        return file_path.read_text(encoding="utf-8", errors="replace")
    if suffix == ".docx":
        try:
            import docx
            d = docx.Document(str(file_path))
            return "\n".join(p.text for p in d.paragraphs if p.text.strip())
        except Exception as exc:
            raise RuntimeError(f"DOCX extraction failed: {exc}") from exc
    if suffix == ".pdf":
        try:
            import pdfplumber
            pages = []
            with pdfplumber.open(str(file_path)) as pdf:
                for pg in pdf.pages:
                    pages.append(pg.extract_text() or "")
            return "\n".join(pages)
        except Exception:
            import PyPDF2
            reader = PyPDF2.PdfReader(str(file_path))
            return "\n".join((p.extract_text() or "") for p in reader.pages)
    return file_path.read_text(encoding="utf-8", errors="replace")


def _chunk_text(text: str, chunk_chars: int = 900, overlap: int = 120) -> List[str]:
    clean = re.sub(r"\r\n?", "\n", (text or "")).strip()
    if not clean:
        return []
    if len(clean) <= chunk_chars:
        return [clean]
    chunks: List[str] = []
    start = 0
    while start < len(clean):
        end = min(len(clean), start + chunk_chars)
        chunks.append(clean[start:end].strip())
        if end >= len(clean):
            break
        start = max(start + 1, end - overlap)
    return [c for c in chunks if c]


def _sanitize_fts_query(raw_query: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9_]{2,}", raw_query or "")
    if not tokens:
        return ""
    return " OR ".join(f'"{t}"' for t in tokens[:14])


class ArkusKnowledgeBase:
    """SQLite FTS5 full-text corpus + bi-temporal entity-relation graph + VAYU snapshot exporter."""

    _instance: Optional[ArkusKnowledgeBase] = None

    def __init__(
        self,
        db_path: Optional[Path] = None,
        snapshots_dir: Optional[Path] = None,
    ) -> None:
        base = get_user_data_dir()
        cfg = base / "config"
        cfg.mkdir(parents=True, exist_ok=True)
        self.db_path = Path(db_path) if db_path is not None else (cfg / "arkus_knowledge.sqlite3")
        self.snapshots_dir = Path(snapshots_dir) if snapshots_dir is not None else (base / "vayu_snapshots")
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @classmethod
    def get_instance(cls) -> ArkusKnowledgeBase:
        if cls._instance is None:
            cls._instance = ArkusKnowledgeBase()
        return cls._instance

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS arkus_documents (
                    doc_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    source_uri TEXT NOT NULL,
                    register TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    chunk_count INTEGER NOT NULL,
                    ingested_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS arkus_chunks_fts USING fts5(
                    doc_id UNINDEXED,
                    chunk_index UNINDEXED,
                    title,
                    register UNINDEXED,
                    content,
                    tokenize = 'porter unicode61'
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS temporal_triples (
                    triple_id TEXT PRIMARY KEY,
                    subject TEXT NOT NULL,
                    predicate TEXT NOT NULL,
                    object TEXT NOT NULL,
                    register TEXT NOT NULL,
                    source_doc_id TEXT NOT NULL,
                    valid_from REAL NOT NULL,
                    valid_until REAL,
                    recorded_at REAL NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_triples_subj ON temporal_triples(subject, register)")

    @staticmethod
    def _norm_register(register: str) -> str:
        r = (register or "personal").strip().lower()
        if r not in VALID_REGISTERS:
            raise ValueError(f"Unsupported register '{register}'. Allowed: {sorted(VALID_REGISTERS)}")
        return r

    def ingest_text(
        self,
        *,
        title: str,
        text: str,
        register: str = "personal",
        source_uri: str = "inline",
        valid_from: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Ingests raw text into FTS5 chunks and extracts temporal triples."""
        reg = self._norm_register(register)
        clean_text = (text or "").strip()
        if not clean_text:
            return {"success": False, "error": "Cannot ingest empty document."}

        sha = hashlib.sha256(f"{reg}::{clean_text}".encode("utf-8")).hexdigest()
        now = time.time()
        v_from = valid_from if valid_from is not None else now

        with self._connect() as conn:
            dup = conn.execute(
                "SELECT doc_id, chunk_count FROM arkus_documents WHERE sha256 = ? AND register = ?",
                (sha, reg),
            ).fetchone()
            if dup:
                return {
                    "success": True,
                    "deduplicated": True,
                    "doc_id": dup["doc_id"],
                    "register": reg,
                    "chunk_count": dup["chunk_count"],
                    "triples_extracted": 0,
                }

            doc_id = f"doc_{uuid.uuid4().hex[:10]}"
            chunks = _chunk_text(clean_text)
            conn.execute(
                """
                INSERT INTO arkus_documents (doc_id, title, source_uri, register, sha256, chunk_count, ingested_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (doc_id, title.strip() or doc_id, source_uri, reg, sha, len(chunks), now),
            )
            for idx, ch in enumerate(chunks):
                conn.execute(
                    "INSERT INTO arkus_chunks_fts (doc_id, chunk_index, title, register, content) VALUES (?, ?, ?, ?, ?)",
                    (doc_id, str(idx), title.strip(), reg, ch),
                )

        triples_added = self._extract_and_store_triples(
            title=title,
            text=clean_text,
            register=reg,
            source_doc_id=doc_id,
            valid_from=v_from,
        )
        return {
            "success": True,
            "deduplicated": False,
            "doc_id": doc_id,
            "title": title,
            "register": reg,
            "chunk_count": len(chunks),
            "triples_extracted": triples_added,
        }

    def ingest_file(self, file_path: Path | str, *, register: str = "personal") -> Dict[str, Any]:
        p = Path(file_path).expanduser().resolve()
        if not p.exists() or not p.is_file():
            return {"success": False, "error": f"File not found: {p}"}
        text = _extract_text_from_file(p)
        return self.ingest_text(
            title=p.stem.replace("_", " ").replace("-", " "),
            text=text,
            register=register,
            source_uri=str(p),
        )

    def _extract_and_store_triples(
        self,
        *,
        title: str,
        text: str,
        register: str,
        source_doc_id: str,
        valid_from: float,
    ) -> int:
        count = 0
        for subj, pred, obj in TRIPLE_ARROW_RE.findall(text):
            self.add_temporal_fact(
                subject=subj.strip(),
                predicate=pred.strip().lower().replace(" ", "_"),
                obj=obj.strip(),
                register=register,
                source_doc_id=source_doc_id,
                valid_from=valid_from,
            )
            count += 1
        for key, val in KV_FACT_RE.findall(text):
            self.add_temporal_fact(
                subject=title.strip() or "Document",
                predicate=key.strip().lower().replace(" ", "_"),
                obj=val.strip(),
                register=register,
                source_doc_id=source_doc_id,
                valid_from=valid_from,
            )
            count += 1
        return count

    def add_temporal_fact(
        self,
        *,
        subject: str,
        predicate: str,
        obj: str,
        register: str = "personal",
        source_doc_id: str = "manual",
        valid_from: Optional[float] = None,
        supersede_previous: bool = True,
    ) -> str:
        """
        Inserts a Graphiti-style bi-temporal triple. If `supersede_previous` is True and an active
        triple with the same `(subject, predicate, register)` has a different object, closes the
        prior fact's `valid_until` timestamp rather than overwriting history.
        """
        reg = self._norm_register(register)
        now = time.time()
        v_from = valid_from if valid_from is not None else now
        tid = f"trp_{uuid.uuid4().hex[:10]}"

        with self._connect() as conn:
            if supersede_previous:
                conn.execute(
                    """
                    UPDATE temporal_triples
                    SET valid_until = ?
                    WHERE lower(subject) = lower(?)
                      AND lower(predicate) = lower(?)
                      AND register = ?
                      AND valid_until IS NULL
                      AND object != ?
                    """,
                    (v_from, subject.strip(), predicate.strip(), reg, obj.strip()),
                )
            conn.execute(
                """
                INSERT INTO temporal_triples
                (triple_id, subject, predicate, object, register, source_doc_id, valid_from, valid_until, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?)
                """,
                (tid, subject.strip(), predicate.strip(), obj.strip(), reg, source_doc_id, v_from, now),
            )
        return tid

    def query_temporal_graph(
        self,
        entity_or_topic: str = "",
        *,
        register: Optional[str] = None,
        as_of: Optional[float] = None,
        include_superseded: bool = False,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        clauses = ["1=1"]
        params: List[Any] = []
        if entity_or_topic.strip():
            q_like = f"%{entity_or_topic.strip().lower()}%"
            clauses.append("(lower(subject) LIKE ? OR lower(predicate) LIKE ? OR lower(object) LIKE ?)")
            params.extend([q_like, q_like, q_like])
        if register:
            clauses.append("register = ?")
            params.append(self._norm_register(register))
        if as_of is not None:
            clauses.append("valid_from <= ? AND (valid_until IS NULL OR valid_until > ?)")
            params.extend([as_of, as_of])
        elif not include_superseded:
            clauses.append("valid_until IS NULL")

        sql = f"SELECT * FROM temporal_triples WHERE {' AND '.join(clauses)} ORDER BY valid_from DESC LIMIT ?"
        params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def search_fts(
        self,
        query: str,
        *,
        register: Optional[str] = None,
        top_k: int = 6,
    ) -> List[Dict[str, Any]]:
        """Runs SQLite FTS5 BM25 full-text search, optionally scoped to a specific register."""
        fts_q = _sanitize_fts_query(query)
        if not fts_q:
            return []

        with self._connect() as conn:
            if register:
                reg = self._norm_register(register)
                rows = conn.execute(
                    """
                    SELECT f.doc_id, f.chunk_index, f.title, f.register, f.content,
                           d.source_uri, bm25(arkus_chunks_fts) AS bm25_rank
                    FROM arkus_chunks_fts f
                    JOIN arkus_documents d ON d.doc_id = f.doc_id
                    WHERE arkus_chunks_fts MATCH ? AND f.register = ?
                    ORDER BY bm25_rank ASC
                    LIMIT ?
                    """,
                    (fts_q, reg, top_k),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT f.doc_id, f.chunk_index, f.title, f.register, f.content,
                           d.source_uri, bm25(arkus_chunks_fts) AS bm25_rank
                    FROM arkus_chunks_fts f
                    JOIN arkus_documents d ON d.doc_id = f.doc_id
                    WHERE arkus_chunks_fts MATCH ?
                    ORDER BY bm25_rank ASC
                    LIMIT ?
                    """,
                    (fts_q, top_k),
                ).fetchall()

        return [
            {
                "doc_id": r["doc_id"],
                "chunk_index": int(r["chunk_index"]),
                "title": r["title"],
                "register": r["register"],
                "content": r["content"],
                "source_uri": r["source_uri"],
                "score": round(-float(r["bm25_rank"]), 4),
            }
            for r in rows
        ]

    def publish_vayu_snapshot(
        self,
        *,
        allowed_registers: Tuple[str, ...] = ("business", "vaos", "vyndi"),
    ) -> Dict[str, Any]:
        """
        Exports a governed VAYU / VAOS knowledge & task snapshot with SHA-256 integrity hash.
        Strictly excludes `personal` register documents and personal tasks by default.
        """
        regs = tuple(self._norm_register(r) for r in allowed_registers)
        placeholders = ",".join("?" for _ in regs)
        with self._connect() as conn:
            docs = [
                dict(r)
                for r in conn.execute(
                    f"SELECT * FROM arkus_documents WHERE register IN ({placeholders}) ORDER BY ingested_at DESC",
                    regs,
                ).fetchall()
            ]
            triples = [
                dict(r)
                for r in conn.execute(
                    f"SELECT * FROM temporal_triples WHERE register IN ({placeholders}) AND valid_until IS NULL",
                    regs,
                ).fetchall()
            ]

        from core.governance import GovernanceEngine

        gov = GovernanceEngine.get_instance()
        reg_items: List[Dict[str, Any]] = []
        for r in regs:
            reg_items.extend(gov.registers.list_items(r, limit=200))

        body = {
            "schema": "vayu.spark.snapshot.v1",
            "published_at": time.time(),
            "registers_included": list(regs),
            "personal_excluded": "personal" not in regs,
            "document_count": len(docs),
            "active_triple_count": len(triples),
            "register_item_count": len(reg_items),
            "documents": docs,
            "temporal_triples": triples,
            "register_items": reg_items,
        }
        canonical = json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")
        manifest_sha256 = hashlib.sha256(canonical).hexdigest()
        body["manifest_sha256"] = manifest_sha256

        out_path = self.snapshots_dir / "vayu_snapshot_latest.json"
        out_path.write_text(json.dumps(body, indent=2, ensure_ascii=False), encoding="utf-8")
        return {
            "success": True,
            "snapshot_path": str(out_path),
            "manifest_sha256": manifest_sha256,
            "registers_included": list(regs),
            "document_count": len(docs),
            "active_triple_count": len(triples),
            "register_item_count": len(reg_items),
        }
