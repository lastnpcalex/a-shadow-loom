# Sensitive child agents: verification of the Gemini review

Initial audit: 2026-10-21. The findings and line references below record the
pre-repair checkout; implemented repairs and verification are recorded at the
end. Pre-existing workspace changes were preserved. Source inspection,
synthetic probes, and test outcomes are evidence; model opinions and an absence
of errors are not acceptance evidence.

## Assessment

The completed-only handoff restriction is real. The original recommendations
also contain stale claims and propose two changes that would weaken existing
boundaries: implicitly adding whole-workspace reads and treating a local
transport as sufficient evidence of a human browser.

Three separate concepts need explicit names in the UI and tool responses:

| Setting | What it controls | What it does not establish |
| --- | --- | --- |
| `profile="local"` | Inference route through Claude Code and llama-server | Private output, successful tool use, or model identity verified at runtime |
| `access.sensitive=true` | Local inference admission and withholding raw child output from parent tools until human release | OS isolation, a shell/network ban, or exclusive ownership of files against the parent |
| Search Space workspace policy `sensitive` | Local-only history/search disclosure and routing | A general filesystem sandbox or prohibition on cloud conversations in that folder |

References: `server.py:565`, `server.py:663`, `agent_access.py:98`,
`agent_access.py:127`, `loom_agent.md:74`, `SEARCH_SPACE.md:27`.

## Recommendation-by-recommendation findings

| Original claim or recommendation | Verdict and evidence |
| --- | --- |
| Failed sensitive runs cannot release a handoff | Confirmed. `server.py:1851` permits only `completed`; `static/chat.js:2027` hides the editor otherwise. The synthetic route probe returns 409 for failed and paused runs and 200 for completed. |
| Sensitive children cannot use shell/network tools | Refuted for writers. `agent_access.py:127` retains ordinary approval checks; `server.py:683` strips shell from read-only children. Sensitive writers retain shell/network tools. `tests/test_agent_access.py:156` exercises normal approval transport. |
| Narrow reads prevent root-wide exploration | True by design. Root-wide exploration exceeds a narrow declaration. Glob already resolves a literal directory prefix (`agent_access.py:141`, `tests/test_agent_access.py:128`). Use explicit granted paths. |
| Automatically add `.` to reads | Reject. This broadens disclosure and adds conflicts with every independent writer. A deterministic probe changed a disjoint writer conflict from false to true after adding root read. |
| Read-only children cannot run shell commands | Superseded for reviewed programs. A child with neither write nor execute is still refused, but `access.execute=True` now permits execution without a workspace write. Commands such as pytest can write caches and artifacts, so a writer still needs declared scratch/write paths. |
| A wait timeout means the run failed | Refuted. `mcp_loom_agents.py:336` returns the current record on deadline expiry; it does not cancel the child or change its status. Queue reasons already distinguish workspace, local-inference, and worker capacity. |
| Local tool-format incompatibility explains high failure rates | Unproven. The route and terminal-result check exist, but neither establishes failure frequency or cause. Missing terminal results have several possible causes. Measure adapter outcomes and stages before attributing failures to Qwen. |
| Parent tools cannot see private raw errors/output | Confirmed and intentional. `agent_access.py:98` uses an allowlist. Ordinary non-sensitive local runs return their evidence normally. |
| Sensitive completed runs need a clearer parent handoff contract | Supported. `result=null` plus lifecycle status leaves the driver to infer disclosure state. Existing prose explains human release, but a structured state would be less ambiguous. |
| Browser classification can fail without Origin/Referer | Confirmed conditional limitation, not demonstrated as the default browser failure. `loom_auth.py:293` and `tests/test_agent_access.py:313` deliberately deny headerless, credentialless clients. The existing real Chromium no-pairing handoff test passes. This audit did not reproduce a particular privacy extension. |
| Fix browser classification using loopback or Host alone | Reject. Native MCP calls use that same local transport and Host. The fallback would disclose private records to ordinary parent tool calls. Current Origin/Referer classification is itself cooperative transport classification, not authentication against header forgery. |
| Child approvals are permanently lost after refresh because subscription happens later | Refuted as stated. `server.py:9574` replays pending permissions immediately after an authorized subscription; `static/chat.js:1672` subscribes active children. A different observed failure needs its own trace. |
| Admin cannot see child runs or approvals | Refuted. `server.py:1606` projects active children; pending requests are included and `static/admin/admin-supervision.js` renders them. Child logs, release, resume and cancellation are a narrower remaining gap. The Cancel turn button requires a generation draft ID. |

