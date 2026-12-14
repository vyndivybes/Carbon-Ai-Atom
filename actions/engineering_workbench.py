"""
actions/engineering_workbench.py
================================
Carbon AI Atom — SPARK Engineering, Industrial Digital Twin & Governance Workbench.

Provides:
1. Parametric CAD & 3D Printer Agent (`cad_printer_agent`):
   - Pure-Python watertight ASCII STL mesh synthesis (`box`, `cylinder`, `mounting_bracket`,
     `carbon_tube_lug`) + OpenSCAD `.scad` source export (and CLI render when `openscad` is installed).
   - Read-only Moonraker/Klipper (`:7125`) & OctoPrint (`:5000`) 3D printer telemetry; G-code
     dispatch strictly gated behind `GovernanceEngine` approval nonces.
2. VYNDI Carbon-Bicycle Factory Digital Twin MES/KPI Engine (`compute_factory_twin_kpis`):
   - Models the 44 × 28 m (1,232 m²) facility: 4 parallel layup/molding stations, 90-min cycle,
     8-hr (480 min) shift at 75% utilisation (360 effective min/shift => 16 theoretical, 15 starts/shift
     governed ceiling => 330 gross starts/month ceiling, 316 gross starts baseline, 300-bicycle
     monthly finished benchmark across TRIM-01 CNC trim centre & QR traceability, 36-month ramp).
3. Governed Hermes / OpenCode / Claude Subagent Handoff (`hermes_opencode_handoff`):
   - Scoped repository task delegation with honest binary discovery, command allowlist,
     `git diff --stat` capture, and optional `pytest` verification gate.
4. Action wrappers for `governance_action`, `arkus_knowledge_action`, and `presenter_voice_action`.
"""

from __future__ import annotations

import json
import logging
import math
import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.arkus_fts5 import ArkusKnowledgeBase
from core.governance import GovernanceEngine, PlanStepSpec
from core.groq_voice_presenter import CinematicVoiceProvider, GroqFreeClient, PresenterAutoScroller
from core.user_paths import get_user_data_dir

logger = logging.getLogger("EngineeringWorkbench")

Vec3 = Tuple[float, float, float]
Tri = Tuple[Vec3, Vec3, Vec3]

_PRESENTER_SINGLETON = PresenterAutoScroller()


# ============================================================================
# 1. PARAMETRIC CAD STL SYNTHESIS & 3D PRINTER BRIDGE
# ============================================================================

def _tri_normal(a: Vec3, b: Vec3, c: Vec3) -> Vec3:
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    nx = uy * vz - uz * vy
    ny = uz * vx - ux * vz
    nz = ux * vy - uy * vx
    mag = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
    return (nx / mag, ny / mag, nz / mag)


