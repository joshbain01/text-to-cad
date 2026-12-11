"""Tests for tools/engineering-kit/ (meshcheck, stamps, decisions, gate, statemap, fitcheck)."""

from __future__ import annotations

import importlib.util
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.python.support.paths import REPO_ROOT

KIT_DIR = REPO_ROOT / "tools" / "engineering-kit"


def _load(name: str):
    if str(KIT_DIR) not in sys.path:
        sys.path.insert(0, str(KIT_DIR))
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, KIT_DIR / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _write_binary_stl(path: Path, tris: list[tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]]) -> None:
    buf = bytearray(80)
    buf.extend(struct.pack("<I", len(tris)))
    for a, b, c in tris:
        buf.extend(struct.pack("<12fH", 0.0, 0.0, 0.0, *a, *b, *c, 0))
    path.write_bytes(bytes(buf))


def _box_tris(x0: float, y0: float, z0: float, x1: float, y1: float, z1: float):
    # 12 outward-wound triangles of a closed axis-aligned box
    v000 = (x0, y0, z0)
    v100 = (x1, y0, z0)
    v110 = (x1, y1, z0)
    v010 = (x0, y1, z0)
    v001 = (x0, y0, z1)
    v101 = (x1, y0, z1)
    v111 = (x1, y1, z1)
    v011 = (x0, y1, z1)
    return [
        (v000, v010, v110), (v000, v110, v100),  # bottom (-Z)
        (v001, v101, v111), (v001, v111, v011),  # top (+Z)
        (v000, v100, v101), (v000, v101, v001),  # front (-Y)
        (v010, v011, v111), (v010, v111, v110),  # back (+Y)
        (v000, v001, v011), (v000, v011, v010),  # left (-X)
        (v100, v110, v111), (v100, v111, v101),  # right (+X)
    ]


def _ring_hole_tris(cx: float, cy: float, r: float, z0: float, z1: float, n: int = 64):
    # Inner cylindrical bore wall (inward-wound) for Z-slice circle fitting
    tris = []
    for i in range(n):
        a0 = 2.0 * math.pi * i / n
        a1 = 2.0 * math.pi * ((i + 1) % n) / n
        p00 = (cx + r * math.cos(a0), cy + r * math.sin(a0), z0)
        p10 = (cx + r * math.cos(a1), cy + r * math.sin(a1), z0)
        p11 = (cx + r * math.cos(a1), cy + r * math.sin(a1), z1)
        p01 = (cx + r * math.cos(a0), cy + r * math.sin(a0), z1)
        tris.append((p00, p01, p11))
        tris.append((p00, p11, p10))
    return tris


