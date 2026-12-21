# Loom refactor research and proposed working practice

Research checkpoint: 2026-10-27. This is a proposal, not a completion claim or
an instruction to change running hosts. The objective is dependable Loom
behavior and clearer ownership, with user-curated model pickers as the one new
product feature. Existing uncommitted work remains outside this checkpoint.

Continuation: the [whole-system scope ledger](REFACTOR_SCOPE_LEDGER.md) and
[Main/Admin ownership map](ROOT_OWNERSHIP_MAP.md) extend this initial research.
The ledger supersedes this document's provisional model-first work ordering;
all original reliability and architecture workstreams remain in scope.

## Findings that change the approach

- The live `server.py` has 14,692 lines and 400 top-level definitions;
  `admin_server.py` has 3,653 lines and 140. Ordinary AST inspection gives these
  counts. `_handle_claude_generation` alone spans lines 10967-12722. Splitting
  files without transferring state and dependency ownership would preserve the
  difficult part of the design.
- There is already useful behavior coverage. The
  [coverage audit](../TEST_COVERAGE_AUDIT.md) distinguishes real browser/server
  behavior from substituted adapters, intercepted launches and direct database
  completion. Preserve those useful tests and make their claims precise.
- Disconnected Stop currently returns before sending anything:
  `static/chat.js:3389`. This is a verified limitation; it does not explain all
  reported mobile failures. Recovery and cancellation need separate scenarios.
- Foreground recovery has conflicting authentication handling:
  `_probeWSOnResume` returns for `_authExpired` (`static/chat.js:706`), but
  `_recoverForegroundConnection` (`:3985`) can call `connectWebSocket` for
  the same expired, closed socket. Both register focus/visibility/pageshow
  listeners. A Node VM probe executing the actual function source recorded
  zero reconnects in the former and one in the latter; hidden/CONNECTING
  negative controls prevented the latter reconnect. This proves the local
  handler discrepancy, not a physical-device failure or an auth bypass.
- Snapshot finalization runs inside the generation wrapper's `finally`, before
  ordinary lease release (`server.py:8524`, `server.py:9036`,
  `server.py:9127`). `finalize_workspace_snapshot` re-enumerates the workspace
  and calls `_collect_files` without a deadline
  (`exo/workspace/workspace_safety.py:640`, `:657`). This is a concrete possible
  source of next-turn delay, not a measured diagnosis of the reported waits.
- Snapshot capture is also awaited before launch (`server.py:8455`). A soft
  deadline can produce partial coverage; timeout/abandonment takes the explicit
  no-recovery path (`server.py:8470`). Do not describe these as equivalent.
- This research observed two non-sensitive Codex children unable to read local
  source. They reported no structured file-reading tools, while their declared
  read-only access and task prohibited shell execution. The production guard
  intentionally rejects read-only execution (`exo/runtime/agent_access.py:171`).
  This is evidence of a task/tool-capability mismatch in these runs, not a
  sensitive-local failure-rate estimate or grounds to broaden access.
- Existing adversarial review checks identity, scope, successful file reads and
  source hashes (`tools/adversarial_review.py:26`, `:111`, `:140`). Its read
  evidence records paths rather than read ranges. A synthetic event probe with
  one-line reads of the diff and a declared 10,000-line source file produced
  `reviewed_clean` and `passed=true`. The probe used invented events and model
  metadata, no provider. This establishes a coverage-assessment gap, not a
  successful native review or a demonstrated production exploit.

## Dependency direction and extraction rules

Keep root launch entry points compatible. They should eventually compose the
application, connect services, register routes and own application lifespan.
Implementation modules must not import a running `server` or `admin_server`
module to recover their old globals.

Proposed direction:

```text
server.py / admin_server.py: composition and lifespan
    -> exo.web: routers, request/auth/response translation
    -> subsystem services: model discovery, runtime, workspace, metrics
    -> existing adapters, repositories and pure decision functions
```

Services receive their real dependencies explicitly: configuration access,
database operations, event publication, provider functions and clocks where
needed. Introduce a small typed dependency object only where several operations
actually share it. Avoid a giant context containing every old global, wildcard
re-exports, module proxies, `sys.modules` aliases and lazy imports back into the
root server.

One authoritative object must own each mutable cache, lock, pending-request map
and task registry. Move its lifespan with its consumers. An alias assignment is
not shared ownership when either module later rebinds it. Request tasks and
event-loop-bound locks must not survive across isolated application lifespans.

Before an extraction, enumerate real callers and test patches. Update patches
at the point where the new implementation looks up its dependencies. Add at
least one route-level observation showing the patched boundary was reached;
passing old tests with a now-irrelevant patch is insufficient evidence.

