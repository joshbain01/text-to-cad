#!/usr/bin/env python3
"""Composable verification CLI for text-to-cad.

Subcommands:
  doctor       Read-only environment, import, and leftover-instance health check.
  drive        Launch an isolated real cad_server engine, drive Streamable HTTP MCP
               + session lifecycle + formal checks, and save proof artifacts under
               tmp/verify/evidence/<run-id>/.
  feature-map  Check that .claude/skills/verify/features/ matches its index and template.
  cleanup      Stop/kill only PIDs started by this CLI and delete scratch state,
               leaving tmp/verify/evidence/ intact.

Standard library alone.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CAD_SRC = REPO_ROOT / "packages/cad/src"
VERIFY_ROOT = REPO_ROOT / "tmp/verify"
SCRATCH_ROOT = VERIFY_ROOT / "scratch"
EVIDENCE_ROOT = VERIFY_ROOT / "evidence"
FEATURES_DIR = REPO_ROOT / ".claude/skills/verify/features"

REQUIRED_FEATURE_H2 = (
    "Sub-features",
    "How to get to it (user POV)",
    "Gotchas",
)


def _ensure_cad_path() -> None:
    if str(CAD_SRC) not in sys.path:
        sys.path.insert(0, str(CAD_SRC))


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _iter_run_manifests() -> list[Path]:
    if not SCRATCH_ROOT.is_dir():
        return []
    return sorted(SCRATCH_ROOT.glob("run-*/manifest.json"))


def _http_mcp(
    url: str,
    *,
    method: str = "POST",
    body: dict | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    hdrs = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    if headers:
        hdrs.update(headers)
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, {k.lower(): v for k, v in err.headers.items()}, err.read()


def cmd_doctor(args: argparse.Namespace) -> int:
    _ensure_cad_path()
    checks: list[dict[str, object]] = []

    py_ok = sys.version_info >= (3, 11)
    checks.append(
        {
            "name": "python_version",
            "ok": py_ok,
            "detail": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        }
    )

    for mod in ("cad_server", "cad_mcp", "cad"):
        spec = importlib.util.find_spec(mod)
        checks.append({"name": f"import_{mod}", "ok": spec is not None, "detail": str(spec.origin) if spec else "missing"})

    kernel_spec = importlib.util.find_spec("build123d")
    checks.append(
        {
            "name": "optional_build123d",
            "ok": True,
            "available": kernel_spec is not None,
            "detail": "installed" if kernel_spec else "absent (stdlib MCP/HTTP/formal/policy checks available)",
        }
    )

    formal_ok = (REPO_ROOT / "formal/check.py").is_file()
    checks.append({"name": "formal_checker", "ok": formal_ok, "detail": "formal/check.py"})

    active_runs: list[dict[str, object]] = []
    for mf in _iter_run_manifests():
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        pid = int(data.get("pid") or 0)
        if _pid_alive(pid):
            active_runs.append({"run_id": data.get("run_id"), "pid": pid, "manifest": str(mf)})
    checks.append(
        {
            "name": "isolated_verify_instances",
            "ok": True,
            "active_count": len(active_runs),
            "active": active_runs,
        }
    )

    overall_ok = all(bool(c["ok"]) for c in checks)
    payload = {"ok": overall_ok, "repo_root": str(REPO_ROOT), "checks": checks}
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        for c in checks:
            tag = "OK" if c["ok"] else "FAIL"
            print(f"[{tag}] {c['name']}: {c.get('detail', c.get('active_count'))}")
    return 0 if overall_ok else 1


def cmd_feature_map(args: argparse.Namespace) -> int:
    errors: list[str] = []
    readme = FEATURES_DIR / "README.md"
    if not readme.is_file():
        errors.append(f"missing {readme.relative_to(REPO_ROOT)}")
        readme_text = ""
    else:
        readme_text = readme.read_text(encoding="utf-8")

    feature_files = sorted(p for p in FEATURES_DIR.glob("*.md") if p.name != "README.md")
    if not feature_files:
        errors.append("no feature files found under .claude/skills/verify/features/")

    checked: list[dict[str, object]] = []
    for path in feature_files:
        rel = str(path.relative_to(REPO_ROOT))
        text = path.read_text(encoding="utf-8")
        headings = re.findall(r"^##\s+(.+?)\s*$", text, flags=re.MULTILINE)
        missing = [h for h in REQUIRED_FEATURE_H2 if h not in headings]
        has_driving = any(h.startswith("Driving it with ") for h in headings)
        if not has_driving:
            missing.append("Driving it with <harness>")
        indexed = path.name in readme_text
        if not indexed:
            errors.append(f"{rel}: not linked in features/README.md")
        for m in missing:
            errors.append(f"{rel}: missing H2 section '{m}'")
        checked.append({"file": rel, "indexed": indexed, "headings": headings, "missing": missing})

    ok = not errors
    payload = {"ok": ok, "features": checked, "errors": errors}
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        for item in checked:
            status = "OK" if item["indexed"] and not item["missing"] else "FAIL"
            print(f"[{status}] {item['file']} ({len(item['headings'])} H2 sections)")
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
    return 0 if ok else 1


def _pid_looks_like_cad(pid: int) -> bool:
    proc_cmdline = Path(f"/proc/{pid}/cmdline")
    if not proc_cmdline.exists():
        return True
    try:
        raw = proc_cmdline.read_bytes().decode("utf-8", "replace").lower()
    except OSError:
        return True
    return "python" in raw or "cad" in raw


def _validate_run_id(run_id: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", run_id):
        raise SystemExit(f"invalid --run-id {run_id!r}: must match [A-Za-z0-9][A-Za-z0-9._-]{{0,63}}")
    return run_id


def _stop_manifest(manifest_path: Path) -> dict[str, object]:
    record: dict[str, object] = {"manifest": str(manifest_path), "stopped_pid": None, "removed_dir": False}
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}

    engine_dir = data.get("engine_dir")
    state_dir = data.get("state_dir")
    pid = int(data.get("pid") or 0)

    if engine_dir and _pid_alive(pid) and _pid_looks_like_cad(pid):
        env = {
            **os.environ,
            "PYTHONPATH": str(CAD_SRC),
            "CAD_ENGINE_DIR": str(engine_dir),
            "CAD_STATE_DIR": str(state_dir or engine_dir),
            "CAD_UPDATE_CHECK": "0",
        }
        subprocess.run(
            [sys.executable, "-c", "from cad.engine.api import stop; stop()"],
            env=env,
            cwd=str(REPO_ROOT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
        deadline = time.monotonic() + 3.0
        while _pid_alive(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        if _pid_alive(pid) and _pid_looks_like_cad(pid):
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            time.sleep(0.1)
        if _pid_alive(pid) and _pid_looks_like_cad(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        record["stopped_pid"] = pid

    run_dir = manifest_path.parent
    if run_dir.is_dir():
        shutil.rmtree(run_dir, ignore_errors=True)
        record["removed_dir"] = not run_dir.exists()
    return record


def cmd_cleanup(args: argparse.Namespace) -> int:
    manifests = _iter_run_manifests()
    if args.run_id:
        run_id = _validate_run_id(args.run_id)
        manifests = [m for m in manifests if m.parent.name == f"run-{run_id}"]

    if args.dry_run:
        payload = {
            "ok": True,
            "dry_run": True,
            "would_clean": [str(m.parent) for m in manifests],
            "preserved_evidence_dir": str(EVIDENCE_ROOT),
        }
        print(json.dumps(payload, indent=2) if args.json else f"[DRY-RUN] would clean {len(manifests)} scratch dir(s); evidence preserved at {EVIDENCE_ROOT}")
        return 0

    cleaned = [_stop_manifest(m) for m in manifests]
    payload = {
        "ok": True,
        "cleaned": cleaned,
        "preserved_evidence_dir": str(EVIDENCE_ROOT),
    }
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(f"Cleaned {len(cleaned)} scratch run(s). Evidence preserved under {EVIDENCE_ROOT}.")
    return 0


def cmd_drive(args: argparse.Namespace) -> int:
    run_id = _validate_run_id(args.run_id) if args.run_id else f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    scratch_dir = SCRATCH_ROOT / f"run-{run_id}"
    evidence_dir = EVIDENCE_ROOT / run_id
    if evidence_dir.resolve().parent != EVIDENCE_ROOT.resolve() or scratch_dir.resolve().parent != SCRATCH_ROOT.resolve():
        raise SystemExit(f"invalid --run-id {run_id!r}: resolved path escapes verify root")
    plan = {
        "run_id": run_id,
        "scratch_dir": str(scratch_dir),
        "evidence_dir": str(evidence_dir),
        "steps": [
            "launch isolated real cad_server engine (CAD_ENGINE_DIR/CAD_STATE_DIR/CAD_VIEWER_DIST)",
            "POST /mcp initialize + notifications/initialized + tools/list",
            "verify cross-origin Origin header rejected with 403",
            "DELETE /mcp session + verify stale session returns 404",
            "run formal/check.py --json exhaustive verifier",
            "write evidence.json and transcript.log to tmp/verify/evidence/<run-id>/",
        ],
    }
    if args.dry_run:
        payload = {"ok": True, "dry_run": True, "plan": plan}
        print(json.dumps(payload, indent=2) if args.json else json.dumps(plan, indent=2))
        return 0

    _ensure_cad_path()
    scratch_dir.mkdir(parents=True, exist_ok=True)
    evidence_dir.mkdir(parents=True, exist_ok=True)

    page_dir = scratch_dir / "page"
    page_dir.mkdir(exist_ok=True)
    for fname in ("index.html", "shell.html"):
        (page_dir / fname).write_text("<!doctype html><title>cad-verify scaffolding</title>", encoding="utf-8")

    engine_dir = scratch_dir / "engine"
    state_dir = scratch_dir / "state"
    manifest_path = scratch_dir / "manifest.json"
    transcript: list[str] = []
    results: list[dict[str, object]] = []

    env = {
        **os.environ,
        "PYTHONPATH": str(CAD_SRC),
        "CAD_ENGINE_DIR": str(engine_dir),
        "CAD_STATE_DIR": str(state_dir),
        "CAD_ENGINE_MESH": "inline",
        "CAD_VIEWER_DIST": str(page_dir),
        "CAD_UPDATE_CHECK": "0",
        "CI": "",
    }

    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json; from cad.engine.client import request, start; start(); "
            "print(json.dumps({'http': request({'op': 'http'}), 'status': request({'op': 'status'})}))",
        ],
        env=env,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.strip() or proc.stdout.strip()
        transcript.append(f"LAUNCH FAILED ({proc.returncode}): {err}")
        (evidence_dir / "transcript.log").write_text("\n".join(transcript) + "\n", encoding="utf-8")
        print(json.dumps({"ok": False, "error": err}) if args.json else f"FAIL launch: {err}", file=sys.stderr)
        return 1

    info = json.loads(proc.stdout.strip().splitlines()[-1])
    pid = int(info["status"]["pid"])
    url = str(info["http"]["url"]).rstrip("/") + "/mcp"
    token = str(info["http"].get("token") or "")
    manifest_path.write_text(
        json.dumps(
            {
                "run_id": run_id,
                "pid": pid,
                "url": url,
                "engine_dir": str(engine_dir),
                "state_dir": str(state_dir),
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    transcript.append(f"LAUNCH OK pid={pid} url={url}")

    auth_headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        st, hdrs, raw = _http_mcp(
            url,
            body={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-11-25",
                    "clientInfo": {"name": "codex-mcp-client"},
                    "capabilities": {},
                },
            },
            headers=auth_headers,
        )
        sid = hdrs.get("mcp-session-id", "")
        init_ok = st == 200 and bool(sid)
        results.append({"step": "mcp_initialize", "ok": init_ok, "status": st, "session_id_len": len(sid)})
        transcript.append(f"POST initialize -> {st} session_len={len(sid)}")

        sess_headers = {**auth_headers, "Mcp-Session-Id": sid, "Mcp-Protocol-Version": "2025-11-25"}
        st_n, _, _ = _http_mcp(
            url,
            body={"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            headers=sess_headers,
        )
        st_l, _, raw_l = _http_mcp(
            url,
            body={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            headers=sess_headers,
        )
        tools_payload = json.loads(raw_l.decode("utf-8")) if st_l == 200 else {}
        tool_names = [t.get("name") for t in tools_payload.get("result", {}).get("tools", [])]
        list_ok = st_n in (200, 202) and st_l == 200 and len(tool_names) >= 1
        results.append({"step": "mcp_tools_list", "ok": list_ok, "status": st_l, "tool_count": len(tool_names), "tools": tool_names})
        transcript.append(f"POST tools/list -> {st_l} tools={tool_names}")

        st_x, _, _ = _http_mcp(
            url,
            body={"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}},
            headers={**sess_headers, "Origin": "https://evil.example"},
        )
        results.append({"step": "mcp_cross_origin_rejected", "ok": st_x == 403, "status": st_x})
        transcript.append(f"POST cross-origin -> {st_x}")

        st_d, _, _ = _http_mcp(url, method="DELETE", headers=sess_headers)
        st_stale, _, _ = _http_mcp(
            url,
            body={"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {}},
            headers=sess_headers,
        )
        results.append({"step": "mcp_session_delete_and_404", "ok": st_d == 200 and st_stale == 404, "delete_status": st_d, "stale_status": st_stale})
        transcript.append(f"DELETE -> {st_d}, post-delete POST -> {st_stale}")

        fproc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "formal/check.py"), "--json"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        formal_ok = fproc.returncode == 0
        formal_data = json.loads(fproc.stdout) if formal_ok else {"error": fproc.stderr}
        results.append(
            {
                "step": "formal_exhaustive_bfs",
                "ok": formal_ok,
                "models": [m["model"] for m in formal_data.get("models", [])] if formal_ok else [],
            }
        )
        transcript.append(f"formal/check.py -> exit={fproc.returncode}")
    except Exception as exc:  # noqa: BLE001 - persist evidence before exiting on unexpected drive errors
        results.append({"step": "unexpected_error", "ok": False, "error": f"{type(exc).__name__}: {exc}"})
        transcript.append(f"ERROR: {type(exc).__name__}: {exc}")
    finally:
        if not args.keep_running:
            _stop_manifest(manifest_path)
            transcript.append(f"AUTO-CLEANUP stopped pid={pid}, removed {scratch_dir}")
        overall_ok = bool(results) and all(bool(r["ok"]) for r in results)
        evidence = {
            "run_id": run_id,
            "ok": overall_ok,
            "engine_pid": pid,
            "endpoint": url,
            "results": results,
        }
        (evidence_dir / "evidence.json").write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        (evidence_dir / "transcript.log").write_text("\n".join(transcript) + "\n", encoding="utf-8")

    if args.json:
        print(json.dumps({**evidence, "evidence_dir": str(evidence_dir)}, indent=2, sort_keys=True))
    else:
        for r in results:
            print(f"[{'OK' if r['ok'] else 'FAIL'}] {r['step']}")
        print(f"Evidence saved: {evidence_dir}")
    return 0 if overall_ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cad_verify.py",
        description="Composable verification harness for text-to-cad (doctor, drive, feature-map, cleanup).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("doctor", help="Read-only environment, import, and leftover instance check.")
    p_doc.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    p_doc.set_defaults(func=cmd_doctor)

    p_drv = sub.add_parser("drive", help="Launch isolated cad_server, drive MCP HTTP + formal checks, save evidence.")
    p_drv.add_argument("--run-id", help="Explicit run identifier (default: timestamp + random hex).")
    p_drv.add_argument("--keep-running", action="store_true", help="Leave isolated engine running until `cleanup` is called.")
    p_drv.add_argument("--dry-run", action="store_true", help="Print planned actions without starting processes or writing files.")
    p_drv.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    p_drv.set_defaults(func=cmd_drive)

    p_fm = sub.add_parser("feature-map", help="Validate .claude/skills/verify/features/ index and H2 template.")
    p_fm.add_argument("--check", action="store_true", help="Exit non-zero on missing links or sections.")
    p_fm.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    p_fm.set_defaults(func=cmd_feature_map)

    p_cln = sub.add_parser("cleanup", help="Stop only PIDs started by this CLI and delete scratch dirs (preserves evidence).")
    p_cln.add_argument("--run-id", help="Clean only a specific run ID.")
    p_cln.add_argument("--dry-run", action="store_true", help="Print scratch dirs that would be cleaned without acting.")
    p_cln.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    p_cln.set_defaults(func=cmd_cleanup)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