class EngineeringKitTests(unittest.TestCase):
    def test_meshcheck_watertight_box_and_broken_mesh_negative_case(self) -> None:
        mc = _load("meshcheck")
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "box.stl"
            _write_binary_stl(good, _box_tris(0.0, 0.0, 0.0, 50.0, 50.0, 25.0))
            rep = mc.check_mesh(
                good,
                expected_extents=(50.0, 50.0, 25.0),
                expected_volume=50.0 * 50.0 * 25.0,
                expected_genus=0,
            )
            self.assertTrue(rep.ok, rep.to_dict())
            self.assertEqual(rep.facts["extents"], [50.0, 50.0, 25.0])
            self.assertAlmostEqual(rep.facts["volume_mm3"], 50.0 * 50.0 * 25.0, places=3)

            # Negative case: drop 1 triangle so the mesh is open
            broken = Path(tmp) / "open.stl"
            _write_binary_stl(broken, _box_tris(0.0, 0.0, 0.0, 50.0, 50.0, 25.0)[:-1])
            bad_rep = mc.check_mesh(broken)
            self.assertFalse(bad_rep.ok)
            failed = {c.name for c in bad_rep.checks if not c.ok}
            self.assertIn("watertight_manifold", failed)

            # Degenerate stray triangle must not pollute extents or Euler genus
            with_degen = Path(tmp) / "degen.stl"
            stray = ((999.0, 999.0, 999.0), (999.0, 999.0, 999.0), (0.0, 0.0, 0.0))
            _write_binary_stl(with_degen, _box_tris(0.0, 0.0, 0.0, 50.0, 50.0, 25.0) + [stray])
            degen_rep = mc.check_mesh(with_degen, expected_extents=(50.0, 50.0, 25.0), expected_genus=0)
            self.assertTrue(degen_rep.ok, degen_rep.to_dict())

    def test_meshcheck_detects_z_slice_hole_diameter(self) -> None:
        mc = _load("meshcheck")
        with tempfile.TemporaryDirectory() as tmp:
            stl = Path(tmp) / "bore.stl"
            tris = _box_tris(0.0, 0.0, 0.0, 50.0, 50.0, 10.0) + _ring_hole_tris(25.0, 25.0, 2.2, 0.0, 10.0)
            _write_binary_stl(stl, tris)
            rep = mc.check_mesh(stl, expected_holes=1, expected_hole_diameter=4.4)
            holes = rep.facts["mid_slice_holes"]
            self.assertEqual(len(holes), 1)
            self.assertAlmostEqual(holes[0]["diameter"], 4.4, places=2)
            self.assertAlmostEqual(holes[0]["cx"], 25.0, places=2)
            self.assertAlmostEqual(holes[0]["cy"], 25.0, places=2)

    def test_stamps_catch_mtime_preserving_content_change(self) -> None:
        stamps = _load("stamps")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "spec.json"
            target = root / "plate.out"
            src.write_text('{"width": 50}\n', encoding="utf-8")
            target.write_text("built-v1\n", encoding="utf-8")
            stamps.write_stamp(root, "plate.out", ["spec.json"])
            self.assertEqual(stamps.stale_inputs(root, "plate.out", ["spec.json"]), [])

            # Mutate content while preserving mtime — content hash must still flag staleness
            st = src.stat()
            src.write_text('{"width": 51}\n', encoding="utf-8")
            os.utime(src, (st.st_atime, st.st_mtime))
            self.assertEqual(stamps.stale_inputs(root, "plate.out", ["spec.json"]), ["spec.json"])
            # Omitting recorded input from caller list must still flag staleness
            self.assertEqual(stamps.stale_inputs(root, "plate.out", []), ["spec.json"])

    def test_decisions_ledger_enforces_evidence_on_changed_files(self) -> None:
        decisions = _load("decisions")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "base.json").write_text('{"parts": [{"ref": "P1", "width": 50}]}\n', encoding="utf-8")
            (root / "bom.json").write_text('{"parts": [{"ref": "P1", "width": 55}]}\n', encoding="utf-8")

            # Missing entry fails
            cfg_empty = {"source": "bom.json", "baseline_file": "base.json", "decisions": []}
            probs, rows = decisions.check_decisions(root, cfg_empty)
            self.assertEqual(len(rows), 1)
            self.assertTrue(any("P1.width" in p for p in probs))

            # Rejected / proposed entry or non-list refs cannot cover a change
            cfg_rejected = {
                "source": "bom.json",
                "baseline_file": "base.json",
                "decisions": [
                    {"id": "D-000", "kind": "design_change", "status": "rejected", "refs": ["P1"], "fields": ["width"], "evidence": "ev"},
                    {"id": "D-SUB", "status": "approved", "refs": "P10", "fields": ["width"], "evidence": "ev"},
                ],
            }
            probs_rej, _ = decisions.check_decisions(root, cfg_rejected)
            self.assertTrue(any("no approved decision" in p for p in probs_rej))
            self.assertTrue(any("must be lists" in p for p in probs_rej))

            # Entry without evidence fails
            cfg_no_ev = {
                "source": "bom.json",
                "baseline_file": "base.json",
                "decisions": [{"id": "D-001", "refs": ["P1"], "fields": ["width"], "evidence": ""}],
            }
            probs_no_ev, _ = decisions.check_decisions(root, cfg_no_ev)
            self.assertTrue(any("missing evidence" in p for p in probs_no_ev))

            # Entry with concrete evidence passes
            cfg_ok = {
                "source": "bom.json",
                "baseline_file": "base.json",
                "decisions": [
                    {
                        "id": "D-001",
                        "kind": "design_change",
                        "status": "approved",
                        "refs": ["P1"],
                        "fields": ["width"],
                        "evidence": "meshcheck OK: 55mm clearance verified",
                    }
                ],
            }
            probs_ok, _ = decisions.check_decisions(root, cfg_ok)
            self.assertEqual(probs_ok, [])

    def test_gate_transitive_staleness_waivers_and_proof_meta_check(self) -> None:
        stamps = _load("stamps")
        gate = _load("gate")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.txt").write_text("v1\n", encoding="utf-8")
            (root / "b.txt").write_text("v1\n", encoding="utf-8")
            (root / "design.out").write_text("d1\n", encoding="utf-8")
            (root / "release.out").write_text("r1\n", encoding="utf-8")
            stamps.write_stamp(root, "design.out", ["a.txt"])
            stamps.write_stamp(root, "release.out", ["b.txt", "design.out"])
            stages = [
                {"id": "design", "target": "design.out", "inputs": ["a.txt"], "depends": [], "checks": ["mesh"]},
                {"id": "release", "target": "release.out", "inputs": ["b.txt"], "depends": ["design"], "checks": ["pack"]},
            ]
            ok_res = gate.evaluate_dag(root, stages, check_results={"mesh": True, "pack": True})
            self.assertTrue(ok_res["ok"])

            # Rebuilding and re-stamping upstream design.out WITHOUT re-stamping release.out must still block release (DesignGate.tla)
            (root / "design.out").write_text("d2\n", encoding="utf-8")
            stamps.write_stamp(root, "design.out", ["a.txt"])
            rebuilt_res = gate.evaluate_dag(root, stages, check_results={"mesh": True, "pack": True})
            self.assertFalse(rebuilt_res["ok"])
            self.assertIn("design.out", rebuilt_res["stages"]["release"]["stale"])

            # Mutate upstream input only — release must be blocked transitively
            (root / "a.txt").write_text("v2\n", encoding="utf-8")
            stale_res = gate.evaluate_dag(root, stages, check_results={"mesh": True, "pack": True})
            self.assertFalse(stale_res["ok"])
            self.assertFalse(stale_res["stages"]["release"]["ok"])
            self.assertEqual(stale_res["stages"]["release"]["blocked_by"], ["design"])

            # Targetless check-only stage depending on a target-producing stage passes, and downstream
            # target-bearing stage still collects upstream targets transitively through targetless stages
            chain = [
                {"id": "design", "target": "design.out", "inputs": ["a.txt"], "depends": [], "checks": ["mesh"]},
                {"id": "verify", "depends": ["design"], "checks": ["mesh"]},
                {"id": "release", "target": "release.out", "inputs": ["b.txt"], "depends": ["verify"], "checks": ["pack"]},
            ]
            (root / "a.txt").write_text("v1\n", encoding="utf-8")
            (root / "design.out").write_text("d3\n", encoding="utf-8")
            stamps.write_stamp(root, "design.out", ["a.txt"])
            stamps.write_stamp(root, "release.out", ["b.txt", "design.out"])
            chain_ok = gate.evaluate_dag(root, chain, check_results={"mesh": True, "pack": True})
            self.assertTrue(chain_ok["ok"], chain_ok)
            self.assertTrue(chain_ok["stages"]["verify"]["ok"])
            (root / "design.out").write_text("d4\n", encoding="utf-8")
            stamps.write_stamp(root, "design.out", ["a.txt"])
            chain_stale = gate.evaluate_dag(root, chain, check_results={"mesh": True, "pack": True})
            self.assertFalse(chain_stale["ok"])
            self.assertIn("design.out", chain_stale["stages"]["release"]["stale"])

            # Empty stages list fails closed
            self.assertFalse(gate.evaluate_dag(root, [], check_results={})["ok"])

            # Duplicate stage IDs fail loudly
            with self.assertRaises(ValueError):
                gate.evaluate_dag(root, [stages[0], stages[0]], check_results={"mesh": True})

            # Static check_results in gate.json must NOT override real commands (High #2)
            cfg_path = root / "gate.json"
            cfg_path.write_text(
                json.dumps({
                    "stages": [{"id": "design", "target": "design.out", "inputs": ["a.txt"], "depends": [], "checks": ["mesh"]}],
                    "commands": {"mesh": [sys.executable, "-c", "raise SystemExit(1)"]},
                    "check_results": {"mesh": True},
                }),
                encoding="utf-8",
            )
            (root / "a.txt").write_text("v1\n", encoding="utf-8")
            stamps.write_stamp(root, "design.out", ["a.txt"])
            proc = subprocess.run(
                [sys.executable, str(KIT_DIR / "gate.py"), "--root", str(root), "--file", str(cfg_path), "--json"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertIn("cannot override command", proc.stderr)

            # Waiver rationale enforcement
            self.assertTrue(gate.validate_waivers([{"id": "W1", "rule": "wall", "items": ["x"], "reason": "too short"}]))
            self.assertEqual(
                gate.validate_waivers(
                    [{"id": "W1", "rule": "wall", "items": ["x"], "reason": "Verified experimentally with 0.3mm printed coupon"}]
                ),
                [],
            )

            # Negative-case proof meta-check
            meta_ok, meta_probs = gate.verify_proofs_meta(["mesh"], {"mesh": lambda: True})
            self.assertTrue(meta_ok)
            self.assertEqual(meta_probs, [])
            meta_bad, meta_bad_probs = gate.verify_proofs_meta(["mesh", "fit"], {"mesh": lambda: False})
            self.assertFalse(meta_bad)
            self.assertEqual(len(meta_bad_probs), 2)

    def test_statemap_caps_claimed_state_and_verifies_digest(self) -> None:
        sm = _load("statemap")
        deliverables = [
            {"id": "plate", "phase": 1, "claimed": "verified", "depends": [], "checks": ["meshcheck"]},
            {"id": "bundle", "phase": 2, "claimed": "released", "depends": ["plate"], "checks": ["pack"]},
        ]
        res = sm.compute_effective_states(deliverables, {"meshcheck": False, "pack": True})
        self.assertEqual(res["plate"]["effective"], "drafted")
        self.assertEqual(res["bundle"]["effective"], "drafted")
        md = sm.render_state_md("Bracket", deliverables, res)
        self.assertIn("bundle <- plate", md)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "STATE.md"
            p.write_text(md, encoding="utf-8")
            self.assertEqual(sm.verify_state_md(p, md), [])
            p.write_text(md + "\nhand edit\n", encoding="utf-8")
            self.assertTrue(sm.verify_state_md(p, md))

        # Cycle in dependencies must not hit RecursionError during blocker rendering
        cyc = [
            {"id": "a", "phase": 1, "claimed": "verified", "depends": ["b"], "checks": []},
            {"id": "b", "phase": 1, "claimed": "verified", "depends": ["a"], "checks": []},
        ]
        cyc_res = sm.compute_effective_states(cyc, {})
        cyc_md = sm.render_state_md("Cycle", cyc, cyc_res)
        self.assertIn("Blocking chains", cyc_md)

    def test_fitcheck_pass_and_collision_negative_case(self) -> None:
        fc = _load("fitcheck")
        enclosure = {
            "inner_cavity": {"min": [0.0, 0.0, 0.0], "max": [60.0, 40.0, 20.0]},
            "inner_corner_radius": 2.0,
            "min_wall_clearance": 0.5,
            "standoff_top_z": 4.0,
            "standoffs": [
                {"x": 6.0, "y": 6.0, "outer_radius": 2.5, "screw_head_radius": 2.2},
                {"x": 54.0, "y": 34.0, "outer_radius": 2.5, "screw_head_radius": 2.2},
            ],
            "ports": [{"name": "usb", "x": 30.0, "y": 3.0}],
        }
        good_board = {
            "outline_bbox": [2.0, 2.0, 58.0, 38.0],
            "corner_radius": 2.0,
            "thickness": 1.6,
            "mounting_holes": [{"x": 6.0, "y": 6.0}, {"x": 54.0, "y": 34.0}],
            "components": [
                {"ref": "J1", "bbox": [26.0, 1.0, 34.0, 5.0], "height": 4.0, "side": "top", "port": "usb"},
                {"ref": "U1", "bbox": [20.0, 15.0, 30.0, 25.0], "height": 3.0, "side": "top"},
            ],
        }
        rep = fc.check_fit(good_board, enclosure)
        self.assertTrue(rep["ok"], rep)

        # Negative case: component overlaps screw head + exceeds lid Z height
        bad_board = {
            **good_board,
            "components": [
                {"ref": "J1", "bbox": [26.0, 1.0, 34.0, 5.0], "height": 4.0, "side": "top", "port": "usb"},
                {"ref": "C1", "bbox": [5.0, 5.0, 8.0, 8.0], "height": 18.0, "side": "top"},
            ],
        }
        bad_rep = fc.check_fit(bad_board, enclosure)
        self.assertFalse(bad_rep["ok"])
        failed = {c["name"] for c in bad_rep["checks"] if not c["ok"]}
        self.assertIn("standoff_and_screw_keepout", failed)
        self.assertIn("z_lid_clearance", failed)

        # Bottom-side component exceeding under-board clearance fails z_floor_clearance; NaN fails loudly
        bottom_bad = {
            **good_board,
            "components": [*good_board["components"], {"ref": "B1", "bbox": [20.0, 15.0, 24.0, 19.0], "height": 5.5, "side": "bottom"}],
        }
        bot_rep = fc.check_fit(bottom_bad, enclosure)
        self.assertFalse(bot_rep["ok"])
        self.assertIn("z_floor_clearance", {c["name"] for c in bot_rep["checks"] if not c["ok"]})
        with self.assertRaises(ValueError):
            fc.check_fit({**good_board, "thickness": float("nan")}, enclosure)

        # Corner fillet geometry: sharp board with 3.5 mm gap inside R10 cavity has +0.8076 mm radial clearance
        r10_enclosure = {
            "inner_cavity": {"min": [0.0, 0.0, 0.0], "max": [107.0, 107.0, 20.0]},
            "inner_corner_radius": 10.0,
            "min_wall_clearance": 0.5,
            "standoffs": [],
        }
        sharp_ok = fc.check_fit(
            {"outline_bbox": [3.5, 3.5, 103.5, 103.5], "corner_radius": 0.0, "mounting_holes": [], "components": []},
            r10_enclosure,
        )
        corner_ok = next(c for c in sharp_ok["checks"] if c["name"] == "corner_fillet_clearance")
        self.assertTrue(corner_ok["ok"], corner_ok)
        self.assertAlmostEqual(corner_ok["margin_mm"], 0.8076, places=3)

        # Sharp board with 2.0 mm gap inside R10 cavity interferes (-1.3137 mm)
        sharp_bad = fc.check_fit(
            {"outline_bbox": [2.0, 2.0, 105.0, 105.0], "corner_radius": 0.0, "mounting_holes": [], "components": []},
            r10_enclosure,
        )
        corner_bad = next(c for c in sharp_bad["checks"] if c["name"] == "corner_fillet_clearance")
        self.assertFalse(corner_bad["ok"], corner_bad)
        self.assertAlmostEqual(corner_bad["margin_mm"], -1.3137, places=3)


if __name__ == "__main__":
    unittest.main()