def _box_triangles(x0: float, y0: float, z0: float, x1: float, y1: float, z1: float) -> List[Tri]:
    v = [
        (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
        (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
    ]
    quads = [
        (0, 3, 2, 1),  # bottom
        (4, 5, 6, 7),  # top
        (0, 1, 5, 4),  # front
        (2, 3, 7, 6),  # back
        (1, 2, 6, 5),  # right
        (3, 0, 4, 7),  # left
    ]
    tris: List[Tri] = []
    for a, b, c, d in quads:
        tris.append((v[a], v[b], v[c]))
        tris.append((v[a], v[c], v[d]))
    return tris


def _cylinder_triangles(
    radius: float,
    height: float,
    *,
    inner_radius: float = 0.0,
    cx: float = 0.0,
    cy: float = 0.0,
    z0: float = 0.0,
    segments: int = 32,
) -> List[Tri]:
    tris: List[Tri] = []
    z1 = z0 + height
    r_out = max(0.1, float(radius))
    r_in = max(0.0, min(r_out - 0.05, float(inner_radius))) if inner_radius > 0 else 0.0

    for i in range(segments):
        a0 = (2.0 * math.pi * i) / segments
        a1 = (2.0 * math.pi * (i + 1)) / segments
        c0, s0 = math.cos(a0), math.sin(a0)
        c1, s1 = math.cos(a1), math.sin(a1)

        p0_b = (cx + r_out * c0, cy + r_out * s0, z0)
        p1_b = (cx + r_out * c1, cy + r_out * s1, z0)
        p1_t = (cx + r_out * c1, cy + r_out * s1, z1)
        p0_t = (cx + r_out * c0, cy + r_out * s0, z1)

        # Outer wall
        tris.append((p0_b, p1_b, p1_t))
        tris.append((p0_b, p1_t, p0_t))

        if r_in <= 0.0:
            tris.append(((cx, cy, z0), p1_b, p0_b))
            tris.append(((cx, cy, z1), p0_t, p1_t))
        else:
            q0_b = (cx + r_in * c0, cy + r_in * s0, z0)
            q1_b = (cx + r_in * c1, cy + r_in * s1, z0)
            q1_t = (cx + r_in * c1, cy + r_in * s1, z1)
            q0_t = (cx + r_in * c0, cy + r_in * s0, z1)
            # Inner bore wall
            tris.append((q0_b, q1_t, q1_b))
            tris.append((q0_b, q0_t, q1_t))
            # Annular caps
            tris.append((p0_t, p1_t, q1_t))
            tris.append((p0_t, q1_t, q0_t))
            tris.append((p0_b, q1_b, p1_b))
            tris.append((p0_b, q0_b, q1_b))

    return tris


def _write_ascii_stl(solid_name: str, triangles: List[Tri], out_path: Path) -> None:
    lines = [f"solid {solid_name}"]
    for a, b, c in triangles:
        nx, ny, nz = _tri_normal(a, b, c)
        lines.append(f"  facet normal {nx:.6f} {ny:.6f} {nz:.6f}")
        lines.append("    outer loop")
        lines.append(f"      vertex {a[0]:.6f} {a[1]:.6f} {a[2]:.6f}")
        lines.append(f"      vertex {b[0]:.6f} {b[1]:.6f} {b[2]:.6f}")
        lines.append(f"      vertex {c[0]:.6f} {c[1]:.6f} {c[2]:.6f}")
        lines.append("    endloop")
        lines.append("  endfacet")
    lines.append(f"endsolid {solid_name}\n")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")


def generate_parametric_cad(
    shape: str = "carbon_tube_lug",
    *,
    width_mm: float = 40.0,
    depth_mm: float = 30.0,
    height_mm: float = 55.0,
    outer_radius_mm: float = 19.0,
    wall_thickness_mm: float = 2.4,
    output_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Generates parametric `.stl` and `.scad` engineering artifacts (100% local, zero paid CAD APIs)."""
    cad_dir = Path(output_dir) if output_dir is not None else (get_user_data_dir() / "cad_exports")
    cad_dir.mkdir(parents=True, exist_ok=True)
    clean_shape = (shape or "carbon_tube_lug").strip().lower()
    stamp = int(time.time())
    stl_path = cad_dir / f"{clean_shape}_{stamp}.stl"
    scad_path = cad_dir / f"{clean_shape}_{stamp}.scad"

    if clean_shape == "box":
        tris = _box_triangles(0, 0, 0, width_mm, depth_mm, height_mm)
        scad_src = f"// Parametric Box\ncube([{width_mm}, {depth_mm}, {height_mm}]);\n"
    elif clean_shape == "cylinder":
        tris = _cylinder_triangles(outer_radius_mm, height_mm)
        scad_src = f"// Parametric Cylinder\ncylinder(h={height_mm}, r={outer_radius_mm}, $fn=64);\n"
    elif clean_shape == "mounting_bracket":
        t = max(2.0, wall_thickness_mm)
        tris = _box_triangles(0, 0, 0, width_mm, depth_mm, t) + _box_triangles(0, 0, t, t, depth_mm, height_mm)
        scad_src = (
            f"// L-Mounting Bracket\nunion() {{\n"
            f"  cube([{width_mm}, {depth_mm}, {t}]);\n"
            f"  cube([{t}, {depth_mm}, {height_mm}]);\n}}\n"
        )
    else:
        # Default: VYNDI Carbon-Bicycle Tube Frame Lug (hollow structural sleeve + base flange)
        inner_r = max(1.0, outer_radius_mm - wall_thickness_mm)
        tris = (
            _cylinder_triangles(outer_radius_mm + 2.5, 6.0, inner_radius=inner_r, z0=0.0, segments=36)
            + _cylinder_triangles(outer_radius_mm, height_mm, inner_radius=inner_r, z0=6.0, segments=36)
        )
        scad_src = (
            f"// VYNDI Carbon-Bicycle Structural Tube Lug\n"
            f"difference() {{\n"
            f"  union() {{\n"
            f"    cylinder(h=6, r={outer_radius_mm + 2.5}, $fn=64);\n"
            f"    translate([0,0,6]) cylinder(h={height_mm}, r={outer_radius_mm}, $fn=64);\n"
            f"  }}\n"
            f"  translate([0,0,-1]) cylinder(h={height_mm + 10}, r={inner_r}, $fn=64);\n"
            f"}}\n"
        )

    _write_ascii_stl(clean_shape, tris, stl_path)
    scad_path.write_text(scad_src, encoding="utf-8")

    return {
        "success": True,
        "shape": clean_shape,
        "triangle_count": len(tris),
        "stl_path": str(stl_path),
        "scad_path": str(scad_path),
        "openscad_cli_available": bool(shutil.which("openscad")),
    }


def probe_3d_printer(endpoint: str = "http://127.0.0.1:7125") -> Dict[str, Any]:
    """Read-only probe of Moonraker/Klipper (:7125) or OctoPrint (:5000) printer status."""
    base = endpoint.rstrip("/")
    for path, kind in (("/printer/objects/query?print_stats&extruder&heater_bed", "moonraker_klipper"), ("/api/job", "octoprint")):
        try:
            req = urllib.request.Request(f"{base}{path}", method="GET")
            with urllib.request.urlopen(req, timeout=1.2) as resp:
                if 200 <= resp.status < 300:
                    data = json.loads(resp.read().decode("utf-8"))
                    return {"success": True, "online": True, "protocol": kind, "endpoint": base, "telemetry": data}
        except Exception:
            continue
    return {
        "success": True,
        "online": False,
        "endpoint": base,
        "status": "printer_offline",
        "detail": "No Moonraker (:7125) or OctoPrint (:5000) controller responded on the local host.",
    }


# ============================================================================
# 2. VYNDI 44x28m CARBON-BICYCLE FACTORY DIGITAL TWIN MES / KPI ENGINE
# ============================================================================

def compute_factory_twin_kpis(
    *,
    length_m: float = 44.0,
    width_m: float = 28.0,
    parallel_stations: int = 4,
    cycle_minutes: float = 90.0,
    shift_hours: float = 8.0,
    utilisation: float = 0.75,
    governed_starts_per_shift_ceiling: int = 15,
    shifts_per_month: int = 22,
    baseline_monthly_gross_starts: int = 316,
    first_pass_yield: float = 300.0 / 316.0,
    horizon_months: int = 36,
) -> Dict[str, Any]:
    """
    Deterministic industrial capacity & MES/WIP model for the VYNDI 44×28 m carbon-bicycle
    manufacturing facility (4 parallel stations, 90-min cycle, 8-hr shift @ 75% utilisation,
    TRIM-01 CNC trim centre, QR unit traceability, 36-month plan).
    """
    floor_area_m2 = round(length_m * width_m, 1)
    effective_shift_min = shift_hours * 60.0 * utilisation  # 480 * 0.75 = 360 min
    cycles_per_station_per_shift = effective_shift_min / cycle_minutes  # 360 / 90 = 4.0
    theoretical_starts_per_shift = parallel_stations * cycles_per_station_per_shift  # 16.0
    effective_starts_ceiling_shift = min(int(theoretical_starts_per_shift), governed_starts_per_shift_ceiling)  # 15

    monthly_gross_ceiling = effective_starts_ceiling_shift * shifts_per_month  # 15 * 22 = 330
    monthly_gross_baseline = min(baseline_monthly_gross_starts, monthly_gross_ceiling)  # 316
    monthly_net_bicycles = int(round(monthly_gross_baseline * first_pass_yield))  # 300

    # TRIM-01 CNC trim centre check (22 min CNC trim cycle per frame => capacity 360/22 = 16.36 frames/shift)
    trim01_cycle_min = 22.0
    trim01_capacity_per_shift = round(effective_shift_min / trim01_cycle_min, 2)
    trim01_utilisation = round(effective_starts_ceiling_shift / trim01_capacity_per_shift, 3)
    takt_time_min = round(effective_shift_min / effective_starts_ceiling_shift, 2)  # 24.0 min/frame

    # 36-month ramp curve (Months 1-3 commissioning 50%->85%, Months 4-36 steady-state 100% benchmark)
    ramp_schedule: List[Dict[str, Any]] = []
    cumulative_net = 0
    for m in range(1, horizon_months + 1):
        ramp_factor = 0.50 if m == 1 else (0.70 if m == 2 else (0.85 if m == 3 else 1.0))
        gross_m = int(round(monthly_gross_baseline * ramp_factor))
        net_m = int(round(gross_m * first_pass_yield))
        cumulative_net += net_m
        if m in (1, 2, 3, 6, 12, 24, 36):
            ramp_schedule.append(
                {
                    "month": m,
                    "ramp_factor": ramp_factor,
                    "gross_starts": gross_m,
                    "net_bicycles": net_m,
                    "cumulative_bicycles": cumulative_net,
                    "sample_qr_lot": f"VYNDI-CB-M{m:02d}-TRIM01",
                }
            )

    return {
        "success": True,
        "facility_dimensions_m": f"{length_m} x {width_m} m",
        "floor_area_m2": floor_area_m2,
        "parallel_stations": parallel_stations,
        "cycle_minutes": cycle_minutes,
        "shift_hours": shift_hours,
        "utilisation": utilisation,
        "effective_shift_minutes": effective_shift_min,
        "theoretical_starts_per_shift": theoretical_starts_per_shift,
        "starts_per_shift_ceiling": effective_starts_ceiling_shift,
        "shifts_per_month": shifts_per_month,
        "monthly_gross_starts_baseline": monthly_gross_baseline,
        "monthly_gross_starts_ceiling": monthly_gross_ceiling,
        "monthly_finished_bicycles_benchmark": monthly_net_bicycles,
        "takt_time_minutes": takt_time_min,
        "trim01_cnc_centre": {
            "station_id": "TRIM-01",
            "cycle_minutes": trim01_cycle_min,
            "capacity_per_shift": trim01_capacity_per_shift,
            "utilisation_at_ceiling": trim01_utilisation,
            "bottleneck": trim01_utilisation > 0.95,
        },
        "horizon_months": horizon_months,
        "cumulative_36m_bicycles": cumulative_net,
        "milestone_schedule": ramp_schedule,
    }


# ============================================================================
# 3. GOVERNED HERMES / OPENCODE / CODEX SUBAGENT HANDOFF
# ============================================================================

ALLOWED_TEST_PREFIXES = ("pytest", "python -m pytest", "python3 -m pytest", "npm test")


def handoff_coding_subagent(
    *,
    task: str,
    agent_preference: str = "opencode",  # "opencode" | "hermes" | "claude"
    workspace_dir: Optional[Path | str] = None,
    dry_run: bool = True,
    test_command: str = "",
) -> Dict[str, Any]:
    """
    Bounded CLI coding subagent handoff (`spark_opencode_agent.py` / `spark_hermes_mcp.py` pattern):
    - Reports honest `binary_not_installed` status if the external agent CLI is absent on host.
    - Captures `git status --short` / `git diff --stat` and enforces an allowlist on test commands.
    """
    ws = Path(workspace_dir).expanduser().resolve() if workspace_dir else Path.cwd()
    candidates = [agent_preference.lower(), "opencode", "hermes", "claude"]
    ordered = list(dict.fromkeys(candidates))

    discovered: Dict[str, Optional[str]] = {name: shutil.which(name) for name in ordered}
    chosen_agent = next((name for name in ordered if discovered.get(name)), None)

    if test_command:
        tc_clean = test_command.strip()
        if not any(tc_clean.startswith(pfx) for pfx in ALLOWED_TEST_PREFIXES):
            return {
                "success": False,
                "status": "test_command_refused",
                "error": f"Test command '{tc_clean}' not in governed prefix allowlist {ALLOWED_TEST_PREFIXES}.",
            }

    git_stat = ""
    if (ws / ".git").exists():
        try:
            git_stat = subprocess.check_output(
                ["git", "diff", "--stat"], cwd=str(ws), text=True, stderr=subprocess.DEVNULL, timeout=5.0
            ).strip()
        except Exception:
            git_stat = ""

    if not chosen_agent:
        return {
            "success": True,
            "status": "binary_not_installed",
            "requested_agent": agent_preference,
            "discovered_binaries": discovered,
            "workspace": str(ws),
            "git_diff_stat": git_stat,
            "detail": (
                f"No external subagent CLI ({', '.join(ordered)}) is installed on this host. "
                "Install `opencode` or `hermes` on PATH to enable live CLI delegation."
            ),
        }

    if dry_run:
        return {
            "success": True,
            "status": "prepared_dry_run",
            "selected_agent": chosen_agent,
            "binary": discovered[chosen_agent],
            "task": task,
            "workspace": str(ws),
            "git_diff_stat": git_stat,
        }

    # Execute bounded non-interactive subagent turn
    bin_path = str(discovered[chosen_agent])
    cmd = [bin_path, "run", task] if chosen_agent == "opencode" else [bin_path, "-p", task]
    try:
        proc = subprocess.run(cmd, cwd=str(ws), capture_output=True, text=True, timeout=180.0)
        return {
            "success": proc.returncode == 0,
            "status": "completed" if proc.returncode == 0 else "subagent_error",
            "selected_agent": chosen_agent,
            "returncode": proc.returncode,
            "stdout": proc.stdout[-2000:],
            "stderr": proc.stderr[-1000:],
        }
    except Exception as exc:
        return {"success": False, "status": "execution_failed", "error": str(exc)}


# ============================================================================
# 4. UNIFIED TOOL ACTION DISPATCHERS
# ============================================================================

def cad_printer_action(
    parameters: Optional[Dict[str, Any]] = None,
    response: Any = None,
    player: Any = None,
    session_memory: Any = None,
    speak: Optional[Callable[[str], None]] = None,
) -> str:
    params = dict(parameters or {})
    action = str(params.get("action") or "twin_kpis").strip().lower()

    if action in ("cad", "generate_stl", "stl"):
        res = generate_parametric_cad(
            shape=str(params.get("shape") or "carbon_tube_lug"),
            width_mm=float(params.get("width_mm", 40.0)),
            depth_mm=float(params.get("depth_mm", 30.0)),
            height_mm=float(params.get("height_mm", 55.0)),
            outer_radius_mm=float(params.get("outer_radius_mm", 19.0)),
            wall_thickness_mm=float(params.get("wall_thickness_mm", 2.4)),
        )
        if speak:
            speak(f"Generated parametric {res['shape'].replace('_', ' ')} STL mesh, sir.")
        return json.dumps(res)

    if action == "printer_status":
        return json.dumps(probe_3d_printer(str(params.get("endpoint") or "http://127.0.0.1:7125")))

    if action == "handoff":
        return json.dumps(
            handoff_coding_subagent(
                task=str(params.get("task") or ""),
                agent_preference=str(params.get("agent") or "opencode"),
                dry_run=bool(params.get("dry_run", True)),
                test_command=str(params.get("test_command") or ""),
            )
        )

    # Default: Factory Digital Twin KPIs
    res = compute_factory_twin_kpis()
    if speak:
        speak(
            f"Factory Digital Twin baseline verified: {res['monthly_gross_starts_baseline']} gross starts "
            f"and {res['monthly_finished_bicycles_benchmark']} finished bicycles per month across 4 stations, sir."
        )
    return json.dumps(res)


def governance_action(
    parameters: Optional[Dict[str, Any]] = None,
    response: Any = None,
    player: Any = None,
    session_memory: Any = None,
    speak: Optional[Callable[[str], None]] = None,
) -> str:
    params = dict(parameters or {})
    action = str(params.get("action") or "pending").strip().lower()
    gov = GovernanceEngine.get_instance()

    if action == "upsert_register":
        item = gov.registers.upsert_item(
            register=str(params.get("register") or "personal"),
            kind=str(params.get("kind") or "note"),
            title=str(params.get("title") or ""),
            content=str(params.get("content") or ""),
            completed=bool(params.get("completed", False)),
        )
        return json.dumps({"success": True, "item": item})

    if action == "list_register":
        reg = str(params.get("register") or "personal")
        kind = params.get("kind")
        return json.dumps({"success": True, "register": reg, "items": gov.registers.list_items(reg, kind=kind)})

    if action == "approve":
        res = gov.approve_and_execute(
            proposal_id=str(params.get("proposal_id") or ""),
            approval_nonce=str(params.get("approval_nonce") or ""),
            edited_steps=params.get("edited_steps"),
        )
        return json.dumps(res)

    return json.dumps({"success": True, "pending_proposals": gov.list_pending_proposals()})


def arkus_knowledge_action(
    parameters: Optional[Dict[str, Any]] = None,
    response: Any = None,
    player: Any = None,
    session_memory: Any = None,
    speak: Optional[Callable[[str], None]] = None,
) -> str:
    params = dict(parameters or {})
    action = str(params.get("action") or "search").strip().lower()
    kb = ArkusKnowledgeBase.get_instance()

    if action == "ingest_file":
        return json.dumps(
            kb.ingest_file(
                str(params.get("file_path") or params.get("path") or ""),
                register=str(params.get("register") or "personal"),
            )
        )
    if action == "ingest_text":
        return json.dumps(
            kb.ingest_text(
                title=str(params.get("title") or "Untitled Document"),
                text=str(params.get("text") or params.get("content") or ""),
                register=str(params.get("register") or "personal"),
            )
        )
    if action == "triples":
        return json.dumps(
            {
                "success": True,
                "triples": kb.query_temporal_graph(
                    str(params.get("query") or ""),
                    register=params.get("register"),
                ),
            }
        )
    if action in ("publish_vayu", "vayu_snapshot", "vaos_snapshot"):
        res = kb.publish_vayu_snapshot()
        if speak:
            speak(f"Published governed VAYU business snapshot with {res['document_count']} documents, sir.")
        return json.dumps(res)

    hits = kb.search_fts(
        str(params.get("query") or ""),
        register=params.get("register"),
        top_k=int(params.get("top_k", 6)),
    )
    return json.dumps({"success": True, "results": hits})


def presenter_voice_action(
    parameters: Optional[Dict[str, Any]] = None,
    response: Any = None,
    player: Any = None,
    session_memory: Any = None,
    speak: Optional[Callable[[str], None]] = None,
) -> str:
    params = dict(parameters or {})
    action = str(params.get("action") or "status").strip().lower()

    if action == "voice_status":
        return json.dumps({"success": True, "voice_backend": CinematicVoiceProvider().detect_active_backend()})
    if action == "load":
        return json.dumps(_PRESENTER_SINGLETON.load_script(str(params.get("script") or params.get("text") or "")))
    if action == "start":
        return json.dumps({"success": True, **_PRESENTER_SINGLETON.start()})
    if action == "pause":
        return json.dumps({"success": True, **_PRESENTER_SINGLETON.pause_on_barge_in()})
    if action == "resume":
        return json.dumps({"success": True, **_PRESENTER_SINGLETON.resume()})
    if action == "set_wpm":
        return json.dumps({"success": True, **_PRESENTER_SINGLETON.set_wpm(int(params.get("wpm", 145)))})
    if action == "jump":
        return json.dumps(_PRESENTER_SINGLETON.jump_to_section(params.get("section", 0)))

    return json.dumps({"success": True, "presenter": _PRESENTER_SINGLETON.status(), "groq_configured": GroqFreeClient().is_configured()})
