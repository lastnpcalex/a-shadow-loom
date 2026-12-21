"""Claude Code CLI subprocess wrapper with NDJSON stream parser."""

from exo.paths import ROOT


import asyncio
import base64
import json
import logging
import mimetypes
import os
import sys
from pathlib import Path

from exo.workspace.loom_agent_prompt import load_loom_agent_prompt, merge_system_prompts
from exo.providers import openrouter_client
from exo.runtime.generation_timing import mark_current


_CMDLINE_BUDGET = 24_000          # headroom under Windows' 32,767-char limit
_SYSTEM_PROMPT_FILE_MIN = 4_000   # shorter appended prompts stay inline
_SYSTEM_PROMPT_FILE_TTL_S = 24 * 3600


def _command_line_length(args: list[str]) -> int:
    # Quoting/escaping adds a few characters per argument on Windows.
    return sum(len(str(a)) + 3 for a in args)


def _system_prompt_dir() -> Path:
    import tempfile
    return Path(tempfile.gettempdir()) / "loom-cc-system-prompts"


# Anthropic image content blocks accept these formats; other attachments
# stay file paths. Keep this aligned with Claude Code stream-json input.
NATIVE_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp"})


def _stream_json_user_message(prompt: str, image_paths: list[str] | None = None) -> str:
    """Build one NDJSON user message for `claude --input-format stream-json`.

    The text block carries the admitted prompt; each readable image is
    embedded as base64 so the model sees pixels rather than a filename.
    """
    content: list[dict] = [{"type": "text", "text": prompt}]
    for raw_path in image_paths or []:
        path = Path(raw_path)
        if path.suffix.lower() not in NATIVE_IMAGE_EXTS:
            continue
        mime = mimetypes.guess_type(path.name)[0] or ""
        if not mime.startswith("image/"):
            continue
        try:
            encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        except OSError as exc:
            print(f"[CC] Could not read attached image {path.name}: {exc}")
            continue
        content.append({
            "type": "image",
            "source": {"type": "base64", "media_type": mime, "data": encoded},
        })
    return json.dumps(
        {"type": "user", "message": {"role": "user", "content": content}},
        ensure_ascii=False,
    ) + "\n"


def _spill_long_system_prompts(cc_args: list[str]) -> bool:
    """Replace long --append-system-prompt values with --append-system-prompt-file.

    One file per launch (never reused across turns). Files older than a day are
    swept on later launches; they hold Loom/role instructions, not user data.
    Returns True when cc_args changed.
    """
    import time
    import uuid
    changed = False
    directory = _system_prompt_dir()
    for i, arg in enumerate(list(cc_args)):
        if arg != "--append-system-prompt" or i + 1 >= len(cc_args):
            continue
        value = cc_args[i + 1]
        if len(value) < _SYSTEM_PROMPT_FILE_MIN:
            continue
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"append-{uuid.uuid4().hex}.md"
        path.write_text(value, encoding="utf-8")
        cc_args[i], cc_args[i + 1] = "--append-system-prompt-file", str(path)
        changed = True
    if changed:
        cutoff = time.time() - _SYSTEM_PROMPT_FILE_TTL_S
        for stale in directory.glob("append-*.md"):
            try:
                if stale.stat().st_mtime < cutoff:
                    stale.unlink()
            except OSError:
                pass
    return changed

log = logging.getLogger(__name__)

# Stable root hook entry point, shared by the native harnesses.
_HOOK_SCRIPT = str(ROOT / "cc_permission_hook.py")

# Cap auto-continue relaunches so a runaway model can't loop forever. Five
# rounds covers any realistic max_tokens trip without becoming a token bomb.
_AUTO_CONTINUE_MAX = 5
_AUTO_CONTINUE_PROMPT = (
    "Continue from where your previous response was cut off. "
    "Do not restate context, apologize, or repeat what you already wrote — "
    "just resume the next token."
)
# Claude Code kills its PreToolUse hook after this long and treats that as a
# refusal. 24 h like agy: a session may wait for the user to come back.
# server.py ends Loom's wait for claude_code approvals just before it.
PERMISSION_HOOK_TIMEOUT_SECONDS = 24 * 60 * 60


def _usage_int(value, default: int = 0) -> int:
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def extract_and_save_tool_image(content_block: dict, conv_id: int, project_dir: str) -> str | None:
    """Detects if content_block is an image block, saves it to project attachments, and returns its URL."""
    if not isinstance(content_block, dict):
        return None

    b64_data = None
    media_type = "image/png"

    if content_block.get("type") == "image":
        source = content_block.get("source")
        if isinstance(source, dict) and source.get("type") == "base64":
            b64_data = source.get("data")
            media_type = source.get("media_type", "image/png")
        else:
            b64_data = content_block.get("data")
            media_type = content_block.get("mimeType", "image/png")

    if not b64_data:
        return None

    try:
        import base64
        import hashlib

        # Decode data
        img_bytes = base64.b64decode(b64_data.strip())

        # Establish directories
        base = Path(project_dir or ".").resolve()
        canvas_dir = base / "canvas"
        attachments_dir = canvas_dir / "_attachments"
        attachments_dir.mkdir(parents=True, exist_ok=True)

        # Write .gitignore if it doesn't exist
        gitignore = canvas_dir / ".gitignore"
        if not gitignore.exists():
            gitignore.write_text(
                "# Canvas output is generated per-conversation — don't commit it\n"
                "*\n"
                "!.gitignore\n",
                encoding="utf-8",
            )

        # Determine filename and extension
        file_hash = hashlib.sha256(img_bytes).hexdigest()[:16]
        ext_map = {
            "image/png": ".png",
            "image/jpeg": ".jpg",
            "image/jpg": ".jpg",
            "image/gif": ".gif",
            "image/webp": ".webp",
        }
        ext = ext_map.get(media_type, ".png")
        filename = f"{file_hash}{ext}"

        target = attachments_dir / filename
        target.write_bytes(img_bytes)

        return f"/api/conversations/{conv_id}/file?path=canvas/_attachments/{filename}"
    except Exception as e:
        log.error("Failed to extract and save tool image: %s", e)
        return None


class _CCHandle:
    """Proxy over the active CC subprocess so the caller's reference stays
    valid across auto-continue relaunches. server.py stores this once in
    `_active_claude_procs[conv_id]`; when the inner stream relaunches CC on
    a max_tokens stop, we swap the underlying proc and `.kill()` / `.pid`
    keep targeting whichever subprocess is currently streaming."""

    __slots__ = ("_proc", "_cancelled", "_loom_context_guard")

    def __init__(self, proc):
        self._proc = proc
        # Set when the caller cancels via kill()/terminate(). The relaunch
        # path checks this after spawning a new proc so a cancel that lands
        # during the spawn await doesn't orphan the just-started subprocess.
        self._cancelled = False
        self._loom_context_guard = None

    def _swap(self, new_proc) -> bool:
        """Adopt new_proc as the active subprocess. Returns False (and kills
        new_proc) if a cancel landed during the spawn await — the caller
        should break out of the relaunch loop instead of streaming on."""
        if self._cancelled:
            try:
                new_proc.kill()
            except Exception:
                pass
            return False
        self._proc = new_proc
        return True

    @property
    def cancelled(self):
        return self._cancelled

    @property
    def pid(self):
        return self._proc.pid

    @property
    def returncode(self):
        return self._proc.returncode

    @property
    def stdin(self):
        return self._proc.stdin

    @property
    def stdout(self):
        return self._proc.stdout

    @property
    def stderr(self):
        return self._proc.stderr

    def kill(self):
        self._cancelled = True
        try:
            self._proc.kill()
        except Exception:
            pass

    def terminate(self):
        self._cancelled = True
        try:
            self._proc.terminate()
        except Exception:
            pass

    async def wait(self):
        return await self._proc.wait()


