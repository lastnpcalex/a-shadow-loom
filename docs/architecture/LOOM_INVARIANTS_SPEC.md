# Loom Invariants — Design Spec (DRAFT)

Status: draft for review, 2026-10-19. Nothing here is implemented.

## Why one spec

The bugs collected here look unrelated: AGY hunting for an attached image, Codex handoffs failing, >120s "workspace rebuild", bare `[Error: ReadTimeout]`, children colliding in a checkout, the wrong model on a turn, and rough edges in named instances. They share one root cause: **a fact that Loom owns is re-derived separately in each harness path, at different times, without a recorded outcome.** This is the "cross-file invariant" class from the recurring-bug notes.

Each invariant below takes one fact and requires four things:

1. **One owner** module computes it.
2. **One binding moment**, after which it doesn't change for that turn or run.
3. **Harness-neutral** semantics, where only the transport varies.
4. **Recorded evidence** of what actually happened, so claims can be checked.

| # | Invariant | Fact Loom must own | Part |
|---|---|---|---|
| L1 | Attachment truth | What the user attached, and how each model receives it | A |
| L2 | Payload truth | A fresh handoff fits its destination, and is actually delivered | B |
| L3 | Bounded preparation | Pre-launch work has its own budget and cannot silently block or starve a turn | C |
| L4 | Named errors | Every failure names the operation, target and limit | D |
| L5 | Reservation truth | One arbiter decides who may write where, with verifiable owners | E |
| L6 | Selection truth | The harness/model for a turn or run is bound once and used everywhere | F |
| L7 | Instance truth | Every per-instance resource derives from the instance, with symmetric path rules | G |

Evidence labels used below:

- **verified**: I read the code and confirmed it.
- **reported**: found by a research agent (Gemini 3.8 Flash, read-only) and not independently re-checked.
- **inference**: a reasoned hypothesis with no direct proof yet.

L1 and L2 are the same shape. AGY receives large handoffs the same way it receives attachments: a file on disk plus an instruction to read it. In both cases Loom treats "we wrote a file and named it" as if it were "the model received the content".

---

## A. Attachments (L1)

### Problem

A user attachment is a property of a Loom message. Today, though, each harness path rebuilds it as an ad-hoc text note, and the model has to work out the rest. In the triggering case, an AGY turn got `d7142f…png (in attached_files/)` and spent tool calls searching for and opening the chart before it could do the task.

Requirement: **every model, on every harness, sees the same attachment object** with:

- the same identity
- an exact location
- a declared delivery state
- explicit instructions for inspecting it

Only the transport underneath may vary by provider. This applies to all attachment types: images, PDFs, Office documents, text/code, and data files.

### Current state (verified)

| Concern | Where | What happens |
|---|---|---|
| Upload | `server.py:5931` `api_upload` | Saved as `uploads/<uuid><ext>`. `original_name` is returned to the browser but **never persisted** (it lives only in the composer state, `static/app.js:4579`). |
| Storage | `database.py:63` | One `messages.image_path` column holds a JSON list of upload paths for *all* file types. `image_alt` holds `{filename: description}` JSON. Neither is an attachment entity. |
| CC / Codex / AGY primary launch | `server.py:11070-11177` | Copies files to `<project>/attached_files/<uuid><ext>`. Adds the note `[User attached N file(s). See attached_files/ for the files.]` plus bare names. If the copy fails, it falls back to the raw upload path outside the workspace. |
| CC / Codex / AGY resume fallback | `server.py:11866-11974` | A near-duplicate of the block above. |
| Goose | `server.py:12738-12786`, `goose_client.py:856` | A third copy implementation with header text `...for copied files.` Images also go as native ACP image blocks. |
| History replay | `server.py:12643-12715` | Attachments from **all** turns are flattened into one `[Attached files:]` prefix, with no turn association. |
| Handoff budget | `context_runtime.py:85-96` | Counts latest-turn attachments as a flat 4096 tokens each (`replay_budget.py:127`), whatever their real size or delivery mode. |
| Weave / llama | `llama_client.py:405` | Native `image_url` data URLs within a verbatim window. Older turns get `[Image: <description>]`. Non-image files are not delivered. |
| Llama agent mode | `server.py:11126`, `cc_permission_hook.py:414` | Pre-flight `describe_image`. The header says "do NOT read image files", and the hook denies image reads. |
| Codex | `exo/providers/codex_client.py` | No image input items; Codex always relies on tools. |
| AGY tool labels | `gemini_client.py:719` | `view_file`→`Read`. Live probe 2026-10-19 (Gemini 3.8 Flash child, `scratch/agy-probes/`): `view_file` on a PNG delivers real pixels (a random secret drawn only into the image was read back correctly), and on a PDF it returns page screenshots plus OCR text for every page. AGY has no native directory-listing tool; listing goes through `run_command`. |

