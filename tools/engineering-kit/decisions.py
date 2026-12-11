#!/usr/bin/env python3
"""Evidence-enforced design decision ledger (stdlib JSON, zero third-party deps).

Every change to a tracked design source (JSON list of items keyed by id_key) since its
baseline snapshot or git commit must be covered by a decision entry carrying non-empty
evidence. Exits 1 when any changed item/field lacks an evidenced decision.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path


def _load_items(text: str, list_key: str, id_key: str) -> dict[str, dict[str, object]]:
    data = json.loads(text)
    items = data.get(list_key, []) if isinstance(data, dict) else []
    return {str(item[id_key]): item for item in items}


def _baseline_items(root: Path, cfg: dict[str, object]) -> dict[str, dict[str, object]]:
    list_key = str(cfg.get("list_key", "parts"))
    id_key = str(cfg.get("id_key", "ref"))
    source = str(cfg["source"])
    snap_rel = cfg.get("baseline_file")
    git_items: dict[str, dict[str, object]] | None = None
    if cfg.get("baseline"):
        proc = subprocess.run(
            ["git", "show", f"{cfg['baseline']}:{source}"],
            cwd=str(root),
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            git_items = _load_items(proc.stdout, list_key, id_key)
    if isinstance(snap_rel, str) and (root / snap_rel).is_file():
        snap_items = _load_items((root / snap_rel).read_text(encoding="utf-8"), list_key, id_key)
        if git_items is not None and git_items != snap_items:
            raise ValueError(f"baseline_file {snap_rel} differs from git {cfg['baseline']}:{source}")
        return snap_items
    if git_items is not None:
        return git_items
    raise ValueError("baseline commit not in git history and no baseline_file snapshot found")


def diff_changes(root: Path, cfg: dict[str, object]) -> list[tuple[str, str, object, object]]:
    base = _baseline_items(root, cfg)
    list_key = str(cfg.get("list_key", "parts"))
    id_key = str(cfg.get("id_key", "ref"))
    cur = _load_items((root / str(cfg["source"])).read_text(encoding="utf-8"), list_key, id_key)
    ignored = set(cfg.get("ignore_fields", []))
    out: list[tuple[str, str, object, object]] = []
    for ref in sorted(set(base) | set(cur)):
        if ref not in base:
            out.append((ref, "*", None, "added"))
            continue
        if ref not in cur:
            out.append((ref, "*", "removed", None))
            continue
        for key in sorted(set(base[ref]) | set(cur[ref])):
            if key not in ignored and base[ref].get(key) != cur[ref].get(key):
                out.append((ref, key, base[ref].get(key), cur[ref].get(key)))
    return out


def check_decisions(root: str | Path, cfg: dict[str, object]) -> tuple[list[str], list[dict[str, object]]]:
    root_p = Path(root)
    decisions = list(cfg.get("decisions", []))
    problems: list[str] = []
    rows: list[dict[str, object]] = []
    valid_decisions: list[dict[str, object]] = []
    for dec in decisions:
        did = str(dec.get("id", "<unnamed>"))
        if not dec.get("evidence"):
            problems.append(f"{did}: missing evidence")
        refs = dec.get("refs")
        fields = dec.get("fields")
        if not isinstance(refs, list) or not isinstance(fields, list):
            problems.append(f"{did}: 'refs' and 'fields' must be lists")
            continue
        status = dec.get("status")
        if dec.get("kind") == "design_change" and status not in ("proposed", "approved", "rejected"):
            problems.append(f"{did}: design_change requires status in proposed|approved|rejected")
        if status is not None and status != "approved":
            continue
        if dec.get("kind") == "design_change" and status != "approved":
            continue
        valid_decisions.append(dec)
    for ref, field, old, new in diff_changes(root_p, cfg):
        matched = [
            str(d.get("id", "<unnamed>"))
            for d in valid_decisions
            if ref in d["refs"] and (field in d["fields"] or "*" in d["fields"])
        ]
        rows.append({"ref": ref, "field": field, "old": old, "new": new, "decisions": matched})
        if not matched:
            problems.append(f"{cfg['source']} {ref}.{field}: {old!r} -> {new!r} has no approved decision entry")
    return problems, rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify every design change since baseline has an evidenced decision.")
    parser.add_argument("--root", default=".")
    parser.add_argument("--file", default="decisions.json")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    cfg = json.loads((root / args.file).read_text(encoding="utf-8"))
    problems, rows = check_decisions(root, cfg)
    ok = not problems
    if args.json:
        print(json.dumps({"ok": ok, "problems": problems, "changes": rows}, indent=2, sort_keys=True))
    else:
        print("\n".join(problems) if problems else f"OK: {len(rows)} change(s) covered by evidenced decisions")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