def _build_continue_cmd(orig_cmd: list, session_id: str, continue_prompt: str) -> list:
    """Mutate a CC command list for an auto-continue relaunch:
    - set the positional prompt after -p (stdin launches have no prompt argument)
    - replace existing --resume value or append a new --resume session_id pair
    - drop --fork-session (we extend the same session, not branch from it)
    """
    new = list(orig_cmd)
    # Native-image launches add `--input-format stream-json`. Auto-continue
    # is text-only and writes its prompt through argv, so drop that pair.
    if "--input-format" in new:
        pos = new.index("--input-format")
        del new[pos:pos + 2]
    try:
        i = new.index("-p")
        if i + 1 < len(new) and not new[i + 1].startswith("--"):
            new[i + 1] = continue_prompt
        else:
            new.insert(i + 1, continue_prompt)
    except ValueError:
        new.extend(["-p", continue_prompt])
    try:
        i = new.index("--resume")
        if i + 1 < len(new):
            new[i + 1] = session_id
        else:
            new.append(session_id)
    except ValueError:
        new.extend(["--resume", session_id])
    if "--fork-session" in new:
        new.remove("--fork-session")
    return new


def _extract_message_text(content) -> str:
    """Pull readable text out of a CC transcript record's message.content."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                t = block.get("text", "")
                if t:
                    parts.append(t)
        return "\n\n".join(parts)
    return ""


async def read_compact_summary(session_id: str, timeout_sec: float = 8.0) -> str | None:
    """Return the narrative summary CC wrote after a compact, or None.

    Modern CC (2.x) opens a post-compact session transcript with a `type:"user"`
    record flagged `isCompactSummary: true` whose message content is the
    narrative summary ("This session is being continued from a previous
    conversation…"). Older CC versions wrote a separate `type:"summary"`
    record. We handle both. The transcript is written asynchronously so we
    retry with a short backoff before giving up.
    """
    if not session_id:
        return None
    projects = Path.home() / ".claude" / "projects"
    deadline = asyncio.get_event_loop().time() + timeout_sec
    delay = 0.25
    while True:
        # Glob across project dirs since the cwd-hash encoding isn't stable to
        # guess — cheaper than computing it and robust to future changes.
        candidates = list(projects.glob(f"*/{session_id}.jsonl"))
        for path in candidates:
            try:
                with open(path, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            rec = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if rec.get("isCompactSummary"):
                            msg = rec.get("message") or {}
                            content = msg.get("content") if isinstance(msg, dict) else None
                            text = _extract_message_text(content).strip()
                            if text:
                                return text
                        if rec.get("type") == "summary":
                            msg = rec.get("message") or {}
                            content = msg.get("content") if isinstance(msg, dict) else None
                            text = _extract_message_text(content).strip()
                            if text:
                                return text
                            alt = rec.get("summary")
                            if isinstance(alt, str) and alt.strip():
                                return alt.strip()
            except OSError:
                continue
        if asyncio.get_event_loop().time() >= deadline:
            return None
        await asyncio.sleep(delay)
        delay = min(delay * 1.5, 1.0)


def _claude_models_equivalent(launch_model: str, effective_model: str) -> bool:
    """Compare a Claude CLI selector with a runtime-reported model id."""
    launch = str(launch_model or "").strip().lower().replace("[1m]", "")
    effective = str(effective_model or "").strip().lower().replace("[1m]", "")
    if not launch or not effective:
        return False
    if launch in {"sonnet", "opus", "haiku", "fable"}:
        return launch in effective

    def key(value: str) -> str:
        for prefix in ("custom:", "openrouter:", "dream:"):
            if value.startswith(prefix):
                value = value[len(prefix):]
        if value.endswith(".gguf"):
            value = value[:-5]
        return "".join(ch for ch in value if ch.isalnum())

    left = key(launch)
    right = key(effective)
    if left == right:
        return True
    # llama-server may report the GGUF's internal model id rather than the
    # selected filename. Restrict fuzzy containment to local-model-shaped ids.
    if launch.endswith(".gguf") or effective.endswith(".gguf"):
        return bool(left and right and (left in right or right in left))
    return False


def _claude_model_attestation(
    requested_model: str,
    launch_model: str,
    effective_model: str | None,
    *,
    source: str,
    session_id: str = "",
    model_provider: str = "anthropic",
    verification_level: str = "harness",
) -> dict:
    """Build Claude Code's requested -> launched -> effective model record."""
    effective = str(effective_model or "").strip()
    if effective and _claude_models_equivalent(launch_model, effective):
        status = "verified"
    elif effective:
        status = "mismatch"
    elif launch_model:
        status = "configured"
    else:
        status = "unverified"
    return {
        "status": status,
        "harness": "Claude Code",
        "requested_model": str(requested_model or "").strip(),
        "launch_model": str(launch_model or "").strip() or None,
        "effective_model": effective or None,
        "model_provider": model_provider or None,
        "source": source,
        "verification_level": verification_level,
        "session_id": session_id or None,
        "fallback_allowed": False,
    }


def _process_event(raw: dict, state: dict | None = None) -> list[dict]:
    """Process a raw CC stream-json event and return simplified event dicts.

    With --include-partial-messages, CC emits incremental Anthropic SSE-style
    `stream_event` records (content_block_start/_delta/_stop, message_delta,
    etc.) AS the response is being generated, plus a final `assistant` event
    at end-of-turn with the assembled content. We stream from the SSE deltas
    and skip content emission from `assistant` to avoid duplication.

    The `state` dict carries per-stream context across calls — primarily a
    map of content_block index -> {type, name, tool_id, input_json} so we
    can finalize tool calls (AskUserQuestion / ExitPlanMode) when their
    accumulated input JSON parses on content_block_stop.

    Top-level NDJSON events handled:
      - system: session info (session_id, cwd, model, tools)
      - stream_event: SSE-style incremental deltas (partial messages)
      - assistant: end-of-turn message; usage extracted, content suppressed
      - user / tool_result: tool output
      - result: turn complete (duration, final text)
    """
    if state is None:
        state = {}
    blocks = state.setdefault("blocks", {})

    events = []
    etype = raw.get("type", "")

    # A resumed CLI may finish queued background notifications before handling
    # the submitted user turn. Their results are not terminal evidence for that
    # turn, even when they contain text or report an error.
    origin = raw.get("origin")
    if etype == "result" and isinstance(origin, dict) and origin.get("kind") == "task-notification":
        return []

    # Track the latest session_id from any event that carries one. CC mints a
    # new session_id at compact_boundary, so capturing only from the initial
    # `system` init event would leave the auto-continue loop --resume'ing the
    # wrong (pre-compact) session.
    sid_in_raw = raw.get("session_id")
    if sid_in_raw:
        state["session_id"] = sid_in_raw

    if etype == "system":
        subtype = raw.get("subtype", "")
        if subtype == "init" and not state.get("init_timed"):
            # The CLI reports init after its MCP servers start. Relaunches
            # in the same turn re-init; only the first is turn-start latency.
            state["init_timed"] = True
            mark_current("native_initialized")
        if subtype == "compact_boundary":
            # CC compactified its context window.
            # The detailed summary is baked into CC's next assistant response,
            # not available as a separate field in this event.
            meta = raw.get("compact_metadata", {})
            events.append({
                "type": "compact_boundary",
                "trigger": meta.get("trigger", "auto"),
                "pre_tokens": meta.get("pre_tokens"),
                "session_id": raw.get("session_id", ""),
            })
        elif subtype == "api_retry":
            events.append({
                "type": "api_retry",
                "attempt": raw.get("attempt"),
                "max_retries": raw.get("max_retries"),
                "retry_delay_ms": raw.get("retry_delay_ms"),
                "error": raw.get("error", ""),
            })
        else:
            # Unknown system subtypes (tool_progress and other heartbeats) repeat
            # the identity already reported by init. Emitting session_info for
            # each one turned provider heartbeats into one database commit each.
            session_id = raw.get("session_id", "") or state.get("session_id", "")
            reported_model = raw.get("model", "")
            identity = (session_id, reported_model)
            if identity == state.get("reported_system_identity"):
                log.debug("Ignoring informational CC system subtype %r", subtype)
            else:
                state["reported_system_identity"] = identity
                events.append({
                    "type": "session_info",
                    "session_id": session_id,
                    "model": reported_model,
                    "model_confirmed": bool(reported_model),
                    "model_attestation": _claude_model_attestation(
                        state.get("requested_model", ""),
                        state.get("launch_model", ""),
                        reported_model,
                        source="claude_code_system_init",
                        session_id=session_id,
                        model_provider=state.get("model_provider", "anthropic"),
                        verification_level="harness",
                    ),
                })

    elif etype == "stream_event":
        # Anthropic SSE-style partial-message events. Map deltas to our
        # streaming events; track per-block state so tool input JSON can
        # be reassembled and parsed at content_block_stop.
        ev = raw.get("event", {})
        evt_type = ev.get("type", "")

        if evt_type == "message_start":
            message = ev.get("message") or {}
            reported_model = str(message.get("model") or "").strip()
            if reported_model and reported_model != state.get("provider_attested_model"):
                state["provider_attested_model"] = reported_model
                session_id = state.get("session_id", "")
                events.append({
                    "type": "session_info",
                    "session_id": session_id,
                    "model": reported_model,
                    "model_confirmed": True,
                    "model_attestation": _claude_model_attestation(
                        state.get("requested_model", ""),
                        state.get("launch_model", ""),
                        reported_model,
                        source="anthropic_compatible_message_start",
                        session_id=session_id,
                        model_provider=state.get("model_provider", "anthropic"),
                        verification_level="provider_response",
                    ),
                })

        # message_delta carries the canonical per-API-call final usage and the
        # turn's stop_reason. With --include-partial-messages the `assistant`
        # event's usage is a stale snapshot from message_start (output_tokens
        # under-reported), so this is now our sole usage source.
        if evt_type == "message_delta":
            sr = (ev.get("delta") or {}).get("stop_reason")
            if sr:
                state["stop_reason"] = sr
            usage = ev.get("usage") or {}
            if usage:
                input_tok = (_usage_int(usage.get("input_tokens"))
                             + _usage_int(usage.get("cache_read_input_tokens"))
                             + _usage_int(usage.get("cache_creation_input_tokens")))
                events.append({
                    "type": "usage",
                    "input_tokens": input_tok,
                    "output_tokens": _usage_int(usage.get("output_tokens")),
                })

        if evt_type == "content_block_start":
            idx = ev.get("index", 0)
            block = ev.get("content_block", {})
            btype = block.get("type", "")
            if btype == "text":
                blocks[idx] = {"type": "text"}
            elif btype == "thinking":
                blocks[idx] = {"type": "thinking"}
            elif btype == "tool_use":
                tool_id = block.get("id", "")
                tool_name = block.get("name", "")
                blocks[idx] = {
                    "type": "tool_use",
                    "tool_id": tool_id,
                    "name": tool_name,
                    "input_json": "",
                }
                events.append({
                    "type": "tool_start",
                    "name": tool_name,
                    "tool_id": tool_id,
                })

        elif evt_type == "content_block_delta":
            idx = ev.get("index", 0)
            delta = ev.get("delta", {})
            dtype = delta.get("type", "")
            blk = blocks.get(idx) or {}
            if dtype == "text_delta":
                txt = delta.get("text", "")
                if txt:
                    events.append({"type": "text_delta", "text": txt})
            elif dtype == "thinking_delta":
                thinking = delta.get("thinking", "")
                if thinking:
                    events.append({"type": "thinking_delta", "text": thinking})
            elif dtype == "input_json_delta":
                pj = delta.get("partial_json", "")
                if blk.get("type") == "tool_use":
                    blk["input_json"] = blk.get("input_json", "") + pj
                events.append({
                    "type": "tool_input_delta",
                    "json": pj,
                    "tool_id": blk.get("tool_id", ""),
                })

        elif evt_type == "content_block_stop":
            idx = ev.get("index", 0)
            blk = blocks.get(idx) or {}
            if blk.get("type") == "tool_use":
                # Parse the accumulated input JSON for interactive tools.
                try:
                    input_data = json.loads(blk.get("input_json", "") or "{}")
                except Exception:
                    input_data = {}
                tool_name = blk.get("name", "")
                tool_id = blk.get("tool_id", "")
                if tool_name == "AskUserQuestion" and isinstance(input_data, dict):
                    events.append({
                        "type": "ask_user_question",
                        "questions": input_data.get("questions", []),
                        "tool_id": tool_id,
                    })
                elif tool_name == "ExitPlanMode" and isinstance(input_data, dict):
                    events.append({
                        "type": "plan_ready",
                        "plan": input_data.get("plan", ""),
                        "plan_file": input_data.get("planFilePath", ""),
                        "tool_id": tool_id,
                    })
            blocks.pop(idx, None)

    elif etype == "assistant":
        # With --include-partial-messages, content has already streamed via
        # stream_event deltas and canonical usage comes from message_delta.
        # Suppress both here to avoid duplicating content and double-counting
        # tokens (the assistant event's usage is a stale message_start snapshot).
        message = raw.get("message", {})
        # Detect CC-synthesized error messages (e.g. rate-limit 429s). CC
        # fabricates these client-side and the wording — "monthly usage limit"
        # for an hourly trip — is unreliable. Surface the diagnostic fields so
        # server.py can annotate the saved message instead of trusting the text.
        if message.get("model") == "<synthetic>" and raw.get("isApiErrorMessage"):
            events.append({
                "type": "cc_synthetic_error",
                "error": raw.get("error", ""),
                "status": raw.get("apiErrorStatus"),
            })

    elif etype == "tool_result":
        content = raw.get("content", "")
        conv_id = state.get("conv_id") if state else None
        cwd = state.get("cwd") if state else None
        image_url = None
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict):
                    url = extract_and_save_tool_image(block, conv_id, cwd)
                    if url:
                        image_url = url
                        parts.append(f"[Image saved to {url}]")
                    else:
                        parts.append(block.get("text", str(block)))
                else:
                    parts.append(str(block))
            content = "\n".join(parts)
        elif isinstance(content, dict):
            url = extract_and_save_tool_image(content, conv_id, cwd)
            if url:
                image_url = url
                content = f"[Image saved to {url}]"
            else:
                content = str(content)
        
        evt_data = {
            "type": "tool_result",
            "content": str(content),
            "tool_id": raw.get("tool_use_id", ""),
        }
        if image_url:
            evt_data["image_url"] = image_url
        events.append(evt_data)

    elif etype == "user":
        # CC sends tool results as "user" events with content blocks
        message = raw.get("message", {})
        content = message.get("content", [])
        conv_id = state.get("conv_id") if state else None
        cwd = state.get("cwd") if state else None
        if isinstance(content, list):
            for block in content:
                btype = block.get("type", "")
                if btype == "tool_result":
                    result_content = block.get("content", "")
                    image_url = None
                    # content can be a list of sub-blocks
                    if isinstance(result_content, list):
                        parts = []
                        for sub in result_content:
                            if isinstance(sub, dict):
                                url = extract_and_save_tool_image(sub, conv_id, cwd)
                                if url:
                                    image_url = url
                                    parts.append(f"[Image saved to {url}]")
                                else:
                                    parts.append(sub.get("text", str(sub)))
                            else:
                                parts.append(str(sub))
                        result_content = "\n".join(parts)
                    elif isinstance(result_content, dict):
                        url = extract_and_save_tool_image(result_content, conv_id, cwd)
                        if url:
                            image_url = url
                            result_content = f"[Image saved to {url}]"
                        else:
                            result_content = str(result_content)
                    
                    evt_data = {
                        "type": "tool_result",
                        "content": str(result_content),
                        "tool_id": block.get("tool_use_id", ""),
                        "is_error": block.get("is_error", False),
                    }
                    if image_url:
                        evt_data["image_url"] = image_url
                    events.append(evt_data)

    elif etype == "result":
        events.append({
            "type": "result",
            "cost_usd": raw.get("total_cost_usd", raw.get("cost_usd", 0)),
            "duration_ms": raw.get("duration_ms", 0),
            "duration_api_ms": raw.get("duration_api_ms", 0),
            "num_turns": raw.get("num_turns", 1),
            "result_text": raw.get("result", ""),
            "session_id": raw.get("session_id", ""),
            "is_error": raw.get("is_error", False),
            "error": raw.get("error") or raw.get("errors") or "",
        })

    elif etype == "rate_limit_event":
        # Forward rate-limit details so server can surface accurate window/reset
        # info instead of trusting CC's verbatim error wording (which has
        # mislabeled hourly trips as "monthly").
        log.info("CC rate_limit_event: %s", json.dumps(raw, default=str)[:1000])
        events.append({
            "type": "rate_limit",
            "data": {k: v for k, v in raw.items() if k != "type"},
        })

    else:
        # Forward unknown events for debugging
        log.info("Unhandled CC event type=%s keys=%s", etype, list(raw.keys()))
        log.info("Event data: %s", json.dumps(raw, default=str)[:1000])
        events.append({
            "type": "cc_raw_event",
            "event_type": etype,
            "data": raw,
        })

    return events


