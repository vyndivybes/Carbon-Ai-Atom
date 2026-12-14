"""
actions/deep_research.py
========================
Carbon AI Atom — Multi-Hop Evidence-Gated Deep Research (`spark_deep_research.py` adoption).

Features:
- Strict 2–8 hop budget (`max_hops` clamped to `[2, 8]`).
- Searches across local ARKUS SQLite FTS5 corpora, Knowledge Galaxy / Obsidian vaults,
  and optional free DuckDuckGo web search (`allow_web=False` by default for deterministic
  account-bound / offline evidence).
- SHA-256 passage deduplication and explicit `[S1]`, `[S2]` inline citations.
- Deterministic contradiction detector flagging conflicting numeric values or opposing
  polarity statements across sources sharing key domain terms.
- Honest `status: "no_evidence_hold"` stop when zero grounded evidence passages match—never
  fabricating unverified answers.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from core.arkus_fts5 import ArkusKnowledgeBase
from core.knowledge_galaxy import KnowledgeGalaxyEngine

logger = logging.getLogger("DeepResearch")

WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{3,}")
NUMBER_UNIT_RE = re.compile(
    r"\b(\d+(?:\.\d+)?)\s*(%|min|mins|minutes|hr|hrs|hours|kg|g|gb|mb|ms|w|watts|km|m|bicycles|units|stations|inr|usd)\b",
    re.IGNORECASE,
)
NEGATION_RE = re.compile(r"\b(?:not|never|cannot|prohibited|disabled|false|zero|none)\b", re.IGNORECASE)

STOP_TERMS = {
    "what", "when", "where", "which", "that", "this", "with", "from", "into",
    "about", "their", "there", "these", "those", "have", "been", "were", "does",
    "explain", "tell", "find", "research", "analyze", "summary", "report",
}


def _extract_hop_terms(texts: List[str], seen_queries: Set[str], limit: int = 3) -> List[str]:
    freq: Dict[str, int] = {}
    for txt in texts:
        for w in WORD_RE.findall(txt):
            lw = w.lower()
            if lw not in STOP_TERMS and lw not in seen_queries:
                freq[lw] = freq.get(lw, 0) + 1
    ranked = sorted(freq.items(), key=lambda kv: kv[1], reverse=True)
    return [k for k, _ in ranked[:limit]]


def detect_contradictions(evidences: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Flags conflicting numeric+unit claims or direct negation conflicts across distinct sources
    sharing >=2 domain keywords.
    """
    contradictions: List[Dict[str, Any]] = []
    parsed: List[Tuple[Dict[str, Any], Set[str], Dict[str, Set[str]], bool]] = []

    for ev in evidences:
        text = str(ev.get("excerpt", ""))
        kws = {w.lower() for w in WORD_RE.findall(text) if w.lower() not in STOP_TERMS}
        unit_vals: Dict[str, Set[str]] = {}
        for num_str, unit_str in NUMBER_UNIT_RE.findall(text):
            u = unit_str.lower().rstrip("s")
            unit_vals.setdefault(u, set()).add(num_str)
        has_neg = bool(NEGATION_RE.search(text))
        parsed.append((ev, kws, unit_vals, has_neg))

    for i in range(len(parsed)):
        ev_a, kw_a, uv_a, neg_a = parsed[i]
        for j in range(i + 1, len(parsed)):
            ev_b, kw_b, uv_b, neg_b = parsed[j]
            if ev_a["citation_id"] == ev_b["citation_id"]:
                continue
            shared_kw = sorted(kw_a & kw_b)
            if len(shared_kw) < 2:
                continue

            # 1. Numeric discrepancy on identical unit & shared subject terms
            shared_units = set(uv_a.keys()) & set(uv_b.keys())
            for u in shared_units:
                if uv_a[u] != uv_b[u]:
                    contradictions.append(
                        {
                            "kind": "numeric_conflict",
                            "sources": [ev_a["citation_id"], ev_b["citation_id"]],
                            "shared_terms": shared_kw[:5],
                            "unit": u,
                            "values": [sorted(uv_a[u]), sorted(uv_b[u])],
                            "detail": (
                                f"{ev_a['citation_id']} reports {sorted(uv_a[u])} {u} whereas "
                                f"{ev_b['citation_id']} reports {sorted(uv_b[u])} {u} on {shared_kw[:3]}."
                            ),
                        }
                    )
                    break

            # 2. Polarity conflict on high-overlap claim (>=4 shared terms)
            if len(shared_kw) >= 4 and (neg_a != neg_b):
                contradictions.append(
                    {
                        "kind": "polarity_conflict",
                        "sources": [ev_a["citation_id"], ev_b["citation_id"]],
                        "shared_terms": shared_kw[:5],
                        "detail": (
                            f"Opposing affirmative/negative statements between {ev_a['citation_id']} "
                            f"and {ev_b['citation_id']} on {shared_kw[:4]}."
                        ),
                    }
                )
    return contradictions


