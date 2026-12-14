"""
Unit & Integration Tests for SPARK-Adopted Capabilities in Carbon AI Atom:
1. Governance, Personal vs. Business (VAOS/VYNDI) Register Isolation, Voice Mutation Holds & Nonce Replay Protection
2. ARKUS SQLite FTS5 BM25 Full-Text Index, Graphiti Bi-Temporal Knowledge Graph & VAYU Business-Only Snapshots
3. Multi-Hop (2–8 Hop) Evidence-Gated Deep Research with Contradiction Detection & Honest `no_evidence_hold`
4. Free-Tier Groq LPU Routing ($0.00 cost), Local Cinematic Male Voice Provider & Hands-Free Presenter Auto-Scroller
5. Parametric CAD Watertight STL Generator, VYNDI 44×28m Carbon-Bicycle Factory Digital Twin KPIs & Hermes/OpenCode Handoff
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from actions.deep_research import run_deep_research
from actions.engineering_workbench import (
    compute_factory_twin_kpis,
    generate_parametric_cad,
    handoff_coding_subagent,
)
from core.arkus_fts5 import ArkusKnowledgeBase
from core.engine_router import EngineRouter
from core.governance import GovernanceEngine, is_voice_action_read_only
from core.groq_voice_presenter import CinematicVoiceProvider, GroqFreeClient, PresenterAutoScroller
from core.intent_dispatcher import IntentDispatcher


def test_governance_voice_allowlist_nonce_replay_and_personal_sync(tmp_path: Path):
    gov = GovernanceEngine(
        audit_path=tmp_path / "audit.jsonl",
        register_db_path=tmp_path / "registers.sqlite3",
    )

    # 1. Voice read-only vs mutating classification
    assert is_voice_action_read_only("carbon_doctor", {}) is True
    assert is_voice_action_read_only("deep_research", {"query": "TRIM-01"}) is True
    assert is_voice_action_read_only("send_message", {"to": "ops"}) is False
    assert is_voice_action_read_only("file_controller", {"action": "delete"}) is False

    # 2. Voice mutation produces a nonce-gated proposal instead of executing directly
    hold = gov.check_execution_authority(
        tool_name="send_message",
        parameters={"recipient": "Vendor", "text": "Confirm PO"},
        channel="voice",
        register="business",
    )
    assert hold["authorized"] is False
    assert hold["reason"] == "VOICE_MUTATION_HOLD"
    prop = hold["proposal"]
    pid = prop["proposal_id"]
    nonce = prop["approval_nonce"]

    # Wrong nonce must be rejected
    bad = gov.approve_and_execute(pid, "forged_nonce_value")
    assert bad["success"] is False
    assert bad["error_code"] == "INVALID_NONCE"

    # Authentic nonce approves & executes edited steps once
    executed = []
    ok = gov.approve_and_execute(
        pid,
        nonce,
        edited_steps=[{"step": 1, "tool": "send_message", "description": "Edited", "parameters": {"text": "Reviewed"}}],
        executor_fn=lambda step: executed.append(step.parameters["text"]) or "sent",
    )
    assert ok["success"] is True
    assert ok["status"] == "executed"
    assert executed == ["Reviewed"]

    # Replay of the same nonce must be blocked
    replay = gov.approve_and_execute(pid, nonce)
    assert replay["success"] is False
    assert replay["error_code"] == "NONCE_REPLAY_OR_CLOSED"

    # 3. SPARK Mobile 0.5 bounded union-only personal sync (never touches business register)
    gov.registers.upsert_item(register="business", kind="decision", title="Board Budget Q4", content="Confidential")
    gov.registers.upsert_item(register="personal", kind="task", title="Check tyre pressure", completed=True)
    sync_res = gov.registers.sync_mobile_union(
        mobile_notes=["Buy chain lube"],
        mobile_tasks=[{"title": "Check tyre pressure", "completed": False}, {"title": "Pack charger", "completed": False}],
    )
    assert sync_res["success"] is True
    tasks_by_title = {t["title"]: t["completed"] for t in sync_res["tasks"]}
    # Completed on desktop stays completed after union merge
    assert tasks_by_title["Check tyre pressure"] is True
    assert tasks_by_title["Pack charger"] is False
    # Over-length entry (>240 chars) is rejected cleanly
    too_long = gov.registers.sync_mobile_union(mobile_notes=["x" * 241], mobile_tasks=[])
    assert too_long["success"] is False
    assert too_long["error_code"] == "ENTRY_TOO_LONG"


def test_arkus_fts5_bitemporal_triples_and_vayu_business_snapshot_isolation(tmp_path: Path, monkeypatch):
    gov = GovernanceEngine(
        audit_path=tmp_path / "audit.jsonl",
        register_db_path=tmp_path / "registers.sqlite3",
    )
    monkeypatch.setattr(GovernanceEngine, "_instance", gov)
    gov.registers.upsert_item(register="personal", kind="note", title="Private Family Note", content="Personal")
    gov.registers.upsert_item(register="vyndi", kind="task", title="Commission TRIM-01 Fixture", content="MES Gate")

    kb = ArkusKnowledgeBase(
        db_path=tmp_path / "arkus.sqlite3",
        snapshots_dir=tmp_path / "snapshots",
    )

    # Ingest a personal note and a VYNDI business specification
    kb.ingest_text(
        title="Private Diary",
        text="Personal weekend cycling route along East Coast Road.",
        register="personal",
    )
    ing_biz = kb.ingest_text(
        title="VYNDI Layup Spec",
        text=(
            "TRIM-01 -> processes -> Toray T800 Carbon Frame\n"
            "- **Autoclave Cure**: 135 C for 90 minutes\n"
        ),
        register="vyndi",
        valid_from=1000.0,
    )
    assert ing_biz["success"] is True
    assert ing_biz["triples_extracted"] >= 2

    # FTS5 BM25 search scoped to 'vyndi' finds Toray T800 and excludes personal diary
    biz_hits = kb.search_fts("Toray T800 Autoclave", register="vyndi")
    assert len(biz_hits) == 1
    assert biz_hits[0]["title"] == "VYNDI Layup Spec"
    assert kb.search_fts("East Coast Road", register="vyndi") == []

    # Bi-temporal fact supersession preserves point-in-time history
    kb.add_temporal_fact(subject="TRIM-01", predicate="spindle_rpm", obj="18000 RPM", register="vyndi", valid_from=1000.0)
    kb.add_temporal_fact(subject="TRIM-01", predicate="spindle_rpm", obj="24000 RPM", register="vyndi", valid_from=2000.0)

    current_facts = kb.query_temporal_graph("TRIM-01", register="vyndi")
    rpm_facts = [f for f in current_facts if f["predicate"] == "spindle_rpm"]
    assert len(rpm_facts) == 1
    assert rpm_facts[0]["object"] == "24000 RPM"

    historical_facts = kb.query_temporal_graph("TRIM-01", register="vyndi", as_of=1500.0)
    hist_rpm = [f for f in historical_facts if f["predicate"] == "spindle_rpm"]
    assert len(hist_rpm) == 1
    assert hist_rpm[0]["object"] == "18000 RPM"

    # Governed VAYU snapshot must include business/vaos/vyndi and strictly exclude personal
    snap = kb.publish_vayu_snapshot()
    assert snap["success"] is True
    snap_payload = json.loads(Path(snap["snapshot_path"]).read_text(encoding="utf-8"))
    assert snap_payload["personal_excluded"] is True
    assert snap_payload["document_count"] == 1
    assert all(d["register"] != "personal" for d in snap_payload["documents"])
    assert all(i["register"] != "personal" for i in snap_payload["register_items"])


def test_deep_research_hop_bounds_contradictions_and_no_evidence_hold(tmp_path: Path):
    kb = ArkusKnowledgeBase(db_path=tmp_path / "dr_arkus.sqlite3", snapshots_dir=tmp_path / "snaps")
    gal = MagicMock()
    gal.query_galaxy.return_value = {"results": []}

    # 1. Empty corpus triggers honest no_evidence_hold (zero hallucination)
    empty_res = run_deep_research(
        "Unobtainium hyperdrive flux capacitor specs",
        max_hops=12,  # Clamped to 8
        register="vyndi",
        arkus_kb=kb,
        galaxy_engine=gal,
    )
    assert empty_res["status"] == "no_evidence_hold"
    assert empty_res["hop_budget"] == 8
    assert empty_res["citations"] == []

    # 2. Conflicting numeric metrics across two ingested engineering memos are flagged
    kb.ingest_text(
        title="Cure Memo Rev A",
        text="Carbon frame layup cure cycle duration requires 90 minutes at standard pressure.",
        register="vyndi",
    )
    kb.ingest_text(
        title="Cure Memo Rev B",
        text="Carbon frame layup cure cycle duration requires 65 minutes under fast-cure resin.",
        register="vyndi",
    )
    grounded = run_deep_research(
        "carbon frame layup cure cycle duration",
        max_hops=3,
        register="vyndi",
        arkus_kb=kb,
        galaxy_engine=gal,
    )
    assert grounded["status"] == "grounded_with_contradictions"
    assert len(grounded["citations"]) == 2
    assert len(grounded["contradictions"]) >= 1
    assert grounded["contradictions"][0]["kind"] == "numeric_conflict"


def test_groq_free_tier_routing_cinematic_male_voice_and_presenter_scroller(tmp_path: Path, monkeypatch):
    # 1. When no local engine is up and GROQ_API_KEY is present, EngineRouter selects Groq at $0.00 cost
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test_free_tier_key")
    router = EngineRouter(ledger_path=tmp_path / "telem.jsonl")
    route = router.select_route("Explain takt time", healthy_local_override={})
    assert route.backend == "groq"
    assert route.model == "llama-3.3-70b-versatile"

    with (
        patch.object(router, "discover_healthy_local_backends", return_value={}),
        patch.object(
            GroqFreeClient,
            "chat_completion",
            return_value={"success": True, "model": "llama-3.3-70b-versatile", "text": "Takt time is 24 minutes."},
        ),
    ):
        gen = router.generate("Explain takt time")
        assert gen["success"] is True
        assert gen["telemetry"]["backend"] == "groq"
        assert gen["telemetry"]["cost_usd"] == 0.0

    # 2. CinematicVoiceProvider defaults to free male neural voice when VoiceStudio/Piper daemons are absent
    vp = CinematicVoiceProvider()
    with patch.object(vp, "probe_voicestudio", return_value=None), patch("shutil.which", return_value=None):
        vb = vp.detect_active_backend()
        assert vb["cost_usd"] == 0.0
        assert vb["voice_profile"] == "en-GB-RyanNeural"

    # 3. PresenterAutoScroller deterministic WPM advancement, barge-in pause, and section jump
    scroller = PresenterAutoScroller(wpm=165, line_height_px=24, words_per_line=11)
    script = "# Executive Summary\nLine one.\nLine two.\n# Factory Layout\nStation details.\nFinal line."
    meta = scroller.load_script(script)
    assert meta["total_lines"] == 6
    assert len(meta["sections"]) == 2

    scroller.start()
    st1 = scroller.advance(elapsed_seconds=2.0)
    assert st1["current_line"] > 0.0
    scroller.pause_on_barge_in()
    frozen_line = scroller.current_line
    scroller.advance(elapsed_seconds=5.0)
    assert scroller.current_line == frozen_line  # Paused on barge-in

    jmp = scroller.jump_to_section("Factory Layout")
    assert jmp["success"] is True
    assert jmp["current_line"] == 3.0


def test_factory_twin_kpis_parametric_cad_stl_and_subagent_handoff(tmp_path: Path):
    # 1. Verify exact VYNDI 44x28m Carbon-Bicycle Factory Digital Twin baseline figures
    kpis = compute_factory_twin_kpis()
    assert kpis["floor_area_m2"] == 1232.0
    assert kpis["parallel_stations"] == 4
    assert kpis["cycle_minutes"] == 90.0
    assert kpis["effective_shift_minutes"] == 360.0
    assert kpis["starts_per_shift_ceiling"] == 15
    assert kpis["monthly_gross_starts_baseline"] == 316
    assert kpis["monthly_gross_starts_ceiling"] == 330
    assert kpis["monthly_finished_bicycles_benchmark"] == 300
    assert kpis["trim01_cnc_centre"]["station_id"] == "TRIM-01"
    assert kpis["horizon_months"] == 36

    # 2. Parametric CAD generates valid ASCII STL + OpenSCAD source
    cad = generate_parametric_cad("carbon_tube_lug", output_dir=tmp_path / "cad")
    assert cad["success"] is True
    assert cad["triangle_count"] > 100
    stl_text = Path(cad["stl_path"]).read_text(encoding="utf-8")
    assert stl_text.startswith("solid carbon_tube_lug")
    assert "endsolid carbon_tube_lug" in stl_text
    assert Path(cad["scad_path"]).exists()

    # 3. Governed Hermes / OpenCode subagent handoff refuses unsafe test commands & reports honest binary state
    refused = handoff_coding_subagent(task="fix lint", test_command="rm -rf /")
    assert refused["success"] is False
    assert refused["status"] == "test_command_refused"

    with patch("shutil.which", return_value=None):
        honest = handoff_coding_subagent(task="refactor module", test_command="pytest -q")
        assert honest["success"] is True
        assert honest["status"] == "binary_not_installed"


def test_intent_dispatcher_and_tools_for_spark_capabilities():
    from main import TOOL_DECLARATIONS

    reg = {t["name"] for t in TOOL_DECLARATIONS if isinstance(t, dict)}
    assert {"governance", "arkus_knowledge", "deep_research", "presenter_voice", "cad_printer_agent"}.issubset(reg)

    d = IntentDispatcher()
    assert d.match_instant_reflex("factory digital twin").intent == "cad_printer_agent"
    assert d.match_instant_reflex("publish vayu snapshot").intent == "arkus_knowledge"
    assert d.match_instant_reflex("deep research on TRIM-01 CNC cycle").intent == "deep_research"
    assert d.match_instant_reflex("generate stl carbon tube lug").action == "generate_stl"
    assert d.match_instant_reflex("start teleprompter").intent == "presenter_voice"