## Additional confirmed monitoring defect

`server.py:1606` queries children with statuses `queued`, `launching`, `running`,
and `cancelling`. The supervisor uses `cancel_requested` when teardown has not
been verified (`agent_supervisor.py:493`). As a result, the active Admin list
omits the child whose process/scope can still be held.

A disposable-database probe called the actual projection and release handlers:

| Synthetic child status | Included in Admin active list | Human handoff route |
| --- | --- | --- |
| running | yes | 409 |
| cancel_requested | no | 409 |
| paused | no | 409 |
| failed | no | 409 |
| completed | no | 200 |

Paused/failed/completed omission from an *active* list is not independently a
bug. Omission of unverified teardown is. The probe stubbed browser classification
and relay authorization, so it establishes status handling only, not auth
acceptance. It used synthetic content, a temporary database, and no provider.

## Repair order and acceptance conditions

1. Correct the Admin child status projection and distinguish queued, inference
   startup, working, awaiting approval, stopping, and unverified exit. Include
   queue reasons and attestation strength. Verify that held scopes stay visible
   until exit is confirmed. Keep raw sensitive diagnostics on the human path.
2. Allow a human-written handoff from failed and paused sensitive runs once
   provider exit is confirmed. Retain exact branch/cursor checks and idempotent
   continuation. Do not mark failure as success, auto-copy errors, or release
   raw logs. Test failed/paused/no-output cases, duplicate clicks, branch
   mismatch, native caller rejection, and preservation of unsent drafts.
3. Expose separate lifecycle, disclosure, and wait outcomes to parent tools:
   `awaiting_human_release`, `released`, and a deadline-expired wait outcome
   should not require a new scheduler lifecycle state. A terminal private run
   with no release must say that output is withheld, not suggest rerunning it.
4. If failure categories are exposed, create a bounded host-owned enum at the
   failure source, not by relaying or summarizing arbitrary error strings.
   Keep private paths, exception details, request inputs and output withheld.
   Quota, unavailable inference, transport failure, and unconfirmed teardown
   need different recovery instructions. Add disclosure negative controls.
5. Repair contradictory documentation alongside these changes:
   `SUBAGENT_ACCESS.md:31` still requires pairing and its later paragraph bans sensitive shell/network;
   `formal/agent_access/README.md:20` repeats both obsolete claims. The current
   agent contract and runtime explicitly allow normally approved operations.
6. Add browser acceptance with absent Referer, ordinary no-pairing access,
   native headerless MCP, wrong Origin and reconnect. Preserve native parent
   redaction; design an explicit browser proof/fallback if needed. Fetch
   metadata is a hint, not an authentication guarantee. Re-enabling legacy
   pairing or accepting Host-only clients is not an incidental repair.
7. Add Admin links/actions for the exact child run and a bounded human failure
   history. Use the existing relay authorization and verified teardown path;
   do not reuse generation draft cancellation for child IDs.
8. Make private recovery an explicit workflow: the human inspects raw evidence,
   resumes a safely stopped child or commissions a bounded local diagnostic,
   then releases only the selected findings. A cloud parent's stronger debugging
   ability does not authorize bypassing the private-output boundary. Sensitive
   workspace search policy should not be presented as file isolation.
9. Bound unproductive tool retries, separately from process heartbeat and
   inference timeout. Repeating the same oversized read or undeclared search
   should produce a recoverable, content-free stall signal. Give source-check
   workers exact file ranges and a tool-call budget, and return the first
   failure instead of retrying an unchanged request. A prompt-only budget is
   guidance; host-enforced budgets and recovery need separate implementation.

