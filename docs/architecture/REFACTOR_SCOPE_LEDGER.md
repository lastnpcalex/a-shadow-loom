# Whole-system refactor and reliability scope ledger

Updated 2026-10-30. This is the active scope of the user's original program,
not a claim that the work is complete. The
[initial research](REFACTOR_RESEARCH.md) remains evidence; its model-first
ordering is provisional and is superseded by the whole-system sequencing here.
The [Main/Admin map](ROOT_OWNERSHIP_MAP.md) assigns all root definitions to
responsibilities and proposed owners.
The [execution checkpoint](REFACTOR_EXECUTION.md) now owns the ordered work
packages and closure gates after the bounded whole-system review; the records
below retain the evidence and limits of prior slices.
Its [progress scorecard](REFACTOR_EXECUTION.md#realistic-project-progress) owns
the current whole-project estimate, structural measurements and update rules.
Keep the eight concerns below as its scope denominator.

The user has already authorized research, refactoring, bug repairs, meaningful
regression coverage, adversarial consultation, and one new feature: curated
model pickers. No further general permission or clarification is needed to
continue those tasks. Host activation, private-output disclosure and external
publishing retain their separate authority requirements.

## Evidence levels and completion

Use **reported** for an observed user symptom without a reproducer;
**source-verified** for an inspected path; **controlled reproduction** for an
executable scenario with declared replacements; **native/device/measured** for
the particular real boundary actually observed; and **implemented/validated**
only for the bounded change tested. A completed child, declared model, passing
suite, chosen filename or proposed destination does not raise the evidence
level by itself.

Each workstream retains: user outcome, current owner/evidence, next concrete
work, dependency, acceptance and remaining uncertainty. None is dropped because
another slice finishes. Model curation is one workstream, not the definition
of project success.

## R1: Tests must establish Loom behavior

Outcome: a failing user workflow can be reproduced, repaired and kept from
regressing. Inventory ownership in `tests/suites.toml` covers 11 suites;
`tools/check.py` enforces file/proof ownership, not behavioral completeness.
The [coverage audit](../TEST_COVERAGE_AUDIT.md) is a sampled baseline, not an
audit of every assertion.

Acceptance identity now includes new core Python helpers/tests/checks and Node
CJS inputs before Git staging. Regression scenarios verify addition/editing
invalidates the old identity and accepted-state projection, while untracked
personal workspace content remains outside core discovery. See the validator
follow-through below; the original broad test name had covered frontend files
without establishing this backend behavior.

Maintain workflow coverage across Send/admission, exact threads/cursors/tabs,
queue/stop/explicit resume, native continuation and fresh handoff, permissions,
workspace preservation, sensitive children, models, reconnect, Admin and
extensions. For each scenario record actual layers executed, substitutions,
independent observations and a negative control. Keep component tests useful;
do not inflate their claims or replace them all with costly model tests.

Representative inspected evidence:

| Test boundary | What actually runs | Important limit |
| --- | --- | --- |
| `test_fullstack_queue_isolation.py:63`, `:188` | Served SPA/HTTP/WS/persistence with controlled provider and delayed exit | Simulated provider exit events do not prove installed CLI descendants exit |
| `test_agent_access.py:52` | Actual child projection/launch path with simulated session/result and preparation | Proves disclosure/identity projection, not actual local inference reliability |
| `test_workspace_safety.py:89` | Real filesystem snapshot/reuse while Git enumeration is disabled | Does not measure a large real Git/OneDrive workspace; separate Git-live-bytes test exists at `:278` |
| `test_send_picker_authority_browser.py:4` | Chromium constructs Send payload; message POST is intercepted with 503 | Does not establish successful admission, routing or model execution |
| `test_admin_extensions.py:12` | Actual ASGI routes and disposable sleeping subprocess lifecycle | Does not prove an installed MCP handshake or remote dashboard reachability |
| `test_permission_policy.py:232` | Runtime decision function against 2,048 generated oracle cases | Does not prove hook delivery, actual tool effects or human prompt usability |
| `test_exoloom_redesign_browser.py:85` | Strengthened real close-frame/foreground/reload scenario | Test auth is disabled; this is close handling, not cookie/session verification or physical suspension |

Next: inventory scenarios across the remaining suites, migrate stale patch
targets with each extraction, and add deliberate negative controls at the
broken boundary. A test that still passes with the relevant behavior broken
needs a narrower claim or stronger assertions. Completion is workflow evidence
plus accurate coverage limits, not a test-count target.

One structural test currently requires every extracted frontend module to
exceed 100 lines (`tests/test_frontend_modules.py:29`); that does not establish
cohesion or useful behavior and can discourage a valid small module. Its
replacement should check ownership/load contracts and representative behavior,
not an arbitrary size threshold. The Node module-load tests use permissive DOM
proxies (`tests/frontend_modules.test.cjs:15`); they remain useful for global
ownership/load failures, but cannot certify real DOM interaction.
Some served-UI dependencies still load from CDNs (`static/index.html:906`):
marked, DOMPurify, KaTeX and Three.js. Therefore an "offline suite" label alone
does not establish hermetic browser execution. Establish asset readiness and
record failed dependency requests; evaluate pinned local assets rather than
silently weakening rendered Markdown/WebGL expectations or discarding failures.

## R2: Mobile reconnect and interaction reliability

Owners: `static/chat.js`, cursor/draft modules, transport/auth middleware,
event router and durable topology. Source-verified gaps include disconnected
Stop (`static/chat.js:3389`) and inconsistent foreground authentication handling
identified in the initial research.

First repair implemented locally: `_recoverForegroundConnection` now retains
the socket's `_authExpired` state. A parameterized browser scenario receives
4401/1012 close frames from its fixture server, dispatches foreground/online
events, checks expiry versus ordinary reconnect, retains the composer draft,
and reloads through the real served UI. The expiry case failed before the
guard at the socket-identity assertion; ordinary outage passed. Both pass with
the fix. This closes one verified bug, not all mobile failures.
The final scenario separates focus/visibilitychange/pageshow/online into eight
close-code/event combinations. Its ordinary-outage control cancels only the
fallback reconnect timer after the real close handler, so that timer cannot
hide a broken foreground path. It does not simulate actual hidden state,
bfcache restoration or a provider run.
The focused repair is committed as `16196d4`; it does not complete this
workstream or require a Main/Admin restart.

Actual Send -> stream -> disconnect -> completion -> reconciliation -> reload
now has two controlled-adapter browser scenarios, without directly completing
the answer in SQLite. They preserve branch/cursor, selected model, attachments
and unsent text and independently count adapter invocations. The mobile
follow-through below records the duplicate-card and connection-status repairs
and their limits. Next: specify disconnected Stop delivery/idempotency before
adding an HTTP fallback. Consolidate foreground
entry points only after their distinct triggers/guards are covered.
The ordering where foreground runs during CLOSING before the expiry handler
records its flag remains a separate race hypothesis requiring a reproducer.

Completion also needs Android/iOS background/lock/refocus, virtual keyboard,
Wi-Fi/cellular switching and the real portal path. These require device
evidence later; they do not block source/fixture work now.

## R3: Turn-start latency and recovery I/O

Owners: generation admission, workspace snapshots/Canvas, context preparation,
provider initialization/MCP, finalization and process teardown. Source-verified
blocking stages and historic checkout timings are in the initial research.
OneDrive attribution and production delay distributions remain unproven.

The workspace preparation/finalization seam now lives in
`exo.workspace.turn_preparation`. Review exposed an inherited cancellation
gap, subsequently reproduced through the root/SQLite lease path and repaired:
ownership now survives repeated cancellation until the filesystem worker
finishes. See the cancellation follow-through below. This closes that specific
race; it does not establish a OneDrive cause or explain turn-start latency.

Next: bind monotonic spans to exact run/instance IDs for lane wait, capture,
context/Canvas preparation, spawn/init/thread setup, turn submission, first
event/visible token, terminal result, provider exit, final snapshot and lease
release. Include the previous turn's finalization; it can delay the next turn.
Measure cold/warm representative workspaces before selecting an optimization.

Acceptance: stage distributions, errors and honest full/partial/unavailable
coverage, with source/configuration identity and native-versus-controlled
boundaries recorded. Optimize the measured dominant stage, then compare
equivalent workloads without weakening before-images, identity checks,
permission routing or exit-before-release. Retention and bounded line diff
remain explicit review items; do not delete recovery data as a research step.

## R4: Main and Admin become maintainable programs

The [ownership map](ROOT_OWNERSHIP_MAP.md) covers all 400 Main and 140 Admin
top-level definitions and identifies mutable state families, root imports,
resource paths, route surfaces and lifetime constraints. Full body-by-body
semantic auditing remains work within each extraction.

The first HTTP extraction moves Main's character/persona/lore/global-state
routes to `exo.web.resource_routes` and Admin's usage relays to
`exo.web.admin_usage`. Main supplies the live config; Admin supplies live Main
lookup and its existing transports. File formats, shared DB, authentication,
resource directories, route order and relay response behavior remain owned by
their existing layers. Validation evidence is recorded below.

The next implemented seam is workspace turn preparation/finalization in
`exo.workspace.turn_preparation`. Main retains mode/workspace authorization,
run identity/events, live config, provider dispatch and lease ownership. The
module takes explicit callbacks/arguments and owns no DB, app config, registry
or second storage root. Eight existing test/helper files now patch this actual
owner rather than removed root imports. The root wrapper is 50 lines.

Next: continue bounded HTTP/read/format seams, then move state families, turn stages,
topology/admission/queues, permission intake and child execution. High-risk
parts have explicit prerequisite scenarios; they remain required scope rather
than being deferred indefinitely. Resource CRUD, uploads/attachments,
bookmarks/search, Canvas, supported RP/OODA/Weave, goals/skills, named instances,
usage/settings, extensions, terminals and sidecars all need preservation.

Completion: root entry points compose services/routes and retain public launch
interfaces; each mutable fact has one owner/lifetime; core services do not
import root servers to recover globals; tests patch the dependencies actually
used; compatibility, suites, relevant proofs and acceptance pass. Counting
moved lines or adding a service object containing every old global is not
completion.

Admin service extraction (2026-10-30): Dream sidecar control/memory sampling,
FacultyOps classroom control, machine diagnostics and terminals now have focused
owners in `exo.web.admin_dream`, `admin_classroom`, `admin_diagnostics` and
`admin_terminal`. Dream launch/idle state and Classroom's lock moved with their
behavior. Admin lifespan drains the owned idle watcher; sidecars remain running.
Checkout paths use `exo.paths.ROOT`. The execution record tracks validation and
the remaining Admin/Main groups; this does not close R4 or the original program.

Admin ownership milestone `cdf9df6` completes the remaining route groups and
their process-lifetime owners: Claude OAuth, llama controls/command planning,
database selection, exact instance actions and Admin restart helper/state.
The root is 568 lines with zero route decorators, retaining composition,
registries, CORS, transport/reconciliation helpers and public bootstrap.
Mounted contracts are preserved; actual-owner tests and independent review
also exposed and repaired bounded launch/cancellation/log-handle defects.
The [execution record](REFACTOR_EXECUTION.md#admin-route-and-process-ownership-milestone)
records checks, failing controls and native limitations. Main state ownership
and the integrated gate remain open; this bounded milestone does not close R4.

## R5: Curated models, the single new feature

The initial research contains the detailed proposal: refresh available models,
select/unselect, order and custom headings/harness sections, retained hidden
current choices, dormant missing references and exact submitted identity.
Existing catalog, discovery/cache, provider gates and launch attestation remain
separate from presentation. Existing OpenRouter removal records stay canonical.

Dependency: explicit discovery/cache ownership and a shared picker projection.
Next: choose instance-scoped persistence identity, serialize revision
read/compare/write, define partial/out-of-order discovery, then build the
Settings editor and all picker consumers. Acceptance spans actual refresh and
save routes, rendered selection, Send/queue identity, adapter arguments,
persistence/reload and a separate native-attestation check. Concurrent editor,
refresh and queued-catalog-change cases must fail visibly rather than select a
different route. This does not block independent reliability repairs.

## R6: Contracts, instructions and sensitive local children agree

Owners: shared contract loader, harness launch/adapters, child context,
supervisor/access/disclosure, tools and UI. Existing
[sensitive-child repairs](../features/SENSITIVE_SUBAGENT_REVIEW.md) are evidence
of prior work; their original defects must not be relabeled as current bugs.

Observed non-sensitive Codex workers lacked a structured filesystem reader
under a no-execution declaration. The source guard intentionally denies
execution for read-only children. This is a real capability mismatch for those
tasks, not evidence that granting scratch writes would confine shell effects.
Several AGY research workers also ended without a returned report after stream
teardown/silence; that is a different failure stage. Neither observation
establishes the user's private-local failure rate.

Next: compare parent instructions, emitted launch configuration, advertised
tools, normalizer/path checks, actual tool results, terminal output, process
exit and disclosure. Use tiny non-sensitive canaries on the same local
harness/model/access shape before broader tasks. Record stage-specific counts,
errors and attestation strength. Provide a supported scoped read capability or
reject an unsupported task shape early; never broaden a grant as a workaround.

Acceptance: the worker really reads an in-scope canary, cannot escape the grant,
does not loop unproductively, distinguishes elapsed wait from failure, stops
with confirmed exit and releases only human-approved private handoff. Raw
private diagnostics remain with the human. A private failing run would help
later, but none is required to continue canary and contract research now.

## R7: Reconsider historical technical choices

Source review identifies current choices and required semantics separately:

| Boundary | Current code evidence | Required behavior / decision to investigate |
| --- | --- | --- |
| Claude and local-via-Claude | `claude_client.py:860`, `:994`, `:1077`, `:1116`; local route in `server.py:663` | Per-launch inline stdio MCP and resume/fork flags; local changes inference route, not the whole harness. Preserve role/tool/approval semantics while measuring per-launch overhead. |
| Codex | `codex_client.py`, `workspace_mcp.py` | App-server handshake and thread-scoped control/extensions; owned ordinary children now receive a permission-gated workspace reader. The successful isolated canary and later missing-reader run do not establish uniform live capability availability. |
| AGY | `gemini_client.py:512`, `:657`, `:698`, `:1195`, `:1398` | Cwd/discovered-root hooks/config, workspace lock and native conversation. Configuration file ownership, lock release and session/tool freshness need explicit evidence. |
| Goose | `goose_client.py:576`, `:938`, `:1104`, `:1130` | ACP initialize/session setup, current MCP on native load/fork, configured builtins. Preserve approval bridge and identity; declared configuration is not proof that tools worked. |
| Extensions | `exo/extensions/managed_extensions.py`, `extension_stdio.py`; Admin generic routes | Manifest references, cwd, port claims, PID/create-time and attachment scope remain core features. Registration/health alone do not establish MCP readiness or remote reachability. |
| Workspace/access | `agent_access.py:159`, `server.py:7125`, workspace integrity helpers | Preserve explicit paths, private disclosure and ordinary approval effects. Native tools outside the bridge and arbitrary shell effects are outside a structured path declaration's guarantee. |

Decisions to evaluate with counterexamples and benchmarks: app/runtime state
ownership; per-session versus persistent MCP; per-turn versus persistent
harness processes; actual capability admission; shared instruction delivery;
snapshot/finalization/retention strategy; explicit versus guessed transport
selection; native approval versus shared bridge authority; and normalized
result/exit/error evidence. A persistent process or consolidated MCP server is
a candidate, not a predetermined replacement.

The provisional decisions below follow inspected code and known ownership
requirements. They are architectural judgments, not measured performance wins:

| Choice | Tradeoff and recommendation | Evidence needed to change it |
| --- | --- | --- |
| Per-turn native CLI process | Retain native resume/fork semantics while extracting orchestration. Persistent processes could reduce handshake cost but add concurrent-session ownership, configuration refresh and cancellation/recovery state. A blanket reuse change risks stale tools or sessions. | Stage timings plus two-tab, cross-harness, stop/exit, approval and resume scenarios on the real installed CLI. |
| Per-session stdio MCP | Preserve the current role-scoped surface initially. Consolidating Loom-owned servers may reduce duplicate imports; persistent HTTP services add endpoint authority, token lifetime, request/run attribution and cleanup requirements. Neither is automatically faster end to end. | Connection/readiness and spawn spans; equivalent allowed/denied tool cases per role; exact run/disclosure attribution after cancellation and reconnect. |
| AGY project configuration | Current merging and workspace locking acknowledge a shared discovery root. Per-run files/directories could reduce collision, but only if the installed CLI actually discovers them without changing the user's workspace semantics. Moving files blindly would repeat past discovery bugs. | Concurrent same-root launches, preserved user hooks, correct tool registry on native resume, and an installed-CLI discovery probe. |
| Workspace path declarations | Keep explicit read/write/sensitive declarations and bridge checks. A writer scratch grant is not a safe filesystem-reading workaround because execution effects are not constrained to scratch. OS isolation is a separate design with substantial compatibility costs. | A real in-scope read capability and negative controls for each supported harness; stronger isolation only for an explicitly required threat boundary. |
| WebSocket plus HTTP reconciliation | Retain push updates and bounded saved-state recovery; give them one run/cursor authority and one frontend recovery coordinator. A transport rewrite alone would not solve duplicate launches, stale cursors or lost drafts. | Controlled lost-ack/half-open/network-loss/expiry/navigation scenarios, then device and real portal observation. |
| Snapshot before writes | Retain honest before-images and abandoned-worker handling. Async overlap or detached finalization may reduce waiting but can race edits/report attribution or hide unbounded worker work. First bound/measure each stage and preserve ownership. | Equivalent recovery bytes under dirty/untracked/ignored files, timeout/cancel/parallel writes, plus measured latency distributions. |
| Root module globals | Replace by explicit service/runtime owners per lifespan, starting with small seams. A factory around unchanged global dictionaries merely hides the coupling. One giant dependency context recreates the same problem. | Two isolated application lifetimes, injected dependencies actually reached by routes, and migrated patch targets without root imports. |
| Config/state/resource locations | Preserve existing env, config, instance and resource semantics. Introducing one universal state directory during module moves would silently migrate or share user data. New picker preferences need an explicit instance identity. | Path/instance-isolation tests, restart/read-back evidence and an explicit migration plan for any deliberate relocation. |
| Plain frontend scripts | Preserve current serving/load-order/theme behavior during reliability work. A framework/build migration adds broad regression risk without evidence it fixes the reported failures. Extract ownership before changing delivery technology. | A demonstrated limitation that cannot reasonably be fixed in the current architecture, and equivalent served-UI behavior/asset loading. |
| Lean | Retain pure decision proofs and production conformance. Expand a model only for a concrete invalid transition the production consumer can share. Proving a substitute model of network or DOM behavior adds little confidence. | Exact mapped transition, pinned build/oracle comparison, conformance and integration evidence at its real boundary. |

These recommendations are revisable when new evidence contradicts them. They
do not freeze historical implementations simply because contracts exist;
the contract's user-visible meaning and authority boundary are what must
survive a better implementation.

Acceptance: same user workflow across supported harnesses, preserved roles and
native boundaries, no duplicated launch after uncertain outcomes, bounded
failure and concrete measured benefit for any complexity added. No revival of
Hermes, Dream Space, Prometheus, deprecated MCP stubs or old backends.

## R8: this-host remains usable without console/focus stealing

Owners: all process launchers, not only providers. The current source guard
has limited path coverage and checks an enclosing function's flag markers;
the four `tools/adversarial_review.py` subprocess calls now pass explicit
suppression and are included in the source guard and per-launch behavior tests.
Main/Admin process identity and shutdown safeguards remain required.

Next: enumerate real production, extension, review-tool and fixture launches;
inspect effective Windows flags including splatted kwargs, wrappers and
descendants. Add launch-boundary tests before centralizing helpers; keep
`CREATE_NO_WINDOW` incompatible flags excluded. Reproduce observed desktop
focus changes separately. Native direct/shell console checks establish only
their exact process shapes, not every third-party descendant.

Completion: effective suppression coverage plus this-host observation under
representative operations, including checks/reviews, without stopping active
hosts or another service. A window title or operation trace would help narrow
the final observation; source and isolated launch work can proceed without it.

## R9: UX regressions and a durable improvement practice

Preserve current user workflows beyond the headline failures. Existing bug
records include branch-local model memory, queued editing/moving controls,
tree search, bookmark landing, AGY continuation/cancellation, long streaming
and context limits. The root and archived bug lists are reports/history, not
proof each bug still exists. Reconcile each against current code and a
reproducer before marking fixed, deleting it or expanding scope.

Each work item records a user trigger, wrong/expected observable result,
invariant, source owner, boundary substitutions, regression/negative control,
fix/refactor diff, independent challenge, validation evidence and residual
limits. Use NROL-style advocate/rebut/adjudication where it improves contested
decisions. The [review runner](../features/ADVERSARIAL_REVIEW.md) now checks
returned content against frozen bytes and requires full selected-input line
coverage. Delivered text and long rationales do not establish understanding.
Code and writing profiles share these evidence gates. Bound reviewer rounds
and cost; unavailable or failed reviews remain visible.

Lean stays targeted at modeled permissions, coordination, access, search and
context transitions. Follow `formal/projects.toml` and exact oracle comparison;
runtime conformance and user-boundary tests remain mandatory. Do not add proofs
for DOM usability, model understanding or device timing. Optional new tree
modes, embeddings, generalized review UI and other historical feature requests
are not silently added to this program's single-new-feature scope.

## Execution sequence and required handoff

1. Close narrow reproduced reliability gaps with stronger behavior tests; keep
   these commits separate from structural moves. The foreground expiry guard
   is the first local repair, not the end of mobile work.
2. Use the root map to extract bounded Main and Admin seams while parallel
   diagnostics collect startup and child capability evidence.
3. Move mutable runtime owners and turn stages, then complete high-risk
   topology/queue/permission/child boundaries with their prerequisites.
4. Deliver curation over stable model services; continue UX regression work
   across every phase.
5. Validate each changed boundary, then complete native/device/performance
   observations before claiming system-wide reliability. Human-controlled
   activation is separate from source completion.

A checkpoint reports what actually changed, commands/outcomes, failures/skips,
native/device limits, the focused local commit and the next unresolved items.
It does not ask the user to reauthorize ordinary continuation or imply the
whole program is complete. Ask only for information or authority that a
specific next action truly requires.

## This checkpoint's evidence and open work

- Parent AST analysis covers all root definition regions, route counts and
  globals. Parent inspected lifespan/auth, path/config ownership, permissions,
  attachment duplication, representative tests, all four harness setup paths
  and the foreground close handling. Structural coverage does not imply a
  semantic audit of every body or installed native tool.
- Test-review child `8de872a6-db13-44cc-b699-2992c9781dc7` returned sampled
  suggestions. Parent verified cited representative tests. Rejected its
  unsupported strict snapshot-failure expectation (current code can explicitly
  launch without coverage), misleading native-suite path attribution and
  unverified blanket claims about conformance/lifecycle coverage.
- Harness child `28c66225-1e1f-4da2-b9d5-29d296752b61` and mobile-test child
  `04d9322c-aa4d-48e4-a2e2-48c05818a5ba` failed without reports after 104/99
  seconds of recorded stream silence. Wait/get confirmed stopped processes.
  No findings are inferred from their absent reports; parent source/test work
  supplied the evidence above.
- Previous lightweight auth test and all 12 interface Node checks passed
  despite the foreground bug. The strengthened actual-close test failed at
  the expired socket-identity assertion while ordinary outage passed. After
  the guard both cases pass, with actual reload/draft assertions. An initial
  follow-up assertion referenced an obsolete status element; it was corrected
  to the existing Send-button status surface, not removed.
- Independent packet review `9bd32b68-de64-44d5-a4f0-464d9fc853dd` (Codex
  GPT-6-Astra, harness identity recorded) found no introduced guard defect in
  supplied source, and identified timing/listener/test-scope limits. Parent
  strengthened the control to disable fallback reconnect timing and split the
  four events; the eight cases pass. The pre-close CLOSING interleaving remains
  unverified. The review used supplied excerpts only, not a live-source read
  or native/device execution.
- No backend policy/reducer, database, grant/disclosure or session semantics
  changed in the foreground repair. Physical devices, real session-cookie
  expiry, native CLI behavior, production latency and private failure rates
  remain unverified. Main/Admin were not restarted or reconfigured.

## Validation record and environment attribution

All checks used `C:\Python314\python.exe` and the maintained entry point.
Existing uncommitted work was preserved. The regression replaced a test inside
its already inventoried file, so no test file was added, moved or omitted from
`tests/suites.toml`.

- `tools/check.py audit`: passed, including the new documentation links.
- `tools/check.py syntax`: passed, 503 source files. Git's sandbox warning
  about inaccessible global ignore configuration did not fail the command.
- `tools/check.py test --suite contracts -- --tb=short`: 102 passed, no skips,
  two dependency deprecation warnings, 52.06 seconds.
- `tools/check.py test --suite interface -- -k foreground_recovery_honors_auth_expiry --tb=short`:
  final eight-case regression passed (23.77 seconds), followed by 12 passing
  Node checks. The earlier original test passed despite the bug, and the
  strengthened pre-fix expiry case failed as expected.
- `tools/check.py test --suite interface -- --tb=short`: sandbox run reported
  397 passed, six failed and one skipped in 663.60 seconds. This run collected
  the earlier two-case regression before its final expansion to eight. It is
  not reported as a green full-suite validation.

The six failures were all retained and reproduced in a focused sandbox run:

```text
test_browser_resource_baseline.py::test_idle_raytracer_cost_and_visibility_signal
test_chat_presentations_browser.py::test_explicit_presentations_stream_reload_and_live_download
test_chat_workspace_browser.py::test_sidebar_canvas_uses_existing_identity_and_workspace_file_scope
test_workspace_browser.py::test_directory_scope_private_paths_and_bounded_listing
test_workspace_browser.py::test_open_directory_stays_pinned_during_enumeration
test_workspace_browser.py::test_workspace_api_is_conversation_scoped
```

A temporary test-only plugin served a frozen copy of `chat.js` with only the
new guard/comment removed; it did not edit live source or weaken assertions.
The same six sandbox failures remained, and the selected focus/4401 regression
also failed as expected: seven failures, 403 deselected, 74.32 seconds. The
served baseline SHA-256 was
`d51cf9a7e6525e443033bea3e5582f1b2870a957e3bc524ffab648b03a6273ba`.
The plugin and source snapshot remain under the session's own
`%TEMP%/loom-auth-guard-baseline-zfij6whi` directory.

A direct isolated Windows handle probe reproduced access-denied (WinError 5)
at ancestor index 2 under the sandbox. The same read-handle probe outside the
sandbox opened every ancestor. No permission check or directory-pinning rule
was relaxed to obtain a pass.

The six affected cases and all eight final regression cases then ran outside
the sandbox with this exact selection:

```powershell
C:\Python314\python.exe tools/check.py test --suite interface -- -k "idle_raytracer_cost or explicit_presentations_stream_reload or sidebar_canvas_uses or directory_scope_private or open_directory_stays or workspace_api_is_conversation or foreground_recovery_honors_auth_expiry" --tb=short
```

Result: **14 passed, 396 deselected, no skips in 303.20 seconds**, followed by
**12 passing Node checks**. This establishes that the selected wider failures
depend on the execution environment and are present without the repair; it
does not identify every rendering failure's exact network/GPU mechanism or
constitute a uniform unrestricted full-suite run. One full-run skip was the
separately gated Three.js GPU/Braille acceptance test, whose deployed asset
requires `LOOM_TEST_THREE_JS`; that boundary remains unverified.

The ownership-map tables were parsed back against live AST definitions:
400 Main definitions across 37 regions and 140 Admin definitions across 22
regions each had exactly one owner region, and every documented count matched.

No modeled reducer/policy or generated oracle changed, so proof recompilation
and lifecycle/permission preflights were not required for this frontend guard
and documentation checkpoint. They remain required when the corresponding
backend boundaries change. Native providers, actual cookie expiry, physical
mobile suspension, production turn latency and private-local failure rates
were not validated by these checks.

## 2026-10-27: first Main/Admin router extraction

Implemented the first R4 slice: 17 Main resource/state-card routes now live in
`exo/web/resource_routes.py`; six Admin usage relays and their private write
helper now live in `exo/web/admin_usage.py`. The roots compose the routers in
their original registration positions. Existing loader formats, relative
persona/lore directories, live character directory config, shared DB, Admin
transports and Main lookup remain unchanged. No root-import compatibility
proxy, second cache, DB owner or process lifetime was introduced.

An AST comparison against the pre-extraction handlers at `d7d0c5e` verified all 17 Main
bodies/declarations and all seven Admin handler/helper bodies after only
router/dependency renaming. Main's existing unrelated HTTPS/model edits are
excluded from this checkpoint. The test inventory's pre-existing addition is
preserved; these regressions extend already registered files.
Checks ran against the live working tree, including preserved pre-existing
changes; no clean-checkout validation is claimed.

Behavior evidence includes real Markdown create/read/update/delete, URL-over-
body identity, live directory changes, persistent state-card duplication and
independence, and all 17 Main routes refusing unauthenticated access without
changing files/cards. Admin tests now use registered HTTP routes, preserve
relay callbacks/instance rebinding, query encoding, validation/status/error/
cache behavior, redaction and total deadlines. Six separate requests exercise
the real Admin gate and prove it refuses before any upstream callback. The
other relay tests deliberately substitute that gate and upstream transport;
they do not establish a live Main/provider round trip.

A temporary pytest plugin suppressed only duplicated characters' card writes;
the duplication regression failed at the missing persisted card assertion
(`0 != 1`). This expected negative-control failure did not edit production
source. Its plugin remains under
`%TEMP%/loom-router-negative-control-k7njn96y`. The normal focused route/auth
selection passed **28 cases**. The initial eight Main cases also passed before
and after the extraction.

An inline-code GPT-6-Astra review found no introduced defect and identified
the incomplete Main authorization coverage, subsequently expanded to all 17
routes. The reviewer did not independently inspect the checkout or execute
tests. Durable review run: `c3b09c7b-bf32-4290-b949-93ea57108e6f`.
Admin implementation run: `ecfe7adb-56a1-4c60-a967-874d559a4ca3`.

Validation uses `C:\Python314\python.exe tools/check.py`:

| Command suffix | Recorded outcome |
| --- | --- |
| `audit` | Passed |
| `syntax` | Passed, 505 source files; sandbox warned about unreadable global Git ignore |
| `test --suite contracts -- --tb=short` | 102 passed, no skips, two dependency deprecation warnings |
| `test --suite storage -- --tb=short` | Final expanded run: 183 passed, no skips (260.49s); earlier 163-case run also passed |
| `test --suite interface -- --tb=short` | Full unrestricted run stopped after more than 35 minutes; partial output reached 70%, one skip, no final pass total |
| `test --suite interface -- -k test_admin_responsiveness.py --tb=short` | Four passed, 406 deselected, no skips; 12 Node checks passed |
| `test --suite interface -- -k test_phone_headers_large_counters_drawers_and_latest_do_not_overlap --tb=short` | Outside sandbox: four passed in 185.83s, 406 deselected; 12 Node checks passed |
| `test --suite lifecycle -- --tb=short` | Interrupted after a prolonged stall around the parallel-send case; incomplete, no final pass total |
| `test --suite lifecycle -- -k "test_parallel_agents.py or test_usage_activity_chart.py or test_usage_activity_integration.py" -o faulthandler_timeout=45 --tb=short` | 77 passed, 433 deselected, no skips (63.83s) |
| `test --suite providers -- --tb=short` | Sandbox: 429 passed, one cancellation timing failure, two skips |
| `test --suite providers -- -k cancel_kills_tree_fast_without_blocking_loop --tb=short` | Outside sandbox: one passed, 431 deselected |

The provider failure took 5.06 seconds against a 4-second ceiling and logged
that the disposable process did not report exit after kill; the unrestricted
rerun passed without changing the adapter or assertion. This is evidence of
an environment-sensitive result, not a uniform full provider-suite pass or a
complete diagnosis of the Windows timing mechanism. The provider skips leave
live OpenRouter catalog and symlink-escape behavior unverified in that run.
The full lifecycle run stopped advancing around
`test_explicit_parallel_send_remains_a_sibling_of_running_branch`; its fixture
timestamp remained unchanged for about eight minutes. A separate maintained
selection of that case passed (one passed, 509 deselected, 5.82s). Process-tree
inspection at the stall found only the owned check/pytest Python processes
and a console host, with no currently running provider descendants. Only the
identity-verified pytest process (PID 67348, parent 79348, matching its unique
temporary root) was stopped; the check runner returned an incomplete failure.
Four skips appeared in partial output; no completed full-suite total is
claimed. Cause and test-order dependence remain hypotheses requiring a
bounded reproducer; the router extraction does not establish their repair.
The full interface run was bounded after more than 35 minutes, with no
assertion-failure markers in the available partial output. Its exact pytest
process identity and unique temporary root were checked before terminating
only that process tree (PID 71728, check-runner parent 28064); the partial run
is incomplete, not a pass. The four slow mobile header stress cases passed
separately in 185.83 seconds, so their cost does not require a full-suite
ordering effect. This does not establish which setup/rendering/network stage
dominates that cost. The unfinished interface skip leaves the separately
gated GPU/Braille boundary unverified. Both stopped test processes were
confirmed absent afterward; active Main/Admin were never lifecycle targets.
The added real-Admin auth fixture initially used a localhost Host for a remote
Tailscale peer and hit the network gate (403); correcting the fixture URL
reached the intended session gate (401), without relaxing production checks.

No modeled transition/policy, generated oracle, permission transport or host
lifecycle behavior changed, so this mechanical router extraction does not
require proof/preflight updates. Native inference, physical mobile recovery,
production startup latency and private-child failure rates remain unverified.
Before a larger extraction, validation follow-through is a bounded reproducer
for the lifecycle stall and profiling/bounding the browser checks. Next
independent runtime work is R3's monotonic stage timing, including preceding-turn
finalization, alongside the remaining R4 ownership extractions and R6/R7
capability/registration contract work. The broader ledger remains active.

## Follow-through: generation timing and retained check evidence

R1/R3 now have an initial implementation boundary. `exo.runtime.generation_timing`
owns bounded-identifier, monotonic records; Main connects admission/task entry,
workspace capture, Canvas preparation, provider handling, first output, recovery
finalization, tracked-provider exit acknowledgement and actual lease release.
Snapshot ordering, lease/queue decisions and persisted wall-clock UI fields
are unchanged. This is partial instrumentation: lock/lane wait, context work,
native CLI spawn/init, MCP readiness and turn submission still need their own
boundaries. Missing records never establish zero cost. Handler span status is
its return/exception status, not the durable provider outcome. The development
guide records these limits and the distinction from descendant verification.

The new integration scenario executes real workspace snapshot/finalization,
file mutation and SQLite draft/lease operations with a controlled provider and
substituted WebSocket delivery. It checks exact run/parent/thread identity,
retained answer, observed file changes, one first-event marker and actual lease
release. A deferred-exit scenario separately asserts no exit/release marker
before the owned process acknowledges exit. Unit checks include cancellation,
original exceptions, sink failures, concurrent identity and overlapping spans.
These do not establish native initialization or live startup latency.

A temporary plugin omitting only the first-provider marker caused the actual
integration assertion to fail at the missing event (`provider_handler` versus
`first_provider_event`). The corrected negative control completed with one
expected failure, 530 deselected, in 2.50 seconds; evidence directory
`%TEMP%/loom-check-evidence-rlvgdwqx`. Production source was not mutated. The
first probe had a plugin API error and is not regression evidence. The next
probe also exposed unfinished idle/queue work racing fixture DB teardown;
the integration test now drains its own tracked background tasks before any
assertion/fixture exit. Fresh telemetry/deferred-exit selection: **38 passed,
493 deselected, no skips, 22.18 seconds**. An earlier pre-cleanup probe emitted
the expected assertion but did not promptly exit; its process deadline and
retained evidence are separate from the successful corrected control.
That probe hit its 180-second process deadline. Sandbox taskkill returned
access denied; the fallback reaped the direct child. An unrestricted process
search afterward found no pytest process with that invocation's exact unique
temporary-root argument. This does not certify all potentially orphaned
descendants or turn the timed-out attempt into a completed control.

`tools/check.py test` now streams windowless output and retains `output.log`,
case/phase events, completed JUnit and 30-second thread/async-task stack dumps
outside the disposable fixture-state directory. Optional complete-case and
Python-subprocess deadlines fail the run and clean up its owned launcher tree.
They never target active Main/Admin. Direct-child reaping still runs if
Windows tree cleanup fails; the original deadline remains primary and cleanup
uncertainty is reported. Descendants already orphaned before observation are
not certified gone. Node's separate existing 120-second bound remains explicit.

Actual subprocess regressions check progress before exit, split UTF-8/CRLF,
failure output, descendant cleanup on timeout, actual pytest phase deadlines,
completed overlong events read together, final events written at observed
process exit, and a simulated taskkill failure
with real direct-child reaping. Final unrestricted contracts selection:
**109 passed, no skips, two deprecation warnings, 49.72 seconds**, via
`tools/check.py test --suite contracts --case-timeout 90 --timeout 240 -- --tb=short`.
The earlier four-test sandbox run exposed a cleanup timing failure; the final
unrestricted suite passed without loosening the descendant-exit assertion.

GPT-6-Astra reviewed the inline source packet in durable run
`fc6e22a5-122a-48e7-91fd-ef6daf03c278`. It did not inspect the checkout or run
tests. Its taskkill-failure and delayed-deadline findings were repaired and
covered above. Its concurrent sequence objection omitted the sole caller's
admission lock; parent search verified no other caller. Its Node timeout
objection concerned an option explicitly scoped to the Python subprocess;
the separate limit is documented. Its orphan-descendant observation remains
an explicit cleanup limit, not a claim of complete tree supervision.
Follow-up review `09f6a675-0694-4b8a-8e22-d788e8b73678` accepted the inspected
admission lock and direct-child cleanup correction, and identified another
exit/progress ordering race. Main-loop exit observation now precedes the final
progress drain, so a finish written at terminal poll is checked before success.
A deterministic controlled-process regression forces exactly that ordering;
it is part of the final 109-case contracts pass.

Browser diagnosis run `36a36a0a-3cfc-4924-b311-fb98f28db1f3` compared the same
three header stress cases: restricted network 14.55 seconds, enabled network
104.95 seconds. Server startup, Chromium launch and teardown were small;
loaded/rendered desktop and mobile views were expensive. This is a controlled
comparison, not a proven CDN/GPU root cause or a persistent-cache cold/warm
benchmark. Closing the unused desktop context produced a navigation-context
failure, so that experiment and instrumentation were removed. No browser fix
is claimed. The full lifecycle run below includes further retained stack
observations; it is distinct from a full interface-suite pass.

The unrestricted full lifecycle command completed:
`tools/check.py test --suite lifecycle --case-timeout 120 --timeout 1200 -- --tb=short`:
**527 passed, four skipped, 818.44 seconds**. The skips are opt-in native
Codex/Goose queue/exit scenarios, not native passes. The previous parallel-send
stall did not reproduce; no cause or repair of that intermittent stall is
claimed. Evidence: `%TEMP%/loom-check-evidence-hpmceetz`. One real rendered
queue/reconnect case passed in 100.13 seconds; its retained 30-second asyncio
snapshot observed the test awaiting a bookmarks-button click. This locates
one observed wait without proving why Chromium was slow. This run collected
the telemetry test before its background-task cleanup correction; the fresh
38-case selection above validates that final test correction separately.

Final `tools/check.py audit` and `tools/check.py syntax` passed (507 source
files); syntax again warned about an unreadable sandbox global Git ignore.
All checks used isolated state and the preserved live working tree. No
uniform final full interface/providers run or native/device pass is implied.

Timing primitive implementation run:
`799723ee-21aa-47d0-8e07-98b0bbe1cc55`; parent integrated it into Main and added
the real snapshot/draft/lease scenario. All children were non-sensitive.
No active host lifecycle action, native inference, private disclosure or
physical-device check was performed. No modeled transition/policy or generated
oracle changed. The broader R2/R4–R9 workstreams remain required scope.

## Workspace preparation extraction: reviewed behavior and checks

The extracted `run_prepared_turn` body matches the previous Main wrapper's
AST after explicit dependency/argument substitution. Snapshot-before-Canvas-
before-provider ordering, soft/hard deadlines, stop signals, status messages,
advisory failures and finalization remain unchanged. No root-import shim or
duplicate helper implementation was added; no resources or recovery data moved.
The existing Canvas-enable route still uses its separate bootstrap binding.

New direct-module tests exercise real manifests/blobs, modified/deleted/created
files, existing Canvas preservation, partial/absent coverage, gated capture and
finalization, ordinary errors, cancellation and worker-exit observation. Their
providers are controlled callbacks. They deliberately omit the shared DB/lock
fixtures because those tests have no database boundary; this does not disable
the host network guard. Their own asyncio.Lock is a model, not SQLite proof.
Separate root integration uses actual SQLite drafts/leases and real snapshot/
finalization. A gated finalizer proves a completed answer still holds its lane,
rejects a competing launch, retains ownership through report delivery, and
persists exact before/after bytes before release. Additional root cases use real
capture for Claude/Codex, disable recovery for Weave, and cover absent
conversations. Existing Canvas and deadline checks cover positive bootstrap
and live configuration without asserting only argument shapes.

A temporary plugin released the lease immediately before finalization. The
root integration failed at its live-lease assertion (`None`) while the worker
was gated: one expected failure, 550 deselected, 2.44 seconds. Evidence:
`%TEMP%/loom-check-evidence-pmhtk6ey`. Production source was not mutated.

Validation through `C:\Python314\python.exe tools/check.py`:

| Selection | Recorded outcome |
| --- | --- |
| `audit`, `syntax` | Passed; 510 source files; sandbox global Git-ignore warning |
| `test --suite contracts --case-timeout 90 --timeout 240 -- --tb=short` | 109 passed, no skips, two deprecation warnings, 62.77s |
| Lifecycle/permissions/continuity/interface selection for workspace safety, Canvas, preparation deadlines, telemetry, deferred exit, parallel agents and the two new files | 167 passed, 1,623 deselected, no skips, 61.42s; 12 Node checks passed |
| Lifecycle/continuity selection for the two new files and preparation deadlines after extending root-mode coverage | 26 passed, 941 deselected, no skips, 8.25s |
| `acceptance lifecycle permission` | Both passed with `source_unchanged: true`; lifecycle core 709, browser 64, continuity 230; permission offline 297; no skips |

Acceptance evidence: `%TEMP%/loom-check-acceptance-yz_nux78`. Lifecycle stage
times were 249.79s, 1,416.03s and 130.95s respectively. These are controlled
provider/browser/persistence/transport checks, not native inference or physical
mobile acceptance. Nothing was published to the live acceptance inbox. Source
and new-test hashes were independently frozen and checked after the runs.
This matters because a separate probe found acceptance identity omits new
untracked backend Python files; the existing test titled uncommitted modules
covered frontend modules only. The validator follow-through below repairs it.

Direct source reviews used non-sensitive Claude/Sonnet 5.5 medium children
`2e54069e-32f3-428d-b156-b0045ec5e361` and
`174a94b2-ab07-41aa-8c60-090c89785da7`. They read actual source through structured
tools, found no introduced defect, and stated their inspected ranges/omissions.
The first review's thin-root-coverage concern led to the real mode/lease tests;
the follow-up inspected those tests and the actual deadline assertions. Parent
search checked stale patch targets across tests/tools/backend. Neither review
executed checks or audited the entire checkout. Direct-module test author:
`db2088c6-4b3f-48fb-8674-01536b9b871f`.

The inherited finalizer-cancellation probe observed a cancelled async task,
a still-running thread, an existing before-manifest and no report yet; the
probe then released and observed the worker's exit. Root lease consequences
still need a targeted reproducer. GPT-6-Astra design consultation
`a4f4228b-45d1-429d-9b0d-ca77f1b4bbeb` proposed a private, shielded worker with
exception envelopes and deferred cancellation; it is a proposal, not a patch.
No coordination/permission policy or generated oracle changed in this
extraction, so no new proof compilation was required.

R6 investigation `3655e995-f043-4b56-8f48-09497963e6c2` traced the generated
Codex MCP surface: ordinary threads receive extensions and agent control but
no Loom workspace read fallback. Parent verified the corresponding source and
the reserved-name exclusion in the extension registry. Claude registers that
fallback; read-only shell denial remains intentional. Native Codex canary
`984d23ee-5797-4fe6-9d83-141ef1a9ac75` returned `read_succeeded: false`, no file
excerpt and no outside-scope read attempt. Completed lifecycle is not a
successful read. Its metadata-discovery account is worker-reported, not an
independently captured tool-list attestation. The finding does not establish
local/sensitive failure rates or rule out separately configured native tools.

Two read-only startup-identity observations read 628 source files/11,729,887
bytes in 368.22ms and 153.31ms. They are warm/recent-checkout observations,
not cold/OneDrive experiments or an explanation of reported long starts.
All existing user edits were preserved. Active Main/Admin, sidecars, global
MCP settings, private child logs and persistent user Canvas were untouched.

## Validator follow-through: new core source invalidates acceptance

After the extraction checkpoint `24d4ccc`, four actual regression cases failed
against the previous validator: new backend Python, Python tests, Node CJS
tests and Python check tools produced the same identity as absent files.
Evidence: `%TEMP%/loom-check-evidence-vkh17bs1`, four failed, 109 deselected,
2.03 seconds. These expected before-fix failures are retained, not omitted.

`source_identity` now discovers Python/CJS under the existing core source roots
and includes CJS in its final suffix filter. It preserves tracked/frontend/
formal inputs and the standalone-extension exclusion. The tests exercise
add/change/delete through the accepted-state projection: a matching report
initially verifies, an edit makes it stale, and untracked ExoHome content does
not affect the core identity. Git output is controlled in those tests; the
filesystem reads and identity/evaluation functions are production code.

Final contracts: **113 passed, no skips, two deprecation warnings, 51.26s**,
using `tools/check.py test --suite contracts --case-timeout 90 --timeout 240 -- --tb=short`.
`audit` and `syntax` passed, 510 source files. This changes source validation,
not the workspace runtime, generation policy or permissions. The full boundary
preflights above ran before this separate validator correction and were not
repeated; no old report was published as a certificate for this later revision.
The workspace implementation remains exactly the already checked runtime.

Source review `0c3e0be3-f303-44a8-87b7-8a0857b96182` inspected the complete
identity helper and the relevant test range through structured tools, ran no
checks, and found no source-evidenced defect. It noted conservative discovery
of ignored code/dependency trees within core-owned roots and incomplete mixed
tracked/untracked test coverage. No such dependency tree was identified in
the inspected inputs. This discovery intentionally includes editable core
source regardless of staging, matching the existing frontend/formal approach;
it does not claim a globally bounded walk or scan personal workspace roots.

## Cancellation follow-through: recovery work keeps its generation lane

The root/SQLite reproducer confirmed the previously inferred consequence:
cancelling during finalization, including another cancellation after stopping
the provider, released the actual lease while the real filesystem worker was
still gated. Both cancellation variants failed against the previous runtime;
the uncancelled control passed. Evidence: `%TEMP%/loom-check-evidence-qb0bwjcp`.

`turn_preparation._finalize_before_cancellation` now holds a private executor
future and repeatedly shields its await. Exceptions are enveloped inside the
thread, preserving a thread-raised `CancelledError` independently of caller
cancellation. The first caller cancellation propagates after work finishes;
cancellation counts remain intact. Ordinary finalization errors stay advisory
and are observed once. Existing provider-error behavior remains covered.
Persisted recovery evidence survives even when cancellation prevents a live
report event. A stuck filesystem operation retains ownership; forced process
termination or a stopped event loop cannot promise eventual completion.

The first adversarial review found a defect in the initial proposed guard:
wrapping `to_thread` in a private Task still allowed cancellation of every
owned task to detach the worker. A new scenario reproduced that failure
(`%TEMP%/loom-check-evidence-g4v_v5ld`). The final implementation has no child
Task and preserves context propagation explicitly. Direct and real-root tests
now cover this cancellation shape, repeated cancellation, before-dispatch and
same-loop completion, error precedence, real before/after blobs and competing
SQLite admission. These simulate shutdown-style task cancellation; they do not
execute global event-loop shutdown or certify host shutdown behavior.

Both preparation files and deferred-provider teardown are now mandatory in
the lifecycle preflight core stage, with the plan-coverage assertion updated.
No coordination reducer, policy, schema or oracle changed.

Validation of the finalization runtime:

| Check | Recorded outcome |
| --- | --- |
| `tools/check.py audit`, `syntax` | Passed; 510 source files; sandbox global Git-ignore warning |
| Direct preparation/root lease/deferred teardown selection | 32 passed before the final root cancel-all parameter; the complete final set ran in acceptance |
| Coordination proof build and exact oracle comparison | Passed; initial sandbox toolchain access failed, unrestricted check succeeded |
| `tools/check.py acceptance lifecycle permission` | Passed, source unchanged: core 742, browser 64, continuity 230, permission offline 297; no skips |

Acceptance artifacts: `%TEMP%/loom-check-acceptance-sbstjrfv`. Browser stage
took 1,421.34 seconds; core took 247.33 seconds. These are controlled provider,
real browser/transport/persistence checks, not physical-device or native-model
acceptance. Results were not published to the active Admin inbox. This ledger
entry records the completed run afterward; it is not a published certificate
for later documentation/implementation changes.

Source reviews: `8dfaf2e2-e5b2-46b3-957d-981159f25feb` and
`760bdc1b-3b43-4a89-9b11-e1ba4487c274`, Claude Sonnet 5.5 medium. Both used
structured source reads, no checks; each disclosed omissions. The follow-up
confirmed the task-cancellation route was closed and noted executor shutdown
of queued work and untested fatal-exception precedence. Queued executor work
cancelled before starting has no active filesystem operation; the code gives
non-cancellation `BaseException` precedence deliberately. These are not claims
of universal process/loop shutdown correctness.

Parallel read-only research `b935ec90-7dcd-4792-a822-0efe94e7dd4f` sampled slow
browser tests but lacked a fixture dependency in its grant. Parent then read
the actual fixture: mobile tests boot a desktop page before their phone page,
and each fixture starts Chromium and an isolated server. This is source-visible
duplicate work, not a measured explanation of total latency. Keep race delays
and real DOM/HTTP coverage; measure phases before changing fixture ownership.
Main cron extraction research also found cancellation has no explicit child
cleanup in `_cron_run_job`; this is an inspected concern, not yet a process
reproducer or a fixed bug. Both remain follow-through work within R1/R4.

All pre-existing user edits remain separate. Active Main/Admin and sidecars
were not stopped, restarted or reconfigured.

## R6 follow-through: usable scoped reads for Codex children

Ordinary Codex children now receive the existing `loom-workspace` bridge with
explicit conversation, agent, permission scope, parent and client identities.
The new `exo.providers.workspace_mcp` configuration helper clears omitted
optional IDs rather than inheriting another caller's identities. Registration
is required for these owned children; top-level generations, unowned control
sessions, operators, backstage and tool-free preparation keep their prior
surface. This avoids adding a new MCP process to ordinary user turns. Added
child startup cost remains unmeasured. Existing read/write declarations and
permission profiles still apply, including SensitiveRead approval behavior.

`read_text_file` gains optional Unicode-character paging without changing
existing calls. The returned-text cap is unchanged; underlying I/O still reads
the whole file. Authorization now precedes existence/type checks: a reviewer
identified that forbidden existing and missing paths returned distinguishable
responses. The actual stdio MCP/HTTP reproducer failed before the repair
(`%TEMP%/loom-check-evidence-ag2acg6l`). Existing/missing forbidden paths now
return identical denials, including after the owning run ends. Tests also
observe allowed file bytes, denied writes and unchanged file contents.

An isolated temporary Git worktree let this repair progress while the primary
checkout remained frozen under finalization acceptance. Its checkpoint is
`5092b1406685473321289e645eb86266b80e5d5b`; its reviewed patch was applied to
the live workspace without staging the user's storage-inventory addition.
Runtime/test source matches that review after Git's CRLF/LF conversion, with
identical parsed Python ASTs. The clean isolated checkout remains at
`%TEMP%/loom-scoped-reader-k92nbyzw` as an inspection artifact.

Final reader validation:

| Check | Recorded outcome |
| --- | --- |
| Isolated Codex/permission/extension/operator/preparation selection | 214 passed, 1,205 deselected, no skips, 204.02s; three Node checks passed |
| Isolated real transport plus installed-Codex canary | Eight passed, 464 deselected, no skips, 18.66s |
| Isolated permission preflight | 297 passed, source unchanged |
| Pinned permission/access proofs and exact oracle comparison | Both passed |
| Integrated preparation/lease/deferred-exit/reader/native selection | 41 passed, 994 deselected, no skips, 27.37s |
| Integrated permission preflight | 297 passed, source unchanged, 120.53s |
| Integrated audit/syntax | Passed; 513 source files; sandbox global Git-ignore warning |

Commands used maintained `tools/check.py test` suite selection, explicit
`--native` and `LOOM_RUN_NATIVE_CODEX_READER=1`, `formal permission_policy agent_access`,
and `acceptance permission`. Two dependency deprecation warnings remain.
Integrated evidence: `%TEMP%/loom-check-evidence-l6sa0cjf` and
`%TEMP%/loom-check-acceptance-0um70kge`. Isolated final selection evidence:
`%TEMP%/loom-check-evidence-fpfncsiq`; native/transport evidence:
`%TEMP%/loom-check-evidence-565poo59`. Full lifecycle acceptance above preceded
this separate reader change; it was not rerun or presented as a certificate
for the combined revision. This entry records completed runs afterward.

The installed Codex/GPT-6.1-Sol low-effort canary read a fresh random nonce
beyond 210,000 Unicode characters through the actual reader tool. It requires
the exact effective model, actual successful tool-result bytes, only that
observed tool, a native terminal and provider exit. Retained XML records
attestation at **harness** level (`codex_app_server_thread_response`), not
independent model-weight verification. Optional extension/control MCPs are
excluded and the synthetic fixture uses trust_review. This does not measure
private/local-model failure rates or validate every installed MCP service.

Inline source-copy reviews `2f1e842f-7de4-475f-85a3-5824b6af3e45` and
`8d0c6a4d-53dd-426a-add4-88abbb437c96` used GPT-6.1-Sol without tools. The
first found the reproduced metadata disclosure; the final review found no
source-evidenced defect and disclosed omitted implementations and boundary
test gaps. These were reviews of captured source, not live filesystem reads
or independently executed tests. No active host or global MCP configuration
was changed. R2/R3/R4/R5 and the remaining whole-system work stay open.

## R2 follow-through: actual mobile Send and connection-status recovery

`test_mobile_turn_recovery_browser.py` now taps the served touch UI's Send,
uses real admission, the Codex handler, events, SQLite persistence and lease
release, and replaces only native execution/cancellation with a gated adapter.
One case lands completion over HTTP with failed native WebSockets; the other
reloads during generation and holds the outage until the saved empty draft
card is visible before allowing a live snapshot. Both require one same-ID
answer card, exactly one adapter invocation, a completed/released lease, and
preservation of the next unsent text, real uploaded attachment, model selection
and durable thread/leaf through final reload. A reload has a new page client ID.

The controlled browser reproduction found two cards for the same message:
snapshot merging filled the in-memory draft before cleanup, causing cleanup
to retain the empty saved DOM card beside the new stream. Reconstruction now
retires the exact `.message-generating` draft row before adding its live stream.
The new cases and their named observations are mandatory in lifecycle acceptance.

A neighboring existing outage test then failed: socket retries overwrote the
HTTP active-run notice. Retry messages now reuse a fresh observation only for
the same conversation/load/branch/navigation owner, thread, run and draft, for
less than ten seconds. This is presentation only. Open, expiry and current
errors clear the observation; it never grants execution or changes a cursor.

New Node negative controls failed before their fixes for cache overwrite and
late metadata overwriting expiry. A reviewer found the remaining history-error
race: the scheduler's unconditional catch could overwrite sign-in expiry after
a delayed history rejection. The added scheduled test failed at `history/auth`
before correction. Both metadata and history error presentation now use the
original ownership/socket guard. Another regression executing the real
`loadMessages` and `_recoverIdleMessages` functions exposed swallowed history
errors; an opt-in `throwOnError` now propagates only transport-independent
recovery failures, preserving ordinary callers' false-on-error behavior.
Error and AbortError controls pass. Polling remains single-flight and aborts
remaining sibling reads before rescheduling. These VM checks substitute I/O;
the separate touch-browser cases establish actual served-UI behavior.

Validation through `C:\Python314\python.exe tools/check.py`:

| Check | Recorded outcome |
| --- | --- |
| `audit`, `syntax` | Passed; syntax checked 514 source files; sandbox global Git-ignore warning |
| `test --suite interface --case-timeout 180 --timeout 1500 -- -k 'mobile_send_recovers_owned_turn or mobile_reconnect_load or foreground_recovery_honors or frontend_modules' --tb=short` | 17 passed, 395 deselected, no skips, 62.98s; 17 Node checks passed |
| `formal coordination` | Pinned proofs compiled and exact checked-in oracles matched; initial sandbox network failure, escalated run passed |
| `acceptance lifecycle` | Passed, source unchanged: core 742, browser 66, continuity 230; no skips |

Final focused evidence: `%TEMP%/loom-check-evidence-aq7emh8t`. Final lifecycle
evidence: `%TEMP%/loom-check-acceptance-fegi1l00`. The earlier acceptance at
`%TEMP%/loom-check-acceptance-1vnbrt81` was explicitly stopped after core passed
and browser remained partial; its owned process tree was reaped. It is an
incomplete run, not passing acceptance. The neighboring pre-repair outage
failure and intermediate test failures remain recorded in branch tool evidence.
This ledger update follows validation; the report was not published to Admin
as a certificate for later documentation or commits.

Source reviews `ee53a8c9-4a81-4f1b-a4a0-5c1547bd7c50`,
`cc20afd2-179a-4daf-82f9-2b8506b655c9` and
`20a38ab2-5fbf-4b05-821a-1ce628ea13a3` used Sonnet 5.5 medium with structured
source reads and disclosed omissions; none ran tests. Their findings led to
the forced draft/snapshot ordering, scoped history-error handling and real
loader regression. Final narrow GPT-6.1-Sol source-copy review
`d167866d-8e69-4806-b511-66ae9fd07cd2` found no concrete loader defect and
explicitly excluded the described-but-unsupplied scheduler/ownership code.
Attempt `ad27d440-9780-4973-8344-84f8e7dc1961` could not access a structured
reader and read no source; its completed lifecycle is a tooling failure, not
a clean review or proof that the broader R6 problem is resolved.

Parent source inspection confirmed the empty-draft class predicate and that
`appendStreamingMessage` creates its DOM element; broader rendering shapes
remain outside this specific duplicate-placeholder repair. Touch Chromium and
synthetic adapter events do not establish native inference, phone OS suspension,
WAN/portal behavior, physical focus or successful disconnected Stop. The
pre-close auth race remains unproven. No policy reducer/oracle was changed.
Existing unrelated edits remain separate; active Main/Admin and sidecars were
not restarted or reconfigured.

Next R4 seam remains cron ownership and extraction. Read-only research
`93b1edc9-31c6-4cbd-a80e-e61c8424434a` identified the cancellation path; the
parent's already-recorded temporary-script probe observed a cancelled job task,
a still-running child and a cleared running claim, then reaped its owned child.
This is a controlled reproduction, not merely a source hypothesis, and it is
not fixed by the mobile change. Parent search found only cron-init substitution
in existing run-ownership tests, with no actual cron execution tests. Preserve
the cwd-backed cron DB path and repair process ownership before extraction.

## Execution checkpoint and review package, 2026-10-28

The [execution record](REFACTOR_EXECUTION.md) reconciles all eight original
concerns, independent source-review coverage/omissions, explicit architecture
decisions, and ordered work packages with observable closure gates. It
supersedes the incidental next-slice ordering without discarding prior evidence.

Package 1 is implemented: code/writing review profiles and criteria, frozen
input integrity, content-verified full selected-file/diff ranges, citation
grounding, bounded pre-inference admission and no-window review launches.
Recorded failures drove corrections rather than relaxed controls. Final
validation: 51 review tests, 113 contracts, 17 Node checks and three real
installed-reviewer calibration cases passed, no skips. Audit/syntax passed;
two native dependency deprecation warnings and the sandbox Git-ignore warning
remain. The [review guide](../features/ADVERSARIAL_REVIEW.md) owns exact commands,
artifact locations, intermediate failures, source-review limits and calibration
scope. No new modeled transition or production permission boundary changed,
so proofs and full lifecycle/permission acceptance were not rerun for this tool.

This closes a reusable review-execution package, not the entire original
review/testing/focus workstreams. Next is application/task and cron ownership
as one coherent runtime package. Model curation, measured startup improvement,
private-local reliability and physical-device/this-host acceptance remain open.
All existing unrelated edits and active hosts were preserved.

## Application-task and existing cron extraction, 2026-10-28

The existing interval-script API, validation and cwd-backed `loom_cron.db` now
have explicit runtime/repository and HTTP owners under `exo.runtime.cron` and
`exo.web.cron_routes`. `BackgroundTasks` owns auxiliary tasks and schedulers;
Main retains composition and generation admission. No new cron handler feature
or execution authority is introduced. A dedicated service never imports Main.
Startup failures now enter cleanup, and repeated cancellation cannot detach
application cleanup or an owned job's late spawn/process teardown. Overlap
exclusion persists until process cleanup and result persistence finish.

Real-process regressions cover successful/nonzero exits, cwd/output, timeout,
cancellation, repeated cancellation, late spawn and overlap. Cleanup failure
retains exclusion and persists `cleanup_failed`; later skip ticks preserve that
status. A failed result save also retains exclusion to prevent an automatic
duplicate execution, and propagates to the application's background-error log.
Automated repair/resume of blocked jobs is not implemented. Script scanning is
unchanged and does not sandbox deliberately detached descendants. Windows
teardown cannot reconstruct an already-exited parent's detached child tree.

Validation exposed a shared test-fixture race: an auxiliary DB callback could
reopen SQLite after teardown, so a new fixture initialized the old shared
connection while transaction writes used the new, uninitialized path. The
fixture now closes admission, drains owned callbacks, closes through its real
captured function and only then restores the DB path. A two-lifetime regression
checks that callback finalizers still use the old initialized DB and the next
fixture starts independently. Production database semantics are unchanged.

Retained failures: `%TEMP%/loom-check-evidence-qh7i9_4l` includes a fixture setup
mistake and sandbox-denied disposable-child termination; all recorded remaining
owned children were reaped. `jahld8j7` exposed a seeded-job fixture expectation.
`bahcr2nl` had passing assertions but leaked fixture SQLite workers, so its
worker was stopped and that run is not a pass. `xbvks6p1` hit a 90-second case
budget; the unchanged isolated browser scenario passed in 102.04 seconds
(`ogh_5nof`), motivating a larger subsequent budget. The first isolated
acceptance core (`loom-check-acceptance-f7s8v58n`) had 786 passes and one
uninitialized-table failure, prompting the shared-fixture correction.

Review `5f6f4a8b-655c-4a07-bbb8-12d81aa39871` had no usable reader and supplied
no source assurance. Review `6d1512f1-1bd8-41e3-8ffd-05d1438cfd2d` inspected
the modules and bounded Main slices; it prompted visible teardown-failure
status and the reaped-group guard. Its lease-binding and cron-init concerns
match pre-existing behavior and were not silently counted as new regressions.
The final runner review (`exo-adversarial-voba7p1w`, child
`f444fb74-31b8-4ebd-bfee-a39c1138d978`) returned findings but failed its full
input-coverage gate; it is not a clean or complete review. Parent triage
confirmed deliberate fail-closed result-save exclusion with a disposable control
and verified that run completion overwriting archive/disabled status predates
the extraction. No further policy change follows from those suggestions.

Final commands: maintained lifecycle/contracts suites; targeted provider/manual
context checks; coordination proof/oracle check; audit/syntax; isolated lifecycle
preflight (now including application-services and shutdown regressions). Actual
outcomes and retained final artifact paths belong to the implementation handoff.
Paid generation/device/physical-focus acceptance remains separate; native skips
are not passes. No permission reducer or grant policy changed.

## 2026-10-29: Main workspace-preview and Admin status route extraction

Two bounded read-only HTTP seams moved out of the root servers. Neither carries
new state: dependencies are injected and resolved per request.

- `exo/web/workspace_routes.py` owns `/api/browse-dirs`,
  `/api/conversations/{id}/file`, `/artifacts`, `/workspace-files` and
  `/workspace-git`, with the image/preview allow-list and component-aware
  containment checks. Supplied dependencies are the shared database module and
  `exo.web.loom_instances`; the project directory still comes from the stored
  conversation, so no instance or config copy is held. Chat-item publication
  stays in Main because it needs live run authority (`_active_generations`,
  capability scope) and belongs to a state-owner migration.
- `exo/web/admin_status.py` owns `/api/admin-status`, `/api/status`,
  `/api/acceptance` and `/api/generations-proxy`. Admin injects its identity
  projection, the live `INSTANCES` mapping, the probe, the instance GET
  transport and the acceptance piece functions, all resolved per request.

server.py 13,604 -> 13,403 lines; admin_server.py 3,523 -> 3,472.

Evidence: the pre-existing real-HTTP `tests/test_project_file_route.py` passes
unchanged against the moved module; new `tests/test_workspace_routes.py` (8
cases: visible-directory listing, file-path refusal, artifact ordering, no-store
header, `.env` privacy, traversal refusal, absent repository, 404s) and
`tests/test_admin_status_routes.py` (8 cases, fakes only) pass. The `storage`
suite's first run was 200 passed and 1 failed on a parent test expectation; the
expectation was corrected to the module's real contract and the three touched
files then ran 28 passed. `tools/check.py syntax` (535 files) and
`tools/check.py audit` pass.

Review note: Admin child run `285a312f` (Claude Code, verified
`claude-sonnet-5-5`) wrote the module, the include and the tests, then failed
with a provider session limit, so it never verified its own work; the parent ran
the suite. Parent review found one unauthorized behavior change: `/api/status`
had been made to synthesize an `{"status": "error"}` row for a raising probe
through `gather(return_exceptions=True)`. That is reverted to the original
fail-the-poll semantics, and the new test asserts the legacy behavior instead of
inventing a row shape the dashboard never consumed. The child's explicit
`timeout=2.0` arguments match `_get_instance`'s existing default and change
nothing. A follow-up read-only turn-stage child (`c992386d`) was refused
immediately by the same provider limit and produced no findings.

Observation for R7, deliberately not changed: `/workspace-files` lists arbitrary
dot directories (e.g. `.hidden`) and hides only `.git`, `.aws`, `.ssh`,
`.codex`, `.agents`, `.venv`, `node_modules`, `.env*` and `*.pem`/`*.key`
(`exo/workspace/workspace_browser.py:13`). That is today's behavior and the
existing UI needs `.claude`; which dot directories should be browsable is a
review decision, not an extraction side effect.

Next: bookmarks, branch pins and state-card resource routers (no test currently
names those routes), then the chat-item publication owner, then the
`_handle_claude_generation` stage map once a provider budget is available. The
unrelated in-progress public-HTTPS work in the same checkout was left unstaged,
including its server.py hunks and its `tests/suites.toml` line. Turn-start
timing still needs a human-controlled Main reload; no host was restarted and no
policy, grant, database or session semantic changed.

## 2026-10-29 (later): OODA turn extracted, and the seam rule it taught

`_handle_ooda_generation` (459 lines) now lives in `exo/generation/ooda_turn.py`;
`server.py` went 13,404 -> 12,867 across the Dream and OODA moves. The moved body
is byte-identical except that the ten root symbols it touched became `deps.*`,
and a shared-registry probe confirmed `deps.active_generations is
server._active_generations` (no copy of live state).

Three failures, all real, all fixed:

- `test_all_generation_families_persist_model_attestations` greps a handler's
  source for the attestation call. It now reads the module that owns the body.
- `test_nonstreaming_ooda_records_response_arrival_without_changing_generation`
  patches `server.sync_chat`; the moved module had captured its own reference, so
  the handler reached a live model server instead of the test double. Model and
  provider calls are now injected (`deps.sync_chat`). Rule for the remaining
  turns: any root symbol a test monkeypatches must resolve through `deps` at call
  time, or the test silently stops testing Loom.
- `tests/test_admin_instance_lifecycle.py` calls `admin_server.api_status()`,
  which the earlier Admin extraction deleted. Those tests live in `lifecycle`,
  which had not been run when that commit was made. `admin_status.endpoint_for`
  now exposes the mounted endpoints under their original names; the 25 tests in
  that file pass.

Evidence: `providers` 491 passed / 2 skipped; `lifecycle` 582 passed / 4 skipped
with the two failures above, fixed afterwards and re-checked on the affected file
only (the full lifecycle suite was not re-run); `syntax` 538 files; `audit`
clean. Residual giants in `server.py`: `_handle_weave_generation` (382),
`_handle_goose_generation` (712), `_handle_claude_generation` (1,760).

## 2026-10-29: Weave turn extracted

`_handle_weave_generation` (384 lines) moved to `exo/generation/weave_turn.py`
with the same recipe as Dream and OODA; `server.py` is now 12,509 lines, down
from 13,404 when this block of work started. The body is unchanged apart from
`deps.*` on the injected symbols.

Two seam details worth carrying forward:

- Weave calls `stream_chat`, an async generator, and `conftest.py` patches
  `server.stream_chat` to keep tests off a live llama server. It is injected
  (`deps.stream_chat`) for exactly that reason; a module-level import would make
  every test silently call the real host.
- A tidy pass removed `sync_chat=` from the first wrapper instead of Weave's, and
  the telemetry test caught it immediately (`TypeError: missing positional
  argument 'sync_chat'`). Positional text edits across two similar wrappers are
  unsafe; target wrappers by name.

`test_all_generation_families_persist_model_attestations` now follows a wrapper
to the module that owns the body, so it will not need editing for Goose or
Claude. An earlier regex matched any `x.run_y(` call and followed Goose's
`gemini_client.run_...`; it is anchored on the wrapper's `await <mod>.run_<turn>(
websocket` shape.

Evidence: `test_api.py` + `test_turn_telemetry_recovery.py` +
`test_model_attestation.py` 117 passed; `roleplay` 45 passed; `syntax` 539 files;
`audit` clean. Dynamic probe: the wrapper reaches the moved body and emits its
error and idle events through the injected callbacks. Residual: goose (712) and
claude (1,760).

## 2026-10-29: Goose turn extracted

`_handle_goose_generation` (714 lines, 28 dependencies) now lives in
`exo/generation/goose_turn.py`; `server.py` is 11,839 lines, down from 13,404
when this extraction block began. Four turns are out (dream, ooda, weave,
goose); Claude (1,760) is the last one.

Process notes that matter for Claude:

- The mover's dependency map is cumulative, so the generated `TurnDeps` carried
  four weave-only fields. Pruning "unused fields" with a regex over
  `^    name:` also deleted five *local annotations* inside the body
  (`content_blocks`, `current_block`, `result_info`, `model_attestation`,
  `first_token_ms`). The module was rebuilt from `git show HEAD:server.py`
  instead of patching the damage, and the dataclass is now generated from the
  fields the body actually uses (28 fields, exact match with the wrapper).
- `tests/test_dream_claude_routing.py` greps `server.py` for the Weave output
  token setting; the previous commit moved that code, and only the `providers`
  suite caught it. The test now reads `server.py` plus `exo/generation/*.py`.
  Lesson repeated: run `providers`, `continuity` and `contracts` after any turn
  extraction — source-grep and dispatch tests live there, not only in `storage`.
- Goose resolves providers through module objects (`goose_client.run_goose`,
  `turn_recovery.events`), so provider-level patches keep working. No test
  patches the from-imported `provider_contract`/`failure_text` helpers at server
  root, so those stay direct imports.

Evidence: `providers` 491 passed / 2 skipped; `continuity` 422 passed;
`contracts` 113 passed; `test_goose_acp.py` + `test_api.py` + telemetry +
attestation 165 passed; `syntax` and `audit` clean. Dynamic probe: the wrapper
reaches the moved body and emits its error and idle events through the injected
callbacks.

## 2026-10-29: Claude turn extracted; every provider turn now has an owner

`_handle_claude_generation` (1,762 lines, 42 dependencies) moved to
`exo.generation.claude_turn`. `server.py` is 10,128 lines, down from 13,404 at
the start of this block: 3,276 lines out, 24% of the file, with five turn
modules (`dream_turn`, `ooda_turn`, `weave_turn`, `goose_turn`, `claude_turn`)
and two route modules owning what used to be inline.

How the last move was kept honest:

- Before touching the body, the nine names that tests patch at `server` root and
  the body uses were listed (`_ws_send`, `_ws_broadcast_all`,
  `_active_generations`, `_generation_snapshots`, `_application_tasks`,
  `_update_gen_snapshot`, `_prepare_agent_handoff`,
  `_teardown_child_provider`, `_send_generation_idle_if_quiescent`). All nine are
  injected, so the wrapper resolves them per call and the patches still land.
  None of the body's 25 imported names is patched at root, so those stay direct.
- The dataclass is generated from the fields the body actually uses, with types
  taken from the live objects (dict -> MutableMapping, set, callable), not from
  a hand-written guess. 42 of 42 mapped fields used.

Two source-grep tests had to follow the code, both in the "test reads server.py
text" style that silently rots when code moves:
`test_provider_contract.py::test_antigravity_only_accepts_provider_confirmed_model_identity`
(now reads `server.py` plus `exo/generation/*.py`) and the attestation guard,
which now checks both the wrapper's wiring and the owning module's body.

Evidence, all six affected maintained suites: providers 491 passed / 2 skipped,
continuity 422, contracts 113, permissions 417, storage 202, lifecycle 584 / 4
skipped — 2,229 passed, 0 failed. `syntax` 541 files, `audit` clean. Dynamic
probe: the wrapper reaches the moved body and emits its error and idle events
through the injected callbacks.

What is left in `server.py` is now the part that was always the real shape of
the program: admission and queue dispatch, websocket routing, permission
routing, startup/shutdown, and the routes that own live state.

## 2026-10-29: Claude Code hook extracted; queued-generation dispatch attempted and reverted

`handle_cc_permission` (417 lines, 18 dependencies) moved to
`exo/permissions/cc_hook.py`; `server.py` is 9,738 lines. The route keeps its
decorator and a thin wrapper, so `/api/cc-permission` and every caller are
unchanged. Eight of its dependencies are patched at `server` root by the
permission tests (`_pending_hook_permissions`, `_permission_rules`,
`_active_websockets`, `_event_router`, `_find_client_websocket`,
`_permission_wait_limit`, `_broadcast_permission_resolved`, `_ws_broadcast_all`);
all are injected, and the `permissions` suite passes 417. Live probe: a POST with
an empty body still answers `{"allow": false, "decision_source": "loom_lifecycle"}`
for a request with no conversation owner.

### The dispatch attempt, and why it is not in this commit

A second cluster was attempted — `_generation_task_entry`,
`_launch_generation_task`, `_launch_generation_task_admitted`,
`_dispatch_ready_queued_generations` (458 lines) into
`exo/runtime/generation_dispatch.py` — and then reverted entirely. Three
distinct failures, each structural rather than a typo:

1. **State sat between the functions.** `_queued_generation_dispatch_lock` was a
   module-level lock declared inside the cut region, so it silently left
   `server.py`; `conftest.py` patched it by name and 55 tests errored at setup.
   Injecting it back fixed that one and exposed the next.
2. **Mutated globals are not read-only dependencies.** `_gen_seq += 1` marks the
   name as assigned, so the dependency scan treated it as local; the module
   raised `NameError` at the first queued launch. A frozen deps object cannot be
   incremented, so the counter needs a callable (`next_gen_seq()`) or stays
   module state.
3. **Sibling calls are test seams.** `dispatch` called its own module-local
   `_launch_generation_task`, so `monkeypatch.setattr(server,
   "_launch_generation_task", ...)` stopped reaching it, and the injected
   launcher must not be handed `deps` (the test double is a plain function).
   Passing it through deps fixed the queue tests but left `contracts` and
   `continuity` failing.

The revert restored the four functions verbatim from `HEAD:server.py` and
deleted the module; `providers`, `continuity`, `contracts`, `permissions`,
`storage` and `lifecycle` all pass afterwards. The lesson for the next attempt:
that cluster's state (lock, counter) and its launch seam are part of the
interface, and they must be designed before the bodies move — not discovered by
watching suites fail.

Evidence for this commit: `permissions` 417 passed; six-suite sweep green after
the revert; `syntax` and `audit` clean; `/api/cc-permission` probed over HTTP.


## 2026-10-30 — generation launch and queue dispatch

The four-routine cluster that the previous attempt had to revert is now out of
`server.py`: `_generation_task_entry`, `_launch_generation_task`,
`_launch_generation_task_admitted` and `_dispatch_ready_queued_generations`
(458 lines) moved into `exo/runtime/generation_dispatch.py`. `server.py` went
from 9,738 to 9,386 lines. The interface was designed before the bodies moved,
which is what the earlier attempt was missing:

- **The state stays in Main.** `_gen_seq` remains a module global and is
  advanced by a new `_next_generation_seq()` that the module receives as a
  callable. `_queued_generation_dispatch_lock` and
  `_generation_admission_lock` are still declared in `server.py` because
  `conftest.py` replaces them by name for each test loop; the module gets the
  current objects through `DispatchDeps.dispatch_lock` /
  `generation_admission_lock`, resolved per call.
- **Sibling calls go through the bundle.** `dispatch` calls
  `deps.launch_generation_task(...)` and the admitted path calls
  `deps.generation_task_entry(...)`, never its own module-local names, and it
  never forwards `deps` to them. `monkeypatch.setattr(server, ...)` therefore
  still intercepts every internal hop; the test doubles are plain functions and
  would reject a `deps` keyword.
- **`GenerationLaneOccupied` moved to the module** and is imported back into
  `server.py`, so `pytest.raises(server.GenerationLaneOccupied)` and the
  `except` clauses in Main still name the same class.
- **One builder, thirty fields.** `_dispatch_deps()` in `server.py` reads every
  seam from module scope at call time. Thirty fields, all of them names a test
  patches or that can reach a provider: the registries, the locks, the timing
  helpers, the draft/cursor/idle helpers, `ws_send`, `find_client_websocket`,
  `provider_lane_occupied`, `truthy_setting`, `mode_for_cc_model`, and the four
  launch routines themselves.

Two source-reading tests in `tests/test_tree_send_static.py` asserted strings
that had moved (`"type": "queue_started"`,
`task._client_instance_id = client_instance_id`). They now read `server.py`
plus `exo/runtime/generation_dispatch.py` through one helper, the same
treatment `test_provider_contract.py` and `test_dream_claude_routing.py` got
when the turns moved.

Verification: targeted run of the ten files that patch these names (208 passed
after the test fix); `providers`, `continuity`, `contracts`, `permissions`,
`storage`, `lifecycle` all exit 0; `tools/check.py syntax` clean over 543 files.
The three `public_ssl_context` hunks in `server.py` were filtered out of the
commit, as before.


## 2026-10-30 — the conversation socket loop

`_continue_ws_chat` — 365 lines, the body that runs for the life of every
`/ws/chat/{conv_id}` page — moved to `exo/web/ws_chat.py` as `run_ws_chat`.
`server.py` went from 9,386 to 9,056 lines. The endpoint `ws_chat` stays in
Main: accepting the socket, recording `client_instance_id`, joining
`_active_websockets`, registering with the event router and replaying the
queue state are all one-time setup that belongs next to the route.

The loop reads one JSON message at a time and routes seven actions (ping,
request_snapshot, cancel/interrupt, subscribe_run, permission answer, compact,
generate). It holds no state: eighteen fields in `WsChatDeps`, all resolved by
`_ws_chat_deps()` at call time. Nine of them are names tests replace on
`server` (`_active_generations`, `_active_websockets`, `_event_router`,
`_pending_hook_permissions`, `_find_client_websocket`,
`_launch_generation_task`, `_send_active_gen_state`,
`_websocket_can_subscribe_run`, `_ws_reply`), so the seam rule applies
unchanged.

One naming trap, caught by the first test run: `server.py` already defines an
endpoint function called `ws_chat`, and a module-level `def` rebinds the name
that `from exo.web import ws_chat` had just bound. The wrapper called
`ws_chat.run_ws_chat` on a function object. The import is aliased
(`ws_chat as ws_chat_routes`) so the endpoint keeps its name and the module
keeps its own.

Six test files call `server._continue_ws_chat(...)` directly, so the wrapper
keeps that name and signature exactly. Verification: those six files plus
`test_parallel_agents`, `test_turn_telemetry_recovery` and
`test_websocket_transport` — 205 passed, 2 skipped; then `providers`,
`continuity`, `contracts`, `permissions`, `storage`, `lifecycle` all exit 0.
