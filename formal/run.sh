#!/usr/bin/env bash
# Run all formal models in formal/.
# Always runs the stdlib Python explicit-state BFS verifier (formal/check.py),
# and additionally runs TLC when java + tla2tools.jar are installed.
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python3}"

"$PYTHON_BIN" "$DIR/check.py"

JAR="${TLA2TOOLS_JAR:-}"
if [[ -z "$JAR" ]]; then
    for cand in "$DIR/.cache/tla2tools.jar" "$HOME/.local/share/tla/tla2tools.jar"; do
        if [[ -f "$cand" ]]; then
            JAR="$cand"
            break
        fi
    done
fi

if command -v java >/dev/null 2>&1 && [[ -n "$JAR" && -f "$JAR" ]]; then
    for name in EngineSupervisor McpSessions DesignGate; do
        echo "==> TLC bug proof: ${name}.cfg (expecting invariant violation)"
        if java -XX:+UseParallelGC -cp "$JAR" tlc2.TLC -workers 1 -cleanup -config "$DIR/${name}.cfg" "$DIR/${name}.tla" >/dev/null 2>&1; then
            echo "FAIL: ${name}.cfg unexpectedly passed (bug model did not violate invariant)" >&2
            exit 1
        fi
        echo "==> TLC fixed proof: ${name}Fixed.cfg (expecting 0 violations)"
        java -XX:+UseParallelGC -cp "$JAR" tlc2.TLC -workers 1 -cleanup -config "$DIR/${name}Fixed.cfg" "$DIR/${name}.tla"
    done
else
    echo "note: java/tla2tools.jar not installed; verified exhaustively with formal/check.py"
fi
