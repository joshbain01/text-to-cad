#!/usr/bin/env python3
"""Content-hash staleness stamps (<root>/.stamps/content.json).

Replaces mtime staleness checks, which break on git checkout/copy/revert.
Matches the content-hash freshness rule verified in formal/DesignGate.tla.
Standard library alone.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import tempfile
from pathlib import Path


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _db_path(root: str | Path) -> Path:
    return Path(root) / ".stamps" / "content.json"


def _load_db(root: str | Path) -> tuple[Path, dict[str, dict[str, object]]]:
    p = _db_path(root)
    try:
        return p, json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return p, {}


def write_stamp(root: str | Path, target: str, inputs: list[str]) -> dict[str, object]:
    """Record target's SHA-256 and each input file's SHA-256 atomically."""
    root_p = Path(root)
    db_p, db = _load_db(root_p)
    db_p.parent.mkdir(parents=True, exist_ok=True)
    input_hashes: dict[str, str] = {}
    for inp in inputs:
        inp_p = root_p / inp
        if not inp_p.is_file():
            raise FileNotFoundError(f"stamp input is missing or not a file: {inp}")
        input_hashes[inp] = sha256_file(inp_p)
    entry = {
        "self": sha256_file(root_p / target),
        "inputs": input_hashes,
    }
    db[target] = entry
    fd, tmp_name = tempfile.mkstemp(prefix=".content.", suffix=".tmp", dir=str(db_p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(db, indent=2, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, db_p)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return entry


def stale_inputs(root: str | Path, target: str, inputs: list[str]) -> list[str]:
    """Return inputs whose content changed since target was stamped ([] = fresh)."""
    root_p = Path(root)
    target_p = root_p / target
    if not target_p.is_file():
        return ["<target missing>"]
    _, db = _load_db(root_p)
    stamp = db.get(target)
    if stamp and stamp.get("self") == sha256_file(target_p):
        recorded = stamp.get("inputs", {})
        if not isinstance(recorded, dict):
            return ["<corrupt stamp>"]
        all_inputs = sorted(set(inputs) | set(recorded.keys()))
        return [
            inp
            for inp in all_inputs
            if not (root_p / inp).is_file() or recorded.get(inp) != sha256_file(root_p / inp)
        ]
    return ["<unstamped or target modified>"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Content-hash staleness stamp ledger.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_w = sub.add_parser("write", help="Record content stamp for target from inputs.")
    p_w.add_argument("--root", default=".")
    p_w.add_argument("--target", required=True)
    p_w.add_argument("--inputs", nargs="+", required=True)
    p_c = sub.add_parser("check", help="Check whether target is fresh against inputs.")
    p_c.add_argument("--root", default=".")
    p_c.add_argument("--target", required=True)
    p_c.add_argument("--inputs", nargs="+", required=True)
    p_c.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.cmd == "write":
        entry = write_stamp(args.root, args.target, args.inputs)
        print(json.dumps({"ok": True, "target": args.target, "stamp": entry}, indent=2))
        return 0
    stale = stale_inputs(args.root, args.target, args.inputs)
    ok = not stale
    if args.json:
        print(json.dumps({"ok": ok, "target": args.target, "stale": stale}, indent=2))
    else:
        print(f"FRESH: {args.target}" if ok else f"STALE {args.target}: {', '.join(stale)}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
