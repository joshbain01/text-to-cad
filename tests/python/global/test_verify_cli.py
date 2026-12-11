"""Contract tests for scripts/verify/cad_verify.py and .claude/skills/verify/ Feature Map.

Standard library alone.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import unittest
import uuid

from tests.python.support.paths import REPO_ROOT

CLI = REPO_ROOT / "scripts/verify/cad_verify.py"
EVIDENCE_ROOT = REPO_ROOT / "tmp/verify/evidence"
SCRATCH_ROOT = REPO_ROOT / "tmp/verify/scratch"


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


class VerifyCliTest(unittest.TestCase):
    def test_help_and_doctor_json(self) -> None:
        h = _run("--help")
        self.assertEqual(h.returncode, 0, h.stderr)
        self.assertIn("doctor", h.stdout)
        self.assertIn("drive", h.stdout)
        self.assertIn("feature-map", h.stdout)
        self.assertIn("cleanup", h.stdout)

        doc = _run("doctor", "--json")
        self.assertEqual(doc.returncode, 0, doc.stderr)
        data = json.loads(doc.stdout)
        self.assertTrue(data["ok"])
        names = {c["name"] for c in data["checks"]}
        self.assertIn("import_cad_server", names)
        self.assertIn("formal_checker", names)

    def test_feature_map_check_passes(self) -> None:
        res = _run("feature-map", "--check", "--json")
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        data = json.loads(res.stdout)
        self.assertTrue(data["ok"])
        self.assertGreaterEqual(len(data["features"]), 4)

    def test_drive_dry_run_creates_no_files(self) -> None:
        run_id = f"dry-{uuid.uuid4().hex[:8]}"
        res = _run("drive", "--dry-run", "--run-id", run_id, "--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertTrue(data["ok"])
        self.assertTrue(data["dry_run"])
        self.assertFalse((SCRATCH_ROOT / f"run-{run_id}").exists())
        self.assertFalse((EVIDENCE_ROOT / run_id).exists())

    def test_rejects_traversal_run_id(self) -> None:
        for bad in ("../outside", ".", "..", "-leading"):
            res = _run("cleanup", f"--run-id={bad}")
            self.assertEqual(res.returncode, 1, f"expected rejection for {bad!r}")
            self.assertIn("invalid --run-id", res.stderr)

    def test_drive_and_cleanup_preserve_evidence(self) -> None:
        run_id = f"test-{uuid.uuid4().hex[:8]}"
        evidence_dir = EVIDENCE_ROOT / run_id
        scratch_dir = SCRATCH_ROOT / f"run-{run_id}"
        try:
            drv = _run("drive", "--keep-running", "--run-id", run_id, "--json")
            self.assertEqual(drv.returncode, 0, drv.stderr + drv.stdout)
            drv_data = json.loads(drv.stdout)
            self.assertTrue(drv_data["ok"])
            self.assertTrue(scratch_dir.is_dir(), "expected scratch dir to remain under --keep-running")
            self.assertTrue((evidence_dir / "evidence.json").is_file())
            self.assertTrue((evidence_dir / "transcript.log").is_file())

            cln = _run("cleanup", "--run-id", run_id, "--json")
            self.assertEqual(cln.returncode, 0, cln.stderr)
            cln_data = json.loads(cln.stdout)
            self.assertTrue(cln_data["ok"])
            self.assertFalse(scratch_dir.exists(), "cleanup did not remove scratch dir")
            self.assertTrue((evidence_dir / "evidence.json").is_file(), "cleanup deleted proof evidence.json")
            self.assertTrue((evidence_dir / "transcript.log").is_file(), "cleanup deleted proof transcript.log")
        finally:
            _run("cleanup", "--run-id", run_id)
            if evidence_dir.exists():
                shutil.rmtree(evidence_dir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