Net result: four header formats, three copy implementations, two path conventions, and no record of whether the model ever saw the content.

### Design

#### A1. Attachment entity (storage)

Add a new table, `message_attachments`:

| Field | Notes |
|---|---|
| `id` | Stable short id, e.g. `att_7f3k2q`. It's model-visible and survives branching, edits and regeneration. |
| `message_id`, `ordinal` | Owning user message and the display order. |
| `original_name` | Persisted from the upload. The model sees this name, not the uuid. |
| `media_type` | Sniffed from content, not just the extension. |
| `kind` | `image` · `pdf` · `office` · `text` · `data` · `other` (derived from `media_type`). |
| `size_bytes`, `sha256` | Integrity and dedupe. Lets us detect that a materialized copy is stale. |
| `storage_path` | Canonical blob in Loom's upload store. Never shown to the model. |
| `created_at` | |

Add a second table, `attachment_derivatives`, for the outputs of processing an attachment (descriptions, extracted text). Each derivative has:

- `attachment_id`
- `kind`: `description` · `extracted_text` · `page_images` · `thumbnail`
- `producer`: model or tool, plus version
- `content` or `path`
- `created_at`

Today's `image_alt` becomes `description` derivatives. A derivative is always labeled as derived, never presented as the file itself.

Compatibility: keep reading `image_path` and backfill the table lazily on first access. New messages write both until every reader has moved over.

#### A2. Materialization (where the model can read it)

`attachments.materialize(attachment, workspace_root) -> MaterializedRef` is the one function allowed to copy files for a model.

- Target: `<workspace_root>/attached_files/<att_id>/<sanitized original_name>`. The per-id directory keeps the human name without collisions.
- The workspace root is the root the harness actually runs in, e.g. AGY's `_agy_workspace_root` if it differs from `project_dir`.
- Output: an absolute path plus a workspace-relative path. Check that the file exists and its `sha256` matches, then return the reference.
- On failure the item is `unavailable` with a reason. **Never** substitute the upload-store path.
- `attached_files/` stays gitignored and keeps today's workspace placement, because harness read permissions are scoped to the workspace. (Open question A-1 covers the alternative.)

#### A3. Delivery plan (per harness, per attachment)

`attachments.plan_delivery(attachments, harness, model) -> list[Delivery]`. Each `Delivery` has one mode:

| Mode | Meaning | Example |
|---|---|---|
| `native` | Content is in the model's input payload | Goose ACP image block; Weave `image_url`; Codex image item (if confirmed) |
| `inline` | Small text content embedded in the prompt | `.md`, `.csv` or code under a size cap |
| `tool` | The model must open it with a named tool at an exact path | Claude `Read` on an image or PDF; AGY `view_file` |
| `derived` | Only a derivative reaches the model | Text-only local model gets a `description` or `extracted_text` |
| `unavailable` | Could not be delivered | Copy failed, or the type is unsupported for this model |