def run_deep_research(
    query: str,
    *,
    max_hops: int = 3,
    register: Optional[str] = None,
    allow_web: bool = False,
    arkus_kb: Optional[ArkusKnowledgeBase] = None,
    galaxy_engine: Optional[KnowledgeGalaxyEngine] = None,
) -> Dict[str, Any]:
    """Executes bounded 2–8 hop multi-corpus research with citations, dedupe, and evidence holds."""
    clean_q = (query or "").strip()
    if not clean_q:
        return {"success": False, "status": "invalid_query", "error": "Research query cannot be empty."}

    hop_budget = max(2, min(8, int(max_hops)))
    kb = arkus_kb or ArkusKnowledgeBase.get_instance()
    galaxy = galaxy_engine or KnowledgeGalaxyEngine.get_instance()

    seen_hashes: Set[str] = set()
    seen_hop_terms: Set[str] = {w.lower() for w in WORD_RE.findall(clean_q)}
    evidences: List[Dict[str, Any]] = []
    hops_executed: List[Dict[str, Any]] = []

    frontier_queries = [clean_q]

    for hop_idx in range(1, hop_budget + 1):
        if not frontier_queries:
            break
        current_q = frontier_queries.pop(0)
        hop_new_texts: List[str] = []

        # Corpus A: ARKUS SQLite FTS5
        fts_hits = kb.search_fts(current_q, register=register, top_k=4)
        for hit in fts_hits:
            norm = re.sub(r"\s+", " ", hit["content"]).strip().lower()
            fp = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
            if fp in seen_hashes:
                continue
            seen_hashes.add(fp)
            cid = f"S{len(evidences) + 1}"
            evidences.append(
                {
                    "citation_id": cid,
                    "corpus": "arkus_fts5",
                    "doc_id": hit["doc_id"],
                    "title": hit["title"],
                    "register": hit["register"],
                    "source_uri": hit["source_uri"],
                    "excerpt": hit["content"][:360],
                    "hop": hop_idx,
                }
            )
            hop_new_texts.append(hit["content"])

        # Corpus B: Knowledge Galaxy / Obsidian Vault (only when not restricted to business-only or when personal allowed)
        if register in (None, "personal"):
            gal_res = galaxy.query_galaxy(current_q, top_k=3)
            for ghit in gal_res.get("results", []):
                norm = re.sub(r"\s+", " ", ghit["excerpt"]).strip().lower()
                fp = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
                if not norm or fp in seen_hashes:
                    continue
                seen_hashes.add(fp)
                cid = f"S{len(evidences) + 1}"
                evidences.append(
                    {
                        "citation_id": cid,
                        "corpus": "knowledge_galaxy",
                        "doc_id": ghit["node_id"],
                        "title": ghit["title"],
                        "register": "personal",
                        "source_uri": ghit["rel_path"] or ghit["node_id"],
                        "excerpt": ghit["excerpt"],
                        "hop": hop_idx,
                    }
                )
                hop_new_texts.append(ghit["excerpt"])

        # Corpus C: Optional free DuckDuckGo web search
        if allow_web and len(evidences) < 4:
            try:
                from ddgs import DDGS

                with DDGS() as ddgs:
                    for r in ddgs.text(current_q, max_results=3) or []:
                        body = str(r.get("body", "")).strip()
                        norm = re.sub(r"\s+", " ", body).strip().lower()
                        fp = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
                        if not norm or fp in seen_hashes:
                            continue
                        seen_hashes.add(fp)
                        cid = f"S{len(evidences) + 1}"
                        evidences.append(
                            {
                                "citation_id": cid,
                                "corpus": "web_ddgs",
                                "doc_id": str(r.get("href", "")),
                                "title": str(r.get("title", "Web Result")),
                                "register": "public_web",
                                "source_uri": str(r.get("href", "")),
                                "excerpt": body[:360],
                                "hop": hop_idx,
                            }
                        )
                        hop_new_texts.append(body)
            except Exception as exc:
                logger.debug(f"[DeepResearch] Web hop skipped: {exc}")

        hops_executed.append({"hop": hop_idx, "query": current_q, "new_sources": len(hop_new_texts)})

        # Expand next-hop bridge queries from newly discovered entities/terms
        if hop_idx < hop_budget and hop_new_texts:
            bridge_terms = _extract_hop_terms(hop_new_texts, seen_hop_terms, limit=2)
            for bt in bridge_terms:
                seen_hop_terms.add(bt)
                frontier_queries.append(f"{clean_q} {bt}")

    if not evidences:
        return {
            "success": True,
            "status": "no_evidence_hold",
            "query": clean_q,
            "hop_budget": hop_budget,
            "hops_used": len(hops_executed),
            "citations": [],
            "contradictions": [],
            "synthesis": (
                "EVIDENCE HOLD: No grounded passages matched in the permitted local corpora. "
                "Refusing to speculate without verifiable source citations."
            ),
        }

    contradictions = detect_contradictions(evidences)
    bullet_lines = [
        f"- [{ev['citation_id']}] **{ev['title']}** ({ev['corpus']}): {ev['excerpt'][:200]}"
        for ev in evidences[:8]
    ]
    if contradictions:
        bullet_lines.append("\n⚠️ **Contradictions Flagged Across Sources:**")
        for c in contradictions:
            bullet_lines.append(f"  - {c['detail']}")

    return {
        "success": True,
        "status": "grounded_with_contradictions" if contradictions else "grounded",
        "query": clean_q,
        "hop_budget": hop_budget,
        "hops_used": len(hops_executed),
        "hops": hops_executed,
        "citations": evidences,
        "contradictions": contradictions,
        "synthesis": "\n".join(bullet_lines),
    }


def deep_research_action(
    parameters: Optional[Dict[str, Any]] = None,
    response: Any = None,
    player: Any = None,
    session_memory: Any = None,
    speak: Optional[Callable[[str], None]] = None,
) -> str:
    params = dict(parameters or {})
    res = run_deep_research(
        query=str(params.get("query") or params.get("topic") or ""),
        max_hops=int(params.get("max_hops", 3)),
        register=params.get("register"),
        allow_web=bool(params.get("allow_web", False)),
    )
    if speak:
        if res.get("status") == "no_evidence_hold":
            speak("Evidence hold engaged, sir. No verified sources matched that query.")
        else:
            speak(
                f"Deep research complete across {res.get('hops_used', 1)} hops with "
                f"{len(res.get('citations', []))} verified citations, sir."
            )
    return json.dumps(res)
