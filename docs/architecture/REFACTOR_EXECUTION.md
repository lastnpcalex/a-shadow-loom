# Refactor execution and closure gates

2026-10-28 checkpoint. This is the execution order for the original program,
superseding the slice-by-slice ordering in the scope ledger. It does not reset
completed work or certify the system. The ledger retains historical evidence.

## Realistic project progress

Assessment dated 2026-10-30, implementation checkpoint `cc1bbb3` (with Main
route and helper modularization); structural counts refreshed 2026-10-31 at
`3c105b9`.
**Planning estimate: 25–35% of the original project complete, low confidence.**
This is an engineering judgment about delivered outcomes and remaining work,
not a measured percentage, an average of package counts, or a schedule forecast.
Roughly two thirds or more of the original program remains. The eight original
concerns in the scope ledger remain the denominator; completing a structural
slice does not replace the rest of that scope.

The structural work alone is roughly 65–70% complete as a planning estimate.
The following are measured changes since the ownership-map baseline, not
completion scores:

| Entry point | Baseline lines → current | Baseline route decorators → current |
| --- | --- | --- |
| Main | 14,692 → 2,352 | 177 → 1 (`@app.websocket`) |
| Admin | 3,653 → 568 | 77 → 0 |
| Combined | 18,345 → 2,920 (84.1% reduction) | 254 → 1 (99.6% reduction) |

**No line-count target.** Earlier handoffs aimed Main at ~1,200–1,500 lines;
that target is withdrawn. What remains in `server.py` is mostly composition
(imports, router construction, lifespan, the provider dispatcher and thin
call-time delegators), and moving that glue would not change ownership.
Concern 4 closes on ownership evidence instead: mutable generation, queue,
socket and child state live in focused owners rather than root globals
forwarded through delegators; lifespan has a real owner; no `exo` module
recovers collaborators by importing `server`; and the maintained suites,
proofs and acceptance pass on the frozen source. Line counts stay a reported
measurement, never a gate.

Extracted turn handlers, thirteen Main HTTP route modules (`canvas_routes`,
`search_routes`, `bookmark_state_routes`, `transfer_routes`, `skill_module_routes`,
`supervision_agent_routes`, `hook_item_routes`, `settings_model_routes`,
`conversation_tree_routes`, alongside `cron_routes`, `model_picker_routes`,
`resource_routes` and `workspace_routes`), and focused helper owners
(`exo.permissions.shell_policy`, `exo.generation.compaction`,
`exo.generation.turn_prompts` and `exo.runtime.model_routing`) explain why
Main now has zero HTTP route decorators (1 `@app.websocket` decorator) and a
71.0% line reduction. Admin's route and process-lifetime extraction is a
completed bounded milestone; Main still has substantial admission, queue, run
and child state ownership work.
The overall 25–35% estimate stays unchanged because performance, native/device
reliability and integrated closure remain open. Additions/removals and root wiring
also affect these counts; they do not prove equivalent ownership or behavior.
No single proxy establishes how much effort remains.

| Original concern | Current position | Required before closing it |
| --- | --- | --- |
| 1. Tests establish Loom behavior | Partial. Review runner, test inventory/diagnostics and selected workflow regressions improved. | Reconcile remaining workflows and negative controls; pass integrated checks on frozen source with accurate evidence limits. |
| 2. Mobile reconnect and UX | Several defects repaired with controlled browser evidence. | Native Stop/exit and physical phone suspension, keyboard, network and portal workflows. |
| 3. Turn-start latency | Instrumentation and bounded I/O repairs exist; representative stage measurements and optimization comparison are missing. | Measure equivalent cold/warm workloads, identify the dominant stage, optimize and compare without weakening recovery. |
| 4. Main/Admin organization | Substantial extraction, further along in Admin. Main still owns major admission, queue, run and child state. | Complete focused state/lifetime owners and route composition, preserve workflows and remove dependency recovery through root globals. |
| 5. Curated model pickers | Feature and discovery owner implemented with controlled HTTP/browser evidence. | Complete the integrated refresh/save/queue matrix and native model-identity/availability verification. |
| 6. Contracts and sensitive local children | Specific capability, queue-context and event-volume defects repaired; general failure rate remains unresolved. | Reproduce actual failing shapes, measure repeated stage-specific outcomes, and reconcile instructions/tools/results without broadening authority. |
| 7. Historical technical choices | Bounded reviews and explicit decisions exist. | Resolve remaining MCP/access/headless tradeoffs using observed behavior and performance, preserving core features. |
| 8. this-host console/focus regressions | Windowless launch guards and selected OS probes exist. | Physical this-host focus checks across relevant installed harness/process paths. |

The integrated release-candidate gate is still open. The completed review-runner
and task/cron packages are useful bounded deliverables, not two equal sevenths
of the project. Model curation being implemented does not close its native and
integration gates. Historical passes do not certify a later checkpoint.

Maintain this assessment after each substantive implementation checkpoint:

- Report the implementation checkpoint, changed original concern, actual
  outcome/evidence, remaining gate and next concrete deliverable.
- Recompute structural counts when roots change. Report them separately from
  the whole-project estimate; do not credit test counts or token expenditure as
  completion.
- Change the estimate only for delivered scope or newly understood remaining
  work, and explain why. New defects may lower it. Keep uncertainty visible and
  avoid decimal precision or a turn-count/calendar forecast without evidence.
- Keep source implementation, controlled validation, native/device observation
  and integrated acceptance distinct. Unavailable evidence remains open.
- Continue independent source/fixture work while activation is deferred. A
  production restart is not a prerequisite for finishing modularization or
  isolated boot/testing; final live measurements remain a separate gate.

## Bounded whole-system review

Three independent read-only source reviews reconciled architecture ownership,
test/review credibility, and harness/MCP/access/Windows behavior. Parent work
checked current model caches/routes, disconnected Stop, generation teardown,
the extracted routers, and remaining imports back into Main. Baseline was
`b829fd5` with preserved unrelated working-tree edits. Findings below distinguish
recorded reproduction, source inference, and missing evidence.

- Architecture: `13da21a7-e931-44f5-84b7-038148303b21`. Read lifespan and cron;
  directory-tool denials stopped inspection. Parent inspected extracted routers,
  queue/teardown seams and root-import references. Most admission/provider bodies
  and Admin internals were not semantically audited in this pass.
- Behavior/reviews: `82d70c0e-59df-41b5-b1ce-f9283f13fedc`. Read the complete
  review runner and sampled tests. Parent read the native worker and remaining
  tests. A line-read false pass and unflagged Windows review launches were
  reproduced before fixing them. No new browser-device evidence was inferred.