def _configure_permission_hook(cwd: str) -> bool:
    """Write a PreToolUse hook to the project's .claude/settings.local.json.

    The hook routes permission requests through Loom's HTTP API so the user
    can approve/deny them in the browser UI.

    Returns True if file was written, False if already configured (idempotent).
    This avoids the ~2s file I/O delay on Windows when called on every turn.
    """
    claude_dir = Path(cwd) / ".claude"
    settings_path = claude_dir / "settings.local.json"

    # Build hook command using the same Python interpreter running Loom
    python_exe = sys.executable.replace("\\", "/")
    hook_path = _HOOK_SCRIPT.replace("\\", "/")
    hook_command = f'"{python_exe}" "{hook_path}"'

    # Use PreToolUse (not PermissionRequest — that doesn't fire in -p mode)
    # Matcher ".*" catches all tools; nested hooks array is required.
    # timeout: PERMISSION_HOOK_TIMEOUT_SECONDS (24 h, matching agy). Without
    # this field, CC applies its ~60s default hook-execution timeout — the hook
    # is killed mid-wait, CC treats the killed hook as a refusal, and the agent
    # sees "permission not granted" ~60s after a tool call if the user hasn't
    # approved yet. A session may stall until the user returns; that is
    # intended. Loom's server-side wait ends just before this limit.
    new_config = {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": ".*",
                    "hooks": [
                        {
                            "type": "command",
                            "command": hook_command,
                            "timeout": PERMISSION_HOOK_TIMEOUT_SECONDS,
                        }
                    ]
                }
            ]
        }
    }

    # Read existing settings (preserve other config if file exists)
    existing = {}
    if settings_path.exists():
        try:
            existing = json.loads(settings_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, IOError):
            existing = {}

    # Only write if the hooks section differs (idempotent check)
    existing_hooks = existing.get("hooks", {})

    # Compare: skip write only if BOTH command AND timeout match the desired
    # config. Previously this compared command alone, so a settings file written
    # before the timeout field existed (CC's ~60s default killed the permission
    # hook mid-wait — looked like a refusal) never got the timeout stamped in.
    if "PreToolUse" in existing_hooks:
        existing_item = existing_hooks["PreToolUse"][0]
        existing_hook = (existing_item.get("hooks", [{}]) or [{}])[0]
        existing_cmd = existing_hook.get("command", "")
        existing_timeout = existing_hook.get("timeout")
        desired_timeout = new_config["hooks"]["PreToolUse"][0]["hooks"][0].get("timeout")
        if existing_cmd == hook_command and existing_timeout == desired_timeout:
            print(f"[CC] Skipping write: command + timeout unchanged")
            return False  # Already configured, skip write

    # Write settings
    claude_dir.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(json.dumps(new_config, indent=2), encoding="utf-8")
    print(f"[CC] Hook configured/updated in {settings_path}")

    return True


