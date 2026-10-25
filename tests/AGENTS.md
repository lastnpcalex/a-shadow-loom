# Tests: agent map

`suites.toml` is the complete ownership inventory. `conftest.py` provides isolated databases, state and live-host guards. `frontend_source.py` expands frontend ownership pointers for source fixtures. Choose suites through `tools/check.py list`; add/move/remove inventory entries with tests. Native inference is opt-in and skipped cases remain unverified.

Read [root rules](../AGENTS.md) and [development checks](../docs/development.md).
