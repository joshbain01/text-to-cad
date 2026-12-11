#!/usr/bin/env python3
"""Kernel-free independent STL geometry checker (pure Python stdlib).

Measures directly from binary or ASCII STL triangles in file millimetres:
- Closed & consistently oriented manifold (every directed edge paired once opposite)
- Single connected body and positive signed volume
- Bounding box extents and signed volume
- Euler characteristic genus: V - E + F = 2 * (1 - g) (N through-holes => genus N)
- Cross-section Z-slice Kasa circle-fit hole count, centers, diameters, and roundness
"""

from __future__ import annotations

import argparse
import json
import math
import struct
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Check:
    name: str
    ok: bool
    detail: str


@dataclass
class MeshReport:
    path: str
    triangles: int = 0
    checks: list[Check] = field(default_factory=list)
    facts: dict[str, object] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.checks)

    def add(self, name: str, ok: bool, detail: str) -> None:
        self.checks.append(Check(name, ok, detail))

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "ok": self.ok,
            "triangles": self.triangles,
            "facts": self.facts,
            "checks": [{"name": c.name, "ok": c.ok, "detail": c.detail} for c in self.checks],
        }


def read_stl(path: str | Path) -> list[tuple[tuple[float, float, float], ...]]:
    data = Path(path).read_bytes()
    if len(data) >= 84:
        (n,) = struct.unpack_from("<I", data, 80)
        if 84 + 50 * n == len(data):
            tris = []
            for i in range(n):
                v = struct.unpack_from("<12f", data, 84 + 50 * i)
                tris.append(((v[3], v[4], v[5]), (v[6], v[7], v[8]), (v[9], v[10], v[11])))
            return tris
    text = data.decode("utf-8", "replace")
    if "facet" not in text:
        raise ValueError("not an STL file (neither binary nor ASCII facets found)")
    verts: list[tuple[float, float, float]] = []
    for line in text.splitlines():
        parts = line.split()
        if parts[:1] == ["vertex"] and len(parts) >= 4:
            verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
    if len(verts) % 3:
        raise ValueError("ASCII STL vertex count is not a multiple of 3")
    return [tuple(verts[i : i + 3]) for i in range(0, len(verts), 3)]


class Mesh:
    def __init__(self, tris: list[tuple[tuple[float, float, float], ...]], weld: float = 1e-4):
        self.vid: dict[tuple[int, int, int], int] = {}
        self.verts: list[tuple[float, float, float]] = []
        self.faces: list[tuple[int, int, int]] = []
        self.degenerate = 0
        for tri in tris:
            if not all(math.isfinite(c) for v in tri for c in v):
                raise ValueError("STL contains non-finite (NaN/Inf) vertex coordinates")
            keys = tuple((round(v[0] / weld), round(v[1] / weld), round(v[2] / weld)) for v in tri)
            if len(set(keys)) < 3:
                self.degenerate += 1
                continue
            ids = tuple(self._vertex(v, k) for v, k in zip(tri, keys))
            self.faces.append((ids[0], ids[1], ids[2]))

    def _vertex(self, v: tuple[float, float, float], key: tuple[int, int, int]) -> int:
        if key not in self.vid:
            self.vid[key] = len(self.verts)
            self.verts.append((float(v[0]), float(v[1]), float(v[2])))
        return self.vid[key]


def _signed_volume(mesh: Mesh) -> float:
    total = 0.0
    for a, b, c in mesh.faces:
        ax, ay, az = mesh.verts[a]
        bx, by, bz = mesh.verts[b]
        cx, cy, cz = mesh.verts[c]
        total += (ax * (by * cz - bz * cy) - ay * (bx * cz - bz * cx) + az * (bx * cy - by * cx)) / 6.0
    return total


def _connected_components(mesh: Mesh) -> int:
    adj: list[list[int]] = [[] for _ in range(len(mesh.verts))]
    for a, b, c in mesh.faces:
        adj[a].extend((b, c))
        adj[b].extend((a, c))
        adj[c].extend((a, b))
    seen = [False] * len(mesh.verts)
    comps = 0
    for i in range(len(mesh.verts)):
        if seen[i] or not adj[i]:
            continue
        comps += 1
        q = deque([i])
        seen[i] = True
        while q:
            u = q.popleft()
            for v in adj[u]:
                if not seen[v]:
                    seen[v] = True
                    q.append(v)
    return comps


