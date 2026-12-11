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


def _finite(val: object, label: str) -> float:
    f = float(val)
    if not math.isfinite(f):
        raise ValueError(f"non-finite numeric value for {label}: {val!r}")
    return f


def _rect_circle_clearance(bbox: list[float], cx: float, cy: float, radius: float) -> float:
    x0, y0, x1, y1 = bbox
    nx = max(x0, min(cx, x1))
    ny = max(y0, min(cy, y1))
    return math.hypot(cx - nx, cy - ny) - radius


def check_fit(board: dict[str, object], enclosure: dict[str, object]) -> dict[str, object]:
    """Return structured fit report {ok, checks: [{name, ok, margin_mm, detail}]}."""
    checks: list[dict[str, object]] = []

    bx0, by0, bx1, by1 = [_finite(v, "outline_bbox") for v in board["outline_bbox"]]
    board_r = _finite(board.get("corner_radius", 0.0), "corner_radius")
    board_thickness = _finite(board.get("thickness", 1.6), "thickness")

    cav = enclosure["inner_cavity"]
    cx0, cy0, cz0 = [_finite(v, "inner_cavity.min") for v in cav["min"]]
    cx1, cy1, cz1 = [_finite(v, "inner_cavity.max") for v in cav["max"]]
    inner_r = _finite(enclosure.get("inner_corner_radius", 0.0), "inner_corner_radius")
    wall_tol = _finite(enclosure.get("min_wall_clearance", 0.2), "min_wall_clearance")

    # 1. Wall clearance
    left, right, front, back = bx0 - cx0, cx1 - bx1, by0 - cy0, cy1 - by1
    margins = [left, right, front, back]
    min_wall = min(margins)
    checks.append(
        {
            "name": "wall_clearance",
            "ok": min_wall >= wall_tol,
            "margin_mm": round(min_wall - wall_tol, 4),
            "detail": f"min_gap={min_wall:.3f}mm (required>={wall_tol:.3f}mm)",
        }
    )

    # 2. Inner corner fillet interference (exact 4-corner radial clearance vs rounded cavity corner)
    if inner_r > 0.0:
        corner_margins: list[float] = []
        for gx, gy in ((left, front), (right, front), (left, back), (right, back)):
            if gx < 0.0 or gy < 0.0:
                corner_margins.append(min(gx, gy))
            elif gx + board_r < inner_r and gy + board_r < inner_r:
                dx = inner_r - (gx + board_r)
                dy = inner_r - (gy + board_r)
                corner_margins.append(inner_r - (math.hypot(dx, dy) + board_r))
            else:
                corner_margins.append(min(gx, gy))
        corner_margin = min(corner_margins)
        checks.append(
            {
                "name": "corner_fillet_clearance",
                "ok": corner_margin >= 0.0,
                "margin_mm": round(corner_margin, 4),
                "detail": f"board_r={board_r:.2f}mm inner_r={inner_r:.2f}mm margin={corner_margin:.3f}mm",
            }
        )

    # 3. Mounting holes vs standoff pilot holes (bidirectional)
    holes = list(board.get("mounting_holes", []))
    standoffs = list(enclosure.get("standoffs", []))
    align_tol = _finite(enclosure.get("hole_alignment_tol", 0.25), "hole_alignment_tol")
    worst_align = align_tol
    unmatched_holes = 0
    for h in holes:
        hx, hy = _finite(h["x"], "hole.x"), _finite(h["y"], "hole.y")
        if not standoffs:
            unmatched_holes += 1
            continue
        best = min(math.hypot(hx - _finite(s["x"], "standoff.x"), hy - _finite(s["y"], "standoff.y")) for s in standoffs)
        worst_align = min(worst_align, align_tol - best)
        if best > align_tol:
            unmatched_holes += 1
    unmatched_standoffs = 0
    for s in standoffs:
        sx, sy = _finite(s["x"], "standoff.x"), _finite(s["y"], "standoff.y")
        if not holes:
            unmatched_standoffs += 1
            continue
        best = min(math.hypot(sx - _finite(h["x"], "hole.x"), sy - _finite(h["y"], "hole.y")) for h in holes)
        worst_align = min(worst_align, align_tol - best)
        if best > align_tol:
            unmatched_standoffs += 1
    checks.append(
        {
            "name": "mounting_hole_alignment",
            "ok": unmatched_holes == 0 and unmatched_standoffs == 0,
            "margin_mm": round(worst_align, 4),
            "detail": (
                f"holes={len(holes)} standoffs={len(standoffs)} "
                f"unmatched_holes={unmatched_holes} unmatched_standoffs={unmatched_standoffs} tol={align_tol:.2f}mm"
            ),
        }
    )

    # 4. Component courtyard keepout vs standoffs / screw heads
    parts = list(board.get("components", []))
    worst_keepout = float("inf")
    collisions: list[str] = []
    for p in parts:
        ref = str(p["ref"])
        bbox = [_finite(v, f"{ref}.bbox") for v in p["bbox"]]
        side = str(p.get("side", "top"))
        for s in standoffs:
            sx, sy = _finite(s["x"], "standoff.x"), _finite(s["y"], "standoff.y")
            r_keep = (
                _finite(s.get("screw_head_radius", 2.5), "screw_head_radius")
                if side == "top"
                else _finite(s.get("outer_radius", 3.0), "outer_radius")
            )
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
    port_tol = _finite(enclosure.get("port_alignment_tol", 0.5), "port_alignment_tol")
    connectors = [p for p in parts if p.get("port")]
    port_mismatches: list[str] = []
    worst_port = port_tol
    for port in ports:
        pname = str(port["name"])
        px, py = _finite(port["x"], f"port.{pname}.x"), _finite(port["y"], f"port.{pname}.y")
        match = next((c for c in connectors if str(c.get("port")) == pname), None)
        if match is None:
            port_mismatches.append(f"{pname}:no_connector")
            worst_port = min(worst_port, -port_tol)
            continue
        mx0, my0, mx1, my1 = [_finite(v, f"connector.{pname}.bbox") for v in match["bbox"]]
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

    # 6. Z-height clearance below lid (top) and above floor (bottom)
    standoff_z = _finite(enclosure.get("standoff_top_z", cz0), "standoff_top_z")
    tallest_top = max(
        (_finite(p.get("height", 0.0), f"{p['ref']}.height") for p in parts if str(p.get("side", "top")) == "top"),
        default=0.0,
    )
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
    tallest_bottom = max(
        (_finite(p.get("height", 0.0), f"{p['ref']}.height") for p in parts if str(p.get("side", "top")) == "bottom"),
        default=0.0,
    )
    bottom_margin = (standoff_z - cz0) - tallest_bottom
    if tallest_bottom > 0.0:
        checks.append(
            {
                "name": "z_floor_clearance",
                "ok": bottom_margin >= 0.0,
                "margin_mm": round(bottom_margin, 4),
                "detail": f"under_board={standoff_z - cz0:.2f}mm bottom_tallest={tallest_bottom:.2f}mm margin={bottom_margin:.2f}mm",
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
