# CLI & Help Surface

## Sub-features

- `scripts/verify/cad_verify.py` composable subcommands (`doctor`, `drive`, `feature-map`, `cleanup`) with `--help`, `--json`, and `--dry-run`.
- `scripts/test/audit_prose.py` (`--json`, `--check`) enforcing `AGENTS.md` size budget, symlink bans, blob size caps, LFS pointers, and sleep bans.
- `cad` package CLI entry points (`packages/cad/src/cad/cli/`).

## How to get to it (user POV)

Invoke commands from the repo root using `python3.13` (with `PYTHONPATH=packages/cad/src` when running from an editable checkout without an active venv).

## Driving it with `cad_verify.py`

```bash
python3.13 scripts/verify/cad_verify.py --help
python3.13 scripts/verify/cad_verify.py doctor --json
python3.13 scripts/verify/cad_verify.py drive --dry-run --json
python3.13 scripts/test/audit_prose.py --check --json
```

Observable end state: every command exits `0`, emits valid JSON when `--json` is passed, and `--dry-run` writes zero files under `tmp/verify/`.

## Gotchas

- `cad` CAD-build commands that execute `build123d` models require `build123d` in the active Python environment; `doctor --json` reports `optional_build123d.available: false` when only stdlib Python is present.
- Never assume `python3` resolves to >= 3.11 on hosts with older system Pythons; pass `PYTHON_BIN=python3.13` to shell wrappers.
