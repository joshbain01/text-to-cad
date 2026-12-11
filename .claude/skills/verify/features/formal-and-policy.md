# Formal Models & Repo Policy Gates

## Sub-features

- Exhaustive formal verification (`formal/run.sh`, `formal/check.py`) and Mermaid/HTML statecharts (`formal/statecharts.mmd`, `formal/statechart.html`).
- Prose and repo hygiene gate (`scripts/test/audit_prose.py`, `test_prose_audit.py`).
- Comment and lint-suppression hygiene gate (`test_comment_hygiene.py`).
- CI workspace path bijection (`test_ci_workspace_selection.py`, `scripts/github-workflows/select_checks.py`).

## How to get to it (user POV)

Run the local verification suite before committing or opening a PR — no remote CI minutes required.

## Driving it with `scripts/test/test-global.sh`

```bash
PYTHON_BIN=python3.13 bash formal/run.sh
PYTHON_BIN=python3.13 bash scripts/test/test-global.sh \
  tests/python/global/test_prose_audit.py \
  tests/python/global/test_comment_hygiene.py \
  tests/python/global/test_core_invariants.py \
  tests/python/global/test_formal_replay.py \
  tests/python/global/test_verify_cli.py \
  tests/python/global/test_document_links.py \
  tests/python/global/test_ci_workspace_selection.py
```

Observable end state: every formal model catches its broken variant and passes its fixed variant with 0 violations and 0 deadlocks, and every global policy test exits `0`.

## Gotchas

- `test_ci_workspace_selection.py` enforces a strict bijection: every tracked file must match a rule in `scripts/github-workflows/select_checks.py`, AND every rule pattern must match at least one currently tracked file. Stage new top-level paths in the same commit that adds their glob.
- `test_cli_stream_contract.py` and `test_viewer_renders_emitted_dxf.py` require `build123d`; on stdlib-only hosts they report `ModuleNotFoundError: No module named 'build123d'`.
