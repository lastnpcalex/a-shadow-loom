# Developing Loom

Use the project interpreter (`C:\Python314\python.exe` on Windows), Node, and
the pinned Lean toolchains declared under `formal/`. Install Chromium for
browser tests with `python -m playwright install chromium`. The frontend has
no build step. The production Main and Admin processes are never test fixtures.
Offline test dependencies are maintained in `requirements-test.txt`; install
with `python -m pip install -r requirements-test.txt`.

Every background process launch must set `CREATE_NO_WINDOW` on Windows,
including discovery, scheduled jobs, shell wrappers and cancellation helpers.
Do not combine it with `DETACHED_PROCESS` or `CREATE_NEW_CONSOLE`: Windows
ignores the no-window flag in either combination. The contracts suite checks
production launch coverage and runs direct/shell console probes on Windows;
these probes do not establish desktop focus behavior for third-party tools.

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

Test output streams live, including windowless Windows runs. Each Python run
prints a retained OS-temporary evidence directory with `output.log`,
`cases.jsonl` (case start/setup/call/teardown/finish), `pytest.xml` on normal
completion, and `stacks.log` when a case lasts 30 seconds. Test state/databases
remain in a separate disposable directory. Interrupted/deadline-limited runs
are incomplete failures; their progress logs do not establish a pass count.
Diagnostics do not substitute fixtures or relax assertions.

Lifecycle source identity includes new Python and Node CJS inputs under the
owned `exo/`, `tests/` and `tools/` source directories before Git staging.
Adding or editing those inputs invalidates a previously accepted identity;
personal workspaces remain outside this additional discovery. Existing tracked
inputs, frontend modules and formal sources retain their coverage.

For a bounded reproducer, put runner options before pytest's `--` separator:

```powershell
C:\Python314\python.exe tools/check.py test --suite lifecycle --case-timeout 90 --timeout 600 -- -k test_parallel_agents --tb=short
```

The optional case deadline covers setup, call and teardown together; zero
(default) disables it. The suite subprocess retains its one-hour default
deadline. Expiry stops the owned check process tree and keeps diagnostics;
it never targets active Main/Admin. Choose explicit budgets suitable for the
scenario, especially opt-in native/acceptance work. Stack evidence distinguishes
thread waits and observable asyncio tasks; it does not prove a deadlock cause.
The timeout option bounds the Python subprocess; Node checks retain their
separate 120-second limit. Tree cleanup targets a still-running owned launcher.
It cannot certify exit of descendants already orphaned before observation;
cleanup errors remain failures rather than evidence of successful tree exit.

Main emits `[GENERATION-TIMING]` JSON records for admitted runs. Their monotonic
clock begins inside admission (after acquiring the admission lock), before
database/lease work. Records identify instance, conversation, run, parent and
Loom thread without prompts, workspace paths, model names or exception text.
Milestones include task entry, first provider output, exit acknowledgement and
actual lease release. Spans cover snapshot capture, Canvas preparation,
provider handling and recovery finalization when those stages run. Missing
stages are not zero-duration measurements. Unsupported identifier values
disable timing for that run without blocking it.

Span status describes return/error/cancellation of that operation; providers
that persist a failure and return normally still have a normally returned
handler span. Durable turn outcome remains separate. Spans can overlap and
must not be added together. Exit acknowledgement uses the existing adapter/
tracked-process boundary, not independent verification of every descendant.
These records do not yet split lane/lock wait, context preparation, CLI spawn,
initialization, MCP readiness or native turn submission. They do not establish
live startup latency or a OneDrive cause by themselves. Existing persisted
wall-clock generation/first-token fields retain their meaning.