def claude_mcp_entry(cfg: dict) -> dict:
    """Map a harness-neutral extension MCP config to Claude Code's schema."""
    if "url" in cfg:
        return {"type": "http", "url": cfg["url"]}
    return {"type": "stdio", "command": cfg["command"], "args": list(cfg.get("args") or []),
            "env": dict(cfg.get("env") or {})}


def _loom_append_system_prompt(
    append_system_prompt: str | None,
    backstage_parent_id: int | None = None,
    nrol_operator: bool = False,
    use_llama: bool = False,
    use_umans: bool = False,
    use_dream: bool = False,
    use_openrouter: bool = False,
    cc_model: str | None = None,
) -> str | None:
    """Add the shared Loom contract only for ordinary Claude sessions.

    Injects the operating-model identity so the agent can tailor behavior to
    its backend (scoped reads on local models; caching active on API/Umans).
    """
    if backstage_parent_id or nrol_operator:
        return append_system_prompt
    contract = load_loom_agent_prompt()
    if cc_model:
        provider = (
            "a local llama-server" if use_llama
            else (
                "the local Dream DiffusionGemma sidecar"
                if use_dream
                else (
                    "OpenRouter"
                    if use_openrouter
                    else ("Umans AI" if use_umans else "the Anthropic API")
                )
            )
        )
        contract = contract + (
            "\n\n## Operating model\n"
            f"You are `{cc_model}` via {provider}. Large raw input-token totals are "
            "normal here: on API/OpenRouter/Umans they are mostly cache reads, on the local "
            "llama-server they are KV-reused but not reported as cached. Either way, "
            "prefer scoped reads over re-dumping whole files into context."
        )
    local_vision = False
    if use_llama:
        from exo.providers.llama_client import model_supports_vision
        local_vision = bool(cc_model and model_supports_vision(cc_model))
    if use_llama and not local_vision:
        image_warning = (
            "\n\nNever use file-reading tools (like `Read`, `view_file`, or `read_text_file`) on binary image formats (e.g., `.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`, `.bmp`, `.ico`). "
            "Reading binary files directly as text wastes context and produces useless output. "
            "If you need to understand or inspect an image inside the workspace, use the `describe_image` tool from the `loom-workspace` MCP server (which uses the local vision-capable Llama Server model to analyze the image). "
            "For attached user uploads, look at the system-provided image descriptions in your context, or ask the user."
        )
        contract = contract + image_warning
    if use_dream:
        dream_warning = (
            "\n\nYou are running through the local Dream DiffusionGemma text endpoint. "
            "It is not a native vision transport. Never read binary image files as text. "
            "If you need to inspect an image inside the workspace, use the `describe_image` tool from the `loom-workspace` MCP server."
        )
        contract = contract + dream_warning
    return merge_system_prompts(contract, append_system_prompt) or None