- Capabilities: `996fa3fb-515a-4af6-94dd-4b0ba32c5638`. Inspected configuration
  gates and identity forwarding. The canary path in its grant was wrong; its
  missing read is not evidence of a canary failure. Prior successful Codex nonce
  evidence and the recent worker's missing reader both remain recorded.

This is a system checkpoint across all original concerns, not a line-by-line
audit of every function. Reviews executed no checks. Parent triage rejected
claims that every separately owned scheduler is necessarily a defect and that
UnicodeDecodeError escapes ValueError handling. Proposed Claude MCP changes
require a reproducer; no authority or session behavior is changed by suggestion.

## Decisions

- Keep native resume/fork boundaries, explicit workspace authority, per-run
  attribution and confirmed provider exit. Persistent harness/MCP processes
  need measured benefit and equivalent cancellation/configuration evidence.
- Keep snapshot before-images and lane ownership until finalization completes.
  Startup latency remains unmeasured end to end; OneDrive is not a diagnosis.
- Move mutable state and lifespan into real owners; root imports/proxies and a
  giant service context do not satisfy extraction. Preserve current data paths.
- Keep plain frontend scripts and existing features. Curation is presentation
  over canonical launch identities; hiding a model cannot reroute a saved turn.
- Use Lean for shared modeled transitions, with production conformance. Device,
  process and model behavior require their own observations.

## Work packages, in execution order

| Package | Original concerns | Observable closure gate |
| --- | --- | --- |
| 1. Dependable review execution | 1, 8; reusable code/writing review | Reject path-only/partial/truncated reads, verify delivered bytes and finding lines, detect frozen-input drift, reject impossible read budgets before inference; cover all review launches with no-window flags; run installed-reviewer planted-defect and clean-control calibration for code and writing. Document probabilistic limits. |
| 2. Application/task and existing cron ownership | 4, 6, 8 | Implemented in `exo.runtime.background_tasks`, `exo.runtime.cron` and `exo.web.cron_routes`; Main composes them. Partial-startup and real-child cancellation/timeout/overlap regressions accompany the extraction, including late spawn and repeated cancellation. Existing HTTP and cwd-backed storage remain. Broader cron-handler development stays separate. Validation outcomes accompany the local commit's handoff. |
| 3. Mobile control and recovery completion | 1, 2, 6 | Deliver disconnected Stop with exact run/thread ownership, bounded acknowledgment and idempotency; reproduce or reject pre-close expiry race; preserve drafts/attachments/models. Controlled adapter tests plus native stop/exit observation. Device/portal matrix is a separate completion gate. Existing recovery repairs are retained. |
| 4. Capability admission and local-child reliability | 1, 6, 7 | Record requested/configured/actually usable tools, reasons for omission, and fresh/resumed behavior. Same small allowed/denied nonce scenario across supported harness/access shapes; record outcomes, terminal/exit and attestation level. Unsupported shapes fail early. Sensitive output requires human release; no grant broadening. |
| 5. Startup measurement and optimization | 1, 3, 7 | Complete lane/context/spawn/init/MCP/turn-submission timings; measure representative cold/warm workspaces and prior-turn finalization; optimize the observed dominant Loom-owned stage and compare equivalent workloads. Preserve recovery bytes and ownership. Current partial spans do not close this package. |
| 6. Model service and curated pickers | 4, 5, 7 | Curated picker and discovery owner implemented; revisioned instance preferences, Settings refresh/hide/show/order/headings, retained current identities and per-provider refresh outcomes have controlled HTTP/browser regressions. Native model availability and the integrated queue/refresh/save matrix remain separate evidence gates. |
| 7. Integrated release-candidate review | all eight | Reconcile every original workflow against actual coverage and remaining defects; run maintained suites, relevant proofs/preflights and bounded native checks on the frozen integrated source. Record physical this-host focus, phone suspension/keyboard/network/portal results separately. An unavailable native/device prerequisite remains open, never a pass. |

Packages 3-6 can use independent workers where paths and verification state
are separate. Every package needs implementation, observable regressions,
independent challenge, appropriate checks and a focused local commit. A green
selection alone cannot close a whole original workstream. Each handoff names
the package closed, remaining gates and actual evidence rather than moving-line
counts. Review rounds and broad checks repeat only for a new change, a failure
or an unresolved concern.

## Current status

Original concerns 1-4 and 6-8 have bounded repairs or research, with substantial
completion gates still open. Model curation and its discovery owner are implemented. Package 1 is
implemented and validated: 51 review tests, 113 contracts, 17 Node checks and
three native calibration cases passed. The [feature guide](../features/ADVERSARIAL_REVIEW.md)
records failures, corrections and limits. This closes the bounded review runner
package, not all testing, review quality or this-host focus concerns. Package 2's
runtime/task and existing-cron extraction is implemented; its checks and review
limits are recorded with the implementation handoff. Shared SQLite test fixtures
now drain auxiliary callbacks before switching database paths, with a regression
across two fixture lifetimes. Package 3 (mobile control/recovery completion) is
in progress: disconnected Stop now falls back to `POST /api/conversations/{id}/stop`,
which requires an exact `gen_id`/`draft_msg_id`, shares `_stop_active_generations`
with the WebSocket action, and answers `not_active` for ended runs so retries are
idempotent. A touch-browser test with a dead socket (`test_mobile_stop_browser.py`)
fails on the previous client and passes now; the controlled adapter replaces
native cancellation. A repeated Stop now joins teardown already underway instead
of re-cancelling the task or rewriting cancel vs interrupt (found by independent
review, reproduced by a failing control). Sign-in expiry is also recognized from
an HTTP 401: a handshake rejected for an expired session reaches the browser as
an ordinary 1006 close, which previously looped on "Reconnecting" forever
(`test_mobile_auth_expiry_browser.py`, control fails without the fix). The
ordering hypothesis about foreground events during CLOSING is not separately
reproduced. Still open for this package: native stop/exit observation and the
device/portal matrix. The prior
mobile checkpoint passed 742 core, 66 browser and 230 continuity cases; it is not
acceptance for later source changes.

Package 4 first observations (2026-10-28, one run each, not rates): a
non-sensitive `profile=local` Qwen3.8-27B child with `read: [allowed dir]`,
no write, read the allowed canary, got the hook refusal for the sibling denied
file, called only Read twice, and ended terminal-confirmed in 121s with
provider-response model attestation (run `df7273a9`). The identical task with
`sensitive=true` completed in 326s with the same attestation and
`awaiting_human_release`; its content was withheld, so a correct read is
unverified here (run `b38828a0`; the human can open it in the Agents panel).
The 2.7x wall-time gap is a single observation and unexplained. These show the
basic read-only local shape works end to end; they do not explain the reported
high failure rate, which needs failing runs, writer/shell shapes and
instruction-versus-outcome comparison. Canary files live in ignored
`scratch/r6_canary/`.