Plans come from a **capability table** in one module, `attachment_capabilities.py`, keyed by harness and model family (vision and document support). Delivery logic should not branch inside each harness handler. Unverified capabilities default to `tool`/`derived` until a live probe proves otherwise.

The delivery plan feeds the payload budget (Part B) with real per-item costs, replacing the flat 4096 tokens per attachment.

#### A4. Model-facing manifest (the invariant surface)

One renderer, `render_attachment_manifest(deliveries, turn="current")`, produces the same structure for every harness:

```xml
<loom_attachments turn="current" count="2">
  <attachment id="att_7f3k2q" name="price-chart.png" kind="image"
              media_type="image/png" size="525 KB"
              path="C:/…/attached_files/att_7f3k2q/price-chart.png"
              delivery="tool" read_with="Read">
    Open this exact path with Read to view the image. Do not search for it.
  </attachment>
  <attachment id="att_9b1x4m" name="notes.md" kind="text"
              delivery="inline">
    …file contents…
  </attachment>
</loom_attachments>
```

Rules:

- Every attachment on the current user message appears exactly once.
- `path` is absolute. For `native` and `inline` it is still included so the model can re-read the file.
- `read_with` uses the harness's native tool name (`view_file` for AGY, `Read` for Claude). This is the opposite of display normalization, because the model needs the name it can actually call.
- `derived` items carry `derived_by` and state that they are a description, not the file itself.
- `unavailable` items carry the reason, so the model can tell the user instead of hunting for the file.
- The manifest sits immediately after the user's text and is part of the prompt the replay budget admits.

Add a short paragraph to `docs/agents/loom_agent.md` explaining the block. The manifest must also stand on its own, because resumed AGY sessions do not get a fresh copy of the contract (`gemini_client.py:707`).

#### A5. History and replay

- In replay (`_build_claude_history_prompt` and its successors), each user turn gets a compact `<loom_attachments turn="prior" …>` block with id, name, kind, path and any stored description. The global flattened prefix goes away.
- Prior-turn content is re-delivered natively only within a verbatim window, generalizing the llama behavior.
- Edits, regenerations, queued messages and branch forks share attachment ids by reference. They never copy or rename them.

#### A6. Delivery evidence

Record one row per generation and attachment in `attachment_deliveries`:

- `message_id` (the assistant draft)
- `attachment_id`
- `mode`
- `status`: `delivered` · `referenced` · `failed`
- `inspected_at`

`inspected_at` is set when a recorded tool call reads the materialized path, matched on normalized path. The chat UI can then show "sent natively", "model opened it" or "never opened". Agents claiming to have seen a file can be checked against evidence.

#### A7. Delegation

Loom child agents can receive `attachments=["att_…"]`. The child's manifest is rendered by the same function and access is checked against the parent's message. Sensitive children inherit only the attachments they are explicitly given.

### Invariants (test targets)

1. **Parity:** for a fixed message, the rendered manifest for every harness is identical in structure. Only the `delivery`, `read_with` and `path` values may differ.
2. **Completeness:** every attachment on the current user message appears exactly once.
3. **Readability:** every `tool`/`native` item's path exists, lies under the harness's workspace root, and matches `sha256` at launch.
4. **No leaks:** no upload-store or out-of-workspace path ever appears in a prompt.
5. **Identity:** `original_name` and `id` are stable across edit, regenerate, queue, fork and replay.
6. **Honesty:** derived content is always labeled with its producer.
7. **Single implementation:** no harness handler copies attachment files or formats attachment notes itself.

---

## B. Handoff payloads (L2)

### Problem

You switch a long branch to Codex and the handoff fails. Meanwhile AGY appears to accept handoffs past 1M tokens. A fresh-payload gate exists (`exo/context/replay_budget.py`, `context_runtime.admit_rendered`), but the numbers it uses are mostly placeholders, and for AGY it measures a prompt the model never receives directly.

### Findings

