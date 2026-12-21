# Child agents: access, concurrency and private results

Spawn with `access={"read":["inputs"],"write":["out/deck-a.pptx"],"sensitive":false}`.
An empty write list means no file writes; add execute=True when the child must
run commands. A path covers that file or a directory's
descendants; declare temporary and output locations as well. Absolute paths
outside the workspace are accepted only with `sensitive=true`; a non-sensitive
child cannot be granted them. A child with `execute` still has a shell that is
not path-confined, so treat the lists as a reviewed declaration, not as
containment. Separate decks can
be edited concurrently. Readers share paths; a reader and writer of the same
path serialize. Omitted access preserves existing exclusive `path_scope`
semantics, including a whole-workspace reservation for empty legacy scope.
Nested children inherit omitted access and may narrow it, never broaden it.

Claude children accept `effort="low"`, `"medium"` or `"high"`; for example,
`harness="claude", model="claude-sonnet-5-5", effort="medium"`.
Omission preserves the adapter default (high), including nested children.
Other harnesses reject explicit effort until their mappings are implemented.
`requested_effort` records configuration, not runtime reasoning attestation.
The MCP/server must load this version before the argument becomes available.

`LOOM_AGENT_MAX_CONCURRENT` defaults to eight independent leaf jobs. Without
the env var, config.json `agent_max_concurrent` (0 = default) sets it; Admin
exposes the same per-instance setting. Either is clamped to 1..32 and refreshed
while the supervisor dispatches new work. The cap bounds process count and
provider exposure; it is not a measured quality optimum.
`LOOM_AGENT_MAX_LOCAL_CONCURRENT` defaults to one and can be increased when the
inference server has sufficient slots/memory. This is admission capacity, not
verified model-server capacity. Queue metadata distinguishes workspace conflict,
local inference capacity and global worker capacity. Failed teardown retains
reservations; recovery keeps the persisted declaration.

The dock above the composer remains visible while closed, with running/queued/
completed counts and a separate approval button. Requests live in their child's
card and share the existing decision transport with notifications. Full task,
exact request arguments and complete final text have scrollable detail views.
Live output remains a bounded tail; API events retain paginated full evidence.
No request automatically opens the dock or moves the chat cursor.

Ordinary Codex children check their required `loom-workspace.read_text_file`
advertisement on the actual fresh, forked or resumed thread before submitting
the task. Missing/disabled readers, failed discovery, unsupported thread
inventory and bounded startup timeouts produce an explicit child failure
without submitting a model turn. The installed CLI must support thread-scoped
`mcpServerStatus/list` inventory and connection status. The result retains a
`tool_capabilities` report with configured servers, the required reader,
advertisement status and a bounded reason code. This is advertisement evidence;
`execution_verified` stays false and permissions/granted paths still apply.
Actual tool results establish execution. Sensitive results retain the existing
human-release boundary, including this report. This check does not cover local
Claude-backed children or establish their reliability.

The toolbar's Goals control opens the former agent side lane. Goal controls no
longer occupy the composer; without a goal the control opens the goal editor
and reserves no lane space. Agents are managed solely from the composer dock.

Use `profile="local"` and `access.sensitive=true` for private work. Admission and
launch reject cloud inference, and nested declarations must retain sensitivity.
Sensitivity governs local inference and output disclosure; it does not remove
shell, network or external tools, and writer tools run under the ordinary
permission bridge and profile. A child with neither write nor execute cannot
run commands; declare access.execute=True to run a reviewed program without
granting file writes.
List/get/wait/cancel/resume return an allowlisted lifecycle projection to agents
and native clients, including a disclosure_state of not_sensitive, withheld,
awaiting_human_release or released. Raw records/events and approval inputs
require a classified human browser request under the instance's existing access.
No extra pairing is required when pairing is disabled. A human reviews a child's
work in the browser using the instance's existing access and writes the handoff;
POST `/api/agent-runs/{run_id}/release` publishes only that supplied text. Stopped
sensitive runs that are completed, failed or paused with no live process (pid
null) can also release a handoff written this way. Raw accumulated output, logs
and errors are never released implicitly, and withheld sensitive output alone is
never a reason to respawn or retry a run. Source tasks must not contain secrets
already seen by a cloud parent.

Workspaces configure a cooperative airlock mode (`strict`, `guarded`, or
`trusted_local`, plus an optional custom term blocklist) in `workspace_airlock_policies`:
- `strict` (default): every handoff waits for human approval in the Agents Airlock queue or card.
- `guarded`: when a sensitive local child completes cleanly (`pid` cleared, verified local `model_attestation` without fallback, uncancelled, valid string text), Loom runs a deterministic local hygiene scan across its final handoff (`airlock_scanner.py`: private keys, API tokens, emails, SSNs, phones, outside-workspace paths, blocklist terms, and zero-width/NFKC obfuscation). Clean handoffs auto-release with `release_source="auto_guarded"`; flagged, failed, paused, unverified, or oversized runs hold in `awaiting_human_release` with 1-click **Approve & continue**, **Release only**, **Redact & release** (fails closed unless full redaction verifies clean), **Approve all clean**, or **Dismiss** / **Dismiss all**.
- `trusted_local`: completed verified-local runs auto-release their final result without PII filtering (`release_source="auto_trusted"`) while keeping raw logs and tool traces withheld from non-browser API routes. This explicitly trades PII filtering for convenience inside that workspace.
Active airlock review queues and the closed-panel composer attention bar surface recent (`<=24h`) runs with releasable content and matching visible branch context; pre-airlock/historical (`>24h`) or dismissed runs stay out of alert banners while manual handoff release remains available inside every run's card (`POST /api/conversations/{conv_id}/airlock/dismiss`).
Parent `wait_agent(..., wait_for_release=True)` optionally polls until an awaiting handoff is released.

This is not an OS isolation claim: processes share the machine, database and
workspace. Children without execute reject command execution and children
without write reject unclassified mutations;
sensitive mode narrows disclosure, not tool authority. Structured file
tools enforce path declarations when they reach the bridge. Native tools outside
that bridge, arbitrary shell effects in ordinary writer tasks, external writers,
and parent filesystem access remain outside the guarantee. A stronger hostile
process boundary requires an OS sandbox and isolated storage.

Bound source tasks: name explicit granted paths, read large files with offsets
and limits, keep a small tool budget, and stop or change strategy after errors
instead of repeating them. A host guard pauses a child after repeated identical
tool/input failures (three failures without intervening successful tool use),
preserving recorded evidence, with human resume after a
verified provider exit. Private troubleshooting works by human review, safe
local recovery and selective handoff release — never by relaying raw logs to a
cloud parent, and never as an OS isolation claim.

Same-origin Origin/Referer or browser Fetch Metadata can identify UI requests
when pairing is disabled, including fetches using a no-referrer policy. These
are cooperative transport hints, not credentials against forged native calls.
Headerless native clients remain redacted; Host/loopback alone is insufficient.

Proofs and their trust boundary: `formal/agent_access/README.md`. Tests cover
separate deck writers, competing writers, readers, nesting, disclosure negative
controls, structured access and existing teardown/recovery/browser behavior.