## Deterministic verification

Executed against the live checkout:

```powershell
C:\Python314\python.exe -m pytest -q -p no:cacheprovider tests/test_agent_access.py tests/test_agent_supervisor.py tests/test_child_run_contract.py tests/test_agent_activity_browser.py tests/test_admin_supervision.py tests/test_loom_auth.py
```

Result: **133 passed in 182.38 seconds**. Includes real headless Chromium with
disposable fixture servers; no paid model calls in this regression command.
These passing tests do not prove coverage of failed sensitive handoff,
header-stripped browser configurations, or the Admin status omission.

Additional direct checks:

- `tool_error` for a sensitive writer: Bash/execute and WebFetch/network have no
  scope denial; Write/elsewhere is rejected; Read/inputs/a is accepted. Normal
  permission decisions remain separate.
- A disjoint writer changes from no conflict to conflict when another child's
  read scope is broadened to `.`.
- Actual Admin/release handler results appear in the status table above.
- Local `/health` returned 200 and `/v1/models` listed the requested Qwen. This
  establishes availability at one instant, not worker correctness or capacity.

## Model-specific worker evidence

All tasks used explicit read paths, no write access, no nested delegation, and
`sensitive=false`: their inputs were non-sensitive source files for this audit.
This intentionally kept their diagnostic output available. Regression tests and
executable probes ran in the parent; child source assessments require independent
checking.

| Worker | Run ID | Recorded outcome |
| --- | --- | --- |
| Claude Sonnet 5.5 (`claude-sonnet-5-5`) | `9c425eda-3196-466a-8665-294667005645` | Failed before the check: account session limit. Requested launch only; no runtime model response verified. No older-model substitution. |
| GLM 5.3 Flash (`z-ai/glm-5.3-flash`) | `271efb7c-f00a-4e1d-83a4-73fc22798224` | Cancelled after observed repeated tool errors; verified stopped (`pid=null`). Provider-response model evidence verified. See trace evidence below. |
| GLM 5.3 Flash, bounded retry | `00bacc2b-ca79-47c8-8ea9-be6879065908` | Completed correctly with the same model. Three explicit line ranges, no exploration, stop on first error. Native duration about 4.3 seconds for four turns. Provider-response model evidence verified. |
| Gemini 3.8 Flash High | `f8ee11ce-c03c-41db-ae32-cdb42f14d599` | Completed. Confirmed writer shell/network behavior, harmless wait expiry, stale documentation and ambiguous release state; correctly left model-format failure frequency unproven. Harness evidence reports `gemini-3.8-flash-high`; this is not the same evidence level as a provider response. |
| Local Qwen 3.8 27B | `b1a03bf6-45fd-44dc-ab41-1c8bdcc523b0` | Completed its one-file access truth table; findings matched the executable probe. Provider-response model evidence verified. Native duration about 256 seconds for two turns. |

This small sample illustrates quota failure and potentially substantial local
latency, not general model quality rankings or production failure rates. Keep
Qwen tasks small and concrete, cap parallel local inference to observed capacity,
and distinguish slow initial response from process failure. Keep GLM/Gemini
checks bounded and verify their citations instead of accepting narrative
confidence. Do not infer a completed check from model identity alone.

### Observed GLM retry loop

The first GLM worker remained active for about nine minutes. A bounded
non-sensitive tool-event inspection (sequences 101-600) contained 17 tool
results, of which 12 were errors: three root Grep requests omitted the required
explicit granted path, and nine Read requests exceeded the tool's file/context
size limit. Later inspected events showed further oversized reads. The errors
explicitly instructed the worker to use offsets and limits; it repeatedly
requested all of the approximately 624 KB `server.py` instead. None of this
requires inspecting or exposing internal reasoning text.

