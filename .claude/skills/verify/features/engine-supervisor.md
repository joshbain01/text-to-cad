# Engine Supervisor & Workers

## Sub-features

- Process cap enforcement (`Supervisor.cap`) and LRU idle eviction (`_evict`).
- Warm standby handoff (`standbys`) without exceeding the counted worker cap.
- Clean teardown (`Supervisor.stop()`) killing both registered workers and in-flight `spawning` children.

## How to get to it (user POV)

Users interact with the supervisor indirectly whenever the engine builds CAD models, renders screenshots, or shuts down (`cad engine stop` / `cad.engine.api.stop()`).

## Driving it with `unittest` and `formal/run.sh`

```bash
PYTHONPATH=packages/cad/src:. python3.13 -m unittest \
  tests.python.packages.cad_server.engine.test_supervisor
PYTHON_BIN=python3.13 bash formal/run.sh
PYTHON_BIN=python3.13 bash scripts/test/test-global.sh tests/python/global/test_formal_replay.py
```

Observable end state: all `test_supervisor` tests pass, `EngineSupervisor` formal verification reports `44 states, 0 violations, 0 deadlocks`, and `test_replay_supervisor_spawning_stop_kills_in_flight_child` confirms in-flight children are terminated on `stop()`.

## Gotchas

- `Supervisor.stop()` leaves the spawning thread's `finally` block to remove the handle from `self.spawning`; verify `in_flight.poll() == -9` and `sup.stopped is True` rather than inspecting `len(sup.spawning)` before the spawning thread unwinds.
- Standby workers that load `build123d` require `build123d` in the configured Python environment; stdlib unit tests mock the child process.
