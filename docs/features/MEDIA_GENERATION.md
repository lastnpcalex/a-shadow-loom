# Durable media jobs and model pins

The `loom-agent-control` MCP exposes named preferences and durable media jobs
through one shared HTTP service at `POST /api/media/{tool_name}`. The service
derives the conversation, workspace, branch, requester and grants from a live
server-issued capability. Clients cannot supply ownership paths or identifiers.
Activation requires loading this checkout in a new Main process through Admin;
development and verification never restart an active host.

## Agent workflow

1. Call `list_media_pins`. If no preference applies, use bounded
   `list_media_models(refresh=true, operation=...)` and `get_media_model`.
2. Create a pin using an exact discovered backend/model, a comment and defaults.
   Names are lower-case ASCII, 1-64 characters, with letters/digits at the ends
   and optional interior hyphens/underscores. No models or paid routes are seeded.
3. Register any existing reference with `register_media_asset(path=...)`.
   Files are signature/decoder checked and checksummed. Registration does not
   upload; a changed reference must be registered again.
4. Call `estimate_media_job`, then `submit_media_job` with an idempotency key.
   User-directed submissions use the existing Loom permission policy. Paid jobs
   require a decimal-string ceiling; uncertain estimates are explicitly included
   in the policy request. Native image workers cannot recursively submit jobs.
5. Use bounded `wait_media_job` (maximum 60 seconds), `get_media_job` and
   `list_media_jobs`. A receipt is admission evidence, not generation success.
   Outputs require locally verified bytes. A later authorized turn on the same
   branch can retrieve them, even after the requesting turn ends.
6. Use the existing `attach_to_chat(path=...)` or `link_file` tools with an available result's
   relative path. Image previews use the existing conversation file route.
   Binary audio/video files can be attached for download; the existing image
   preview route does not render those formats.

Example (the model must have been discovered and pinned first):

```json
{
  "schema_version": 1,
  "pin": "product-photo",
  "operation": "text_to_image",
  "prompt": "A glass bottle on a dark studio table",
  "parameters": {},
  "output_directory": "media/product",
  "idempotency_key": "product-shot-1",
  "max_cost_usd": "0.50"
}
```

Pins are instance-global or workspace-specific in the existing instance SQLite
database. Workspace names shadow global names. Top-level runs administer pins;
children cannot mutate them. Updates/deletes require the expected revision;
delete/recreate keeps a monotonically increasing revision to reject stale
editors. Omitted patch fields stay unchanged; explicit null clears a ceiling,
while null defaults/comments are rejected. Refresh changes cached capability
and price evidence without changing preferences, model selections or revisions.
Accepted jobs retain complete pin/capability/effective-request snapshots.

## Capability matrix

These are adapter capabilities, not claims of live account access. No live paid
or quota-consuming generation canary is included in offline verification.

| Backend | Operations | Execution and verification boundary |
| --- | --- | --- |
| OpenRouter images | `text_to_image`; `image_edit` only when the dedicated catalog/endpoint advertises reference support (`max_inputs` from `input_references` range up to 16, or 1 if boolean; 32 MiB combined input bound) | `/images`; one generated PNG/JPEG/WebP output; exact fixture requests and raster decoding |
| OpenRouter speech | `speech_synthesis` | `/audio/speech`; explicit voice, MP3 byte stream in order; `ffprobe` required |
| OpenRouter chat audio | `music_generation` for discovered Lyria 3 Pro/Clip model IDs; `audio_response` for other audio-output models | `/chat/completions`; ordered SSE audio fragments, terminal evidence and decoded WAV/MP3; `ffprobe` required |
| OpenRouter video | `text_to_video`; `image_to_video` gated by explicit frame capability (`first_frame` and optional `last_frame` via `supported_frame_images`) | `/videos`; exact provider ID, bounded polling and authenticated content lookup; MP4 plus `ffprobe` |
| Antigravity | `text_to_image`, `image_edit` when its executable exists | Existing supervised AGY image child; successful native tool evidence, provider exit and raster verification remain required |
| Codex native | Unavailable in this adapter | Current Loom Codex child adapter has no verified native image-tool/file-transfer contract; parent tool presence is insufficient; no OpenAI API fallback |
| Voice conversion, denoising, dubbing, separation, interpolation, video editing/extension | Unsupported | No implemented endpoint/role contract is advertised for these operations |

`native-image` is a native tool selector, explicitly marked as harness-selected;
it is not an invented provider image-model ID. AGY's existing agent model is
separate from its internal image model. Unknown native quota stays unknown.
The legacy `generate_image` tool retains its existing response/run contract.