| Finding | Evidence | Status |
|---|---|---|
| No native Codex or AGY model has a `context_length`. `model_catalog.json` only lists OpenRouter entries under `models`. Codex (`codex-gpt-6.1-sol` …) and Gemini exist only as picker values. | `model_catalog.json:4-70`, `:109-146` | verified |
| So capacity falls back to hardcoded values: Codex **272,000**, Gemini **1,000,000**. Preparation is planned against these before any process exists. | `replay_budget.py:113-116`, `context_runtime.py:104` | verified |
| Codex's runtime correction reads `config/read → result.config.model_context_window`. That key is only present when the user sets it in Codex config, so it is normally absent and the 272k fallback stands. | `codex_client.py:1777-1802` | verified (code) / inference (normally absent) |
| Codex reports the real window *after* the turn (`usage.modelContextWindow`), but nothing feeds that back into later capacity lookups. | `codex_client.py:472` | verified |
| Late shrink fails hard. If admission discovers a smaller window, re-reduction runs with `summarizer=None`. It also refuses whenever the planned region isn't found exactly once in the decorated prompt. Result: `ContextLimit`, with no summarization. | `context_runtime.py:192-209` | verified |
| AGY spills prompts over 28,000 chars to `.agents/loom_prompt_*.md` and tells the model to read it. Admission measured the full prompt, but delivery is a **tool read**, and nothing records how much was actually read. Live probe: one `view_file` call returns at most **800 lines / 46,080 bytes** ("Content truncated … call this tool again with … ContentOffset=46080"). A multi-hundred-KB handoff is therefore only partly read unless the model pages through it. That is why ">1M handoffs" appear to succeed. | `gemini_client.py:1296-1314`, `scratch/agy-probes/` | verified (code + live probe) |
| Claude's path calls `check_fresh_payload`, which has no reduction loop. It does not call `admit_rendered`. | `claude_client.py:1043-1049` | verified |
| Notices, the canvas notice and attachment notes are appended after `_prepare_agent_handoff` budgets the branch. Only adapters that call `admit_rendered` re-check the final prompt. | `server.py:11173-11244` | verified |
| Claude Code launches checked only the prompt's length before moving it to stdin. The ~21K `--append-system-prompt` contract plus MCP flags pushed a 4.5K child task past Windows' 32,767-char command line (`WinError 206`, observed live 2026-10-19). **Fixed in `eb4beca`**: long system prompts use `--append-system-prompt-file`, and stdin is chosen by total command length. | `exo/providers/claude_client.py` | verified (live failure + fix) |
| NROL operator and backstage runs skip admission entirely. | `codex_client.py:1797`, `gemini_client.py:1286` | verified |
| Token estimate is UTF-8 bytes / 3 with a 10% margin. It's an estimate for every cloud harness, not a tokenizer count. | `replay_budget.py:48-50, 128` | verified |

The research agent's claims that Claude uses a 175k fallback and `len//4` estimation were **wrong**: the code says 200k and bytes/3. Treat the other "reported" items with the same caution.

### Design

1. **Capacity registry entries for every native harness model.** Add `context_length` (input window) and an `effective_input_ratio` for Codex and AGY models to `model_catalog.json` under `models`, with `backend: "codex" | "gemini"`. Fall back only for unknown ids, and record `context_source = "fallback"` so the UI can show it.
2. **Learned runtime capacity.** Persist the `modelContextWindow` Codex reports per model id and prefer it over the catalog on the next turn, because it is authoritative. Do the same for any window AGY reports.
3. **Plan against the final capacity.** `prepare_snapshot` gets the capacity that admission will use, not a pre-launch guess. That makes late shrink exceptional rather than the normal case.
4. **One admission entry point for all adapters.** Claude, Codex, AGY and Goose all call `admit_rendered` with the final decorated prompt and harness-specific instructions and tool reserves. Re-reduction may use the destination summarizer within the remaining preparation budget (Part C).
5. **Delivery mode is part of the payload.** A handoff payload is delivered `inline` (on the command line or stdin) or `tool` (spilled to a file). For `tool`:
   - The spill file joins the attachment manifest as a `kind="context"` item with an exact path, size and a paging instruction.
   - The spill is split into pages no larger than the harness read tool's probed limit (AGY `view_file`: 800 lines / 46,080 bytes per call).
   - Delivery evidence (A6) records which pages were read, and the turn reports "handoff partially read" when pages were skipped.
   - Prefer stdin over file spill if `agy -p` accepts piped input (to probe).