def _slice_loops(mesh: Mesh, axis: int, h: float) -> list[list[tuple[float, float]]]:
    u, v = [a for a in range(3) if a != axis]
    span = (max(p[axis] for p in mesh.verts) - min(p[axis] for p in mesh.verts)) or 1.0
    eps = span * 1e-7
    for k in range(1, 50):
        if not any(abs(p[axis] - h) < eps for p in mesh.verts):
            break
        h += span * 3.1e-6 * k * ((-1) ** k)
    point: dict[tuple[int, int], tuple[float, float]] = {}
    adj: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for f in mesh.faces:
        crossing: list[tuple[int, int]] = []
        for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            pa, pb = mesh.verts[a], mesh.verts[b]
            if (pa[axis] - h) * (pb[axis] - h) < 0:
                e = (min(a, b), max(a, b))
                if e not in point:
                    s = (h - pa[axis]) / (pb[axis] - pa[axis])
                    point[e] = (pa[u] + s * (pb[u] - pa[u]), pa[v] + s * (pb[v] - pa[v]))
                crossing.append(e)
        if len(crossing) == 2:
            e1, e2 = crossing
            adj.setdefault(e1, []).append(e2)
            adj.setdefault(e2, []).append(e1)
    loops: list[list[tuple[float, float]]] = []
    seen: set[tuple[int, int]] = set()
    for start in adj:
        if start in seen:
            continue
        loop: list[tuple[float, float]] = []
        prev: tuple[int, int] | None = None
        cur = start
        while cur not in seen:
            seen.add(cur)
            loop.append(point[cur])
            nxt = [e for e in adj[cur] if e != prev and e not in seen]
            if not nxt:
                break
            prev, cur = cur, nxt[0]
        if len(loop) >= 3:
            loops.append(loop)
    return loops


def _circle_fit(loop: list[tuple[float, float]]) -> tuple[float, float]:
    n = len(loop)
    sx = sum(p[0] for p in loop) / n
    sy = sum(p[1] for p in loop) / n
    u = [p[0] - sx for p in loop]
    v = [p[1] - sy for p in loop]
    suu = sum(a * a for a in u)
    svv = sum(b * b for b in v)
    suv = sum(a * b for a, b in zip(u, v))
    r1 = 0.5 * sum(a * a * a + a * b * b for a, b in zip(u, v))
    r2 = 0.5 * sum(b * b * b + b * a * a for a, b in zip(u, v))
    det = suu * svv - suv * suv
    if abs(det) < 1e-18:
        return sx, sy
    return sx + (r1 * svv - r2 * suv) / det, sy + (r2 * suu - r1 * suv) / det


def _loop_stats(loop: list[tuple[float, float]]) -> dict[str, float]:
    n = len(loop)
    area = sum(loop[i][0] * loop[(i + 1) % n][1] - loop[(i + 1) % n][0] * loop[i][1] for i in range(n)) / 2.0
    cx, cy = _circle_fit(loop)
    radii = [math.hypot(p[0] - cx, p[1] - cy) for p in loop]
    mean_r = sum(radii) / n
    return {
        "area": abs(area),
        "cx": cx,
        "cy": cy,
        "diameter": 2.0 * mean_r,
        "roundness": (max(radii) - min(radii)) / mean_r if mean_r else 1.0,
    }


