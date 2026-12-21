# Media generation verification — 2026-11-11

This records observed results, including unsuccessful checks. All provider
execution was synthetic. No paid generation, native quota canary, production
database mutation or Main/Admin restart was performed.

## Focused evidence

Commands use `C:\Python314\python.exe` from the repository root.

- `tools/check.py audit`: passed. `tools/check.py syntax`: passed, 994 source
  files checked; Git emitted an inaccessible global-ignore-file warning.
- `tools/check.py test --suite media --case-timeout 60 --timeout 180`:
  54 passed, zero skipped. Includes actual Main capability/permission routes,
  durable recovery, concurrent idempotency and budget transactions, immutable
  pin snapshots, scope isolation, provider endpoint fixtures, valid and invalid
  bytes, ordered speech/audio streams, music WAV inspection with ffprobe,
  later-turn attachment download and independent checksums.
- `tools/check.py formal media_jobs coordination agent_access permission_policy`:
  passed using the installed pinned Lean 4.33.1 compiler on PATH. The standard
  runner compares the generated Lean oracles with Python/JS conformance.
  `media_jobs` exhaustively checks 81 transitions, 18 lease fences and 18
  recovery cases; coordination checks 3,360 cases and permission 2,048.
- Isolated `tools/check.py acceptance permission`: 300 passed; accepted true.
  Recovery output was directed to a temporary directory rather than the
  production recovery root.
- Isolated `tools/check.py acceptance lifecycle`: core 807 passed, accepted
  true; browser 74 passed and five failed, accepted false. Overall lifecycle
  acceptance is therefore **not passing**.

## Exploratory user-flow evidence

Independent exploratory children drove isolated instances with actual Main
routes, capability tokens, WAL storage, permission policy and supervision;
providers and native execution were synthetic. They received the user workflow
and running fixture, without the implementation diff.

HTTP exploration completed image, speech, video and synthetic native jobs;
checked global/workspace pin precedence, revision conflicts, delete/recreate,
refresh, queued cancellation, later-turn retrieval and rejected stale tokens.
Identical retries produced one provider submission.

Real stdio MCP exploration discovered the actual tool schemas, created a named
pin, estimated/submitted a job, retrieved it from fresh later-requester daemons,
and called the existing `attach_to_chat(path=...)`. Downloading its returned
attachment URL produced 97 bytes with SHA-256
`b3c22cec5be0320073d69b0ffd50b7d9473836cc1fccda904c78d9ea22e16736`,
matching the verified PNG metadata. Provider counts remained exactly one image
POST after retries, retrieval, attachment and download. An earlier exploration
found an incorrect attachment-tool hint; it was corrected and the complete
attachment workflow was subsequently observed passing. UI rendering and live
provider behavior were not verified. Music SSE has automated transport/decoder
evidence rather than exploratory or live music-generation evidence.

Sanitized local reports remain under `tmp/media-exploratory`,
`tmp/media-exploratory2`, `tmp/media-mcp-exploratory` and
`tmp/media-attachment-exploratory`; they are scratch evidence, not committed
product files.

## Broader checks and failures

A combined lifecycle/permissions/contracts run returned 1,336 passed, 17 failed,
four skipped. Failures were:

- Five application-service cleanup cases: overlap claim cancellation, timeout
  and late spawn; timeout release; failed cleanup visibility.
- Browser cold-open latest message, queued-row stability, and quota/footer gap.
- Two destructive permission bridge cases, four opt-in trust-review bridge
  normalizers, and the destructive-review browser card.
- Windows background-launch inventory and repository check timeout cleanup.

Observed permission failures attempted the existing production workspace
recovery path and received access denied. Directing recovery to isolated
temporary state made all 300 counted permission cases pass. Process cleanup
checks also encountered sandbox process-access restrictions; cleanup success
was not inferred from those failures. The Windows launch inventory reproduction
identified unchanged `exo/workspace/predelete_capture.py` launch sites.

Provider/storage regression attempts were not clean: the provider family
whitelist reproduction returned one failed, 22 passed, 543 deselected, identifying
the existing `app.js` harness list missing `umans`; another attempt observed a
Gemini lifecycle timing failure (5.04 seconds against a four-second limit).
That latter combined run also hit a Windows console encoding error while
printing failures, so it is not reported as a completed passing run.

Full-worktree `git diff --check` finds pre-existing blank EOF lines in
`tests/test_studio_editor.py` and `tests/test_studio_spinners.py`; those unrelated
edits were preserved. The focused staged change is checked separately.

## Operational boundaries

Codex native images remain explicitly unavailable until its child adapter has
a verified image-tool and file-transfer contract. AGY production execution
retains its existing native tool-evidence checks, but no live AGY canary was run.
Advanced media transforms listed as unsupported in the capability matrix are
not implemented. Catalog availability is not account execution evidence.

The local ceiling is a reservation, not a remote hard billing cap. Uncertain
submissions retain liability and are never automatically replayed. Conservative
accounting may double count settled costs until human evidence-based
reconciliation. Provider download redirects are refused; providers requiring
CDN redirects need an additional credential-safe collection adapter.

Activation is left to the human through Admin; the active hosts were preserved.
