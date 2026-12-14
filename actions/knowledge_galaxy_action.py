"""
actions/knowledge_galaxy_action.py
==================================
Tool executor for Carbon AI Atom's 3D Knowledge Galaxy & H.O.L.O. 3D Model Deck.
Supports:
- `open` / `stats`: Launch the 3D Knowledge Galaxy or summarize constellations
- `query` / `search`: Answer from indexed Markdown vault + MemoryCortex and fly camera to cited star
- `capture` / `remember`: Save a new Markdown note into `captures/` and spawn a live 3D star
- `set_vault`: Point the galaxy at any Obsidian / Markdown directory
- `holo_explode` / `list_models`: Open H.O.L.O. 3D Deck and dissect a 3D model into exploded shards
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable, Dict, Optional

from core.knowledge_galaxy import KnowledgeGalaxyEngine

logger = logging.getLogger("KnowledgeGalaxyAction")


def _notify_galaxy_ui(player: Any, payload: Dict[str, Any]) -> None:
    if player is not None and hasattr(player, "open_knowledge_galaxy"):
        try:
            player.open_knowledge_galaxy(payload)
            return
        except Exception as exc:
            logger.debug(f"[KnowledgeGalaxyAction] UI callback skipped: {exc}")


def knowledge_galaxy(
    parameters: Optional[Dict[str, Any]] = None,
    response: Any = None,
    player: Any = None,
    session_memory: Any = None,
    speak: Optional[Callable[[str], None]] = None,
) -> str:
    params = dict(parameters or {})
    action = str(params.get("action") or "open").strip().lower()
    engine = KnowledgeGalaxyEngine.get_instance()

    if action in ("set_vault", "index_vault"):
        vault_path = str(params.get("vault_path") or params.get("path") or "").strip()
        if not vault_path:
            return json.dumps({"success": False, "error": "Missing 'vault_path' parameter."})
        res = engine.set_vault_directory(vault_path)
        if res.get("success"):
            _notify_galaxy_ui(player, {"action": "open", "mode": "galaxy"})
            if speak:
                speak(f"Indexed {res['node_count']} stars across your knowledge vault, sir.")
        return json.dumps(res)

    if action in ("capture", "remember", "add_note"):
        content = str(params.get("content") or params.get("note") or params.get("text") or "").strip()
        title = str(params.get("title") or "").strip() or None
        tags = params.get("tags") if isinstance(params.get("tags"), list) else None
        res = engine.capture_note(content=content, title=title, tags=tags)
        if res.get("success"):
            _notify_galaxy_ui(player, {"action": "spawn_star", "node": res.get("node")})
            if speak:
                speak("Captured into your Knowledge Galaxy, sir. A new star is live.")
        return json.dumps(res)

    if action in ("query", "search", "ask"):
        q = str(params.get("query") or params.get("question") or "").strip()
        if not q:
            return json.dumps({"success": False, "error": "Missing 'query' parameter."})
        res = engine.query_galaxy(q, top_k=int(params.get("top_k", 5)))
        fly_id = res.get("fly_to_node_id")
        if fly_id:
            note_detail = engine.get_note_content(fly_id)
            _notify_galaxy_ui(
                player,
                {
                    "action": "fly_to",
                    "node_id": fly_id,
                    "content": note_detail.get("content", ""),
                },
            )
        return json.dumps(res)

    if action in ("holo", "holo_explode", "explode_model", "dissect"):
        model_id = str(params.get("model_id") or "carbon_6_atom").strip()
        factor = float(params.get("explode_factor", params.get("factor", 0.72)))
        factor = max(0.0, min(1.0, factor))
        _notify_galaxy_ui(
            player,
            {"action": "holo_explode", "model_id": model_id, "factor": factor},
        )
        if speak:
            speak(f"Engaging H.O.L.O. 3D deck for {model_id.replace('_', ' ')} at {int(factor * 100)} percent shard separation.")
        return json.dumps(
            {
                "success": True,
                "mode": "holo",
                "model_id": model_id,
                "explode_factor": factor,
                "available_models": engine.list_holo_models(),
            }
        )

    if action == "list_models":
        return json.dumps({"success": True, "models": engine.list_holo_models()})

    # Default: open / stats
    payload = engine.build_graph()
    mode = "holo" if "holo" in str(params.get("mode", "")).lower() else "galaxy"
    _notify_galaxy_ui(player, {"action": "open", "mode": mode})
    if speak:
        speak(f"Opening your 3D Knowledge Galaxy with {payload['node_count']} stars, sir.")
    return json.dumps(
        {
            "success": True,
            "mode": mode,
            "vault_dir": payload["vault_dir"],
            "node_count": payload["node_count"],
            "link_count": payload["link_count"],
            "clusters": payload["clusters"],
        }
    )
