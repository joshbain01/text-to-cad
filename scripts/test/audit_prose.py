#!/usr/bin/env python3
"""Audit unstructured prose (Markdown) and enforce repository-wide claims from AGENTS.md.

Implements the /no-prose discipline:
- Inventories every tracked Markdown file by subsystem and byte size.
- Caps root AGENTS.md so the index stays short instead of growing into an unverified manual.
- Mechanically enforces repository rules previously stated only in prose (no tracked symlinks,
  no tracked blobs over 5 MiB, no Git LFS pointers, no fixed time.sleep >= 1s in policy tests).

Standard library alone.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MAX_AGENTS_MD_BYTES = 9200
MAX_TRACKED_FILE_BYTES = 5 * 1024 * 1024
SLEEP_RE = re.compile(r"\btime\.sleep\(\s*([0-9]+(?:\.[0-9]+)?)\s*\)")
LFS_POINTER_HEADER = b"version https://git-lfs.github.com/spec/v1"


def _git(repo: Path, *args: str, stdin: str | None = None) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        input=stdin,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def subsystem_of(relpath: str) -> str:
    parts = relpath.split("/")
    if len(parts) == 1:
        return "root"
    if parts[0] == "skills" and len(parts) >= 2:
        return f"skills/{parts[1]}"
    if parts[0] in ("packages", "apps", "docs", "models", "tools", "formal"):
        return "/".join(parts[:2]) if len(parts) >= 2 else parts[0]
    return parts[0]


def inventory_markdown(repo: Path = REPO_ROOT) -> dict[str, object]:
    tracked = _git(repo, "ls-files", "-z", "*.md").split("\0")
    files = [path for path in tracked if path and (repo / path).is_file()]
    groups: dict[str, dict[str, int]] = {}
    largest: list[dict[str, object]] = []
    total_bytes = 0
    for rel in sorted(files):
        size = (repo / rel).stat().st_size
        total_bytes += size
        key = subsystem_of(rel)
        entry = groups.setdefault(key, {"files": 0, "bytes": 0})
        entry["files"] += 1
        entry["bytes"] += size
        largest.append({"path": rel, "bytes": size})
    largest.sort(key=lambda item: (-int(item["bytes"]), str(item["path"])))
    agents_bytes = (repo / "AGENTS.md").stat().st_size if (repo / "AGENTS.md").is_file() else 0
    return {
        "total_files": len(files),
        "total_bytes": total_bytes,
        "agents_md_bytes": agents_bytes,
        "agents_md_budget": MAX_AGENTS_MD_BYTES,
        "subsystems": dict(sorted(groups.items(), key=lambda kv: -kv[1]["bytes"])),
        "largest": largest[:15],
    }


def check_agents_budget(agents_bytes: int, budget: int = MAX_AGENTS_MD_BYTES) -> list[str]:
    if agents_bytes > budget:
        return [
            f"AGENTS.md is {agents_bytes} bytes, over the {budget}-byte index budget; "
            "move mechanically enforceable rules into tests/python/global/ and keep AGENTS.md an index"
        ]
    return []


def check_git_tree_entries(
    entries: Iterable[tuple[str, int, str]],
    max_bytes: int = MAX_TRACKED_FILE_BYTES,
) -> list[str]:
    """Check (git_mode, blob_size, path) tuples for symlinks and oversized blobs."""
    violations: list[str] = []
    for mode, size, path in entries:
        if mode == "120000":
            violations.append(
                f"{path}: tracked symlink (mode 120000); commit plain files or generate links at runtime"
            )
        if size > max_bytes:
            violations.append(
                f"{path}: {size} bytes exceeds the {max_bytes}-byte limit; keep heavy artifacts out of git"
            )
    return violations


def tracked_tree_entries(repo: Path = REPO_ROOT) -> list[tuple[str, int, str]]:
    rows = [row.split(None, 3) for row in _git(repo, "ls-files", "-s", "-z").split("\0") if row]
    shas = "".join(f"{sha}\n" for _mode, sha, _stage, _path in rows)
    sizes = _git(repo, "cat-file", "--batch-check=%(objectsize)", stdin=shas).split() if rows else []
    return [(mode, int(size), path) for (mode, _sha, _stage, path), size in zip(rows, sizes)]


def check_no_lfs_pointers(files: Mapping[str, bytes]) -> list[str]:
    violations: list[str] = []
    for path, head in sorted(files.items()):
        if head.startswith(LFS_POINTER_HEADER):
            violations.append(f"{path}: Git LFS pointer is tracked; commit source directly, not LFS pointers")
    return violations


def check_policy_test_sleeps(sources: Mapping[str, str], max_sleep_seconds: float = 1.0) -> list[str]:
    """Flag unexcused fixed time.sleep(>= 1s) calls in policy tests."""
    violations: list[str] = []
    for path, text in sorted(sources.items()):
        for lineno, line in enumerate(text.splitlines(), 1):
            if "allow-sleep:" in line or line.lstrip().startswith("#"):
                continue
            for match in SLEEP_RE.finditer(line):
                seconds = float(match.group(1))
                if seconds >= max_sleep_seconds:
                    violations.append(
                        f"{path}:{lineno}: fixed time.sleep({match.group(1)}) in policy test; "
                        "await the condition instead (or annotate `# allow-sleep: <reason>` if testing a timer)"
                    )
    return violations


def run_all_checks(repo: Path = REPO_ROOT) -> dict[str, object]:
    inv = inventory_markdown(repo)
    violations: list[str] = []
    violations.extend(check_agents_budget(int(inv["agents_md_bytes"])))
    entries = tracked_tree_entries(repo)
    violations.extend(check_git_tree_entries(entries))

    lfs_heads: dict[str, bytes] = {}
    for _mode, size, rel in entries:
        if 0 < size <= 512:
            full = repo / rel
            if full.is_file() and not full.is_symlink():
                try:
                    lfs_heads[rel] = full.read_bytes()[:64]
                except OSError:
                    pass
    violations.extend(check_no_lfs_pointers(lfs_heads))

    policy_sources = {
        p.relative_to(repo).as_posix(): p.read_text(encoding="utf-8", errors="replace")
        for p in sorted((repo / "tests/python/global").glob("test_*.py"))
        if p.name != "test_prose_audit.py"
    }
    violations.extend(check_policy_test_sleeps(policy_sources))
    return {"inventory": inv, "violations": violations, "ok": not violations}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit Markdown prose footprint and enforce AGENTS.md tree rules.")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    parser.add_argument("--check", action="store_true", help="Exit 1 when any prose/tree rule is violated.")
    args = parser.parse_args(argv)
    report = run_all_checks(REPO_ROOT)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        inv = report["inventory"]
        print(
            f"Markdown inventory: {inv['total_files']} tracked files, "
            f"{inv['total_bytes']:,} bytes (AGENTS.md: {inv['agents_md_bytes']:,} / {inv['agents_md_budget']:,} B)"
        )
        for name, stats in list(inv["subsystems"].items())[:10]:
            print(f"  {name:28s} {stats['files']:3d} files  {stats['bytes']:9,d} B")
        if report["violations"]:
            print("\nViolations:")
            for item in report["violations"]:
                print(f"  - {item}")
        else:
            print("\nChecks: OK (0 violations)")
    return 1 if (args.check and not report["ok"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