Package 4 capability follow-through (2026-10-29): the previous review child's
missing reader is still an unexplained observation. The installed Codex scoped
reader canary passed against an isolated Main before changes (`xlerzvn7`), so
the live-host observation is not treated as proof that current source cannot
deliver the tool. Seven controlled app-server cases then failed against the
existing adapter: it submitted tasks with missing/disabled readers and did not
check the actual fresh/forked/resumed thread's inventory (`dtg1y883`).

`exo.providers.codex_capabilities` now checks the required workspace reader via
thread-scoped native `mcpServerStatus/list` before `turn/start`. It bounds total
discovery time and pagination, handles asynchronous startup, and reports an
explicit unavailable result for missing/disabled/unverifiable surfaces without
submitting a task. It does not enable a disabled tool, broaden declared paths,
or alter permission decisions. Main retains `result.tool_capabilities` under
the existing sensitive disclosure projection. Its status is `advertised` and
`execution_verified` remains false; actual tool outcomes establish execution.
The native parser uses the installed CLI's generated schema, including exact
thread/server filtering, runtime connection state and Tool.name. Older CLI
surfaces that cannot report these fields fail explicitly before task submission.

Native positive evidence includes an actual paged nonce read, exact model
attestation, native terminal result and provider exit (`a6wpsvoz`). Negative
native controls use synthetic MCPs with an absent or disabled reader and record
outbound JSON-RPC methods to require zero `turn/start` submissions (`l653py4r`).
No real workspace data, production database or active host is used by these
checks. They do not prove model willingness to use every advertised tool.
Independent inline review `8d6cdb91-e171-4437-9ded-5ff6fb78ff94` found no confirmed
production defect but requested cancellation cleanup and stronger native
non-submission evidence; both are covered. The 13 controlled adapter cases
include cancellation, bounded/no-response discovery, pagination, wrong-server
catalogs and fresh/fork/resume identity. The Codex guard alone does not close
Package 4.

Two additional non-sensitive local Qwen canaries used the active instance only
to coordinate explicitly requested child work, with new synthetic files under
`scratch/child-capability-canary-db006aee2aab447690de1d9baa9140a7/`:

- Writer `f74854fa-771a-4cc5-bdb0-0d7547a752fb`: recorded Read then Write,
  completed in 171s with provider-response model attestation and no live PID.
  The output copied the nonce but inserted a space after `COPIED:`. It fails
  the parent's exact expected-content check; the task's separator wording was
  ambiguous, so this is not independently a demonstrated model defect.
- Shell `907ae6c8-0ed7-4744-9056-5c9d08865c59`: completed in 302s with the same
  attestation level and no live PID. The output file exactly matches the
  requested token. Recorded events nevertheless show Bash (`git diff`), two
  denied Read calls, then PowerShell. This violates the one-command/stop-after-
  denial instruction, despite the final response claiming no extra calls.
  Reasoning referred to an unrelated capability task. That reference alone
  does not prove cross-run context leakage; its source remains unresolved.

The shell child's launch plan did establish a reproducible host bug: an
`agent_waiting` event for inference capacity caused a fresh child to receive
`child_explicit_recovery` and an explicitly-resumed prompt. The context adapter
now treats waiting as scheduling metadata, alongside queued/started events.
Six regressions across all three queue reasons and Codex/local fail before the
fix (`vvcsdl3x`) and pass after it; the complete child-context file passes
20 cases (`h7iedr28`), retaining actual prior tool/terminal evidence on recovery.
Inline reviewer `187e3c2a-a5b0-476c-b31b-87788c31cc8e` found no confirmed defect
and requested queued recovery coverage. All 11 existing recovery launch lanes
now include a capacity wait after explicit resume and still retain the prior
terminal attempt and unresolved tool call; the final child-context selection
passes 20/20 (`mq4mzq50`).
This repairs false recovery classification, not the unexplained task reference
or general local instruction following. Sensitive output remains withheld;
the cross-harness/access matrix, repeated reliability measurements and an
isolated native queued-child check on updated source remain open.

Checks for this capability/queued-child slice use the maintained entry point
and `C:\Python314\python.exe`. Evidence IDs are under
`%TEMP%/loom-check-evidence-`:

- `test --suite providers --suite lifecycle --timeout 2400 -- -rs --tb=short`:
  **1065 passed, 6 skipped**, two dependency deprecation warnings (`uhzs8s0t`).
  Skips: unavailable symlinks, live OpenRouter catalog, two native Codex queue
  cases and two native Goose queue cases. This run began before the queue
  classification fix; its source assurance is for the capability guard. The
  continuity and child-context checks separately cover the queue change.
- `test --suite permissions --suite contracts --timeout 600 -- -k
  'test_codex_permissions or test_loom_agent_prompt or test_nested_agent_contract
  or test_background_process_windows' --tb=short`: **110 passed** (`bxamdxc3`).
- `test --suite continuity --timeout 1800 -- -rs --tb=short`: **422 passed**,
  no skips, two dependency deprecation warnings (`a4wjucai`). The strengthened
  queued-recovery assertions were added during this run; their final-source
  child-context selection passed separately (`mq4mzq50`).
- `formal portable_context` compiled with warnings as errors and compared its
  generated oracle byte-for-byte. The first sandboxed elan invocation failed
  reaching the toolchain server; the outside-sandbox retry and the maintained
  runner using the already installed pinned compiler both passed. These proofs
  do not establish native instruction following or prove this event adapter.
- `audit` and `syntax` passed (529 source files). Existing native positive and
  missing/disabled-reader evidence is described above; skipped native cases in
  the broad suite are not counted as native passes.

The first isolated `acceptance lifecycle permission` invocation
(`%TEMP%/loom-check-acceptance-pp29l1pm`) began while these documentation notes
were still being updated. Documentation is part of its source fingerprint, so
that invocation cannot certify source-stable acceptance. Preserve its outcome
and run the maintained preflights again against the frozen local checkpoint.
Final preflight reports remain outside source control; the checkpoint handoff
must state their actual outcome, not infer it from the suite counts above.

Frozen-checkpoint acceptance (2026-10-29) ran from a detached worktree at
`2076a0e`, so later unrelated working-tree edits could not enter the source
fingerprint. Audit and syntax passed (522 files). **Lifecycle acceptance is not
granted**: core passed 788/788, browser passed 71 with one failure
(`%TEMP%/loom-check-acceptance-zgll98tz`). The failure is
`test_followup_then_edited_branch_launch_and_land_without_reload[True-False]`
(delayed branch snapshot, no prior recovery): the post-edit follow-up
`sendMessage()` raised Playwright "Execution context was destroyed", i.e. the
document navigated during an ordinary follow-up. Main's frontend has no
reload/location-assignment/form-submit path, so the navigation source is
unexplained. Three isolated reruns of all four parametrizations on the same
frozen source passed (12/12); it is intermittent under full-suite load and is
not treated as a pass or dismissed as flake. Permission acceptance passed
separately (offline 297/297, `%TEMP%/loom-check-acceptance-kylt1lp0`).

