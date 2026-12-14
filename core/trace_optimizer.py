"""
core/trace_optimizer.py
=======================
Carbon AI Atom — Trace-Driven Skill & Prompt Optimizer (`carbon optimize` / `carbon bench`).

Inspired by Stanford OpenJarvis trace learning (`jarvis optimize skills --policy dspy`):
- Captures structured execution traces (`ExecutionTrace`) into `<user_data>/traces/execution_traces.jsonl`.
- Mines per-tool success rates, latency distributions, and failure signatures.
- Bootstraps proven few-shot demonstrations (`optimized_skill_demos.json`) from high-reward
  local traces and synthesizes corrective routing rules into `LearnedRulesEngine`.
- Benchmarks skill/intent routing accuracy and latency over historical golden traces.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.user_paths import get_user_data_dir

logger = logging.getLogger("TraceOptimizer")


@dataclass
class ExecutionTrace:
    query: str
    tool: str
    parameters: Dict[str, Any] = field(default_factory=dict)
    success: bool = True
    latency_ms: float = 0.0
    energy_joules: float = 0.0
    error: str = ""
    output_preview: str = ""
    trace_id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class TraceOptimizer:
    """Records local execution traces and runs DSPy-style few-shot & rule optimization."""

    _instance: Optional[TraceOptimizer] = None

    def __init__(
        self,
        traces_path: Optional[Path] = None,
        demos_path: Optional[Path] = None,
    ) -> None:
        base_dir = get_user_data_dir()
        traces_dir = base_dir / "traces"
        cfg_dir = base_dir / "config"
        traces_dir.mkdir(parents=True, exist_ok=True)
        cfg_dir.mkdir(parents=True, exist_ok=True)

        self.traces_path = Path(traces_path) if traces_path is not None else (traces_dir / "execution_traces.jsonl")
        self.demos_path = Path(demos_path) if demos_path is not None else (cfg_dir / "optimized_skill_demos.json")

    @classmethod
    def get_instance(cls) -> TraceOptimizer:
        if cls._instance is None:
            cls._instance = TraceOptimizer()
        return cls._instance

    def record_trace(self, trace: ExecutionTrace) -> str:
        try:
            self.traces_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.traces_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(trace.to_dict(), ensure_ascii=False) + "\n")
        except Exception as exc:
            logger.debug(f"[TraceOptimizer] Trace write skipped: {exc}")
        return trace.trace_id

    def load_traces(self, limit: int = 500) -> List[Dict[str, Any]]:
        if not self.traces_path.exists():
            return []
        out: List[Dict[str, Any]] = []
        try:
            lines = self.traces_path.read_text(encoding="utf-8").splitlines()
            for raw in lines[-limit:]:
                if raw.strip():
                    out.append(json.loads(raw))
        except Exception as exc:
            logger.debug(f"[TraceOptimizer] Trace read error: {exc}")
        return out

    def mine_insights(self, limit: int = 500) -> Dict[str, Any]:
        traces = self.load_traces(limit=limit)
        if not traces:
            return {"total_traces": 0, "overall_success_rate": 1.0, "tools": {}, "failure_hotspots": []}

        by_tool: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for t in traces:
            by_tool[str(t.get("tool", "unknown"))].append(t)

        tool_stats: Dict[str, Dict[str, Any]] = {}
        hotspots: List[Dict[str, Any]] = []

        for tool_name, rows in sorted(by_tool.items()):
            total = len(rows)
            ok_rows = [r for r in rows if r.get("success")]
            fail_rows = [r for r in rows if not r.get("success")]
            pass_rate = round(len(ok_rows) / total, 3)
            avg_lat = round(sum(float(r.get("latency_ms", 0.0)) for r in rows) / total, 1)

            err_counter = Counter(str(r.get("error", "")).split(":")[0][:60] for r in fail_rows if r.get("error"))
            top_err = err_counter.most_common(1)[0][0] if err_counter else ""

            tool_stats[tool_name] = {
                "calls": total,
                "successes": len(ok_rows),
                "failures": len(fail_rows),
                "success_rate": pass_rate,
                "avg_latency_ms": avg_lat,
                "top_error": top_err,
            }
            if fail_rows and (len(fail_rows) >= 2 or pass_rate < 0.7):
                hotspots.append(
                    {
                        "tool": tool_name,
                        "failures": len(fail_rows),
                        "success_rate": pass_rate,
                        "top_error": top_err or "Unhandled failure",
                    }
                )

        overall_ok = sum(1 for t in traces if t.get("success"))
        return {
            "total_traces": len(traces),
            "overall_success_rate": round(overall_ok / len(traces), 3),
            "tools": tool_stats,
            "failure_hotspots": sorted(hotspots, key=lambda h: h["failures"], reverse=True),
        }

    def optimize_skills(self, max_demos_per_tool: int = 3, apply_rules: bool = True) -> Dict[str, Any]:
        """
        DSPy-style trace bootstrap:
        1. Selects fastest, highest-signal successful traces per tool as few-shot exemplars.
        2. Synthesizes defensive behavioral directives for recurring failure hotspots.
        """
        traces = self.load_traces(limit=600)
        insights = self.mine_insights(limit=600)

        exemplars: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        seen_queries: set[str] = set()

        # Sort successful traces by lowest latency (high efficiency + clean execution)
        good_traces = [
            t for t in traces
            if t.get("success") and str(t.get("query", "")).strip()
        ]
        good_traces.sort(key=lambda r: float(r.get("latency_ms", 0.0)))

        for row in good_traces:
            tool = str(row.get("tool", ""))
            q_norm = str(row.get("query", "")).strip().lower()
            if not tool or q_norm in seen_queries:
                continue
            if len(exemplars[tool]) < max_demos_per_tool:
                seen_queries.add(q_norm)
                exemplars[tool].append(
                    {
                        "query": row["query"],
                        "tool": tool,
                        "parameters": row.get("parameters", {}),
                        "latency_ms": row.get("latency_ms", 0.0),
                    }
                )

        payload = {
            "updated_at": time.time(),
            "policy": "dspy_bootstrap_fewshot",
            "total_traces_analyzed": len(traces),
            "exemplars": dict(exemplars),
        }
        self.demos_path.parent.mkdir(parents=True, exist_ok=True)
        self.demos_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

        synthesized_rules: List[str] = []
        if apply_rules:
            try:
                from core.learned_rules import LearnedRulesEngine

                for spot in insights.get("failure_hotspots", []):
                    rule_text = (
                        f"When calling '{spot['tool']}', validate required parameters carefully "
                        f"to avoid '{spot['top_error']}' (observed {spot['failures']} failures)."
                    )
                    LearnedRulesEngine.add_rule(rule_text, category="trace_optimization")
                    synthesized_rules.append(rule_text)
            except Exception as exc:
                logger.debug(f"[TraceOptimizer] Rule injection skipped: {exc}")

        return {
            "success": True,
            "policy": "dspy_bootstrap_fewshot",
            "traces_analyzed": len(traces),
            "tools_optimized": len(exemplars),
            "demos_saved_path": str(self.demos_path),
            "synthesized_rules": synthesized_rules,
            "insights": insights,
        }

    def format_fewshot_context(self, tool_filter: Optional[str] = None) -> str:
        """Formats bootstrapped trace exemplars for planner prompt injection."""
        if not self.demos_path.exists():
            return ""
        try:
            data = json.loads(self.demos_path.read_text(encoding="utf-8"))
            ex_map = data.get("exemplars", {})
            if not ex_map:
                return ""
            lines = ["[TRACE-OPTIMIZED TOOL EXEMPLARS]:"]
            for tool_name, demos in ex_map.items():
                if tool_filter and tool_name != tool_filter:
                    continue
                for d in demos[:2]:
                    lines.append(f"- Query: {d['query']!r} -> {tool_name}({json.dumps(d.get('parameters', {}))})")
            return "\n".join(lines) if len(lines) > 1 else ""
        except Exception:
            return ""

    def benchmark_skills(self, max_samples: int = 25) -> Dict[str, Any]:
        """Benchmarks local IntentDispatcher reflex/fastpath hit rate & latency on recent golden traces."""
        from core.intent_dispatcher import IntentDispatcher

        traces = [t for t in self.load_traces(limit=300) if t.get("success") and t.get("query")]
        sample = traces[-max_samples:]
        if not sample:
            return {
                "success": True,
                "samples": 0,
                "fastpath_hit_rate": 0.0,
                "avg_dispatch_latency_ms": 0.0,
            }

        dispatcher = IntentDispatcher()
        hits = 0
        latencies: List[float] = []
        for row in sample:
            t0 = time.perf_counter()
            res = dispatcher.match_instant_reflex(row["query"]) or dispatcher.match_semantic_fastpath(row["query"])
            dt_ms = (time.perf_counter() - t0) * 1000.0
            latencies.append(dt_ms)
            if res is not None:
                hits += 1

        return {
            "success": True,
            "samples": len(sample),
            "fastpath_hits": hits,
            "fastpath_hit_rate": round(hits / len(sample), 3),
            "avg_dispatch_latency_ms": round(sum(latencies) / len(latencies), 3),
        }