The worker was deliberately cancelled, its terminal status and cleared PID
were verified through wait/get, and the same model was given a smaller
extraction task with explicit Read offsets/limits. That retry completed with
correct extraction in about 4.3 seconds of reported native execution. A direct
assertion over its recorded tool events verified exactly three Read calls,
the requested ranges, and zero tool errors. This is a narrower task, not a
controlled speed comparison or a general failure-rate estimate.

The access and read-size denials did their jobs. Broadening permissions or
lifting read limits would be the wrong remedy. Actual call budgets, repeated
error detection and an authorized way to redirect a running child are stronger
controls than asking a parent to infer useful progress from heartbeats.

## Implemented repairs

The follow-up repair preserves declared access, local-only sensitive admission,
native parent redaction, and the existing permission bridge. It does not add
whole-workspace reads or classify Host/loopback alone as human traffic.

- Stopped completed, failed and paused sensitive children can release an
  explicitly written human handoff. A retained PID or active/stopping status
  prevents release. Existing branch/cursor checks and continuation idempotency
  remain in force. Per-child control locks serialize release, resume and cancel;
  explicit recovery clears the previous release so new work stays withheld.
- Run projections expose separate disclosure, execution and recovery states,
  human-review availability, and allowlisted host-owned failure kinds. Raw
  private diagnostics remain withheld. Wait responses distinguish terminal
  lifecycle from an elapsed wait deadline without cancelling the child.
- A bounded guard pauses after three failures of the same normalized tool and
  arguments without an intervening recorded success. Partial argument chunks,
  duplicate/orphan results and preliminary observations are handled explicitly.
  AGY's empty completion markers remain provisional until actual output/error
  arrives. The failed outcome is saved before provider teardown; pause/recovery
  is published only after verified exit. Teardown failure or an unexpected crash
  with a retained PID keeps the scope and reports unverified exit.
- Admin retains `cancel_requested` children, displays queue/model evidence,
  includes the 30 most recently stopped children by finish time, and offers
  exact-instance child Cancel/Resume actions through the existing relay gate.
  Child identifiers are normalized independently of generation draft IDs.
  Ambiguous control requests are never replayed automatically. Exact child Chat
  links now open the named card, including older rows beyond the normal limit.
- Referrerless same-origin browser fetches can use the browser's Fetch Metadata
  tuple when pairing is disabled. Cross-site, incomplete, contradictory-origin
  and headerless native requests remain redacted. Pairing-enabled instances still
  require browser credentials. The UI shows a useful notice when browser review
  proof is absent rather than silently hiding all explanation.
- MCP control transport is discovered with a read-only probe before a mutation;
  timeout/protocol ambiguity after submission returns an unconfirmed-outcome
  message instead of retrying a spawn/cancel/resume using another protocol.
- The agent contract and access/formal-boundary documentation now agree with
  the runtime. Existing Lean proofs were not changed or extended to cover these
  lifecycle and transport additions.

The guard is deliberately narrow: successful tool use resets failure counts,
so it does not detect all possible unproductive loops or impose a total tool
budget. This avoids treating legitimate test/fix cycles as repeated failures.
Only explicit structured error flags count; free-form result prose is not
parsed into failure authority. Failure kinds do not infer quota or model quality
from arbitrary provider text. Browser transport hints remain a cooperative
classification, not credentials against deliberate native header forgery.

Repair work used Gemini 3.8 Flash High for the isolated Admin contribution,
GLM 5.3 Flash for bounded documentation edits, and local Qwen 3.8 27B for a
one-file guard check. Parent review corrected integration gaps in child output:
namespaced IDs at the Main boundary, a missing deep-link handler, stale pairing
wording, and a pending Resume action that otherwise stayed disabled. Child
prose claims were not used as proof that those flows worked.

Backend changes and the additive `failure_kind` migration load on the next
human-controlled Main/Admin reload. The active hosts were not restarted or
reconfigured during repair. Frontend asset versions were advanced for the
updated scripts. No private production logs were released for testing.

### Final repair verification