Parameter schemas reject unsupported fields rather than dropping them. Current
image requests resolve an advertised provider endpoint that supports the full
parameter/operation contract and freeze its routing tag. A model-level union
alone is insufficient; the generation call disables fallback and pins that tag.
Cross-field defaults and requests use the same validator (for example, size
cannot be combined with resolution/aspect ratio, and transparency needs PNG/WebP).
Current
Chat audio concatenates ordered base64 fragments before decoding once; text-only,
truncated and nonterminal streams cannot complete. Music uses WAV; generic audio
responses require an explicit voice and support WAV/MP3. An audio modality alone
does not establish music semantics. Music model IDs come from official model
documentation and must still be discovered; they are not seeded pins. Audio
output has the same 32 MiB bound as other artifacts, so longer WAV results may
exceed the collection limit.

Adapters deliberately support one output, no image SSE partials, no arbitrary
provider passthrough, no raw PCM, no masks, and no arbitrary artifact-URL fetches.
Video downloads use a constructed provider content endpoint, never a supplied
polling/signed URL. Redirects are refused so generation credentials cannot be
forwarded to output hosts. A provider requiring a CDN redirect will therefore
need a separately reviewed download adapter; collection retains its provider ID.

## Durability, money and cancellation

The header **Usage** panel and Admin **Quotas** include a **Media usage** tracker
for the dedicated OpenRouter media key. It shows daily, weekly and monthly
spend, how much remains in configured Loom budgets, and the provider key cap
with its own reset schedule. A failed refresh preserves previous values and
marks them as last known. These are provider spend counters. Loom can also hold
outstanding job liabilities when deciding whether to admit a new job.

Jobs, references, immutable selections and sequenced events are persisted in the
instance WAL database. The existing child-supervisor loop admits media workers;
application `BackgroundTasks` owns their lifetime. There is no detached queue
process or reconnect-triggered generation. At most two media worker tasks run at
once; native execution additionally uses existing child-supervisor capacity and
path reservations. Each worker has a renewable lease and fenced writes.

Queued/proven-unsubmitted work can be claimed after restart. A lost worker after
possible submission without a known provider/child ID becomes
`submission_unknown`, retaining liability and prohibiting automatic replay.
Known video IDs can be polled and collected without another submission. Polling
and content failures retain those IDs with bounded exponential backoff. Native
jobs reuse the recorded child; paused/lost children are reported without
relaunch. Synchronous image/speech results lost before persistence are not
regenerated. Completion requires verified artifacts; actual charges and local
collection status are separate fields.

Idempotency keys are scoped to instance/conversation/workspace. Identical calls
return the existing authorized job, including after pin edits. Reusing a key
with a changed request conflicts. Access checks precede duplicate disclosure;
later turns must still satisfy branch ancestry, workspace and child grants.

Money comparisons and reservations use Decimal strings. OpenRouter media uses
the dedicated `OPENROUTER_MEDIA_API_KEY` credential (configured via `.env` or
the Admin OpenRouter tab) rather than the LLM `OPENROUTER_API_KEY`, so media
spending and caps stay isolated from LLM inference. Media headroom uses its own
machine-wide `openrouter_media_weekly_limit_usd` / `openrouter_media_monthly_limit_usd`
settings (env `OPENROUTER_MEDIA_WEEKLY_LIMIT_USD` / `OPENROUTER_MEDIA_MONTHLY_LIMIT_USD`,
defaulting to `$12.50` / `$50.00`; setting both to `0` requires a provider cap on
the media key) alongside the media key's OpenRouter cap. A separate machine-wide
WAL ledger under `EXO_STATE_DIR/media/liabilities.db` serializes reservations
across instances sharing a generation key. Only a SHA-256 key fingerprint is
stored. Existing current-key usage and configured media weekly/monthly/key limits
bound headroom, including external usage. The strictest request/pin ceiling is
reserved before submission; it does not create a remotely enforceable hard cap.
The existing permission path receives that limitation before dispatch.