6. **Operator/backstage get admission too,** with their own reserve. The bypass is removed.

### Invariants (test targets)

- **B-1:** for every harness, `admitted_tokens(final_prompt) + reserves ≤ capacity(destination)`, using the same capacity value preparation used. A parametrized test checks Claude, Codex, AGY and Goose with a 400k-token branch.
- **B-2:** `context_source` is never `fallback` for a model listed in the picker.
- **B-3:** a spilled payload is fully covered by the manifest's page list, and each page is at most the read tool's limit.
- **B-4:** no adapter dispatches without an admission record, including operator and backstage runs.

---

## C. Bounded preparation (L3)

### Problem

"Workspace rebuild" often runs past 120 seconds before an agent turn launches.

### Findings

| Finding | Evidence | Status |
|---|---|---|
| Every agent turn first captures a workspace recovery snapshot (`capture_workspace_snapshot`) in a thread, with progress text "Preparing workspace (Ns elapsed)…". Past the limit it raises `TimeoutError("Workspace preparation exceeded 120s; provider was not launched")`. | `server.py:8329-8366` | verified |
| That limit is `context_preparation_timeout_seconds` (default 120), the same setting that bounds handoff summarization. Workspace snapshot, canvas setup and history preparation all draw from one clock (`preparation_started`), so a slow snapshot starves the steps after it. | `config.py:118`, `server.py:8330`, `context_runtime.py:66-69` | verified |
| The snapshot walks the whole checkout with up to 16 threads, opening each file via `CreateFileW` to read its change time, plus `git status --untracked-files=all`. The checkout lives under OneDrive, whose filter driver adds cost per open. | `workspace_safety.py:448-455`, `workspace_fingerprint.py:43-72` | verified (thread pool) / reported (per-file open, git calls) / inference (OneDrive cost dominates) |
| History "rebuild" (handoff summarization) can make up to 32 sequential provider calls (`context_preparation_max_calls`). | `config.py:117`, `exo/context/context_preparation.py` | verified |
| A recovery snapshot is a safety net, yet timing out still prevents launch. Snapshot *errors*, by contrast, degrade to "Workspace recovery unavailable · launching agent…". | `server.py:8367-8376` | verified |

### Design

1. **Separate budgets.** Add `workspace_snapshot_timeout_seconds` and keep `context_preparation_timeout_seconds` for history. Each step reports its own elapsed time.
2. **Snapshot timeout degrades instead of blocking:** "Workspace recovery partial (timed out after Ns; N files covered) · launching agent…", with a partial manifest recorded. This matches today's error path. Whether this should be configurable is open question C-1.
3. **Incremental snapshots.** Reuse the previous manifest and re-fingerprint only paths that `git status` or a cheap `stat` marks as changed. Do the full walk only on the first turn per workspace or on a schedule. Cap concurrent opens (≤4) on cloud-synced roots, and detect OneDrive roots so the status line can explain the slowness.
4. **Visible phase names.** The status line distinguishes "workspace snapshot", "history preparation (call k/32)" and "launching provider", so ">120s" can be attributed.

### Invariants

- **C-1:** No preparation step's slowness can cancel a different step's budget. (Test: a slow fake snapshot with a fast handoff still launches.)
- **C-2:** A safety-net timeout never prevents launch; it is recorded as degraded protection.
- **C-3:** A second turn on an unchanged workspace does O(changed files) work. (Test: a counting fake filesystem.)