Package 5 turn-start milestones (2026-10-29). Before this, timing covered only
admission, workspace capture, the whole provider handler and the first model
event, so the wait between handler start and first output was one opaque span.
New milestones split it: `context_prepared` (Main: resume decision, prompt,
attachments), `provider_spawned` (Main: Claude/Codex/AGY adapters return after
spawning), `native_initialized` (Claude CLI first `system/init`, after its MCP
servers start; Codex `initialize`), and for Codex `context_admitted`,
`native_session_ready`, `required_tools_checked` and `turn_submitted`. Goose,
AGY native setup and the Claude resume-fallback relaunch have no inner marks;
an absent milestone is not a zero. Adapters mark through a per-task context
binding (`bind_task_timing`, `mark_current`) set at run entry; in-run Main marks
now use the same binding, and only cross-task teardown names the task. Tests:
Main ordering through `_handle_claude_generation`, Codex protocol ordering on
the controlled app-server (success, and missing reader with no tools-checked or
submission mark), single Claude init across relaunch, no leakage to the
creator, and the launch-path integration case. The Main ordering test failed
before in-run marks moved to the binding.

No measurement exists yet: the live Main process started 2026-10-26, before
any timing code (2026-10-27), and its log has zero timing records. After a
human-controlled Main reload, `tools/turn_start_report.py main_server.log`
reports per-run gaps and medians from ordinary use. Optimization waits for that
evidence. The same log inspection found Claude's reader printing one
`[CC-TRACE]` line per token delta with a 40-character output snippet;
`main_server.log` in the synced checkout had reached 1.4 GB. Deltas are no
longer logged and block-level lines carry no content (failing control first).
`[WS-TRACE]` keeps its content-free lifecycle/tool lines by the R6 contract;
token-delta events are opt-in with `LOOM_WS_TRACE=1`, so ordinary streaming no
longer writes a line per token.

Two independent Sonnet reviews were split by adapter after the combined
package was refused before inference for exceeding the read budget. Both read
only the diff region of their adapter (`evidence_valid=false`), so they are not
whole-file assurance. Accepted and fixed, each with a failing control first:
`native_session_ready` had been marked before Codex model attestation, so an
unattested thread looked ready; and `bind_task_timing(None)` left a nested run
inside its creator's timeline. Rejected: "no test covers the Claude mark" (the
coverage is in `test_turn_start_timing.py`, outside that package). The
`_run_compact_handoff` helper has no callers, so its CLI init cannot be
mis-attributed. Checks: audit/syntax (532 files); contracts+lifecycle+providers
**1184 passed, 6 skipped** (opt-in live Codex/Goose/OpenRouter, symlinks)
before the review fixes; the timing/telemetry/Codex/Claude selection **96
passed** after them.

Lifecycle reproduction on the live tree (`%TEMP%/loom-check-acceptance-2tz2c428`,
not acceptance: source changed during the run) passed core 788/788 and browser
71 with one failure, a *different* case:
`test_exoloom_mobile_browser.py::test_upload_finishing_after_branch_switch_stays_in_original_draft`,
again "Execution context was destroyed" during an awaited `page.evaluate`
(`loadConversation`), this time from the `activity_browser` fixture. The
follow-up case passed. Two cases in two fixtures share the symptom, so this is
treated as one unexplained document replacement under load, not two flakes.
`tests/browser_diagnostics.py` now records main-frame document requests,
navigations, crashes and console errors for both fixtures, writes
`navigation-evidence.json` in each case's temporary directory (retained under
acceptance evidence) and prints when more than the initial document loaded.
It never asserts, because many cases reload deliberately.

Package 6 (curated pickers) is implemented. `exo.core.model_picker` owns
validation, projection and compare-and-set storage in the instance's own SQLite
database (table `model_picker_preferences`), rather than the external state root
the research proposed: each named instance already owns its database, and a
single `UPDATE ... WHERE revision = ?` is atomic across processes.
`exo.web.model_picker_routes` serves `GET/PUT /api/model-picker`; `/api/cc-models`
stays the canonical, uncurated catalog. Settings → Model → Customize… edits hidden
models, custom sections and order. A hidden current selection stays selected
exactly; dormant selectors are kept but never offered; saving a layout that
would empty every picker is rejected, and a layout that later loses every model
to discovery falls back to provider groups. Evidence: 21 unit/HTTP cases
(including concurrent saves), 3 real-Settings browser cases with a Send through
admission that delivers the hidden selected model to the adapter, a failing
control for hidden-current preservation, and an independent review whose seven
findings were triaged (five fixed, one documented, one rejected).
Known limits: a selector listed in two provider groups (e.g. Pareto and its
provider) appears once in curated sections with the first catalog row's
effort preset; the effort control remains user-changeable and routing is
unchanged. The initial picker commit left discovery in Main; the following
extraction supplies that owner. No native attestation was checked.

Discovery ownership followed: `exo.runtime.model_discovery` now owns the catalog
(formerly `server.CC_MODELS`), every write to it, the Anthropic/Codex/Antigravity
refresh and the served projection; Main keeps thin routes plus
`GET /api/cc-models/status`. Each provider refresh takes a ticket and applies
only if no later-started refresh already settled (including a failed request);
outcomes are explicit
(`complete`, `cached`, `failed`, `skipped`). This fixed a reproduced-in-source
ordering defect: startup ran live discovery and then overwrote Codex and
Antigravity with their older local caches. An `all` refresh whose live discovery
raises now falls back to the local cache instead of only reporting a skip; a
single-provider refresh reports failure (502) rather than an unhandled 500.
Codex's forced adapter discovery now returns only live evidence; the owner
decides cache fallback so saved lists cannot be reported as live successes.
Disk snapshots seen at refresh completion, including a rejected older refresh,
cannot replace newer accepted results. Subsequent ordinary-turn cache updates
still appear without a provider call and become the retained last usable list.
Cancelled attempts record `skipped` before cancellation propagates. Malformed
rows cannot corrupt the catalog, and all-mode refresh can fall back to a valid
cache after malformed live data. Both Settings refresh controls report live,
saved-list and skipped results while preserving saved curation.
Refresh tickets order attempts within one Main process; native provider cache
files remain shared evidence. Cross-process cache ordering and native model
availability are not established by these controlled tests.