Conditional unit prices are retained with units, source, timestamps, expiry and
conditions. Unknown prices/costs remain null. Known actual costs settle once
and release their reservation (since live `/key` headroom already reflects billed
provider spend); unknown submissions, unpriced completions and cancellations
without non-submission proof retain their reservations until settled or reconciled.
`estimate_media_job` returns a request-specific admission summary: `status`,
`reason`, provider headroom, current Loom outstanding liabilities and an
inclusive `suggested_max_cost_usd`. The summary is a snapshot; the worker
rechecks at reservation time, and a refusal names the measured room or the need
to release, reconcile or raise the limit.
A confirmed OpenRouter non-execution rejection on a generation submission
(HTTP `400`, `401`, `402`, `403`, `404`, `413`, `415`, `422`, or `429` rate
limiting) records a `failed` job with `duplicate_risk: false` and immediately
releases its Loom reservation. The job's cost status becomes
`rejection_released` and the provider-reported cost stays null. Retrying a
`failed` job (including `rate_limited` HTTP `429`) requires a new
`idempotency_key`, because reusing the same key returns the existing failed
job. Ambiguous outcomes (`408`, `499`, `5xx`, transport errors, or invalid
HTTP `200` payloads without a durable provider ID) stay `submission_unknown`
and retain their reservations. The supervisor also repairs older jobs with the
exact saved redacted rejection evidence, preserving their event history and
recording each release with its HTTP status in the ledger. That repair is an
evidence-gated accounting decision in the media-jobs model, not an ordinary
lifecycle transition, and it never makes the job claimable again.
Jobs settled with a known actual cost stop counting as outstanding liabilities
immediately so they do not double count against live OpenRouter key usage, while
their settled records remain auditable in the ledger. Only in-flight
reservations and unknown-cost holds (`reserved`) count against headroom until
settled with a known cost or reconciled. The human-only Admin relay endpoint
`POST /api/admin/media/{job_id}/reconcile` requires an `evidence` note and records
it in the ledger. It does not retry execution or change provider outcome.

Cancellation records intent. Queued work is confirmed unsubmitted; submitted
OpenRouter jobs currently have unsupported remote cancellation and continue to
be collected. Native cancellation targets only the owned child, and local exit
does not establish remote cancellation. A completed result can win a cancellation
race, reported as too late. No media cancellation controls Main or Admin.

## Files, retention and diagnostics

Inputs and outputs remain within admitted grants, with paths resolved again
before dispatch/collection. Windows drive/UNC paths, alternate streams,
traversal and resolved escapes are refused. Outputs use a unique job directory,
exclusive publication and no replacement of existing files. Images decode under
byte/pixel limits; audio/video require bounded `ffprobe` inspection. Returned
artifact checksums are rechecked during get; altered/missing files are marked
unavailable. These checks are cooperative application boundaries, not OS
containment against hostile filesystem races or external processes.

No automatic retention cleanup removes active media or registered assets.
Conversation deletion cascades its database media records, while generated
workspace files stay user-owned and budget liabilities remain in the separate
ledger. Keep the instance database and ledger in normal backups. Raw provider
payloads, API keys, management keys and signed URLs are not persisted in media
records, client responses or diagnostics.

Structured errors distinguish invalid fields, unavailable capabilities,
permission, price/budget uncertainty, provider failures, ambiguous submission
and collection failure. Use the durable event cursor and exact job ID for
diagnosis. A notification is sent to the exact requester subscription after
events are persisted; missed notifications do not hide jobs or start a new turn.

## Verification

Run `tools/check.py test --suite media`, the affected provider/storage/lifecycle
and permission suites, and the counted lifecycle/permission acceptance checks.
`formal/media_jobs` owns the finite transition, fencing and recovery oracle;
existing coordination/access/permission proofs remain separately checked.

`tools/media_fixture.py --synthetic-only --port PORT --receipt PATH` starts an
isolated loopback fixture with production Main media routes, capability checks,
permission policy, WAL storage and supervisor. Providers/native execution are
synthetic. Select an unclaimed port first. Its receipt contains fixture-only
tokens; an exploratory verifier can exercise real HTTP workflows and
`/fixture/next-turn` to end one requester and issue the next. This is separate
from live-provider validation. No live canary should run without explicit opt-in.

Provider contracts were checked against the official
[image](https://openrouter.ai/docs/guides/overview/multimodal/image-generation),
[speech](https://openrouter.ai/docs/guides/overview/multimodal/tts),
[video](https://openrouter.ai/docs/guides/overview/multimodal/video-generation)
and [OpenAPI](https://openrouter.ai/openapi.json) documentation on 2026-11-11.
Chat audio follows the [audio output guide](https://openrouter.ai/docs/guides/overview/multimodal/audio)
and the [Lyria 3 Pro](https://openrouter.ai/google/lyria-3-pro-preview)
and [Lyria 3 Clip](https://openrouter.ai/google/lyria-3-clip-preview) model pages.
See [recorded verification and limitations](MEDIA_GENERATION_VERIFICATION.md).