- Combined regression run across 21 test modules: **489 passed, 1 skipped in
  379.42 seconds**. Coverage includes real Chromium handoffs and no-referrer
  requests, Admin child history/actions on mobile and desktop, exact child links,
  actual Admin-to-Main relay routing, auth/disclosure negative controls, five
  representative child routes with disposable providers, teardown and repeated-error
  behavior, recovery/context, image-job compatibility, and permission conformance.
- Three additional focused checks passed for migration of the previous child
  schema without losing evidence, history failure without losing live
  supervision, and no replay after an uncertain control mutation.
- Python compilation passed for the nine changed runtime modules. Node syntax
  checks passed for Main app/chat and Admin supervision. Staged diff checks
  passed. Existing unrelated workspace changes were not included in the commit.
- Subsequent parent-run verification used explicit unique temporary roots after
  a shared-default-root collision was identified; the repository's pre-existing
  conftest changes were preserved. A scheduler test now waits for queue metadata
  rather than assuming it is ready as soon as two providers have started.

The regression command used `C:\Python314\python.exe -m pytest -q -x -p
no:cacheprovider --basetemp=<unique temporary directory>` with these modules:

```text
tests/test_sensitive_subagent_repair.py
tests/test_sensitive_subagent_repair_browser.py
tests/test_admin_child_controls.py
tests/test_admin_child_controls_browser.py
tests/test_agent_access.py
tests/test_agent_supervisor.py
tests/test_child_run_contract.py
tests/test_admin_supervision.py
tests/test_admin_auth.py
tests/test_loom_auth.py
tests/test_loom_agent_prompt.py
tests/test_image_generation.py
tests/test_recovery_budget.py
tests/test_database.py
tests/test_agent_event_batching.py
tests/test_child_context.py
tests/test_agy_quota_and_stream_repair.py
tests/test_agy_update_regressions.py
tests/test_agent_activity_browser.py
tests/test_codex_permissions.py
tests/test_permission_policy.py
```

Repair worker records, all collected with wait/get and verified stopped:
Admin `bb673953-5866-4e52-b8b5-23a3cd69a503` (Gemini, harness-level identity);
docs `c13cd57a-b175-4ea0-bce1-b572f2162425` (GLM, provider-response identity);
guard review `34f3c9a4-ccb4-4072-9cc1-8ac02bff4603` (Qwen, provider-response
identity). Native model reviews are distinct from the deterministic provider
fixtures: the running production hosts have not loaded this repair yet.

## Sonnet adversarial review and reusable workflow — 2026-10-21

The requested reviewer was Claude Sonnet 5.5 (`claude-sonnet-5-5`), medium
effort, explicitly non-sensitive. These were isolated real Loom-supervised
children with temporary databases/listeners and frozen code copies, not jobs
in the live instance's Agents panel. No production host was restarted. Effort
was recorded at the actual adapter call; successful reviews also emitted
provider-response model attestations. This is not runtime attestation of
reasoning effort.

| Child run | Recorded outcome |
| --- | --- |
| `15105b85-d0ca-41cc-9c3a-8c7f98c8a7fe` | Sandbox network attempt failed with ECONNREFUSED before any tool calls; no runtime model verification or review |
| `23490c5f-ed80-462e-a689-15bae68e8c21` | Approved native network path; completed, provider-verified Sonnet 5.5; five concerns; invalid source-line citations prevented acceptance |
| `c0ea1ba1-a418-4a68-8fca-1f57d59150f7` | Completed, provider-verified; 26 recorded calls, zero tool errors; incomplete scope and annotated/noncanonical coverage prevented acceptance |
| `dc28148d-bd90-4695-9b5c-27b691617f8b` | Narrow review of the new runner/tests; completed, provider-verified; six calls, zero errors; valid structured findings report, not a passing review |

Raw reports, frozen inputs and worker logs remain under the distinct OS-temp
directories `loom-sonnet-adversarial-20261021a` through `...21d`. None was
overwritten or published as passing acceptance. The final review used the real
wait/get control functions against its fixture listener before collecting its
result. Earlier fixtures waited and fetched their own database rows directly.
The first successful fixture's tool counter used the wrong normalized event
name; later fixtures count `tool_start` identities. Historical counter zero
must not be read as evidence that no source was inspected.