The interrupted extraction's equivalence check compared served groups across
Goose/Umans/Dream toggles before the cache-ordering repairs; it does not prove
equivalence of the intentionally changed freshness/error behavior. Five new
regressions failed against that interrupted implementation. Independent inline
review `5b4adda6-0631-47ac-894d-585a87ead34a` found three more defects; all three
were reproduced with failing tests and fixed. Its input covered the owner,
discovery tests and Codex adapter diff, not Main's complete lifespan or routes.
Review `b6f08c65-c252-4c5f-b738-f9aed99d0ad2` had no structured file reader and
read zero files; it supplied no source assurance. This is a concrete capability
observation for Package 4, not a diagnosis of private-local failures.

Verification used `C:\Python314\python.exe tools/check.py` from the live checkout,
including its preserved unrelated edits. Evidence directories below are under
`%TEMP%/loom-check-evidence-`:

- `test --suite providers --timeout 900 -- -rs --tb=short`, outside the sandbox:
  **477 passed, 2 skipped**, two dependency deprecation warnings (`x9c_8s07`).
  Skips: unavailable symlink creation and the opt-in live OpenRouter catalog.
  The earlier sandboxed final-source run (`4aae9nuk`) had 476 passes and one
  process-tree cancellation timeout; that case passed outside the sandbox
  (`jmu5oydm`) and in the full provider rerun. Discovery has 13 controlled cases;
  the real Settings/browser picker file has five cases, including both refresh
  controls and saved curation through refresh.
- `test --suite providers --suite interface --timeout 180 -- -k
  'settings_refresh_reports_saved or test_frontend_modules' --tb=short`:
  **6 Python and 17 Node cases passed** (`1f22xmw2`).
- The broader `test --suite providers --suite lifecycle --suite storage
  --suite contracts --timeout 2400 -- -rs --tb=short` started before the last
  review corrections: **1334 passed, 8 failed, 6 skipped, 1 teardown error**
  (`vig927bi`). This is not an integrated pass. Seven failures involved
  sandbox-denied disposable process cleanup; the eighth was the controlled
  Gemini interrupt/next-Send browser timeout. All eight Stop/next-Send cases
  and the runner timeout case passed in the outside-sandbox retry (`u3qc41q8`),
  which still recorded the separate Admin fixture teardown error. The browser
  timeout's cause is unproven; one retry does not establish a reliability rate.
- The teardown error reproduced outside the sandbox: an Admin test replaced
  the shared `asyncio.create_task` through DB cleanup. Its scheduling mock now
  uses a bounded monkeypatch context, restoring real named tasks before teardown.
  `test --suite lifecycle --timeout 120 -- -k test_admin_instance_lifecycle
  --tb=short`: **25 passed** (`4h4xu54v`). A final lifecycle/contracts selection
  of that exact Admin case and the runner descendant-timeout case passed
  **2/2** (`4u00z9ko`). `test --suite lifecycle --timeout 300 -- -k
  test_application_services --tb=short` also passed **14/14** (`h9p903c1`).
- The eight newly reproduced discovery defects retain failing controls in
  `ufs58y7m` (five) and `ixvcieiv` (three). Final owner/cache regressions plus
  the ordinary-turn cache case passed **14/14** (`qi1fj535`). Audit, syntax
  and staged whitespace checks passed. Git's sandbox ignore-file access warning
  remains non-fatal. No assertions or timing limits were relaxed.

No modeled policy/coordination transition, permission boundary or host
lifecycle control changed; no formal oracle or full acceptance preflight is
claimed for this extraction. Provider/device/focus evidence remains open.

Entry-point composition (structure workstream, not a numbered package), historical
checkpoint `6dc98d5`, 2026-10-30: `admin_server.py` had 15 HTTP route decorators
in 1,773 lines. This slice moved 18 registrations (17 HTTP and one WebSocket) and their implementation
from the 2,971-line checkpoint into four focused owners:

- `admin_dream.DreamService`: sidecar controls, memory sampling, launch/idle
  state and watcher task. Admin lifespan cancels and drains this watcher without
  stopping sidecars. Starting outside an event loop no longer disables future
  watcher creation. Config and shared child-process registry resolve live.
- `admin_classroom.ClassroomService`: fixed FacultyOps controller calls and
  their serialization lock.
- `admin_diagnostics.DiagnosticsService`: disk and machine reports.
- `admin_terminal.TerminalService`: existing socket terminal and ttyd controls.
  The parent ttyd log handle now closes after spawn, including a failed spawn.

Diagnostics/terminal paths use `exo.paths.ROOT`; certificates, executables and
logs remain in the checkout. Existing endpoint names are bound aliases to the
same mounted methods. The served Admin app still has 86 HTTP registrations and
one socket; an import-only comparison against the preceding source produced an
identical complete OpenAPI schema (80 paths). No new host was launched for it.

Independent source review `28df973e-3768-4b5e-8ff3-a662689408ed` compared all
37 moved functions and 18 registrations and found no extraction regression.
Its snapshot preceded the ttyd log-handle fix. Parent tests verify checkout
roots, mounted HTTP responses, config rebinding, concurrent Dream launch,
unload order, watcher drain/recreation, classroom serialization/errors, ttyd
argv/logs and socket cleanup. The review identified two pre-existing issues
still open: blocking pipe reads in the legacy socket terminal and healthy
status polling resetting Dream's activity timestamp. Its static assessment is
not evidence of native or physical-device behavior.

At that checkpoint the remaining Admin groups were Claude OAuth tools (four
routes), llama lifecycle and command/config helpers (five), database switching (one), instance actions
(three), and Admin shutdown/restart (two), plus their process-lifetime owners.
Main remains at 152 route decorators in 9,092 lines. The original work packages
and integrated release-candidate gate above remain open; this structural slice
does not replace them. The earlier interface run overlapped source changes and
does not certify this checkpoint.

Validation for this service extraction used `C:\Python314\python.exe
tools/check.py` and isolated fixtures. Evidence directory suffixes below are
under `%TEMP%/loom-check-evidence-`:

- `audit` and `syntax`: passed; 560 source files parsed/checked. Staged
  whitespace checks passed. The sandbox's global Git ignore-file warning was
  non-fatal.
- `test --suite interface --timeout 240 -- -k
  'test_admin_service_routes or test_admin_responsiveness' --tb=short`:
  24 Python cases and 17 Node cases passed (`98gwiv4g`). The initial run
  (`bfvbx7cw`) had 21 passes and three failures: two fixture mistakes (missing
  timeout exception in the fake asyncio surface and a DB sharing the disk-list
  fixture directory), and the pre-existing ttyd log-handle leak. The fixtures
  were corrected and the leak fixed without relaxing assertions.
- `test --suite interface --suite lifecycle --suite extensions --timeout 1200
  -- -k 'admin or service_extension_boundary' -rs --tb=short`: 176 Python cases
  and 20 Node cases passed, no skips (`0c64_khm`). This is the Admin selection,
  not the full interface/lifecycle/extensions suites.