---

## D. Named errors (L4)

### Problem

Turns fail with a bare `[Error: ReadTimeout]`.

### Findings

| Finding | Evidence | Status |
|---|---|---|
| `httpx.ReadTimeout` has an empty `str()`. The Goose path formats errors as `str(exc).strip() or exc.__class__.__name__`, which produces `ReadTimeout`. | `goose_client.py:641`, `server.py:12842`, `server.py:13355/13454` | verified |
| The timeout check covers only `asyncio.TimeoutError`/`TimeoutError`. `httpx.TimeoutException` is not a subclass of either, so it misses the "operation timed out" branch. | `server.py:12840-12842` | verified |
| llama/OpenRouter/Dream adapters catch only `ConnectError`/`ConnectTimeout`/`OSError`, so `ReadTimeout` (300s, or 600s for Dream) escapes raw. | `llama_client.py:592, 657, 1003, 1111` | verified |
| Likely sources: the OpenRouter `/key` preflight (8s read timeout) before Goose/Claude-OpenRouter launches, and slow local or OpenRouter completions past 300s. | `openrouter_client.py:307` | reported |
| The generic handler writes `[Error: {e}]`, which is empty or near-empty for message-less exceptions. | `server.py:12541` | verified |

### Design

- **One function, `describe_failure(exc, operation, target, limit)`,** produces the user-visible string, for example: "OpenRouter key check timed out after 8s (GET /key) — provider not launched". Every `[Error: …]` writer calls it.
- Adapters wrap transport exceptions into `ProviderTransportError(operation, target, timeout, cause)` at their boundary.
- Timeout classification includes `httpx.TimeoutException`.

### Invariants

- **D-1:** No persisted error text consists of only an exception class name, or is empty after `[Error:`. A test parametrizes `httpx.ReadTimeout()`, `TimeoutError()` and `Exception()` through every error writer.
- **D-2:** Every error names the operation and whether the provider launched.

---

## E. Workspace reservations (L5)

### Problem

You've noticed glitches when several agents share a checkout.

### Findings

| Finding | Evidence | Status |
|---|---|---|
| Child reservations are arbitrated only among `agent_runs` rows. Top-level generations from *other* conversations in the same checkout are invisible to the arbiter, and vice versa. (A child sharing a reservation with its own parent generation is by design.) | `agent_supervisor.py:294-375`, `server.py` generation leases keyed by `conv_id` | verified (arbiter scope) / reported (lease keying) |
| After a restart, a run whose recorded PID "exists" is held as `cancel_requested` and keeps its scope. `psutil.pid_exists` without a create-time check treats any **reused PID** as the old provider. Overlapping children then wait with `workspace_conflict` indefinitely. | `agent_supervisor.py:131-141`, `:350` | verified (code) / inference (PID reuse is common on Windows) |
| Dispatch builds its `queued` list, then awaits many DB reads before writing `status="launching"` unconditionally. A cancel in that window gets overwritten: cancelled → launching → running → cancelled. `_run_one` re-checks `cancel_requested`, so the provider doesn't launch, but status flickers and events are emitted. | `agent_supervisor.py:297-381, 396-409` | verified |
| AGY's shared `.agents/hooks.json` and `mcp_config.json` carry a single run's identity. The workspace lock is released on agy's first stdout line. If agy reads its MCP config after that, a sibling launch can swap the identity underneath it. | `gemini_client.py:580-604, 1410-1435` | reported (lock release) / inference (agy read timing) |
| If the failure handler itself fails (DB error during `emit`), the row stays `running` with no task. Nothing reaps it until restart. | `agent_supervisor.py:456-464` | reported / plausible |

### Design