An AST scan of recognizable `setattr`/string patch calls found 82 core test
files patching `server`/`admin_server`. Frequent targets include
`server._generation_snapshots` (28), `server._ws_send` (28),
`server._pending_hook_permissions` (23) and `server._handle_generation` (19).
This count excludes unresolved aliases and dynamic targets. There are also
real imports back into `server` in `exo/context/context_preparation.py:155`
and `:266`, for teardown and provider clients. Replace those dependencies
explicitly when extracting their owners; moving files alone leaves this cycle.

## Proposed order of work

| Slice | Existing seam | Proposed ownership and completion evidence |
| --- | --- | --- |
| Model discovery and picker projection | `server.py:6184` through refresh at `:6640`; `exo/core/model_registry.py` already owns metadata/routing | Separate a provider discovery/cache service from pure picker projection. Preserve refresh responses, selectors, provider gates and explicit selection. Exercise actual routes and rendered selectors. |
| Curated picker feature | Main model endpoints, Admin relay at `admin_server.py:3134`, `static/model-registry.js`, `static/ui/model-controls.js` | Add presentation preferences over resolved selectors; keep launch identity in the registry. Verify reload, persistence, stale discovery and pending Send races. |
| Read-only Admin projections | Status, usage and supervision routes; existing `exo/metrics` and `exo/web` packages | Extract focused services/routers with an injected instance relay. Preserve authentication, exact target instance and failure responses; verify with disposable Main/Admin fixtures. |
| Workspace preparation/reporting | `server.py:8376`; existing `exo/workspace/workspace_safety.py` | Extract orchestration only after stage timing and cancellation scenarios. Preserve before-images, honest coverage, worker abandonment and report/run attribution. |
| Run admission, queue and provider dispatch | `server.py:9024`, `:9299`; existing coordination reducer and event router | Defer until real route/queue/exit scenarios exist. Keep exact run/thread/cursor identity and release-after-exit behavior; run relevant proofs and acceptance. |
| Permission transport and child orchestration | `server.py:545`, `:7125`; existing access, supervisor and policy modules | Move after dependency/authority ownership is explicit. Preserve disclosure, grant scope, native approval routing and lifecycle distinctions. |

This ordering is risk-based, not a promise that all model code forms one easy
extraction. Each slice should finish in a focused local commit, with a small
reviewable diff. Do not mix a mechanical move with changes to queue semantics,
snapshot safety, permission authority or provider session behavior.

For the first model slice, inventory local discovery (`server.py:3449`), CC
groups/caches and refresh, registry-backed projections, and startup/background
refresh callers before moving anything. Proposed modules are
`exo/providers/model_discovery.py` for provider calls/cache ownership,
`exo/core/model_picker.py` for pure presentation projection, and
`exo/web/model_routes.py` for HTTP translation. These paths are proposals, not
existing components. Keep settings persistence, catalog routing and launch
dispatch stable in that commit; add curation in a following commit.

Other seams worth retaining in the backlog are the Canvas guidance constant,
Admin llama command construction and diagnostics, and the cron scheduler.
Cron has its own persistence but also calls the root background-task owner
(`server.py:1473`); it is not independent of lifespan. A core-test search found
only `_cron_init_db` substitution in a lifespan test, not the route coverage
claimed by one reviewer. Do not choose it as a supposedly already-covered
first extraction. Admin command builders must receive the checkout root
explicitly: moving their `Path(__file__).parent` calculations would otherwise
change model configuration, executable and template resolution.

## MCP, headless operation and Windows review

Retain current MCP registration, attachment and workspace-access features.
Review them as a capability matrix per harness and role: requested tools,
actually loaded tools, allowed workspace paths, approved effects, connection
failure behavior and native session reuse. Include registered extensions in
that matrix. A configured server name does not prove a ready or usable tool.

Audit headless launch behavior separately from model quality: instruction
injection, workspace discovery, MCP loading, native approvals, terminal-result
format and eventual provider exit. Do not introduce persistent harness
processes as a startup shortcut without a separate native-session design.

For this-host, expand launch inspection to actual tool/extension/test subprocess
paths and inspect effective flags at representative launch boundaries. The
current source guard covers selected core/tools paths and can accept a marker
elsewhere in the enclosing function
(`tests/test_background_process_windows.py:22`, `:47`). Four launch calls in
`tools/adversarial_review.py` lack explicit no-window flags (`:31`, `:58`,
`:63`, `:221`). These are audit findings; none identifies the popup the user
actually observed. Keep desktop observation as separate evidence.

## User-curated models: proposed behavior