- `test --suite storage --suite contracts --timeout 900 -- -rs --tb=short`:
  sandboxed run `3_5j1th9` recorded 313 passes and two failures: workspace
  directory enumeration returned HTTP 400, and disposable timeout cleanup
  reported OS access denied. A targeted outside-sandbox directory check passed
  (`r553v_26`), then the complete outside-sandbox rerun passed 315 cases with
  no skips and two dependency deprecation warnings (`obkq7gsa`). The earlier
  disposable descendant was separately confirmed gone.

No modeled policy/coordination transition changed. No proof rebuild, full
release acceptance, native sidecar exercise, phone/portal run or physical
this-host focus check is claimed for this slice. Existing unrelated changes in
`tests/test_followup_continuity_browser.py` and `tools/preflight_restart.py`
were preserved outside the commit.

Active Main/Admin and sidecars are never test fixtures. Activation and any
required live reload remain human-controlled. Preserve unrelated changes and
private evidence throughout this execution plan.

## Admin route and process ownership milestone

2026-10-30, implementation `cdf9df6`: Admin is now 568 lines with no root route
decorators, down from 1,773 lines and 15 decorators at the preceding checkpoint.
The remaining groups listed above are implemented in focused owners:

- `admin_claude_auth.ClaudeAuthService` owns OAuth login/process/reader state,
  serialized nonblocking probes and shutdown cleanup.
- `admin_llama.LlamaService` owns all nine existing llama/VRAM routes, live
  config/model lookup and command planning. Start preserves a tracked process
  still warming up instead of launching a duplicate.
- `admin_processes.AdminProcessService` owns exact PID/create-time discovery,
  lifecycle locks/timeouts, instance actions and Admin restart state/helper.
  Both restart launch paths explicitly use the root `admin_server.py`.
- `admin_database.DatabaseSelectionService` owns existing database-selection
  persistence and optional restart. Existing response/path semantics remain.
- `admin_sidecar_process.SidecarLauncher` owns common windowless launches and
  scoped parent log handles. Failed instance launches also close their log.

Root retains composition, shared instance/process registries, CORS, transports,
registry reconciliation, bootstrap and compatibility method aliases. Services
receive explicit dependencies; they do not import the root to recover state.
Tests now patch actual owners. No existing test functions were removed.
All 86 HTTP and one WebSocket registrations match the previous app. The 80
OpenAPI path contracts match after excluding four OAuth method descriptions.

Independent reviews `7d92049e`, `02da05db` and `9ab8de9e` covered the moved
ownership and follow-up fixes. They exposed OAuth cleanup/cancellation defects
and a misplaced parent test assertion. Parent reproduced and corrected them:
reader cleanup now has bounded failure when inherited stdout remains open,
retains unresolved ownership, and avoids closing a stream under a live reader.
Cancelled executor-queued probes cannot later invoke the runner; probes already
running remain tracked through their subprocess timeout. The valid explicit
restart-script override assertion was preserved; the checkout-path assertion
now belongs to the route test. Final narrow source review found no further
concrete defect. Source review is supplementary evidence, not acceptance.

Fake-process negative controls demonstrated duplicate llama Start, the initial
OAuth cleanup hang and the executor-queue cancellation defect before their fixes.
Mounted ASGI and controlled process/thread cases exercise the corrected owners.
Real native Claude login/descendant EOF and sidecar behavior remain unverified.
Legacy broad sidecar taskkill, blocking terminal pipe reads and Dream status
polling affecting activity remain separate open issues.

Validation used `C:\Python314\python.exe tools/check.py`; suffixes refer to
`%TEMP%/loom-check-evidence-`:

- `audit`, `syntax` (566 files) and staged whitespace checks passed.
- `test --suite interface --suite lifecycle --suite extensions --timeout 1200
  -- -k 'admin or service_extension_boundary' -rs --tb=short`: **221 passed**,
  no skips (`aizc9d89`). The preceding run had 219 passes and the misplaced
  assertion failure (`rb217ckt`); the failure was corrected, not excluded.
- `test --suite storage --suite contracts --timeout 900 -- -rs --tb=short`:
  **315 passed**, no skips, two dependency deprecation warnings (`7ltmeyp9`).
  This run preceded the final OAuth-only correction; the final Admin selection
  includes all 33 OAuth cases.
- `test --suite interface --suite extensions --timeout 120 -- -k
  test_frontend_modules --tb=short`: **4 Python and 20 Node cases passed**
  (`na07v8dv`), reconciling Node results after loss of the tool session.
- Import-only route/OpenAPI comparisons and all three negative controls passed.
  These checks used no host lifecycle action or native provider.

The isolated lifecycle acceptance preflight is the next frozen-source gate;
these suite selections do not claim that gate passed. No modeled transition or
permission policy changed, so this ownership extraction requires no new oracle.
Its first run (`%TEMP%/loom-check-acceptance-u0gur72n/lifecycle`) stopped after
core: **789 passed, one failed**, no skips. The child-effort route fixture
requested a model absent from the catalog it encountered, so admission rejected
the positive case before effort validation. The fixture now supplies explicit
Claude and Codex catalog rows while retaining the real model/effort guards,
route, supervisor and database. It also asserts the rejection actually names
effort, plus model identity and unchanged run count. All 16 child-effort cases
passed (`n6_7dotf`).

## Lifecycle browser reconciliation and Main HTTP route composition milestone

2026-10-30: A second isolated lifecycle preflight (`%TEMP%/loom-check-acceptance-pesy4ou3/lifecycle`)
passed core (**790 passed, 0 failed**) and ran the browser stage (**72 passed, 2 failed**
before interruption):

- `test_fullstack_queue_isolation.py::test_real_browser_can_cancel_visible_prelaunch_without_losing_prompt`:
  reproduced deterministically. When a conversation's `cc_model` was a bare Codex
  or Antigravity slug (`gpt-5.6-sol`) while `model_catalog.json` stored the
  canonical selector as `codex:gpt-5.6-sol`, `exo.runtime.subagent_models.validate_subagent_request`
  rejected inherited child spawns because `_find_catalog_entry` only matched exact
  raw values. `_find_catalog_entry` now also checks `<harness>:<model>` for
  `codex` and `gemini` when no exact catalog row matches, while still rejecting
  cross-harness bare slugs unless `requested_harness` is explicit. Added unit
  and route regressions in `tests/test_subagent_model_validation.py` and updated
  `tests/test_child_effort.py`; all **27 cases** across `test_subagent_model_validation.py`,
  `test_child_effort.py` and the real-browser prelaunch cancel test passed (`job02vm1`).
