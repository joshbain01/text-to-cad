#!/usr/bin/env python3
"""Electromechanical PCB-vs-enclosure fit and clearance verifier (pure Python stdlib).

Checks a board specification against an enclosure inner-cavity specification in one
shared Z-up coordinate frame (mm) and reports pass/fail + signed margin in mm for:
1. Mounting hole alignment against enclosure standoff pilot holes.
2. Board outline clearance against enclosure inner walls and rounded inner corners.
3. Component courtyard keepout against standoffs and screw heads.
4. Connector-to-enclosure-port center alignment.
5. Tallest component Z-height clearance below the enclosure inner lid.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path


def _rect_circle_clearance(bbox: list[float], cx: float, cy: float, radius: float) -> float:
    x0, y0, x1, y1 = bbox
    nx = max(x0, min(cx, x1))
    ny = max(y0, min(cy, y1))
    return math.hypot(cx - nx, cy - ny) - radius


def check_fit(board: dict[str, object], enclosure: dict[str, object]) -> dict[str, object]:
    """Return structured fit report {ok, checks: [{name, ok, margin_mm, detail}]}."""
    checks: list[dict[str, object]] = []

    bx0, by0, bx1, by1 = [float(v) for v in board["outline_bbox"]]
    board_r = float(board.get("corner_radius", 0.0))
    board_thickness = float(board.get("thickness", 1.6))

    cav = enclosure["inner_cavity"]
    cx0, cy0, cz0 = [float(v) for v in cav["min"]]
    cx1, cy1, cz1 = [float(v) for v in cav["max"]]
    inner_r = float(enclosure.get("inner_corner_radius", 0.0))
    wall_tol = float(enclosure.get("min_wall_clearance", 0.2))

    # 1. Wall clearance
    margins = [bx0 - cx0, cx1 - bx1, by0 - cy0, cy1 - by1]
    min_wall = min(margins)
    checks.append(
        {
            "name": "wall_clearance",
            "ok": min_wall >= wall_tol,
            "margin_mm": round(min_wall - wall_tol, 4),
            "detail": f"min_gap={min_wall:.3f}mm (required>={wall_tol:.3f}mm)",
        }
    )

    # 2. Inner corner fillet interference (board corner vs rounded cavity corner)
    if inner_r > 0.0:
        corner_margin = min_wall + (board_r - inner_r) * (math.sqrt(2.0) - 1.0)
        checks.append(
            {
                "name": "corner_fillet_clearance",
                "ok": corner_margin >= 0.0,
                "margin_mm": round(corner_margin, 4),
                "detail": f"board_r={board_r:.2f}mm inner_r={inner_r:.2f}mm margin={corner_margin:.3f}mm",
            }
        )

    # 3. Mounting holes vs standoff pilot holes
    holes = list(board.get("mounting_holes", []))
    standoffs = list(enclosure.get("standoffs", []))
    align_tol = float(enclosure.get("hole_alignment_tol", 0.25))
    worst_align = align_tol
    unmatched = 0
    for h in holes:
        hx, hy = float(h["x"]), float(h["y"])
        if not standoffs:
            unmatched += 1
            continue
        best = min(math.hypot(hx - float(s["x"]), hy - float(s["y"])) for s in standoffs)
        worst_align = min(worst_align, align_tol - best)
        if best > align_tol:
            unmatched += 1
    checks.append(
        {
            "name": "mounting_hole_alignment",
            "ok": unmatched == 0,
            "margin_mm": round(worst_align, 4),
            "detail": f"holes={len(holes)} standoffs={len(standoffs)} unmatched={unmatched} tol={align_tol:.2f}mm",
        }
    )

    # 4. Component courtyard keepout vs standoffs / screw heads
    parts = list(board.get("components", []))
    worst_keepout = float("inf")
    collisions: list[str] = []
    for p in parts:
        ref = str(p["ref"])
        bbox = [float(v) for v in p["bbox"]]
        side = str(p.get("side", "top"))
        for s in standoffs:
            sx, sy = float(s["x"]), float(s["y"])
            r_keep = float(s.get("screw_head_radius", 2.5)) if side == "top" else float(s.get("outer_radius", 3.0))
            clr = _rect_circle_clearance(bbox, sx, sy, r_keep)
            worst_keepout = min(worst_keepout, clr)
            if clr < 0.0:
                collisions.append(f"{ref}@{side}({clr:.2f}mm)")
    if worst_keepout == float("inf"):
        worst_keepout = 999.0
    checks.append(
        {
            "name": "standoff_and_screw_keepout",
            "ok": not collisions,
            "margin_mm": round(worst_keepout, 4),
            "detail": "none" if not collisions else "collisions: " + ", ".join(collisions),
        }
    )

    # 5. Connector-to-port alignment
    ports = list(enclosure.get("ports", []))
    port_tol = float(enclosure.get("port_alignment_tol", 0.5))
    connectors = [p for p in parts if p.get("port")]
    port_mismatches: list[str] = []
    worst_port = port_tol
    for port in ports:
        pname = str(port["name"])
        px, py = float(port["x"]), float(port["y"])
        match = next((c for c in connectors if str(c.get("port")) == pname), None)
        if match is None:
            port_mismatches.append(f"{pname}:no_connector")
            worst_port = min(worst_port, -port_tol)
            continue
        mx0, my0, mx1, my1 = [float(v) for v in match["bbox"]]
        dist = math.hypot((mx0 + mx1) / 2.0 - px, (my0 + my1) / 2.0 - py)
        worst_port = min(worst_port, port_tol - dist)
        if dist > port_tol:
            port_mismatches.append(f"{pname}:offset={dist:.2f}mm")
    if ports:
        checks.append(
            {
                "name": "port_alignment",
                "ok": not port_mismatches,
                "margin_mm": round(worst_port, 4),
                "detail": "all aligned" if not port_mismatches else ", ".join(port_mismatches),
            }
        )

    # 6. Z-height clearance below lid
    standoff_z = float(enclosure.get("standoff_top_z", cz0))
    tallest_top = max((float(p.get("height", 0.0)) for p in parts if str(p.get("side", "top")) == "top"), default=0.0)
    top_z = standoff_z + board_thickness + tallest_top
    z_margin = cz1 - top_z
    checks.append(
        {
            "name": "z_lid_clearance",
            "ok": z_margin >= 0.0,
            "margin_mm": round(z_margin, 4),
            "detail": f"top_z={top_z:.2f}mm inner_lid={cz1:.2f}mm margin={z_margin:.2f}mm",
        }
    )

    return {"ok": all(bool(c["ok"]) for c in checks), "checks": checks}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify PCB-vs-enclosure electromechanical fit.")
    parser.add_argument("--board", required=True, help="Path to board JSON specification.")
    parser.add_argument("--enclosure", required=True, help="Path to enclosure JSON specification.")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    board = json.loads(Path(args.board).read_text(encoding="utf-8"))
    enclosure = json.loads(Path(args.enclosure).read_text(encoding="utf-8"))
    rep = check_fit(board, enclosure)
    if args.json:
        print(json.dumps(rep, indent=2, sort_keys=True))
    else:
        for c in rep["checks"]:
            print(f"[{'OK' if c['ok'] else 'FAIL'}] {c['name']}: {c['detail']}")
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
