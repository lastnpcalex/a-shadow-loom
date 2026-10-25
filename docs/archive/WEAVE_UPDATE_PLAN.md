# Weave update plan

Date: 2026-10-16. Status: proposed implementation phases; only the sampling
baseline described below has landed. No host restart or live RP evaluation
is included in this change.

## Constraints and baseline

- Preserve minimal Weave as custom-prompt, single-writing-pass roleplay.
- All model work uses the conversation's selected model on llama-server,
  including memory extraction, retrieval interpretation, and compaction.
  No separate summarizer model, cloud fallback, or external embedding service.
- Design and evaluate against the actual quantized Qwen3.8-27B and its deployed
  template, with larger models optional. Do not infer support from size alone.
- Preserve original messages, branch ancestry, legacy state cards, and user edits.
- State operations should give the writer useful world information, without
  requiring a mood update, sensory detail, or tool operation on every turn.

Sampling baseline now implemented in config.py and llama_client.py:

| Parameter | Thinking/template-default | Explicit non-thinking |
| --- | --- | --- |
| temperature | 1.0 | 0.7 |
| top_p | 0.95 | 0.80 |
| top_k | 20 | 20 |
| min_p | 0 | 0 |
| presence_penalty | 0 | 1.5 |
| repeat_penalty | 1.0 | 1.0 |

Streaming and synchronous local requests share the preset. Explicit request
overrides, including zero temperature, take priority. Existing saved overrides
remain overrides; this instance's former baseline temperature, top_p, and
repeat_penalty were changed to the requested defaults. Additional settings
inherit their code defaults until saved. Template-default does not guarantee
thinking is enabled. Dream and OpenRouter do not receive the new sampler fields.
No output ceiling was reduced. Runtime settings already loaded by the host
need a normal settings reload/save or a human-managed reload to take effect.