1. **One reservation arbiter** (`workspace_reservations.py`) for top-level generations and children alike. Top-level agent turns register `{workspace, write: ["."]}`, or a narrower scope when the mode allows. Overlapping unrelated writers queue, or warn and proceed, per a policy you choose (open question E-1).
2. **Process identity = (pid, create_time, exe).** Store all three at launch and compare all three after restart. A mismatch means "dead", and the scope is released.
3. **Monotonic status transitions.** `update_agent_run` uses compare-and-set (`WHERE status = 'queued'` for the launch). Terminal states never go back to active.
4. **Per-run provider config.** Write AGY/Codex/Claude per-run config to run-scoped paths where the CLI supports it. Otherwise hold the workspace config lock until a readiness signal that proves config was loaded (e.g. the first MCP handshake to Loom from that run id), not the first stdout byte.
5. **Supervisor heartbeat reaper.** Any active row with no task and no verified process is marked `failed`, with the reason recorded.

### Invariants

- **E-1:** At most one unrelated writer holds any path (top-level or child). A property test runs random interleavings against the arbiter.
- **E-2:** No transition from `cancelled`/`completed`/`failed` to an active status.
- **E-3:** A recycled PID never retains a reservation. (Test: fake psutil with the same pid and a different create_time.)
- **E-4:** Every MCP or permission request carries the run id of the process that made it.

---

## F. Model selection (L6)

### Problem

Turns sometimes run with the wrong model, which looks like a race.

### Findings

| Finding | Evidence | Status |
|---|---|---|
| At send time the composer uses `modelSel.value || branchModel || conv.cc_model`. The visible picker wins whenever it has a value. A race needs the picker to be empty or mid-repopulation (e.g. after `_fetchAllModelsOnce`), and then falls back to possibly stale `conv.cc_model`. | `static/chat.js:6466-6480` | verified (code) / inference (empty-picker window) |
| The picker change also fires an async conversation PUT (`saveCC`). Its ordering against the send isn't controlled, so a later PUT response can overwrite the state the next send falls back to. | `static/app.js:2836-2871` | reported |
| For children, the dispatcher resolves the target with `target_resolver(row, conv)`, while launch uses `_agent_inheritance_context(conv, parent)`. A child of a local parent can be scheduled as cloud and skip the local-inference cap, then launch locally. | `agent_supervisor.py:323-331`, `server.py:554-555` | verified (dispatcher) / reported (launcher) |
| AGY reuses `.agents/*` per workspace (see E). A sibling launch can change MCP identity, which looks like a selection bug in the UI. | see E | inference |

### Design

- **Bind once.** On send, the client includes `{harness, model, effort}` from an explicit selection object, never from DOM reads with fallbacks. The server persists it on the user message (`requested_target`) before anything else. Every later step (preparation, admission, launch, attestation comparison) reads that record.
- If the picker has no settled value, **block send** with "model list loading" instead of falling back.
- Supervisor scheduling and launch call one `resolve_child_target(run)`, and the result is written to the run row at dispatch time.
- The attestation UI flags `effective_model ≠ requested_target.model` as a mismatch.

### Invariants

- **F-1:** For every turn, the model used for preparation, admission, launch and attestation equals the `requested_target` stored at send. A test asserts all four call sites receive the same value.
- **F-2:** A child's scheduled target equals its launched target.

---

## G. Named Loom instances (L7)

Commit `6e3dd05` is fresh and untested.

### Findings