The isolated [lifecycle preflight](operations/LIFECYCLE_PREFLIGHT.md) and
[permission preflight](features/PERMISSION_POLICY.md#pre-deployment-acceptance) retain
their counted acceptance requirements. Run them when changing those boundaries:

```powershell
C:\Python314\python.exe tools/check.py acceptance lifecycle permission
```

Ordinary Codex children receive the permission-gated `loom-workspace` fallback
reader. Existing child read/write grants and permission profiles still apply;
top-level turns, operator/backstage roles and tool-free preparation retain
their prior tool surface. `read_text_file` accepts `offset_chars` for Unicode
character paging, with the existing returned-text cap. It still reads the
whole file internally. Authorization precedes file existence checks.

The bounded installed-Codex canary uses synthetic files, a disposable Main/DB
and GPT-6.1-Sol at low effort. Optional MCPs/control are excluded:

```powershell
$env:LOOM_RUN_NATIVE_CODEX_READER='1'
C:\Python314\python.exe tools/check.py test --suite native --native -- -k 'test_installed_codex_reads_scoped_nonce or test_installed_codex_rejects_missing_reader'
```

It requires actual reader output beyond the first page, exact attested model,
terminal confirmation and provider exit. Separate offline transport checks
verify denied reads/writes and stopped-run denial. Neither establishes private
local-model reliability or full installed-MCP configuration behavior.
The missing/disabled-reader native cases use synthetic stdio MCP servers and
record outbound request methods to require zero `turn/start` submissions,
alongside an explicit capability failure and provider exit. Advertisement and
actual read execution are recorded separately.

## Invariants to preserve

Compatible nearest-harness/model boundaries resume natively; fresh handoffs use
the selected destination and a complete request budget. Preparation is bounded,
destination-owned, and mutation-free. Retrieval is a recorded fallback. Original
messages, current instructions, exact branch identity, and tool outcomes remain
available. A summary or assistant claim does not establish an action's success.

Fresh replay has an additional ceiling of 64,000 estimated tokens, even for
million-token destinations. This leaves working room for CLI-owned instructions,
tools and subsequent results; it is not an exact measurement of hidden provider
overhead. Larger histories use destination preparation or scoped retrieval.
Claude's final rendered admission can replan the replay before either argv or
stdin is constructed. Native resumes retain harness-owned context management.

An actual destination rejection (`Prompt is too long`, including the first
exchange that cannot be compacted) enters the existing one-recovery gate only
after tool-outcome and provider-exit checks. Recovery reduces the previous
replay allowance rather than resending the same estimated-to-fit history.

For a zero-inference-cost installed-CLI check, set
`LOOM_RUN_NATIVE_CLAUDE_LOOPBACK=1` and run
`C:\Python314\python.exe tools/check.py test --suite native --native -- -k loopback_handoff`.
This runs the real Claude CLI, handler, planner, admission and adapter against
a local Anthropic-protocol receiver with dummy credentials and isolated state.
The receiver independently limits the complete serialized request in bytes,
including CLI-added system/tools. It checks rejection, smaller recovery, exact
evidence retrieval, native follow-up and bounded failure. It tests the request
and recovery contract; its byte metric is not Anthropic tokenization or model
understanding. Normal offline runs do not claim this opt-in check passed.

Run ownership is exact across tabs, threads, queued continuations, children,
permissions, and reconnects. Navigation never changes a submitted run's parent.
Cancel and pause target the selected run; queue dispatch waits for confirmed
provider exit and lease release. A terminal result is distinct from process
teardown. Paused work requires explicit resume, and reconnect restores persisted
state without launching another generation.

Application auxiliary tasks and schedulers belong to `BackgroundTasks` in
`exo.runtime.background_tasks`; Main composes their startup and shutdown.
Cleanup covers partial startup and drains finalizer-created work before closing
SQLite. The existing interval-job API is composed from `exo.web.cron_routes`
and `exo.runtime.cron`. Its injected repository retains `loom_cron.db` relative
to the launch working directory. Cancellation, repeated cancellation and timeout
retain job exclusion until owned process cleanup and result persistence finish.
Failed teardown retains exclusion and logs a failure. Windows uses windowless
tree termination; POSIX launches each script in its own process group. This is
not containment of deliberately detached processes. Script validation remains
the existing containment/suffix/pattern check, not a sandbox or permission grant.

Recovery finalization retains the generation lane until the filesystem worker
finishes, including repeated Stop/cancellation during cleanup. Cancellation
then propagates; the saved report remains available even if its live event is
not delivered. A stuck filesystem operation can therefore keep the lane held.
The guarantee requires an operational event loop draining its work; it does
not promise completion after forced process termination.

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