Maintain three separate inputs: shipped catalog, provider discovery results,
and user presentation preferences. Discovery updates availability and metadata;
it must not erase hide/order/group choices or resurrect explicitly removed
OpenRouter entries. Existing OpenRouter catalog editing is a separate capability
(`server.py:6184`, `:6240`), not a complete picker-curation implementation.
Its current removal authority is `model_overrides.json`'s `hidden` IDs and
`_compose_openrouter` (`exo/core/model_registry.py:195`, `:256`). Keep those
catalog removals in their existing store and require explicit catalog restoration
to clear them. Picker visibility preferences must not clear those records.

Use stable canonical selectors that preserve the harness/route distinction.
Labels and section headings are presentation. The same provider model through
two harnesses may be two deliberate launch choices. A custom heading cannot
change routing, permissions, context limits or attestation.

A minimal proposed preference record has a schema version, revision, ordered
sections with stable IDs/titles/selector references, and a hidden-selector set.
Validate types, size limits, duplicate membership and known supported routes.
Preserve missing selector references as dormant preferences instead of deleting
them on a failed discovery. Unknown references never become executable routes.
Adding an unknown model still uses the existing validated catalog mechanism.

Discovery results need explicit complete/partial/failed outcomes, freshness and
request ordering. Only a successful complete result may establish absence for
the source it owns. Failed or partial discovery preserves last-known metadata
with an uncertainty indicator; it does not prove removal. An older completion
cannot overwrite a later accepted refresh. Stale metadata never authorizes a
disabled route or silently changes existing launch/permission gates.

With no saved preferences, preserve the existing picker. Once curated, show
newly discovered, unassigned models in the Settings editor for selection; do
not silently rearrange the user's picker. Permit custom headings and ordering
within/across the available harness sections without removing route labels.
If curation leaves no selectable entries, preserve active existing selections
and show an explicit empty-picker recovery action in new conversations; do not
quietly choose an arbitrary hidden model.

Keep an already selected hidden model visible as the current selection until
the user chooses another. Hiding a selector is a presentation choice, not
revocation. Distinguish hidden, temporarily unavailable, removed and disabled
provider states. An unavailable selection needs an explicit error or choice;
never silently substitute a different model.

Freeze the submitted model/harness/effort in the launch operation. An in-flight
refresh cannot rewrite that operation or an explicit subsequent user choice.
Also define the resolution point: persist a resolved route/backend/model
descriptor at admission, including for queued work. If later catalog changes
materially alter that resolution, preserve the admitted identity or reject the
change explicitly rather than silently reroute. Recheck current permission and
provider-enable gates before execution. The implementation must first examine
existing admitted/queued payloads to avoid creating a second identity owner.
Reconcile the editor and all picker surfaces from one projection, including new
conversation, branch controls and any child model selection that shares it.

Proposed persistence: external state through `exo/core/exo_state.py`, scoped to
the target instance rather than the project checkout. Choose and document the
instance namespace before implementation; current state-root reuse alone does
not establish per-instance isolation. Main owns validation and writes; Admin
relays to the selected instance using existing authority. Use atomic writes
and revision comparison so two editors cannot silently overwrite each other.
Serialize the whole read/compare/write operation in the owning Main process;
atomic replacement alone is insufficient. If the chosen namespace has multiple
process writers, use cross-process transaction/locking or reject the second
writer. Return a conflict that preserves the losing editor's unsaved draft.
Include simultaneous save, failed/partial/out-of-order discovery, and
remove-refresh-restart-rediscovery scenarios in acceptance.

## Acceptance must follow the user action

For each bug, record the trigger, expected observable result, independently
observed wrong result, affected invariant and the exact substituted boundaries.
For a regression scenario, deliberately break the relevant behavior once and
verify that the scenario fails for that reason. Remove the deliberate break
before committing; do not weaken assertions to recover a pass.