async def run_claude(prompt: str, cwd: str, conv_id: int = 0, server_port: int = 8000,
                     model: str = "sonnet", effort: str = "high",
                     permission_mode: str = "default",
                     resume_session_id: str = None, fork_session: bool = False,
                     use_llama: bool = False,
                     use_umans: bool = False,
                     use_dream: bool = False,
                     use_openrouter: bool = False,
                     backstage_parent_id: int | None = None,
                     nrol_operator: bool = False,
                     extra_mcp_servers: dict | None = None,
                     extra_disallowed_tools: list[str] | None = None,
                     append_system_prompt: str | None = None,
                     extra_env: dict | None = None,
                     requested_model: str | None = None,
                     permission_scope: str = "",
                     context_replay_history: str = "",
                     preparation: bool = False,
                     image_paths: list[str] | None = None):
    """Run Claude Code CLI and yield parsed events as an async generator.

    Returns (process, generator) so the caller can cancel via process.terminate().
    When resume_session_id is provided, uses --resume to continue an existing session.
    When fork_session is True (with --resume), creates a new branch from that session.
    When use_llama is True, launches plain `claude` with ANTHROPIC_BASE_URL/auth/model
    env vars pointing at the local llama-server (which speaks Anthropic's /v1/messages
    natively on port 11434). The model filename (e.g. Qwen3.6-27B-NVFP4.gguf) is set
    as all three DEFAULT_*_MODEL env vars so CC routes to it regardless of preset.
    When use_umans is True, routes through Umans AI's Anthropic-compatible endpoint
    (api.code.umans.ai) for remote model access.
    When use_openrouter is True, routes through OpenRouter's Anthropic-compatible
    endpoint using OPENROUTER_API_KEY.
    When use_dream is True, routes through Loom's local Anthropic-to-Dream shim,
    which forwards to the DiffusionGemma OpenAI sidecar.
    Permission hooks route tool approvals through Loom's HTTP API.
    Image paths are sent as native Anthropic image blocks through
    stream-json stdin; preparation launches ignore them.
    """
    native_images = bool(image_paths) and not preparation
    if nrol_operator and (use_dream or sum(bool(route) for route in
                                         (use_llama, use_umans, use_dream, use_openrouter)) > 1):
        raise ValueError("Operator mode requires one supported provider route")
    if use_openrouter:
        # Covers parent, durable-child, resume and preparation launches.
        await openrouter_client.ensure_budget_available()
    # Configure the permission hook in the project directory (idempotent, skips if already set)
    # Skip on resume since the original session already configured the hook
    # Preparation runs are tool-free: no project hook, no MCP, no Loom prompt.
    # LOOM_PREPARATION is set ONLY in the preparation child's environment
    # (see the env block below) — never in os.environ, which would contaminate
    # every later ordinary launch in this server process.
    if not preparation:
        _configure_permission_hook(cwd) if not resume_session_id else None

    # Build the Claude Code arguments
    disallowed_list = ["AskUserQuestion"]
    # Backstage: lock the agent down to state-card MCP tools only — no filesystem
    # or shell access, no sub-agents. Otherwise the agent treats the Loom repo
    # (its cwd) as a codebase to refactor instead of editing cards.
    if backstage_parent_id:
        disallowed_list += [
            "Read", "Write", "Edit", "NotebookEdit",
            "Bash", "Glob", "Grep", "Agent",
            "WebSearch", "WebFetch",
        ]
    # Operator role: perception and typed proposals only. File/shell/
    # subagent tools are stripped so the only mutation surface is the
    # operator-scoped extension MCP (whose own writes stay behind Loom approval).
    # Read/Glob/Grep/Web* stay — the operator reads sources, it just can't
    # write anything except through typed transitions.
    if nrol_operator:
        disallowed_list += [
            "Write", "Edit", "NotebookEdit", "Bash",
            "Agent", "Task", "KillShell", "SlashCommand",
        ]
    # Llama/local/umans/dream/openrouter models: block built-in WebSearch/WebFetch
    # (require Anthropic API). The MCP web-tools server provides replacement
    # search/fetch for these routed backends.
    # The MCP web-tools server (registered below) provides keyless web_search/web_fetch
    # via DuckDuckGo + trafilatura as the replacement.
    if use_llama or use_umans or use_dream or use_openrouter:
        disallowed_list += ["WebSearch", "WebFetch"]
    if extra_disallowed_tools:
        disallowed_list += [tool for tool in extra_disallowed_tools if tool not in disallowed_list]
    cc_args = ["-p", prompt,
               "--output-format", "stream-json",
               "--include-partial-messages",
               "--verbose",
               "--disallowedTools", ",".join(disallowed_list)]
    if native_images:
        cc_args.extend(["--input-format", "stream-json"])

    # Detect protocol (HTTPS if certs exist). Resolve relative to this script
    # — the server's cwd may differ from the project root (e.g. worktree),
    # which silently flips this to http:// and breaks the backstage MCP.
    _certs_dir = ROOT / "certs"
    protocol = "https" if (_certs_dir / "cert.pem").exists() and (_certs_dir / "key.pem").exists() else "http"

    # Backstage: inject the state-cards MCP server scoped to the parent conv.
    # Inline JSON config — no temp file needed. The subprocess receives
    # LOOM_API_URL / LOOM_BACKSTAGE_PARENT_ID via the server entry's env.
    mcp_servers: dict = {}
    if preparation:
        # Tool-free preparation: never attach any MCP server, never read any
        # project/user-scope MCP configuration, and deny every builtin tool.
        mcp_servers.clear()
        disallowed_list = sorted(set(disallowed_list) | {
            "Read", "Write", "Edit", "NotebookEdit", "Bash", "PowerShell",
            "Glob", "Grep", "Agent", "Task", "KillShell", "SlashCommand",
            "WebSearch", "WebFetch", "AskUserQuestion", "apply_patch",
            "TodoWrite", "ExitPlanMode", "ListMcpResources", "ReadMcpResource",
        })
        cc_args.append("--strict-mcp-config")
        cc_args.extend(["--mcp-config", json.dumps({"mcpServers": {}})])
    elif backstage_parent_id:
        mcp_script = str(ROOT / 'exo/mcp/mcp_state_cards.py')
        mcp_servers["loom-state-cards"] = {
            "type": "stdio",
            "command": sys.executable,
            "args": [mcp_script],
            "env": {
                "LOOM_API_URL": f"{protocol}://127.0.0.1:{server_port}",
                "LOOM_BACKSTAGE_PARENT_ID": str(backstage_parent_id),
            },
        }

        # Append a backstage-specific system prompt so the agent knows it's
        # editing state cards for a parent RP conv, not assisting with code.
        backstage_md = ROOT / 'docs/agents/backstage.md'
        if backstage_md.exists():
            cc_args.extend(["--append-system-prompt", backstage_md.read_text(encoding="utf-8")])

    # Llama/local/umans/dream/openrouter models: register MCP web-tools so they get web_search/web_fetch
    # via DuckDuckGo + trafilatura (keyless, no Anthropic API needed).
    if use_llama or use_umans or use_dream or use_openrouter:
        web_tools_script = ROOT / 'exo/mcp/mcp_web_tools.py'
        if web_tools_script.is_file():
            mcp_servers["web-tools"] = {
                "type": "stdio",
                "command": sys.executable,
                "args": [str(web_tools_script)],
            }

    # Every ordinary Loom agent receives the same portable child-run control
    # surface. Backstage and NROL operator roles are intentionally isolated.
    if not backstage_parent_id and not nrol_operator:
        from exo.providers.codex_client import _agent_control_mcp_config
        task = asyncio.current_task()
        gen_key_for_mcp = getattr(task, "_gen_key", None)
        run_id_for_mcp = permission_scope or (
            f"gen:{gen_key_for_mcp[2]}" if gen_key_for_mcp else None
        )
        parent_run_for_mcp = getattr(task, "_parent_run_id", None) or run_id_for_mcp
        control = _agent_control_mcp_config(
            conv_id,
            server_port,
            agent_run_id=run_id_for_mcp,
            parent_run_id=parent_run_for_mcp,
            client_instance_id=getattr(task, "_client_instance_id", None),
            workspace_root=cwd,
            local_search=bool(use_llama or use_dream),
        )
        if control:
            mcp_servers["loom-agent-control"] = {
                "type": "stdio",
                **control,
            }
        workspace_script = ROOT / 'exo/mcp/mcp_loom_workspace.py'
        if workspace_script.is_file():
            workspace_env = {
                "LOOM_API_URL": f"{protocol}://127.0.0.1:{server_port}",
                "LOOM_PORT": str(server_port),
                "LOOM_CONV_ID": str(conv_id),
                "LOOM_WORKSPACE_ROOT": cwd,
            }
            if run_id_for_mcp:
                workspace_env["LOOM_PERMISSION_SCOPE"] = str(run_id_for_mcp)
                if str(run_id_for_mcp).startswith("agent:"):
                    workspace_env["LOOM_AGENT_RUN_ID"] = str(run_id_for_mcp).split(":", 1)[1]
            if parent_run_for_mcp:
                workspace_env["LOOM_PARENT_RUN_ID"] = str(parent_run_for_mcp)
            client_id_for_mcp = getattr(task, "_client_instance_id", None)
            if client_id_for_mcp:
                workspace_env["LOOM_CLIENT_INSTANCE_ID"] = str(client_id_for_mcp)
            mcp_servers["loom-workspace"] = {
                "type": "stdio",
                "command": sys.executable,
                "args": [str(workspace_script)],
                "env": workspace_env,
            }

    # Registered extensions attach per session: ordinary sessions get the
    # "ordinary" scope, operator sessions only the "operator" scope. stdio
    # servers are launched by Claude Code itself with Loom's per-session env.
    operator_instructions = ""
    if not preparation and not backstage_parent_id:
        from exo.extensions.managed_extensions import ExtensionRegistry
        registry = ExtensionRegistry()
        operator_provider = "umans" if use_umans else "claude"
        if nrol_operator and not registry.operator_profiles(operator_provider):
            raise ValueError(f"No approved {operator_provider} operator extension profile is registered")
        session_servers = registry.mcp_servers(
            scope="operator" if nrol_operator else "ordinary",
            provider=operator_provider if nrol_operator else None,
            conv_id=conv_id,
            loom_port=server_port,
            workspace_root=cwd,
            api_url=f"{protocol}://127.0.0.1:{server_port}",
        )
        mcp_servers.update({
            name: claude_mcp_entry(cfg)
            for name, cfg in session_servers.items()
            if name not in mcp_servers
        })
        if nrol_operator:
            operator_instructions = registry.operator_instructions(operator_provider)

    if extra_mcp_servers and not preparation:
        mcp_servers.update(extra_mcp_servers)
    if nrol_operator and not preparation:
        # Only the inline-configured servers (operator-scoped extensions,
        # web-tools for routed backends) load — user/project-scope MCP servers
        # are ignored so the operator can't reach unrelated tool surfaces.
        cc_args.append("--strict-mcp-config")
        if operator_instructions:
            cc_args.extend(["--append-system-prompt", operator_instructions])
    if mcp_servers:
        cc_args.extend(["--mcp-config", json.dumps({"mcpServers": mcp_servers})])
    if preparation:
        append_system_prompt = None
    else:
        append_system_prompt = _loom_append_system_prompt(
            append_system_prompt,
            backstage_parent_id=backstage_parent_id,
            nrol_operator=nrol_operator,
            use_llama=use_llama,
            use_umans=use_umans,
            use_dream=use_dream,
            use_openrouter=use_openrouter,
            cc_model=model,
        )
    if append_system_prompt:
        cc_args.extend(["--append-system-prompt", append_system_prompt])

    if not preparation and not nrol_operator and not backstage_parent_id and not use_llama:
        from exo.context.context_runtime import admit_rendered
        prompt = await admit_rendered(
            prompt, model=model, harness="claude", resume_session_id=resume_session_id,
            instructions=append_system_prompt or "",
            backend=("llama" if use_llama else "dream" if use_dream else "openrouter" if use_openrouter else None),
        )
        # Admission can replace the replay with a bounded retrieval plan. Both
        # argv and stdin must carry that admitted prompt, never the original.
        cc_args[cc_args.index("-p") + 1] = prompt

    # Always launch plain claude — use_llama overrides via env vars below.
    cc_args.extend(["--model", model, "--effort", effort])

    if permission_mode and permission_mode != "default":
        cc_args.extend(["--permission-mode", permission_mode])

    if resume_session_id:
        cc_args.extend(["--resume", resume_session_id])
        if fork_session:
            cc_args.append("--fork-session")

    cmd = ["claude"] + cc_args

    # Pass Loom connection info to the hook script via env vars
    env = {**os.environ}
    env["LOOM_CONV_ID"] = str(conv_id)
    gen_key = getattr(asyncio.current_task(), "_gen_key", None)
    if permission_scope:
        env["LOOM_PERMISSION_SCOPE"] = str(permission_scope)
    elif gen_key:
        env["LOOM_PERMISSION_SCOPE"] = f"gen:{gen_key[2]}"
    if preparation:
        # Child-scoped preparation lockdown; see the top of run_claude.
        env["LOOM_PREPARATION"] = "1"
    else:
        # An ordinary launch must never inherit a preparation lockdown, even
        # if the server process environment was contaminated externally.
        env.pop("LOOM_PREPARATION", None)
    if nrol_operator:
        env["LOOM_OPERATOR_MODE"] = "1"
    if backstage_parent_id:
        env["LOOM_BACKSTAGE_PARENT_ID"] = str(backstage_parent_id)
    env["LOOM_PORT"] = str(server_port)
    client_instance_id = getattr(asyncio.current_task(), "_client_instance_id", None)
    if client_instance_id:
        env["LOOM_CLIENT_INSTANCE_ID"] = str(client_instance_id)
    parent_run_id = getattr(asyncio.current_task(), "_parent_run_id", None)
    if parent_run_id:
        env["LOOM_PARENT_RUN_ID"] = str(parent_run_id)
    env["BASH_DEFAULT_TIMEOUT_MS"] = "1200000"  # 20 minutes (default is 2m)
    env["BASH_MAX_TIMEOUT_MS"] = "3600000"      # 60 minutes (default is 10m)
    if extra_env:
        env.update({str(k): str(v) for k, v in extra_env.items() if v is not None})
    # Always clear legacy entrypoint flags — we never use external model launchers anymore.
    env.pop("CLAUDECODE", None)
    env.pop("CLAUDE_CODE_ENTRYPOINT", None)

    # Llama Server as CC backend: point the Anthropic SDK at llama-server's
    # native /v1/messages endpoint. Both API_KEY and AUTH_TOKEN are set because
    # different SDK code paths read different env vars. The DEFAULT_*_MODEL vars
    # override CC's internal preset→API-id mapping so the .gguf filename routes
    # correctly regardless of which preset (sonnet/opus/haiku) the user picked.
    if use_llama:
        from exo.core.config import config as _loom_config
        base = _loom_config.llama_host_url()
        alias = model  # e.g. "Qwen3.6-27B-NVFP4.gguf"
        env["ANTHROPIC_BASE_URL"] = base
        env["ANTHROPIC_API_KEY"] = "dummy"
        env["ANTHROPIC_AUTH_TOKEN"] = "dummy"
        env["ANTHROPIC_DEFAULT_OPUS_MODEL"] = alias
        env["ANTHROPIC_DEFAULT_SONNET_MODEL"] = alias
        env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] = alias
        # Suppress the per-request attribution hash that defeats KV-cache prefix.
        env["CLAUDE_CODE_ATTRIBUTION_HEADER"] = "0"
        env["LOOM_USE_LLAMA"] = "1"
    # Dream DiffusionGemma as CC backend: Claude Code still speaks Anthropic
    # Messages. The local shim serves /v1/messages and forwards to Dream's
    # OpenAI-compatible /v1/chat/completions sidecar.
    elif use_dream:
        alias = model
        port = os.environ.get("DREAM_SHIM_PORT", "8788")
        base = os.environ.get("DREAM_SHIM_BASE_URL", f"http://127.0.0.1:{port}")
        env["ANTHROPIC_BASE_URL"] = base.rstrip("/")
        env["ANTHROPIC_API_KEY"] = "dummy"
        env["ANTHROPIC_AUTH_TOKEN"] = "dummy"
        env["ANTHROPIC_DEFAULT_OPUS_MODEL"] = alias
        env["ANTHROPIC_DEFAULT_SONNET_MODEL"] = alias
        env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] = alias
        env["CLAUDE_CODE_ATTRIBUTION_HEADER"] = "0"
        env["LOOM_USE_LLAMA"] = "0"
        env["LOOM_USE_DREAM"] = "1"
    # OpenRouter as CC backend: Claude Code speaks Anthropic Messages to
    # https://openrouter.ai/api/v1/messages when ANTHROPIC_BASE_URL is
    # https://openrouter.ai/api.
    elif use_openrouter:
        _or_key = openrouter_client.api_key()
        if _or_key:
            alias = openrouter_client.model_slug(model)
            base = openrouter_client.base_url()
            if base.endswith("/v1"):
                base = base[:-3]
            env["OPENROUTER_API_KEY"] = _or_key
            env["ANTHROPIC_BASE_URL"] = base.rstrip("/")
            env["ANTHROPIC_API_KEY"] = _or_key
            env["ANTHROPIC_AUTH_TOKEN"] = _or_key
            env["ANTHROPIC_DEFAULT_OPUS_MODEL"] = alias
            env["ANTHROPIC_DEFAULT_SONNET_MODEL"] = alias
            env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] = alias
            env["CLAUDE_CODE_SUBAGENT_MODEL"] = alias
            env["LOOM_USE_LLAMA"] = "0"
            env["LOOM_USE_OPENROUTER"] = "1"
        else:
            print("[CC] WARNING: OPENROUTER_API_KEY not set - OpenRouter routing will fail")
    # Umans AI as CC backend: point the Anthropic SDK at Umans' Anthropic-compatible
    # /v1/messages endpoint. Session resumption works across providers because the
    # conversation history lives in Loom's DB, not the provider.
    elif use_umans:
        # Read API key from environment or .env file
        _umans_key = os.environ.get("UMANS_API_KEY", "").strip()
        if not _umans_key:
            _env_path = ROOT / ".env"
            if _env_path.exists():
                try:
                    _text = _env_path.read_text(encoding="utf-8")
                    for _line in _text.splitlines():
                        _line = _line.strip()
                        if _line.startswith("#") or "=" not in _line:
                            continue
                        _k, _, _v = _line.partition("=")
                        if _k.strip() == "UMANS_API_KEY":
                            _umans_key = _v.strip()
                            break
                except Exception:
                    pass
        if _umans_key:
            env["ANTHROPIC_BASE_URL"] = "https://api.code.umans.ai"
            env["ANTHROPIC_API_KEY"] = _umans_key
            env["ANTHROPIC_AUTH_TOKEN"] = _umans_key
            # Model alias for umans (e.g. "umans-coder", "umans-flash")
            env["ANTHROPIC_DEFAULT_OPUS_MODEL"] = model
            env["ANTHROPIC_DEFAULT_SONNET_MODEL"] = model
            env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] = model
            env["LOOM_USE_LLAMA"] = "0"
            env["LOOM_USE_UMANS"] = "1"
        else:
            print("[CC] WARNING: UMANS_API_KEY not set — umans routing will fail")

    # Windows CreateProcess caps the whole command line near 32K characters.
    # Long appended system prompts (the Loom contract alone is ~21K) go to
    # files, and the prompt moves to stdin whenever the full line is still
    # large; checking the prompt alone let child launches fail with WinError 206.
    if _spill_long_system_prompts(cc_args):
        cmd = ["claude"] + cc_args
    # Native images must travel through stream-json stdin; a long text
    # prompt already does the same thing. Either way the positional prompt
    # is removed so the entire input comes from the pipe.
    use_stdin = native_images or len(prompt) > 20000 or _command_line_length(cmd) > _CMDLINE_BUDGET
    spawn_input = _stream_json_user_message(prompt, image_paths) if native_images else prompt
    if use_stdin:
        # '-' is a literal positional prompt, not a stdin sentinel in Claude
        # Code. Leave -p in place and remove only the prompt argument so the
        # entire canonical handoff/current input comes from the pipe.
        del cc_args[cc_args.index("-p") + 1]
        # Rebuild cmd with updated cc_args
        cmd = ["claude"] + cc_args

    async def _spawn_cc(spawn_cmd: list, spawn_input: str | None, spawn_use_stdin: bool):
        """Launch a CC subprocess and start its stderr drainer. Returns the
        asyncio.subprocess.Process. Used for the initial run and each
        auto-continue relaunch on max_tokens stop."""
        kwargs = {}
        if sys.platform == "win32":
            import subprocess
            # Use CREATE_NO_WINDOW (0x08000000) and CREATE_NEW_PROCESS_GROUP (0x00000200)
            kwargs["creationflags"] = 0x08000000 | 0x00000200
        p = await asyncio.create_subprocess_exec(
            *spawn_cmd,
            cwd=cwd,
            env=env,
            stdin=asyncio.subprocess.PIPE if spawn_use_stdin else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=16 * 1024 * 1024,
            **kwargs
        )
        if spawn_use_stdin and p.stdin and spawn_input is not None:
            async def _feed_stdin():
                try:
                    p.stdin.write(spawn_input.encode("utf-8"))
                    await p.stdin.drain()
                    p.stdin.close()
                except Exception as e:
                    print(f"[CC] Error feeding stdin: {e}")
            asyncio.create_task(_feed_stdin())

        async def _read_stderr():
            async for line in p.stderr:
                text = line.decode("utf-8", errors="replace").strip()
                if text:
                    print(f"[CC-stderr] {text}")
        asyncio.create_task(_read_stderr())
        return p

    print(f"[CC] Starting subprocess in {cwd}")
    # Inline -p arguments contain user data and retrieval capabilities. Never
    # print argv: short recovery prompts used to leak their full scope token.
    print(f"[CC] Launch: stdin={use_stdin} resume={bool(resume_session_id)}")
    print(f"[CC] use_llama={use_llama} use_openrouter={use_openrouter} model={model} effort={effort}")
    print(f"[CC] Prompt length: {len(prompt)} chars (stdin={use_stdin})")
    print(f"[CC] Hook env: LOOM_CONV_ID={conv_id} LOOM_PORT={server_port}")

    context_guard = None
    if use_llama:
        from exo.context.local_context_guard import LocalContextGuard
        context_guard = LocalContextGuard(env["ANTHROPIC_BASE_URL"], replay_history=context_replay_history)
        context_guard.response_model_observer = lambda effective: {
            "type": "model_attestation",
            "model_attestation": _claude_model_attestation(
                requested_model or model, model, effective,
                source="llama_server_response", model_provider="llama-server",
                verification_level="provider_response",
            ),
        }
        try:
            env["ANTHROPIC_BASE_URL"] = await context_guard.start()
            env["ANTHROPIC_API_KEY"] = context_guard.secret
            env["ANTHROPIC_AUTH_TOKEN"] = context_guard.secret
        except BaseException:
            await context_guard.close()
            raise
    try:
        proc = await _spawn_cc(cmd, spawn_input, use_stdin)
    except BaseException:
        if context_guard:
            await context_guard.close()
        raise
    print(f"[CC] Process started, pid={proc.pid}")
    handle = _CCHandle(proc)
    handle._loom_context_guard = context_guard

    async def _event_stream():
        # Per-stream state carried across _process_event calls — content_block
        # index map, captured session_id, captured stop_reason. Survives across
        # auto-continue relaunches so the second run knows which session_id
        # to --resume against and so accumulated tool_use blocks don't reset.
        stream_state: dict = {
            "conv_id": conv_id,
            "cwd": cwd,
            "requested_model": requested_model or model,
            "launch_model": model,
            "model_provider": (
                "llama-server" if use_llama else
                "umans" if use_umans else
                "dream" if use_dream else
                "openrouter" if use_openrouter else
                "anthropic"
            ),
        }
        relaunches = 0
        # Buffer the `result` event across relaunches: the caller treats it
        # as "stream done", so we only emit it after we've decided not to
        # relaunch. Cost / duration / num_turns get summed across rounds.
        pending_result: dict | None = None
        cum_cost_usd = 0.0
        cum_duration_ms = 0
        cum_turns = 0

        while True:
            active = handle._proc
            saw_result = False
            async for line in active.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    raw = json.loads(line.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    print(f"[CC] Non-JSON line: {line[:200]}")
                    continue

                rtype = raw.get("type", "?")
                if rtype == "stream_event":
                    # Stdout is Main's persistent log: record block structure
                    # only. Per-delta lines scaled with output and copied it.
                    _evt_type = (raw.get("event") or {}).get("type", "?")
                    if _evt_type != "content_block_delta":
                        print(f"[CC-TRACE] stream_event {_evt_type}")
                else:
                    print(f"[CC] event: {rtype}")

                for evt in _process_event(raw, stream_state):
                    et = evt.get("type")
                    if et == "result":
                        saw_result = True
                        # Aggregate across relaunches; emit once at the end.
                        cum_cost_usd += float(evt.get("cost_usd") or 0)
                        cum_duration_ms += int(evt.get("duration_ms") or 0)
                        cum_turns += int(evt.get("num_turns") or 0)
                        merged = dict(evt)
                        merged["terminal_confirmed"] = True
                        merged["cost_usd"] = cum_cost_usd
                        merged["duration_ms"] = cum_duration_ms
                        merged["num_turns"] = cum_turns
                        pending_result = merged
                    elif et == "session_info" and relaunches > 0:
                        # Suppress the relaunch's session_info — the UI already
                        # has the session_id from the first invocation, and a
                        # second one mid-stream confuses the message-finalize path.
                        continue
                    else:
                        yield evt

                if saw_result:
                    print("[CC] Got result event, stopping stream reader")
                    break

            # Reap the just-finished proc before deciding whether to relaunch.
            try:
                rc = await asyncio.wait_for(active.wait(), timeout=10)
                print(f"[CC] Process exited with code {rc}")
            except asyncio.TimeoutError:
                print("[CC] Process didn't exit within 10s (likely spawned background server), terminating")
                active.terminate()
                try:
                    await asyncio.wait_for(active.wait(), timeout=5)
                except asyncio.TimeoutError:
                    active.kill()

            sr = stream_state.get("stop_reason")
            sid = stream_state.get("session_id")
            should_continue = (
                saw_result
                and sr == "max_tokens"
                and bool(sid)
                and relaunches < _AUTO_CONTINUE_MAX
            )
            if not should_continue:
                if sr == "max_tokens" and relaunches >= _AUTO_CONTINUE_MAX:
                    print(f"[CC] Auto-continue cap ({_AUTO_CONTINUE_MAX}) reached; stopping")
                break

            relaunches += 1
            print(f"[CC] Auto-continue #{relaunches}: stop=max_tokens, sid={sid[:8]}...")
            # Surface a status banner immediately — without this the user sees
            # a 1–2s silent gap while CC respawns before the next text_delta.
            yield {"type": "auto_continue", "round": relaunches}
            # Reset per-round state so the next round can capture its own
            # stop_reason without inheriting "max_tokens" from this one.
            stream_state["stop_reason"] = None
            # Tool-use block index map is per-message; clear it so the
            # continuation's content_block indexes don't collide with the
            # truncated message's indexes.
            stream_state["blocks"] = {}

            cont_cmd = _build_continue_cmd(cmd, sid, _AUTO_CONTINUE_PROMPT)
            if handle.cancelled:
                # User cancelled while we were reaping the previous proc.
                print("[CC] Auto-continue aborted: cancel before relaunch")
                break
            try:
                new_proc = await _spawn_cc(cont_cmd, _AUTO_CONTINUE_PROMPT, False)
            except Exception as e:
                print(f"[CC] Auto-continue spawn failed: {e}")
                break
            print(f"[CC] Auto-continue subprocess started, pid={new_proc.pid}")
            if not handle._swap(new_proc):
                # Cancel landed during the spawn await; _swap killed new_proc.
                print("[CC] Auto-continue aborted: cancel during spawn")
                break
            # Loop back to drain the new proc's stdout.

        if pending_result is not None:
            yield pending_result

    stream = _event_stream()
    return handle, context_guard.wrap_stream(stream) if context_guard else stream


async def cancel_claude(proc):
    """Kill a running Claude Code subprocess and its process tree."""
    guard = getattr(proc, "_loom_context_guard", None)
    if guard:
        await guard.close()
    if proc.returncode is None:
        import sys
        if sys.platform == 'win32':
            # On Windows, terminate() only kills the top process.
            # Use taskkill /T to kill the entire process tree.
            import subprocess
            try:
                subprocess.run(['taskkill', '/F', '/T', '/PID', str(proc.pid)],
                               capture_output=True, timeout=5, creationflags=0x08000000)
            except Exception:
                proc.kill()
        else:
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except asyncio.TimeoutError:
            proc.kill()
