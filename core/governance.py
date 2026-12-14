"""
core/governance.py
==================
Carbon AI Atom — SPARK-Grade Execution Governance, Personal/Business Register Isolation,
Read-Only Voice Allowlist & Cryptographic Nonce Plan Approvals.

Adopted from `vyndivybes/spark` (`spark_workbench_voice.py`, `spark_proactive_agent.py`):
1. Strict separation between `personal` and `business` (`vaos`, `vyndi`) registers.
2. Server-side `READ_ONLY_VOICE_TOOLS` allowlist: voice commands may run read-only queries
   immediately, while mutating/external actions generate an editable `PlanProposal` requiring
   explicit owner approval with a single-use cryptographic nonce (10-min TTL, replay-protected).
3. Append-only SHA-256 audit trail (`<user_data>/config/governance_audit.jsonl`).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import sqlite3
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.user_paths import get_user_data_dir

logger = logging.getLogger("Governance")

VALID_REGISTERS = {"personal", "business", "vaos", "vyndi"}

# Voice is strictly restricted to read-only inspection, retrieval, and diagnostics.
READ_ONLY_VOICE_TOOLS = frozenset({
    "web_search",
    "weather_report",
    "recall_memory",
    "carbon_doctor",
    "doctor",
    "engine_router",
    "energy_telemetry",
    "trace_optimizer",
    "knowledge_galaxy_read",
    "arkus_knowledge_search",
    "deep_research",
    "system_diagnostics_read",
    "connect_list_devices",
    "connect_get_device",
    "connect_get_capabilities",
    "todo_read",
    "factory_twin_kpis",
    "printer_status",
})

# Actions inside multi-purpose tools that mutate state or trigger external side effects
MUTATING_SUBACTIONS = frozenset({
    "delete", "remove", "purge", "kill", "send", "post", "publish",
    "write", "overwrite", "install", "import", "patch", "heal",
    "rollback", "print_gcode", "execute", "apply", "handoff_apply",
})

MUTATING_TOOLS = frozenset({
    "send_message",
    "file_controller",
    "computer_control",
    "desktop_control",
    "auto_heal",
    "skill_forge",
    "skill_catalog",
    "connect_execute",
    "connect_disconnect_device",
    "hermes_opencode_handoff",
    "cad_printer_agent",
    "shutdown_carbon",
})

PROPOSAL_TTL_SECONDS = 600.0  # 10 minutes, matching SPARK Mobile/Workbench policy


@dataclass
class PlanStepSpec:
    step: int
    tool: str
    description: str
    parameters: Dict[str, Any] = field(default_factory=dict)
    register: str = "personal"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class PlanProposal:
    proposal_id: str
    title: str
    channel: str
    register: str
    steps: List[PlanStepSpec]
    nonce: str
    plan_sha256: str
    created_at: float
    expires_at: float
    status: str = "pending"  # "pending" | "approved" | "rejected" | "expired" | "executed"

    def to_public_dict(self) -> Dict[str, Any]:
        """Returns UI-safe representation including nonce for the local owner approval card."""
        return {
            "proposal_id": self.proposal_id,
            "title": self.title,
            "channel": self.channel,
            "register": self.register,
            "steps": [s.to_dict() for s in self.steps],
            "approval_nonce": self.nonce,
            "plan_sha256": self.plan_sha256,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "status": self.status,
        }


def _compute_steps_sha256(steps: List[PlanStepSpec]) -> str:
    canonical = json.dumps([s.to_dict() for s in steps], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def is_voice_action_read_only(tool_name: str, parameters: Optional[Dict[str, Any]] = None) -> bool:
    """Determines whether a tool invocation is safe for unprompted voice execution."""
    t = (tool_name or "").strip().lower()
    params = parameters or {}
    sub_action = str(params.get("action") or "").strip().lower()

    if sub_action in MUTATING_SUBACTIONS:
        return False
    if t in MUTATING_TOOLS:
        # Allow purely read-only subactions on multi-action tools
        if t == "skill_catalog" and sub_action in ("list", "search"):
            return True
        if t == "cad_printer_agent" and sub_action in ("printer_status", "twin_kpis", "list_stl"):
            return True
        if t == "hermes_opencode_handoff" and sub_action == "status":
            return True
        return False
    if t == "knowledge_galaxy":
        return sub_action in ("", "open", "query", "search", "ask", "list_models", "holo", "holo_explode")
    if t == "arkus_knowledge":
        return sub_action in ("", "search", "query", "triples", "stats")
    if t in ("system_diagnostics", "diagnostics"):
        return sub_action not in ("kill", "brightness", "clean")
    return t in READ_ONLY_VOICE_TOOLS


class RegisterStore:
    """SQLite-backed isolated storage for `personal` vs `business` (`vaos`/`vyndi`) records."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        cfg_dir = get_user_data_dir() / "config"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = Path(db_path) if db_path is not None else (cfg_dir / "governance_registers.sqlite3")
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS register_items (
                    item_id TEXT PRIMARY KEY,
                    register TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    completed INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_reg_kind ON register_items(register, kind)")

    @staticmethod
    def _validate_register(register: str) -> str:
        r = (register or "personal").strip().lower()
        if r not in VALID_REGISTERS:
            raise ValueError(f"Invalid register '{register}'. Must be one of {sorted(VALID_REGISTERS)}.")
        return r

    def upsert_item(
        self,
        *,
        register: str,
        kind: str,  # "note" | "task" | "decision"
        title: str,
        content: str = "",
        completed: bool = False,
        item_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        reg = self._validate_register(register)
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("Item title cannot be empty.")
        iid = item_id or f"{reg}_{kind}_{uuid.uuid4().hex[:10]}"
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO register_items (item_id, register, kind, title, content, completed, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_id) DO UPDATE SET
                    title=excluded.title,
                    content=excluded.content,
                    completed=excluded.completed,
                    updated_at=excluded.updated_at
                """,
                (iid, reg, kind.strip().lower(), clean_title[:240], (content or "")[:4000], int(completed), now),
            )
        return {
            "item_id": iid,
            "register": reg,
            "kind": kind,
            "title": clean_title[:240],
            "content": (content or "")[:4000],
            "completed": bool(completed),
            "updated_at": now,
        }

    def list_items(self, register: str, kind: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        reg = self._validate_register(register)
        with self._connect() as conn:
            if kind:
                rows = conn.execute(
                    "SELECT * FROM register_items WHERE register = ? AND kind = ? ORDER BY updated_at DESC LIMIT ?",
                    (reg, kind.strip().lower(), limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM register_items WHERE register = ? ORDER BY updated_at DESC LIMIT ?",
                    (reg, limit),
                ).fetchall()
        return [
            {
                "item_id": r["item_id"],
                "register": r["register"],
                "kind": r["kind"],
                "title": r["title"],
                "content": r["content"],
                "completed": bool(r["completed"]),
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]

    def sync_mobile_union(
        self,
        mobile_notes: List[str],
        mobile_tasks: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """
        SPARK Mobile 0.5 compatible bounded union-only personal sync:
        - Enforces <=100 notes, <=100 tasks, <=240 chars per entry.
        - Completed on either side stays completed; never touches business/VAOS registers.
        """
        existing_notes = {r["title"]: r for r in self.list_items("personal", kind="note", limit=200)}
        existing_tasks = {r["title"]: r for r in self.list_items("personal", kind="task", limit=200)}

        merged_note_titles = list(dict.fromkeys([*existing_notes.keys(), *(n.strip() for n in mobile_notes if n and n.strip())]))
        merged_task_titles = list(
            dict.fromkeys([*existing_tasks.keys(), *(str(t.get("title", "")).strip() for t in mobile_tasks if str(t.get("title", "")).strip())])
        )

        if len(merged_note_titles) > 100 or len(merged_task_titles) > 100:
            return {
                "success": False,
                "error_code": "OVER_CAPACITY",
                "error": "Union merge exceeds 100-note or 100-task personal sync cap; rejected without data loss.",
            }
        for entry_text in [*merged_note_titles, *merged_task_titles]:
            if len(entry_text) > 240:
                return {
                    "success": False,
                    "error_code": "ENTRY_TOO_LONG",
                    "error": "Personal sync entries must be <= 240 characters.",
                }

        for nt in merged_note_titles:
            if nt not in existing_notes:
                self.upsert_item(register="personal", kind="note", title=nt, content=nt)

        mobile_done_map = {str(t.get("title", "")).strip(): bool(t.get("completed")) for t in mobile_tasks}
        for tt in merged_task_titles:
            prev = existing_tasks.get(tt)
            done = bool(prev and prev["completed"]) or mobile_done_map.get(tt, False)
            self.upsert_item(
                register="personal",
                kind="task",
                title=tt,
                content=tt,
                completed=done,
                item_id=prev["item_id"] if prev else None,
            )

        return {
            "success": True,
            "register": "personal",
            "notes": self.list_items("personal", kind="note", limit=100),
            "tasks": self.list_items("personal", kind="task", limit=100),
        }


class GovernanceEngine:
    """Enforces voice mutation holds, nonce-verified plan approvals, and audit logging."""

    _instance: Optional[GovernanceEngine] = None

    def __init__(
        self,
        audit_path: Optional[Path] = None,
        register_db_path: Optional[Path] = None,
    ) -> None:
        cfg_dir = get_user_data_dir() / "config"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        self.audit_path = Path(audit_path) if audit_path is not None else (cfg_dir / "governance_audit.jsonl")
        self.registers = RegisterStore(db_path=register_db_path)
        self._proposals: Dict[str, PlanProposal] = {}
        self._used_nonces: set[str] = set()

    @classmethod
    def get_instance(cls) -> GovernanceEngine:
        if cls._instance is None:
            cls._instance = GovernanceEngine()
        return cls._instance

    def _append_audit(self, event: str, details: Dict[str, Any]) -> None:
        record = {"timestamp": time.time(), "event": event, **details}
        try:
            self.audit_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.audit_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception as exc:
            logger.debug(f"[Governance] Audit write error: {exc}")

    def check_execution_authority(
        self,
        *,
        tool_name: str,
        parameters: Optional[Dict[str, Any]] = None,
        channel: str = "ui",  # "voice" | "ui" | "cli" | "remote"
        register: str = "personal",
    ) -> Dict[str, Any]:
        """
        Evaluates whether a tool call can execute immediately or must pause for owner approval.
        On `voice` or `remote`, any non-allowlisted mutating action produces a nonce-gated proposal.
        """
        params = dict(parameters or {})
        if channel in ("voice", "remote") and not is_voice_action_read_only(tool_name, params):
            proposal = self.propose_plan(
                title=f"Approve {tool_name} ({channel})",
                steps=[
                    PlanStepSpec(
                        step=1,
                        tool=tool_name,
                        description=f"Execute {tool_name} with parameters {json.dumps(params)[:160]}",
                        parameters=params,
                        register=register,
                    )
                ],
                channel=channel,
                register=register,
            )
            return {
                "authorized": False,
                "reason": "VOICE_MUTATION_HOLD",
                "message": (
                    f"Action '{tool_name}' mutates state and is blocked on direct {channel} input. "
                    f"Prepared reviewed plan '{proposal.proposal_id}' awaiting owner approval."
                ),
                "proposal": proposal.to_public_dict(),
            }

        self._append_audit("authorized_direct", {"tool": tool_name, "channel": channel, "register": register})
        return {"authorized": True, "tool": tool_name, "channel": channel}

    def propose_plan(
        self,
        *,
        title: str,
        steps: List[PlanStepSpec],
        channel: str = "voice",
        register: str = "personal",
        ttl_seconds: float = PROPOSAL_TTL_SECONDS,
    ) -> PlanProposal:
        reg = RegisterStore._validate_register(register)
        pid = f"plan_{uuid.uuid4().hex[:10]}"
        nonce = secrets.token_urlsafe(24)
        now = time.time()
        proposal = PlanProposal(
            proposal_id=pid,
            title=title,
            channel=channel,
            register=reg,
            steps=list(steps),
            nonce=nonce,
            plan_sha256=_compute_steps_sha256(steps),
            created_at=now,
            expires_at=now + ttl_seconds,
            status="pending",
        )
        self._proposals[pid] = proposal
        self._append_audit(
            "plan_proposed",
            {"proposal_id": pid, "title": title, "register": reg, "plan_sha256": proposal.plan_sha256},
        )
        return proposal

    def approve_and_execute(
        self,
        proposal_id: str,
        approval_nonce: str,
        *,
        edited_steps: Optional[List[Dict[str, Any]]] = None,
        executor_fn: Optional[Callable[[PlanStepSpec], Any]] = None,
    ) -> Dict[str, Any]:
        """Verifies single-use nonce + TTL, optionally applies owner step edits, and executes."""
        prop = self._proposals.get(proposal_id)
        if not prop:
            return {"success": False, "error_code": "PROPOSAL_NOT_FOUND", "error": f"Unknown proposal '{proposal_id}'."}

        if approval_nonce in self._used_nonces or prop.status != "pending":
            return {"success": False, "error_code": "NONCE_REPLAY_OR_CLOSED", "error": "Proposal already processed or nonce replayed."}

        if time.time() > prop.expires_at:
            prop.status = "expired"
            self._append_audit("plan_expired", {"proposal_id": proposal_id})
            return {"success": False, "error_code": "PROPOSAL_EXPIRED", "error": "Approval window (10 min) expired."}

        if not hmac.compare_digest(prop.nonce, approval_nonce or ""):
            self._append_audit("plan_invalid_nonce", {"proposal_id": proposal_id})
            return {"success": False, "error_code": "INVALID_NONCE", "error": "Cryptographic approval nonce mismatch."}

        self._used_nonces.add(approval_nonce)

        if edited_steps is not None:
            prop.steps = [
                PlanStepSpec(
                    step=int(s.get("step", idx + 1)),
                    tool=str(s["tool"]),
                    description=str(s.get("description", "")),
                    parameters=dict(s.get("parameters") or {}),
                    register=prop.register,
                )
                for idx, s in enumerate(edited_steps)
            ]
            prop.plan_sha256 = _compute_steps_sha256(prop.steps)

        prop.status = "approved"
        outputs: List[Any] = []
        if executor_fn is not None:
            for st in prop.steps:
                outputs.append(executor_fn(st))
            prop.status = "executed"

        self._append_audit(
            "plan_approved",
            {"proposal_id": proposal_id, "status": prop.status, "plan_sha256": prop.plan_sha256},
        )
        return {
            "success": True,
            "proposal_id": proposal_id,
            "status": prop.status,
            "plan_sha256": prop.plan_sha256,
            "results": outputs,
        }

    def list_pending_proposals(self) -> List[Dict[str, Any]]:
        now = time.time()
        out = []
        for p in self._proposals.values():
            if p.status == "pending" and now > p.expires_at:
                p.status = "expired"
            if p.status == "pending":
                out.append(p.to_public_dict())
        return out