| Workflow | Required observable evidence | Separate evidence still needed |
| --- | --- | --- |
| Mobile completion during disconnect | Real served UI submits through the production route; controlled provider streams; socket drops; provider completes; HTTP/WS reconciliation and reload show one persisted answer, same branch, retained unsent draft and model; invocation count stays one | Physical background/lock/refocus and Wi-Fi/cellular transitions; portal transport and actual native execution |
| Stop during lost socket | Tap the actual rendered control and observe whether cancellation reaches the exact run, then verify persisted state after reconnect | Product decision on HTTP fallback versus a pending control; native process-tree exit and pending approvals |
| Authentication expiry and foreground | Trigger the real socket's expiry path, then dispatch focus/visibility/pageshow; observe constructor/connection counts, saved draft and sign-in state | Real browser cookie/session expiry and physical resume; the Node handler probe does not establish these |
| Picker refresh and Send | Discovery/cache fixture -> actual refresh endpoint -> rendered editor -> save -> picker -> real Send route -> adapter arguments -> persisted launch identity -> reload; concurrent refresh cannot change the submitted selection | Installed discovery and native model/harness attestation; controlled adapter arguments alone prove neither |
| Queue and teardown | One controlled provider produces a terminal result but withholds exit; next run stays blocked until exit; interruption pauses dependent work; reconnect never admits a duplicate | Installed CLI descendants, native session continuation and Windows termination behavior |
| Child read capability | Child with explicit read-only scope actually reads a canary using an available approved tool; a scope escape and execution remain denied | Harness/version-specific tool availability; local model tool-use reliability measured separately |
| Sensitive child recovery | Synthetic private run preserves redaction, waits without rerun, then releases only human-selected handoff after confirmed exit; exact cursor continuation occurs once | A failing private run inspected by its human owner; no cloud-parent access to unreleased logs |
| No Windows focus stealing | Production launch paths pass effective non-conflicting flags; direct and shell descendant console checks; actual desktop observation on this-host | Third-party child behavior and focus events; source flag presence alone is insufficient |

The [existing coverage audit](../TEST_COVERAGE_AUDIT.md) remains the detailed
baseline. Do not replace useful component tests with only expensive native
tests, or rename component coverage as end-to-end native acceptance.

## Startup and mobile investigation before optimization

Record monotonic spans and exact run IDs for: Send acceptance, lane wait,
snapshot capture, Canvas preparation, context preparation/admission, spawn,
initialization/thread operations, tool-service readiness where observable,
turn submission, first provider event, first visible content, terminal result,
provider exit, snapshot finalization and lease release. A single total hides
the distinction between previous-turn cleanup and new-turn preparation.

Measure cold and warm starts in representative workspaces and retain stage
distributions, failures and partial snapshots. The two checkout measurements
in the earlier audit do not explain all workspaces or establish a latency
ceiling. OneDrive causation remains a hypothesis until isolated. Do not disable
file identity checks, overlap writes with before-image capture, or release
ownership early merely because those changes improve a benchmark.

Trace mobile failures with the same run identity through browser lifecycle,
socket state, HTTP recovery and persisted result. Separate socket loss, all
network loss, OS suspension, stale subscription and authentication expiry.
Desktop touch emulation cannot certify mobile OS background behavior.

For sensitive/local failures, first classify the stopping stage: admission,
queue, inference availability, tool availability, scoped-tool denial, repeated
tool error, terminal output, teardown, or human disclosure. The
[sensitive-child review](../features/SENSITIVE_SUBAGENT_REVIEW.md) records
already implemented repairs; do not reintroduce its pre-repair defects as
current findings. A paused child awaiting explicit resume and a finished child
awaiting release are different from failed inference.

Use non-sensitive synthetic canaries on the same harness/model/access shape
to observe a real in-scope file read, an outside-scope denial, a recorded tool
outcome and eventual exit. Then the human can compare the relevant private
failure locally and release selected findings. Count stage-specific outcomes
over an explicit sample before claiming a general failure rate. Do not weaken
access or expose private logs to make diagnosis convenient.

## Adversarial review design notes

Typed advocate/rebut/jury records provide a reference pattern for linking proposals and
objections outside core. Jury recording does not itself commit domain
state. Preserve that distinction in Loom: critique is evidence for a decision,
not permission to edit, publish or change policy.

Build on `tools/adversarial_review.py` rather than duplicating its frozen-input,
hash, evidence and identity machinery. Proposed practice:

1. Author freezes the relevant diff, dependencies, user scenario, intended
   invariants and exact test substitutions into a bounded review packet.
2. Independent challenger looks for concrete counterexamples, race schedules,
   authority leaks, preservation failures and tests that pass when behavior is
   broken. Do not initially supply the author's preferred verdict.
3. Author responds to each numbered finding with evidence or a patch. Track
   confirmed, refuted and unresolved findings separately.
4. A fresh adjudicator is useful for contested, high-impact findings. It sees
   the source and both records; it does not settle facts by majority vote.
5. Deterministic reproducers, behavioral scenarios and relevant formal
   conformance decide executable claims. Re-review the changed affected scope;
   unchanged-source hashes prevent accepting a review of obsolete bytes.

Improve coverage accounting before advertising review completion: track the
recorded ranges and truncation of reads against the declared changed/dependency
ranges. A successful file open or a long rationale does not establish useful
inspection or understanding. NROL jury code itself records short rationales
and flags them (`jury.py:247`); do not infer enforcement from schema prose.

