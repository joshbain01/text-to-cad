"""Structural comment and suppression hygiene checks (/no-comments).

Prevents recurring comment decay and workaround leaks:
- No workaround markers (HACK, XXX, WORKAROUND) in Python source under packages/cad/src, scripts, tools, formal.
- No bare unscoped `# noqa` or `# type: ignore` without rule/error codes.
- No `# noqa: E731` assigned-lambda suppressions (use `def`).
- No bare `# noqa: BLE001` without an inline `- <reason>` justification in hardened core modules and new tooling.

Standard library alone.
"""

from __future__ import annotations

import re
import unittest
from collections.abc import Mapping
from pathlib import Path

from tests.python.support.paths import REPO_ROOT

WORKAROUND_RE = re.compile(r"#.*\b(HACK|XXX|WORKAROUND)\b")
BARE_NOQA_RE = re.compile(r"#\s*noqa\s*$")
BARE_TYPE_IGNORE_RE = re.compile(r"#\s*type:\s*ignore\s*$")
E731_RE = re.compile(r"#\s*noqa:\s*E731\b")
BARE_BLE001_RE = re.compile(r"#\s*noqa:\s*BLE001\s*$")

STRICT_SUPPRESSION_PREFIXES = (
    "packages/cad/src/cad_server/engine/supervisor.py",
    "packages/cad/src/cad_server/engine/daemon.py",
    "packages/cad/src/cad_server/mcp/http.py",
    "packages/cad/src/cad_mcp/shim.py",
    "scripts/test/audit_prose.py",
    "scripts/verify/",
    "tools/",
    "formal/",
)

SCAN_ROOTS = ("packages/cad/src", "scripts", "tools", "formal")


def check_comment_hygiene(sources: Mapping[str, str]) -> list[str]:
    violations: list[str] = []
    for rel, text in sorted(sources.items()):
        strict = rel.startswith(STRICT_SUPPRESSION_PREFIXES)
        for lineno, line in enumerate(text.splitlines(), 1):
            if WORKAROUND_RE.search(line):
                violations.append(
                    f"{rel}:{lineno}: workaround marker in comment; fix the root cause instead of annotating a hack"
                )
            if BARE_NOQA_RE.search(line):
                violations.append(f"{rel}:{lineno}: bare `# noqa`; name the exact lint code and reason")
            if BARE_TYPE_IGNORE_RE.search(line):
                violations.append(f"{rel}:{lineno}: bare `# type: ignore`; specify the error code")
            if strict and E731_RE.search(line):
                violations.append(f"{rel}:{lineno}: `# noqa: E731` assigned lambda; replace with a local `def`")
            if strict and BARE_BLE001_RE.search(line):
                violations.append(
                    f"{rel}:{lineno}: bare `# noqa: BLE001`; narrow the exception or state `- <why>`"
                )
    return violations


def _repo_python_sources(repo: Path) -> dict[str, str]:
    sources: dict[str, str] = {}
    for root_name in SCAN_ROOTS:
        root = repo / root_name
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            sources[path.relative_to(repo).as_posix()] = path.read_text(encoding="utf-8", errors="replace")
    return sources


class CommentHygieneTest(unittest.TestCase):
    def test_repository_comment_hygiene(self) -> None:
        violations = check_comment_hygiene(_repo_python_sources(REPO_ROOT))
        self.assertEqual(violations, [], "\n".join(violations))

    def test_rejects_workaround_markers_and_bad_suppressions(self) -> None:
        sample = {
            "packages/cad/src/cad_mcp/shim.py": "\n".join(
                [
                    "x = 1  # HACK: patch around broken state",
                    "y = 2  # noqa",
                    "z = 3  # type: ignore",
                    "fn = lambda a: a  # noqa: E731",
                    "except Exception:  # noqa: BLE001",
                    "except Exception:  # noqa: BLE001 - intentional fault boundary",
                ]
            )
        }
        violations = check_comment_hygiene(sample)
        self.assertEqual(len(violations), 5, "\n".join(violations))
        self.assertIn("workaround marker", violations[0])
        self.assertIn("bare `# noqa`", violations[1])
        self.assertIn("bare `# type: ignore`", violations[2])
        self.assertIn("E731", violations[3])
        self.assertIn("bare `# noqa: BLE001`", violations[4])


if __name__ == "__main__":
    unittest.main()
