# Developing Loom

Use the project interpreter (`C:\Python314\python.exe` on Windows), Node, and
the pinned Lean toolchains declared under `formal/`. Install Chromium for
browser tests with `python -m playwright install chromium`. The frontend has
no build step. The production Main and Admin processes are never test fixtures.
Offline test dependencies are maintained in `requirements-test.txt`; install
with `python -m pip install -r requirements-test.txt`.

## One check entry point

```powershell
C:\Python314\python.exe tools/check.py list
C:\Python314\python.exe tools/check.py audit
C:\Python314\python.exe tools/check.py syntax
C:\Python314\python.exe tools/check.py test --suite providers --suite lifecycle
C:\Python314\python.exe tools/check.py formal coordination
C:\Python314\python.exe tools/check.py acceptance
C:\Python314\python.exe tools/check.py all
```

`audit` rejects missing, stale, or multiply owned test entries. Suites in
`tests/suites.toml` organize stable test paths by subsystem; fixture imports,
pytest node IDs, and existing preflight selectors remain usable. Add or remove
inventory entries with the corresponding files. `test` without suite arguments
runs every offline suite, including browser checks and Node tests. Pass pytest
options after `--`, for example `-- -x --tb=short`.

`syntax` parses tracked Python without importing it and checks JavaScript with
Node. `formal` builds with warnings as errors and generates each oracle into a
temporary directory, then compares exact bytes with the reviewed fixture. It
never silently updates proof evidence. `formal/projects.toml` lists every Lean
project and oracle; adding a new toolchain directory without registration fails
the inventory audit. Pinned compiler installation may require network access.
The single `.github/workflows/checks.yml` workflow derives its test/proof matrix
from these inventories and runs both counted acceptance preflights.

The runner uses temporary databases, state roots, and pytest directories. It
removes inherited model-test flags and parent run identity. Native suites
require `--native` plus the test's documented environment flag. Controlled
provider tests, real browser interaction, formal conformance, and native model
tests establish different things; record their outcomes separately. A skipped
native test proves no native behavior.

The isolated [lifecycle preflight](operations/LIFECYCLE_PREFLIGHT.md) and
[permission preflight](features/PERMISSION_POLICY.md#pre-deployment-acceptance) retain
their counted acceptance requirements. Run them when changing those boundaries:

```powershell
C:\Python314\python.exe tools/check.py acceptance lifecycle permission
```

## Invariants to preserve

Compatible nearest-harness/model boundaries resume natively; fresh handoffs use
the selected destination and a complete request budget. Preparation is bounded,
destination-owned, and mutation-free. Retrieval is a recorded fallback. Original
messages, current instructions, exact branch identity, and tool outcomes remain
available. A summary or assistant claim does not establish an action's success.

Run ownership is exact across tabs, threads, queued continuations, children,
permissions, and reconnects. Navigation never changes a submitted run's parent.
Cancel and pause target the selected run; queue dispatch waits for confirmed
provider exit and lease release. A terminal result is distinct from process
teardown. Paused work requires explicit resume, and reconnect restores persisted
state without launching another generation.

Lean proves properties of the modeled transitions, not truthful provider inputs,
DOM hit testing, model fidelity, eventual process exit, or remote reachability.
Every modeled runtime change needs proof compilation, exact oracle comparison,
production conformance, and the relevant integration/browser tests. Keep the
individual proof READMEs explicit about these boundaries.

## Documentation maintenance

`README.md` describes shipped behavior and setup. `AGENTS.md` is the code map and
local work contract. This guide owns development checks and enduring invariants;
the subsystem documents own operational detail. Superseded execution plans do
not define current behavior; Git history preserves their original evidence.
Keep proposed features explicitly marked as proposals and completion claims
backed by recorded tests. Update the map and affected documentation with code.