Sources: [Qwen3.8 model card](https://huggingface.co/Qwen/Qwen3.8-27B),
[llama-server](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md).
These are model-author sampling recommendations, not validated RP optima.

## Phase 1: reliable context and generation diagnostics

Files: context_manager.py, llama_client.py, server.py, tests.

1. Repair the legacy context path: get_context_for_generation currently removes
   older messages above its budget while update_rolling_summary is retired.
   Audit existing continuity infrastructure for reuse before adding another
   compactor. Do not assume LocalContextGuard wraps direct Weave calls.
2. Count the complete rendered request with the selected llama-server template;
   reserve generation capacity against the live per-slot context capacity.
3. Compact only the omitted branch prefix with the same selected model. Store
   summaries with exact ancestry/prefix identity, model identity, and revision.
   Reject incomplete summaries; retain original history and report the failure.
   Cache valid summaries and extend incrementally without re-summarizing all
   history each turn. Preserve current scene, character ownership, and dialogue.
4. Propagate finish reason, actual input/output/reasoning usage where reported,
   and the effective sampling configuration. Never count SSE chunks as tokens
   for a hard budget. Separate estimates from provider-reported values.

Acceptance: history cannot silently disappear; fork/regenerate and edited
prefixes never reuse incompatible summaries; overflow and failed compaction
preserve canonical history; length-limited responses are identifiable.

## Phase 2: minimal Weave controls and turn boundaries

Files: config.py, database.py, llama_client.py, server.py,
static/app.js, static/index.html, static/chat.js, prompt_engine.py.

1. Add conversation overrides with model-default inheritance and reset. Define
   precedence: per-request > conversation > model preset > global fallback.
2. Basic UI: response-length preference, thinking toggle/effort, temperature.
   Advanced UI: top_p, top_k, min_p, repetition penalty/window, presence/frequency
   penalties, seed, thinking budget, generation ceiling, context budget.
   Validate ranges; unsupported controls must not appear effective.
3. Verify installed build/template support for reasoning effort and budget.
   Distinguish effort guidance from an enforced budget. Keep thinking available;
   do not use the total completion ceiling as a prose-length preference.
4. Optional cast mapping: stable character IDs, human/assistant controller,
   pronouns, aliases, narrative person and viewpoint. Never infer pronouns from
   names or silently impose a cast on custom-prompt-only conversations.
5. Revise optional minimal OODA guidance to plan one response beat and stop when
   another writer must act. Add a soft prose target (initial short candidate:
   100-180 words), with exceptions for explicit user requests. No compulsory
   question, sensory detail, XML, state card, or additional model pass.
6. Evaluate a prose-only cap separately: account for tokenizer and streaming
   boundaries, cancel upstream correctly, preserve drafts, and expose truncation.
   Avoid naive punctuation stops or forced EOS bias as a substitute for pacing.

Acceptance: explicit settings survive reload/fork; controls reach both sync and
stream paths; minimal remains a single ordinary writing request; thinking can
improve prose without consuming all answer space. Test same-pronoun groups,
second-person dialogue, multiple human-controlled characters, and delegation.

## Phase 3: state cards as usable world tools

Files: ooda_harness.py, database.py, server.py, local_tools.py,
state-card UI and focused tests. Audit exact integration points before editing.

1. Keep legacy cards readable/editable. Add versioned state and stable entity IDs
   with source-message references; provide a reversible import, not a destructive
   migration. Preserve branch overrides and manual corrections.
2. Separate established facts, character-specific beliefs/knowledge, intentions,
   and unresolved attempts. A plan in reasoning is not an event in the story.
3. Supply a compact current-scene brief. Implement inspect_scene() and recall()
   as genuine pre-writing tools, with bounded tool rounds and result sizes.
   Current OODA reads run after prose generation and read base cards; replace
   that behavior with reads of effective state at the exact branch parent.
4. Use record_changes() for proposed changes tied to the saved response.
   Validate entity IDs, fields, ownership, provenance, and expected state revision.
   Commit only with the accepted message, atomically; failed/cancelled attempts
   and regenerations cannot mutate another branch's state. Persist creations
   as well as updates (audit current update-only delta persistence).
5. Remove required XML/OODA emission and unconditional mood/recent_events updates
   once tool behavior is verified. Permit zero operations. Unknown information
   remains unknown; do not manufacture emotional precision to fill fields.
6. Prefer native supported tool calls for world interaction. If automatic memory
   extraction is needed, use a bounded schema-constrained pass on the same model,
   not every turn by default. Schema validates shape, not truth. Buffer candidate
   changes and validate evidence; the next request must include pending source
   messages or await completion. Show corrections in a compact memory inspector.

Acceptance: inspect results can affect the actual prose; secrets do not leak
between characters; attempted actions do not silently succeed; tool retries
cannot duplicate changes; fork/cancel/edit/regenerate have isolated state.

## Phase 4: selective long-term memory

1. Retrieve earlier events by names, aliases, locations, unresolved threads,
   and lexical search over the exact branch. Reuse existing scoped search only
   if it can enforce story ancestry and local-only processing.
2. Start without embeddings; any later semantic retrieval must stay local and
   comply with the selected-model constraint. Do not add a hidden embedding model.
3. Bound the scene brief, retrieved memories, and recent verbatim history as
   separate allocations. Store provenance and invalidation rules. Keep pinned
   user facts authoritative over model-inferred memories.

Acceptance: recalling old facts works without loading all cards; sibling events
never appear; corrected facts supersede earlier claims; stale asynchronous work
cannot publish into an edited branch.

## Evaluation and rollout

- Build a small repeatable RP set using the actual deployed quant/template:
  terse exchanges, action, introspection, shared pronouns, group scenes, secrets,
  long history, and alternate branches. Include user-authored examples.
- Compare current minimal, tuned minimal, and new full Weave using several seeds;
  seeds aid comparison but are not a cross-build determinism guarantee.
- Measure reply word-count distributions, ceiling-hit rate, character takeover,
  continuity errors, tool validity, time to first prose, total latency, and extra
  inference cost. Human preference judges writing quality and satisfying pacing.
- Land phases separately with scoped tests and local commits. Keep legacy full
  Weave selectable during tool-path validation. Do not claim live RP improvement
  from mocked transport tests alone. No Loom host lifecycle operations by agents.