def check_mesh(
    path: str | Path,
    *,
    expected_extents: tuple[float, float, float] | None = None,
    extent_tol: float = 0.25,
    expected_volume: float | None = None,
    volume_tol_rel: float = 0.02,
    expected_genus: int | None = None,
    expected_holes: int | None = None,
    expected_hole_diameter: float | None = None,
    hole_tol: float = 0.2,
) -> MeshReport:
    report = MeshReport(path=str(path))
    tris = read_stl(path)
    report.triangles = len(tris)
    mesh = Mesh(tris)
    if not mesh.faces:
        report.add("non_empty", False, "mesh has zero non-degenerate triangles")
        return report

    directed: dict[tuple[int, int], int] = {}
    undirected: dict[tuple[int, int], int] = {}
    for a, b, c in mesh.faces:
        for p, q in ((a, b), (b, c), (c, a)):
            directed[(p, q)] = directed.get((p, q), 0) + 1
            key = (min(p, q), max(p, q))
            undirected[key] = undirected.get(key, 0) + 1

    boundary_edges = sum(1 for cnt in undirected.values() if cnt == 1)
    non_manifold_edges = sum(1 for cnt in undirected.values() if cnt > 2)
    orientation_mismatches = sum(1 for (p, q), cnt in directed.items() if cnt != 1 or directed.get((q, p), 0) != 1)
    manifold_ok = boundary_edges == 0 and non_manifold_edges == 0 and orientation_mismatches == 0
    report.add(
        "watertight_manifold",
        manifold_ok,
        f"boundary={boundary_edges} non_manifold={non_manifold_edges} orientation_mismatches={orientation_mismatches}",
    )

    comps = _connected_components(mesh)
    report.add("single_body", comps == 1, f"components={comps}")

    vol = _signed_volume(mesh)
    report.add("positive_volume", vol > 0.0, f"volume={vol:.3f} mm^3")

    xs = [p[0] for p in mesh.verts]
    ys = [p[1] for p in mesh.verts]
    zs = [p[2] for p in mesh.verts]
    extents = (max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs))
    v_cnt, e_cnt, f_cnt = len(mesh.verts), len(undirected), len(mesh.faces)
    euler = v_cnt - e_cnt + f_cnt
    genus = (2 - euler) // 2 if manifold_ok and comps == 1 and (2 - euler) % 2 == 0 else None

    mid_z = min(zs) + 0.5 * extents[2]
    mid_loops = sorted((_loop_stats(lp) for lp in _slice_loops(mesh, 2, mid_z)), key=lambda d: d["area"], reverse=True)
    hole_loops = mid_loops[1:] if len(mid_loops) > 1 else []

    report.facts = {
        "bbox_min": [round(min(xs), 4), round(min(ys), 4), round(min(zs), 4)],
        "bbox_max": [round(max(xs), 4), round(max(ys), 4), round(max(zs), 4)],
        "extents": [round(e, 4) for e in extents],
        "volume_mm3": round(vol, 4),
        "vertices": v_cnt,
        "edges": e_cnt,
        "faces": f_cnt,
        "euler": euler,
        "genus": genus,
        "mid_slice_holes": [
            {
                "cx": round(h["cx"], 4),
                "cy": round(h["cy"], 4),
                "diameter": round(h["diameter"], 4),
                "roundness": round(h["roundness"], 4),
            }
            for h in hole_loops
        ],
    }

    if expected_extents is not None:
        diffs = [abs(a - b) for a, b in zip(extents, expected_extents)]
        report.add(
            "extents",
            all(d <= extent_tol for d in diffs),
            f"got={[round(e, 3) for e in extents]} expected={list(expected_extents)} tol={extent_tol}",
        )
    if expected_volume is not None:
        rel = abs(vol - expected_volume) / max(abs(expected_volume), 1e-9)
        report.add(
            "volume",
            rel <= volume_tol_rel,
            f"got={vol:.3f} expected={expected_volume:.3f} rel_err={rel:.4f}",
        )
    if expected_genus is not None:
        report.add("genus", genus == expected_genus, f"got={genus} expected={expected_genus}")
    if expected_holes is not None:
        report.add("hole_count", len(hole_loops) == expected_holes, f"got={len(hole_loops)} expected={expected_holes}")
    if expected_hole_diameter is not None:
        roundness_tol = 0.08
        ok_d = bool(hole_loops) and all(
            abs(h["diameter"] - expected_hole_diameter) <= hole_tol and h["roundness"] <= roundness_tol
            for h in hole_loops
        )
        report.add(
            "hole_diameter",
            ok_d,
            f"diameters={[round(h['diameter'], 3) for h in hole_loops]} roundness={[round(h['roundness'], 3) for h in hole_loops]} expected={expected_hole_diameter} tol={hole_tol}",
        )
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Independent kernel-free STL mesh verifier.")
    parser.add_argument("stl", help="Path to binary or ASCII STL file.")
    parser.add_argument("--extents", nargs=3, type=float, metavar=("X", "Y", "Z"), help="Expected X Y Z extents (mm).")
    parser.add_argument("--volume", type=float, help="Expected volume (mm^3).")
    parser.add_argument("--genus", type=int, help="Expected Euler genus (number of through-holes).")
    parser.add_argument("--holes", type=int, help="Expected hole loop count at mid-Z slice.")
    parser.add_argument("--hole-diameter", type=float, help="Expected hole diameter at mid-Z slice (mm).")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    args = parser.parse_args(argv)
    rep = check_mesh(
        args.stl,
        expected_extents=tuple(args.extents) if args.extents else None,
        expected_volume=args.volume,
        expected_genus=args.genus,
        expected_holes=args.holes,
        expected_hole_diameter=args.hole_diameter,
    )
    if args.json:
        print(json.dumps(rep.to_dict(), indent=2, sort_keys=True))
    else:
        for c in rep.checks:
            print(f"[{'OK' if c.ok else 'FAIL'}] {c.name}: {c.detail}")
    return 0 if rep.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