- `test_mobile_landing_browser.py::test_http_lands_answer_when_every_replacement_socket_fails`
  and `test_exoloom_mobile_browser.py`: `mobile_browser` in `test_exoloom_mobile_browser.py`
  now routes `**/api/provider-usage` to an empty stub (matching `activity_browser`)
  and waits for `!document.body.classList.contains('app-booting')` before `networkidle`
  so initial `openExoHomeChat()` settles deterministically. Isolated full-file
  browser verification passed **10/10** in `test_mobile_landing_browser.py` (280.10s)
  and **13/13** in `test_exoloom_mobile_browser.py` (434.08s).

Main HTTP route composition also advanced from 9,092 lines and 152 route decorators
to **7,853 lines and 82 route decorators** (202 mounted routes, 151 OpenAPI paths
unchanged) by extracting five cohesive route domains into `exo/web/`:

- `exo.web.canvas_routes` (`create_canvas_router`, 15 route decorators): Canvas
  toggle/share/list/revision/static file serving, SPA `/` and `/search` entry
  points, `/{slug}` direct-access wrapper, `/api/health`, `/api/server-status/{target}`,
  `/api/admin-status`, and Bluesky XRPC/token routes plus `CANVAS_CLAUDE_MD`.
- `exo.web.search_routes` (`create_search_router`, 14 route decorators):
  conversation and message search, Search Space workspace catalog/policy/index/query/retrieve/session
  routes, and capability-gated `/api/history/{tool}` routes with per-request
  `search_index_fn` and `search_source_id_fn` injection.
- `exo.web.bookmark_state_routes` (`create_bookmark_state_router`, 20 route
  decorators): bookmarks, agent notification dismissals, branch pins, state
  schemas/cards/scoped mutations/branch-state/auto-seeding, and backstage
  conversation creation.
- `exo.web.transfer_routes` (`create_transfer_router`, 9 route decorators):
  conversation/character/persona/lore JSON and Markdown export/import and
  `/api/upload`.
- `exo.web.skill_module_routes` (`create_skill_module_router`, 9 route decorators):
  `/api/skills`, `/api/cc-hooks`, `/api/codex-diagnostics`, `/api/modules`
  list/sync/toggle, and custom user skill CRUD.

All five routers receive explicit dependencies without importing `server`, and
`server.py` re-exports original endpoint function names via `endpoint_for`.
Updated `_describe_preflight_gates()` in `tests/test_operator_parity.py` to
inspect `exo/generation/claude_turn.py` (where `_handle_claude_generation`'s
image-describe pre-flight gates moved) alongside `server.py`.
Validation via `C:\Python314\python.exe tools/check.py`:

- `audit` and `syntax` (571 source files) passed.
- `test --suite storage --timeout 180 -- -rs --tb=short`: **202 passed, 0 failed** (`2zzj0icl`).
- `test --suite search --suite interface --suite extensions --timeout 300 -- -k
  '(test_search_space or test_search_history or test_search_policy or test_canvas_contract
  or test_canvas_links or test_branch_sidebar_routes or test_message_pins_notifications
  or test_operator_parity) and not browser' -rs --tb=short`: **168 Python + 20 Node passed, 0 failed** (`gln468k3`).

## Main HTTP route completion and helper modularization milestone

2026-10-30, implementation checkpoint following `d5be41f`: Main HTTP route
composition is now complete (`177 → 1` route decorators in `server.py`, retaining
only `@app.websocket("/ws/{conv_id}")`), and four cohesive helper subsystems
have moved into `exo/` owners, reducing `server.py` from **7,853 lines to 4,262
lines** while preserving all **202 mounted routes** and **151 OpenAPI paths**:

- `exo.web.supervision_agent_routes` (`create_supervision_agent_router`, 19
  routes): `/shutdown`, `/api/generations`, `/api/build-identity`,
  `/api/admin/supervision`, `/api/admin/permissions/{request_id}`, context-retrieval
  routes, `/api/agent-models`, `/api/conversations/{conv_id}/agent-runs`,
  `/api/agent-runs/{run_id}*`, `/api/admin/agent-runs/{run_id}/{action}`,
  `/api/generations/{draft_msg_id}/kill`, and `/api/debug/*`.
- `exo.web.hook_item_routes` (`create_hook_item_router`, 7 routes):
  `/api/conversations/{conv_id}/permission-rules` GET/DELETE,
  `/api/chat-items/publish`, `/api/chat-items/{item_id}/file`,
  `/api/cc-permission`, `/api/cc-tool-start`, and `/api/cc-tool-result`.
- `exo.web.settings_model_routes` (`create_settings_model_router`, 25 routes):
  `/api/local/*`, `/api/models-config`, `/api/disk-models`,
  `/api/update-model-ids`, `/api/config`, `/api/visual-settings`,
  `/api/openrouter/*`, `/api/provider-usage`, `/api/models/openrouter`,
  `/api/cc-models*`, `/api/model-registry.js`, `/api/goose/diagnostics`, and
  `/api/llama/models`.
- `exo.web.conversation_tree_routes` (`create_conversation_tree_router`,
  `GREEK`, `_compute_branch_names`, 30 routes): conversation CRUD,
  `/api/casual-chats`, `/api/conversations/{conv_id}/codex-goal`,
  `/api/conversations/{conv_id}/weave/*`, `/tree`, `/map`, message PUT/DELETE/POST,
  branch GET/switch, threads/cursors, generation-queue GET/resume,
  siblings/children, regenerate, stop, redescribe, and fork.
- `exo.permissions.shell_policy`: pure shell/command tokenization, git destructive
  and read-only classification, PowerShell and bare-binary path checks, and
  Goose ACP permission target extraction.
- `exo.generation.compaction`: Claude `/compact` handoff, background marker
  summary patching, manual context checkpoints, and fresh-context handoff
  preparation with keyword-only collaborator injection (`ws_send_fn`,
  `update_gen_snapshot_fn`, `spawn_named_task_fn`, `build_history_prompt_fn`).
- `exo.generation.turn_prompts`: error normalization, image path parsing, Claude
  Code result/failure formatting, history replay prompt construction, Goose
  attachment preparation, and ACP permission feedback.
- `exo.runtime.model_routing`: selector-to-harness classification, Umans mode
  gating, Dream shim process launch, operator profile/lockdown inspection, and
  per-turn model attestation persistence/broadcasting with keyword-only overrides.

Validation via `C:\Python314\python.exe tools/check.py`:

- `audit` and `syntax` (579 source files) passed.
- `test --suite storage --suite contracts --timeout 360 -- -rs --tb=short`:
  **315 passed, 0 failed** (`l67rgj2b`).