| Finding | Evidence | Status |
|---|---|---|
| In Main Loom, `require_workspace` blocks any folder that is an **ancestor** of a named instance's `data_root` or `workspace_root` (`_overlaps` is symmetric). Placing an instance inside, say, `Documents\Loom2\…` blocks Main Loom conversations and cwd'd tool calls in parent folders with "That folder belongs to another Loom instance". This may be intentional (a parent exposes the child's data) but is surprising. | `loom_instances.py:49-50, 168-173, 203-204` | verified |
| Instance-scoped CORS accepts any origin whose **port** matches an instance port and doesn't check the hostname, despite the comment "same host, instance ports". | `admin_server.py:606-615` | verified |
| `_CASUAL_CHAT_ROOT` is computed at import and indexes `current_instance()["workspace_root"]` whenever `LOOM_DATA_ROOT` is set. Only the instance launcher sets that variable today, so this is a latent crash if it's set alone. | `server.py:166-167`, `loom_instances.py:140-156` | verified (low severity) |
| `INSTANCES` and the CORS port set load once at Admin import, so edits or removals need an Admin restart. | `admin_server.py:105, 612, 617-625` | reported |
| Instance stop/start refuses (fail-closed) when `psutil` returns `AccessDenied` on any matching process, or when the cwd differs only in case or drive-letter casing. | `admin_server.py:424-426, 441-475, 534` | reported |
| The instance's log file handle stays open in Admin after a successful start, locking the file on Windows. | `admin_server.py:4003-4017` | verified |
| Tests mock `psutil` discovery, so the lifecycle failure paths are untested. | `tests/test_admin_named_instances.py` | reported |

### Invariants

- **G-1:** Every per-instance resource (DB, uploads, config, ExoHome, recovery root, search index, logs) is derived from the instance at use time, never from import-time globals. A test starts two instance configs in one process and diffs every resolved path.
- **G-2:** Path ownership checks normalize case and drive letter and are documented as either symmetric or one-way. The Main Loom ancestor rule is explicit and tested.
- **G-3:** CORS admits only same-host origins on instance ports.

---

## Cross-cutting prevention

These are the smallest checks that catch the next fork of each bug class:

1. **Parity harness** (`tests/test_harness_parity.py`): build the final launch payload for Claude, Codex, AGY, Goose, llama agent and Weave from one fixture branch containing a 400k-token history, an image, a PDF, a `.md` and an `.xlsx`. Assert L1 (manifest), L2 (admission record against non-fallback capacity), L6 (one bound target) and D-1 (error text on injected failures).
2. **Single-owner grep guards:** fail if `attached_files`, `check_fresh_payload(`, `[Error: ` or `pid_exists(` appear outside their owner modules.
3. **Status transition table** for `agent_runs`, checked in `database.update_agent_run`, with a property test.

## Phases

1. **Errors and timeouts (smallest, highest relief):**
   - D (`describe_failure`, httpx timeout classes)
   - C (separate budgets, degrade-not-block)
   - E-2/E-3 (CAS status, pid+create_time)
2. **Capacity:** B1–B4 (catalog entries, learned Codex window, unified `admit_rendered`, Claude path).
3. **Attachments:** A1–A4, plus B5 (spilled handoff as a paged manifest item).
4. **Reservations and selection:** E1, E4, E5, plus F.
5. **Evidence and UI:** A6, page-read evidence for handoffs, mismatch flags.
6. **Named instances:** G fixes, plus real lifecycle tests.

## Open questions

- **A-1:** Should attachments be materialized in the workspace, or in an `exo_state` location with a per-run read grant?
- **A-2:** What size cap for `inline` text, and what to do with very large PDFs and spreadsheets?
- **A-3:** For ExoHome images, should the default be native or derived delivery where both work?
- **B-1 (answered 2026-10-19):** The user estimates the real Codex limit at about **250k tokens**. Use 250,000 as the catalog `context_length` for native Codex models until a learned `modelContextWindow` replaces it. Also reserve Codex's auto-loaded `AGENTS.md` explicitly (23 KB ≈ 8k estimated tokens in this repo; it isn't counted today). Still to confirm from a real failure: is the overflow in the window, or in Codex's hidden overhead?
- **B-2:** Should AGY handoffs past N pages refuse instead of relying on paged reads?
- **C-1:** Should a snapshot timeout degrade silently, or should it ask first ("launch without full recovery?")?
- **E-1:** When an unrelated top-level agent and a child overlap, should one queue, or should both proceed with a warning? Today they proceed silently.
- **G-1:** Is blocking Main Loom in ancestor folders of an instance intended?
