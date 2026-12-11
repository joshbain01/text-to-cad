"""Prose audit and structural enforcement of AGENTS.md tree/test rules (/no-prose).

Mechanically enforces rules previously carried only as prose in AGENTS.md:
- AGENTS.md stays an index within its byte budget.
- No tracked symlinks (mode 120000), no tracked blobs over 5 MiB, no Git LFS pointers.
- No unexcused fixed time.sleep(>= 1s) calls in policy tests.

Standard library alone.
"""

from __future__ import annotations

import importlib.util
import unittest

from tests.python.support.paths import REPO_ROOT

_SPEC = importlib.util.spec_from_file_location("audit_prose", REPO_ROOT / "scripts/test/audit_prose.py")
assert _SPEC is not None and _SPEC.loader is not None
audit_prose = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(audit_prose)


class ProseAndTreeRulesTest(unittest.TestCase):
    def test_repository_passes_prose_and_tree_checks(self) -> None:
        report = audit_prose.run_all_checks(REPO_ROOT)
        self.assertEqual(report["violations"], [], "\n".join(report["violations"]))

    def test_agents_budget_rejects_bloated_index(self) -> None:
        issues = audit_prose.check_agents_budget(audit_prose.MAX_AGENTS_MD_BYTES + 1)
        self.assertEqual(len(issues), 1)
        self.assertIn("over the", issues[0])
        self.assertEqual(audit_prose.check_agents_budget(audit_prose.MAX_AGENTS_MD_BYTES), [])

    def test_git_tree_check_rejects_symlinks_and_oversized_blobs(self) -> None:
        issues = audit_prose.check_git_tree_entries(
            [
                ("100644", 1024, "ok.py"),
                ("120000", 12, "bad_link"),
                ("100644", audit_prose.MAX_TRACKED_FILE_BYTES + 1, "huge.bin"),
            ]
        )
        self.assertEqual(len(issues), 2)
        self.assertIn("bad_link: tracked symlink", issues[0])
        self.assertIn("huge.bin:", issues[1])

    def test_lfs_pointer_check_rejects_lfs_files(self) -> None:
        issues = audit_prose.check_no_lfs_pointers(
            {
                "plain.txt": b"hello world\n",
                "asset.bin": b"version https://git-lfs.github.com/spec/v1\noid sha256:abc\n",
            }
        )
        self.assertEqual(len(issues), 1)
        self.assertIn("asset.bin: Git LFS pointer", issues[0])

    def test_policy_sleep_check_rejects_fixed_sleeps_and_allows_annotated_timer(self) -> None:
        issues = audit_prose.check_policy_test_sleeps(
            {
                "tests/python/global/test_fake.py": "\n".join(
                    [
                        "import time",
                        "time.sleep(0.05)",
                        "time.sleep(2.5)",
                        "time.sleep(1.5)  # allow-sleep: exercises daemon idle timer",
                    ]
                )
            }
        )
        self.assertEqual(len(issues), 1)
        self.assertIn("test_fake.py:3: fixed time.sleep(2.5)", issues[0])


if __name__ == "__main__":
    unittest.main()