For writing/research, reuse the review record and disagreement workflow with
claim/source/scope checks, not code-specific pass criteria. This is a working
practice first, not authorization for a second new product feature or a large
review UI. Cap rounds/cost and report blockers, missing context and unavailable
reviewers honestly. Prefer bounded source tasks on inexpensive compatible
models; reserve stronger independent review for architectural disagreements.

## Lean and validation boundaries

Use Lean for finite policy/coordination/access/context/search transitions where
it rules out a concrete invalid state. It cannot establish native CLI behavior,
network reachability, DOM usability, useful model reading, latency or a local
model's understanding. A mechanical extraction preserves the existing pure
consumer and conformance tests. A changed modeled transition needs the pinned
project build, exact oracle comparison and matching production conformance,
plus integration tests at the affected boundary.

Follow `formal/projects.toml` and [development checks](../development.md).
Run maintained suites via `tools/check.py`, register test additions in
`tests/suites.toml`, and run isolated lifecycle/permission acceptance when
changing those boundaries. Record native opt-ins and skips separately. Never
use the running Main/Admin hosts as fixtures or restart them to validate work.

## Evidence and remaining work

Parent inspection covered the live repository maps, model routes and Admin
relay, generation wrapper/lease release, workspace finalization and probing,
child launch/access/guard, review capture/evidence/assessment and representative
review tests, frontend Stop/launch handling, NROL typed jury and review helpers,
and existing coverage/sensitive-child audits. Historical audit claims remain
historical unless explicitly rechecked above.

Delegation records are durable research evidence, not acceptance certificates:

| Run ID | Result and use |
| --- | --- |
| `7b3f70c3-ee3a-4f1a-8a23-b79713c9bd24` | Codex architecture task ended without source inspection because structured file tools were unavailable. |
| `246fbc19-a40b-4f48-8526-7d85ed9266ed` | Codex reconnect task hit the same capability gap; its scenarios are proposals only. |
| `7cf064ea-8b35-440b-8a67-f506fd2b1deb` | Gemini picker review supplied candidate schema/edge cases. Parent inspection verified selector rules and frontend selection revisions. Rejected unsupported Send-route/database citations and automatic pruning of missing preferences. |
| `021f9142-582c-429c-8011-7d56423f117b` | Gemini modularization review supplied alternative seams. Parent verified cron's DB/task coupling and rejected its unsupported existing-test coverage claim. |
| `7994a836-8fbc-4850-bb57-15320d1dfde3` | Gemini reconnect review failed without a report: the host recorded stream teardown without result/process exit, followed by a stop after 117 seconds of log silence. No mobile findings are attributed to that run. Parent inspected recovery and focused handler behavior directly. |
| `f572829f-c7e7-4243-b1e9-80b40fbd92dc` | Codex reviewed the self-contained proposal without tools. Its concurrency, removal ownership, queued selector-resolution and partial-discovery objections were incorporated. This was reasoning review, not independent source verification. |

All these tasks used non-sensitive scope. Runtime identity evidence reported
the configured Codex/Gemini model at harness level; it does not prove useful
inspection or correctness. The two blocked Codex runs are not successful
research merely because their lifecycle status is completed.

Validation of this documentation checkpoint:

- `C:\Python314\python.exe tools/check.py list`: inspected maintained suites.
- `C:\Python314\python.exe tools/check.py audit`: passed.
- `C:\Python314\python.exe tools/check.py syntax`: passed, 503 source files.
  Git warned that the user's global ignore file could not be read; the command
  still succeeded. This warning is not evidence of source syntax failure.
- `C:\Python314\python.exe tools/check.py test --suite contracts -- --tb=short`:
  102 passed, no skips, two dependency deprecation warnings, 52.50 seconds.
- Pure synthetic `review_evidence`/`assess` probe: reproduced path-only read
  coverage acceptance described above. No source test or fixture was changed.
- Node VM probe of the actual `_probeWSOnResume` and
  `_recoverForegroundConnection` source: reproduced expired-session handler
  disagreement with hidden/CONNECTING controls; no DOM, socket or device run.

No proof, native inference, physical-device or lifecycle/permission acceptance
run was required for this documentation-only change. Those checks have not
been run for the proposed implementation; existing passing checks do not
establish that any reported product failure is fixed.

No private child logs, production databases, credentials or global MCP settings
were inspected for this checkpoint. No production implementation was changed.
No real mobile suspension, installed provider behavior, local-sensitive failure
rate or live-turn latency was measured. These remain explicit acceptance work.