Confirmed repairs from this review:

- Persist optional Claude child `effort` from MCP → REST → supervisor → SQLite
  → adapter, validating low/medium/high and rejecting unsupported harnesses.
  Omission retains the existing high default rather than inventing inheritance.
- Clear stale teardown-failure metadata after cancellation with verified exit,
  including restart reconciliation. Preserve uncertainty when exit is unknown.
- Revalidate cached HTTP/TLS transport with read-only probes before submitting
  one mutation. An ambiguous mutation is still never replayed.
- Keep worker lifecycle independent from model-attestation completeness;
  an unverified identity no longer labels a running worker as starting inference.
- Require a recorded terminal review answer; progress text cannot masquerade as
  the final JSON. Accept one JSON presentation fence, validate scope/citations,
  and retain explicit validation errors.
- Gate review acceptance on recorded successful source/diff Reads, complete
  bounded event evidence, allowed tools, call/error limits, no stated omissions,
  model identity, unchanged source, and successful worker execution. A clean
  self-reported coverage list alone cannot pass. Replaying the final real trace
  through the collector found successful Reads of review.diff only: the model's
  four-file coverage claim was not independent evidence of source-file reads.
- Build diffs from frozen bytes, including selected untracked additions; keep
  literal path semantics, source hashes, input bounds and controlled publication.
  Published acceptance summaries exclude raw code-derived review prose.

Triage and remaining limits:

- Browser header spoofing is a known cooperative-boundary limitation with
  pairing disabled, including the pre-existing Origin/Referer path. Fetch
  Metadata is not authentication against a hostile native process. The repair
  does not claim OS isolation or restore mandatory pairing.
- The repeated-error guard intentionally counts known identical failures until
  a recorded success. Unknown/missing/oversized arguments cannot prove identical
  requests. Zero-argument calls without complete input evidence and arbitrary
  model loops remain outside this guard. Existing normalized adapters and
  intervening-success behavior have deterministic checks.
- Admin resume state clears when a child reappears after falling out of the
  bounded history list. Added browser controls exercise that exact scenario.
- A worker exception with an unverified process tree retains its reservation.
  A vanished parent PID alone does not establish descendant exit; automatic
  scope release would be unsafe. A live orphan/unverified tree still needs
  operator inspection. No automatic kill/restart path was added.
- HTTP probing establishes transport, not a cryptographic service identity;
  the configured loopback port remains trusted. Up to two read probes can add
  latency before a mutation. Raw results never auto-release.
- Review coverage is intentionally narrow. The copied server contains the
  pre-existing Bluesky/public_https edits; those are not part of this checkpoint.
  References to unavailable neighbors in a bounded copy do not prove those
  modules are missing from the canonical checkout.
- Reviews remain supplementary and paid/opt-in. Recorded Reads do not prove
  comprehension. No clean full-scope adversarial acceptance is claimed, and the
  final tightened runner has deterministic verification rather than another
  paid rerun seeking a clean verdict.

The reusable commands and review gate are documented in
`docs/operations/LIFECYCLE_PREFLIGHT.md`. Deterministic checks precede the optional paid stage;
failed checks prevent that stage from launching. The normal development/test
path does not incur paid review usage. No full lifecycle preflight report was
published by this task.

Verification: 261 broader checks passed with one intentional opt-in native
skip; after the lifecycle-label correction, 164 focused checks passed; the final
review-evidence/effort/preflight tests passed 77 checks. These suites overlap
and must not be summed as unique coverage. Python compilation and diff
whitespace checks passed. The native review workers' pytest completion records
mean their evidence was collected; findings/invalid reviews did not pass the
adversarial acceptance gate.

The new MCP effort argument and additive database migration need a
human-controlled Main/MCP reload before live tools expose them. Host lifecycle
was left to the human; unrelated workspace changes remain preserved.
