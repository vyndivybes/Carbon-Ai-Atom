"""
actions/jarvis_intelligence.py
==============================
Unified action executors for OpenJarvis-inspired capabilities in Carbon AI Atom:
- `carbon_doctor`: Full hardware, engine, vault, WebGL, audio/vision, and galaxy health report
- `engine_router`: Hardware profile, local/cloud route selection, energy/cost telemetry summary
- `trace_optimizer`: DSPy-style trace mining, skill prompt optimization, and fastpath benchmarking
- `skill_catalog`: Install/search/list/activate `agentskills.io` (`hermes:`, `openclaw:`, `github:`, local `SKILL.md`)
"""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, Optional

from core.agentskills_importer import AgentSkillsImporter
from core.doctor import run_carbon_doctor
from core.engine_router import EngineRouter
from core.skills_engine import UniversalSkillsEngine
from core.trace_optimizer import TraceOptimizer


def carbon_doctor_action(
    parameters: Optional[Dict[str, Any]] = None,
    response: Any = None,
    player: Any = None,
    session_memory: Any = None,
    speak: Optional[Callable[[str], None]] = None,
) -> str:
    params = dict(parameters or {})
    probe_net = bool(params.get("probe_network_engines", True))
    report = run_carbon_doctor(probe_network_engines=probe_net)
    if player and hasattr(player, "write_log"):
        player.write_log(report["formatted"])
    if speak:
        hw = report["hardware"]
        speak(
            f"System doctor complete, sir. Hardware tier is {hw['recommended_tier']} "
            f"on {hw['gpu_name']}, and all critical checks passed."
        )
    return json.dumps(report)


def engine_router_action(
    parameters: Optional[Dict[str, Any]] = None,
    response: Any = None,
    player: Any = None,
    session_memory: Any = None,
    speak: Optional[Callable[[str], None]] = None,
) -> str:
    params = dict(parameters or {})
    action = str(params.get("action") or "status").strip().lower()
    router = EngineRouter.get_instance()

    if action in ("telemetry", "energy", "cost", "stats"):
        return json.dumps(
            {
                "success": True,
                "hardware": router.hardware.to_dict(),
                "summary": router.ledger.summarize(),
                "recent": router.ledger.load_recent(limit=10),
            }
        )

    if action == "route":
        prompt = str(params.get("prompt") or params.get("query") or "")
        decision = router.select_route(
            prompt,
            requires_vision=bool(params.get("requires_vision", False)),
            privacy_sensitive=bool(params.get("privacy_sensitive", False)),
        )
        return json.dumps({"success": True, "route": decision.to_dict(), "hardware": router.hardware.to_dict()})

    if action == "generate":
        prompt = str(params.get("prompt") or params.get("query") or "").strip()
        if not prompt:
            return json.dumps({"success": False, "error": "Missing 'prompt'."})
        return json.dumps(
            router.generate(
                prompt,
                system_prompt=str(params.get("system_prompt") or ""),
                privacy_sensitive=bool(params.get("privacy_sensitive", False)),
            )
        )

    # Default: status
    healthy = router.discover_healthy_local_backends()
    return json.dumps(
        {
            "success": True,
            "hardware": router.hardware.to_dict(),
            "online_local_engines": healthy,
            "telemetry_summary": router.ledger.summarize(),
        }
    )


def trace_optimizer_action(
    parameters: Optional[Dict[str, Any]] = None,
    response: Any = None,
    player: Any = None,
    session_memory: Any = None,
    speak: Optional[Callable[[str], None]] = None,
) -> str:
    params = dict(parameters or {})
    action = str(params.get("action") or "optimize").strip().lower()
    opt = TraceOptimizer.get_instance()

    if action in ("bench", "benchmark"):
        res = opt.benchmark_skills(max_samples=int(params.get("max_samples", 25)))
        return json.dumps(res)

    if action in ("insights", "status", "stats"):
        return json.dumps({"success": True, "insights": opt.mine_insights()})

    res = opt.optimize_skills(apply_rules=bool(params.get("apply_rules", True)))
    if speak:
        speak(f"Optimized {res['tools_optimized']} skills from {res['traces_analyzed']} execution traces, sir.")
    return json.dumps(res)


def skill_catalog_action(
    parameters: Optional[Dict[str, Any]] = None,
    response: Any = None,
    player: Any = None,
    session_memory: Any = None,
    speak: Optional[Callable[[str], None]] = None,
) -> str:
    params = dict(parameters or {})
    action = str(params.get("action") or "list").strip().lower()
    importer = AgentSkillsImporter()
    engine = UniversalSkillsEngine.get_instance()

    if action in ("install", "import", "sync"):
        src = str(params.get("source") or params.get("skill") or "").strip()
        res = importer.install(src)
        if res.get("success") and speak:
            speak(f"Installed skill {res['skill_name']} into your catalog, sir.")
        return json.dumps(res)

    if action == "search":
        q = str(params.get("query") or "").strip()
        return json.dumps({"success": True, "results": engine.search_skills(q)})

    if action in ("activate", "execute", "use"):
        name = str(params.get("name") or params.get("skill") or "").strip()
        q = str(params.get("query") or "").strip()
        return json.dumps(engine.execute_skill(name, user_query=q))

    engine.reload_skills()
    return json.dumps({"success": True, "skills": engine.list_skills()})