- `test --suite permissions --timeout 360 -- -rs --tb=short`: **417 passed, 0 failed** (`3ltece6i`).
- `test --suite continuity --suite providers --suite lifecycle --timeout 360 -- -k "(test_recovery_budget or test_turn_context_recovery or test_context_manual or test_context_runtime or test_codex_completion_recheck or test_claude_prompt_transport or test_goose_acp or test_dream_claude_routing or test_anthropic_dream_router or test_model_attestation or test_umans_mode_whitelist or test_subagent_model_validation or test_child_effort or test_turn_start_timing or test_server_shutdown_lifecycle or test_run_ownership) and not browser" -rs --tb=short`:
  **337 passed, 0 failed** (`biayajq3`).

Main's generation/admission, queue and child state owners and a complete
frozen-source lifecycle acceptance preflight remain the next gates. Unrelated
working-tree changes in `tests/test_followup_continuity_browser.py` and
`tools/preflight_restart.py` are preserved outside this checkpoint.

## Turn lifecycle, WS transport and child/permission helper milestone

2026-10-31, implementation checkpoint `3c105b9` (concern 4). Main fell from
4,262 to 2,352 lines. Six helper owners now hold former `server.py` bodies:

- `exo.runtime.turn_lifecycle`: lane occupancy, Stop/cancel/interrupt
  resolution, queue-target resolution, lease-bound draft creation, timing and
  deferred provider-exit teardown.
- `exo.web.ws_transport`: envelope delivery, explicit run and cursor
  subscriptions, live generation snapshots and global notifications.
- `exo.runtime.child_launch`, `exo.runtime.model_config_helpers`,
  `exo.runtime.process_reconcile` and `exo.permissions.bridge`.

This is a structural step, not closure. `server.py` keeps call-time delegators
that pass root registries (`_active_generations`, `_generation_snapshots`,
`_active_websockets`, the router and sequencer) by keyword, so test patches of
`server` globals still intercept. Per the Decisions section, these proxies do
not yet count as moving state into real owners.

Validation on the checkpoint source: `audit` and `syntax` (585 files) passed;
`permissions` 417 passed; `contracts` 113 passed; `lifecycle` 603 passed and 4
skipped in one run, and 602 passed with 1 failure in a second run that
overlapped a duplicate suite. That failure,
`test_turn_workspace_preparation.py::test_repeated_cancellation_settles_worker_and_observes_failure[OSError-True]`,
does not import `server` and passed 6/6 in isolation. Treat it as a
load-sensitive thread-timing flake, still open. `interface` gave 505 passed,
1 skipped and 1 failed:
`test_tree_send_static.py` searched only `server.py` for delivery code that
moved. Its source list now includes the new owners, it asserts Main injects the
live router (`event_router=_event_router`), and it passes, but the full
`interface` suite was not rerun after that test change.

Next gates: the remaining suites, formal proofs and
`acceptance lifecycle permission` on this source, then a single generation
state owner that replaces root registry forwarding.

## Generation state owner milestone

2026-10-31 (concern 4). Baseline gates on `cb26d4c` finished first and passed:
`formal coordination` (proofs compiled, oracles match) and
`acceptance lifecycle permission` (core 790, browser 72, continuity 230,
permission offline 297; `passed` and `source_unchanged` true). With the earlier
runs, every maintained non-native suite passed on that source.

`exo.runtime.generation_state.GenerationState` now owns the fifteen former
Main registries: active generation tasks, the generation counter, Claude/Goose
processes, sockets, event router and sequencer, stream state, pending hook
permissions, branch auto-approvals, session permission rules, live and recent
snapshots and the queued-dispatch lock. `server.py` reads
`_generation_state.<field>` at call time (105 sites). The legacy
`server._name` attributes are data descriptors on the module class, so the
132 test replacement sites and all mutation sites reach the live state; the
names are absent from the module namespace, and a tokenizer test fails on any
bare-name read reintroduced into `server.py`. The admission lock and
application tasks remain lifespan/admission concerns outside this owner, and
exo helper signatures still take registries by keyword.

Validation on the working tree (commit `224ae91` plus this change): `audit`
and `syntax` (588 files) passed; `lifecycle` 609 passed, 4 skipped (603 + six
new `test_generation_state.py` cases; skips unchanged); `permissions` 417;
`contracts` 113; `continuity` 422; `providers` 491, 2 skipped; `storage` 202;
`extensions` 147; `search` 44; `roleplay` 45; `acceptance lifecycle
permission` core 790, browser 72, continuity 230, permission offline 297 with
`passed` and `source_unchanged` true. `interface` gave 505 passed, 1 skipped,
1 failed: `test_tree_send_static.py` asserted the old
`event_router=_event_router,` spelling. It now asserts
`event_router=_generation_state.event_router,` and that file passes; the full
`interface` suite was not rerun after the one-line test change.

Next gates: narrow helper signatures to take the state owner instead of
individual registries, then the queue/admission and child state owners.

## Model cache and application state owners milestone

2026-10-31 (concern 4). Gates on `d15b65a` first: `formal coordination`
passed (proofs compiled, oracles match); `interface` gave 505 passed,
1 skipped, 1 failed. The failure,
`test_regeneration_user_workflow.py::test_mobile_rerun_streams_reloads_returns_from_focus_and_lands`,
counted the regenerated message twice after a mobile reload. It passed in the
previous `interface` run and in six isolated reruns (three on `d15b65a`, three
on `ef5c284`), so it is recorded as flaky, not fixed. The likely cause is a
reload-deduplication race; it was not diagnosed.

Signature narrowing was skipped: the helpers already take explicit keyword
collaborators, and passing a whole owner would widen what each one can touch.
Instead the remaining rebound module globals moved to owners:

- `3d54555`: `exo.runtime.model_config_helpers.ModelCacheState` owns the
  local, vision and all-engines lists and the all-engines refresh lock. The
  descriptor installer moved to `exo.runtime.state_aliases` so every owner
  shares it; installs compose and refuse double aliases. The unread
  `_VISION_MODEL_CACHE` global was removed. `test_generation_state.py` became
  `test_state_owners.py`, and its alias and bare-name guards cover every owner.
- `ef5c284`: `exo.runtime.application_state.ApplicationState` owns the
  auxiliary task set and shutdown flag, the launch admission lock, the child
  supervisor and the uvicorn handle. `server.py` no longer has `global`
  statements for runtime state.

Validation on `ef5c284`: `audit` and `syntax` (589 files) passed; `lifecycle`
617 passed, 4 skipped (skips unchanged); `interface` 506 passed, 1 skipped;
`continuity` 422; `providers` 491, 2 skipped; `permissions` 417; `storage`
202; `extensions` 147; `contracts` 113; `roleplay` 45; `search` 44;
`formal coordination` passed (oracles match); `acceptance lifecycle
permission` core 790, browser 72, continuity 230, permission offline 297 with
`passed` and `source_unchanged` true.

Next gates: fix the flaky mobile rerun test, then the queue and child state
that `generation_dispatch` and `child_launch` still receive as loose keywords.
