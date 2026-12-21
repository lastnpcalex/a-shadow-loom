#!/usr/bin/env python3
"""PreToolUse / BeforeTool hook -> Loom HTTP bridge.

Works with both Claude Code (PreToolUse) and Antigravity/agy (PreToolUse).
Routes tool permission decisions through Loom's HTTP API so the user
can approve/deny in the browser UI.

Claude Code output format:
  {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow/deny", ...}}

Antigravity (agy) output format:
  {"decision": "allow/deny", "reason": "..."}

Codex PermissionRequest output format:
  {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow/deny", ...}}}

Environment variables (set by Loom when launching CC/agy):
  LOOM_PORT: Port of the Loom server (default: 3000)
  LOOM_CONV_ID: Conversation ID in Loom
  LOOM_PERMISSION_SCOPE: Exact generation/child-run scope (gen:<n> or agent:<uuid>)
  LOOM_AGENT_RUN_ID: Supervisor child-run UUID, when this is a child
  LOOM_CLIENT_INSTANCE_ID: Browser window identity, when known
"""
import sys
import json
import os
import ssl
import urllib.request
import urllib.error


def normalize_tool_name(name: str) -> str:
    mapping = {
        "view_file": "Read",
        "read_file": "Read",
        "read_many_files": "Read",
        "write_to_file": "Write",
        "write_file": "Write",
        "replace_file_content": "Edit",
        "multi_replace_file_content": "Edit",
        "edit_file": "Edit",
        "run_command": "Bash",
        "execute_command": "Bash",
        "run_shell_command": "Bash",
        "grep_search": "Grep",
        "list_dir": "Glob",
        "list_directory": "Glob",
        "glob": "Glob",
        "search_web": "WebSearch",
        "google_web_search": "WebSearch",
        "read_url_content": "WebFetch",
        "web_fetch": "WebFetch",
        "find_by_name": "Glob",
        "manage_task": "Task",
        "apply_patch": "apply_patch",
    }
    return mapping.get(name, name)


def clean_arg_val(val):
    if isinstance(val, str):
        if val.startswith('"') and val.endswith('"') and len(val) >= 2:
            return val[1:-1]
    return val


def unwrap_call_mcp_tool(name: str, args) -> tuple[str, dict]:
    """Unwrap agy's lazy call_mcp_tool wrapper into mcp__<server>__<tool>."""
    if name != "call_mcp_tool" or not isinstance(args, dict):
        return name, args if isinstance(args, dict) else {}
    server = args.get("ServerName") or args.get("server_name") or args.get("serverName") or ""
    inner = args.get("ToolName") or args.get("tool_name") or args.get("toolName") or ""
    if not (isinstance(server, str) and server.strip() and isinstance(inner, str) and inner.strip()):
        return name, args
    raw_inner_args = args.get("Arguments")
    if raw_inner_args is None:
        raw_inner_args = args.get("arguments")
    if isinstance(raw_inner_args, str):
        try:
            raw_inner_args = json.loads(raw_inner_args)
        except json.JSONDecodeError:
            raw_inner_args = {"input": raw_inner_args}
    inner_args = dict(raw_inner_args) if isinstance(raw_inner_args, dict) else {}
    return f"mcp__{server.strip()}__{inner.strip()}", inner_args


def normalize_tool_args(name: str, args: dict) -> dict:
    # Path wrappers from legacy hooks are not content quoting. In particular,
    # stripping a JSON string's first/last quote corrupts the requested write.
    path_keys = {"AbsolutePath", "TargetFile", "Path", "FilePath",
                 "file_path", "filePath", "Cwd", "DirectoryPath",
                 "SearchDirectory", "SearchPath"}
    cleaned = {k: clean_arg_val(v) if k in path_keys else v for k, v in args.items()}
    # Preserve all supplied destinations while adding canonical aliases.
    mapped = dict(cleaned)
    if name in ("view_file", "read_file", "read_many_files"):
        mapped["file_path"] = cleaned.get(
            "Path",
            cleaned.get("AbsolutePath", cleaned.get("TargetFile", cleaned.get("file_path", cleaned.get("filePath", "")))),
        )
    elif name in ("write_to_file", "write_file"):
        mapped["file_path"] = cleaned.get(
            "TargetFile",
            cleaned.get("Path", cleaned.get("file_path", cleaned.get("filePath", ""))),
        )
        mapped["content"] = cleaned.get("CodeContent", cleaned.get("Content", cleaned.get("content", "")))
    elif name in ("replace_file_content", "multi_replace_file_content", "edit_file", "edit"):
        mapped["file_path"] = cleaned.get(
            "TargetFile",
            cleaned.get("Path", cleaned.get("file_path", cleaned.get("filePath", ""))),
        )
        mapped["old_string"] = cleaned.get("TargetContent", cleaned.get("Target", cleaned.get("old_string", "")))
        mapped["new_string"] = cleaned.get("ReplacementContent", cleaned.get("Replacement", cleaned.get("new_string", "")))
    elif name in ("run_command", "execute_command", "run_shell_command"):
        mapped["command"] = cleaned.get("CommandLine", cleaned.get("command", ""))
    elif name == "apply_patch":
        mapped["command"] = cleaned.get("command", cleaned.get("patch", ""))
    elif name in ("grep_search", "grep"):
        mapped["query"] = cleaned.get("Query", cleaned.get("query", ""))
        mapped["dir"] = cleaned.get(
            "SearchPath",
            cleaned.get("SearchDirectory", cleaned.get("Path", cleaned.get("dir", ""))),
        )
    else:
        mapped = cleaned
    for source, target in (("Cwd", "cwd"), ("DirectoryPath", "path"),
                           ("SearchDirectory", "path"), ("SearchPath", "path"),
                           ("Path", "path")):
        if source in cleaned:
            mapped.setdefault(target, cleaned[source])
    return mapped


# Tools that don't need user permission (read-only or low-risk)
READ_ONLY = {
    # Claude Code tools (CamelCase)
    "Read", "Glob", "Grep", "WebSearch", "WebFetch", "Task",
    "TaskGet", "TaskList", "TaskUpdate", "TaskCreate", "TaskStop",
    "TaskOutput", "TodoWrite", "Skill",
    "EnterPlanMode", "EnterWorktree", "ExitWorktree",
    "Explore", "CronList", "ToolSearch", "Agent",
    # Antigravity (agy) tools (snake_case)
    "read_file", "read_many_files", "glob", "grep_search",
    "list_dir", "list_directory", "find_by_name", "google_web_search", "web_fetch",
    "write_todos", "enter_plan_mode",
    "cli_help", "codebase_investigator", "get_internal_docs",
    # MCP web-tools (keyless DuckDuckGo search for local models)
    "web_search",
}

AGY_TOOLS = {
    "view_file", "read_file", "read_many_files",
    "write_to_file", "write_file",
    "replace_file_content", "multi_replace_file_content", "edit_file",
    "run_command", "execute_command", "run_shell_command",
    "grep_search", "list_dir", "list_directory", "glob", "find_by_name", "manage_task",
    "enter_plan_mode", "exit_plan_mode",
    "search_web", "google_web_search",
    "read_url_content", "web_fetch",
    "call_mcp_tool",
    "generate_image",
    "invoke_subagent", "define_subagent", "manage_subagents",
    "run_workflow", "swarm", "schedule",
}


_LOCKDOWN_DENY_TOOLS = frozenset({
    "Write", "Edit", "MultiEdit", "NotebookEdit", "Bash", "PowerShell", "Replace",
    "apply_patch", "Agent", "Task", "KillShell", "SlashCommand", "send_message",
    "generate_image",
    "invoke_subagent", "define_subagent", "manage_subagents",
    "run_workflow", "swarm", "schedule",
})

_AGY_NATIVE_SUBAGENT_TOOLS = frozenset({
    "invoke_subagent",
    "define_subagent",
    "manage_subagents",
    "send_message",
})

# Built-in non-delegation specialist subagents that AGY ACP completes in-turn.
_AGY_ALLOWED_NATIVE_SUBAGENT_TYPES = frozenset({
    "image-generator",
})

_AGY_NATIVE_ASYNC_TOOLS = frozenset({
    "schedule",
    "run_workflow",
})


def agy_subagent_type(tool_input: dict | None) -> str:
    """Return normalized TypeName for an AGY invoke_subagent call, or ''."""
    if not isinstance(tool_input, dict):
        return ""
    for key in ("TypeName", "type_name", "typeName"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip().lower()
    return ""


def is_agy_allowed_specialist_subagent(tool_input: dict | None) -> bool:
    """Return True only for built-in AGY specialist subagents with no Loom MCP replacement."""
    return agy_subagent_type(tool_input) in _AGY_ALLOWED_NATIVE_SUBAGENT_TYPES


def is_agy_subagent_reply(request: dict | None, tool_input: dict | None) -> bool:
    """Return True only when an allowed AGY child subagent replies to its own root session."""
    if not isinstance(request, dict) or not isinstance(tool_input, dict):
        return False
    conv_id = str(request.get("conversationId") or request.get("conversation_id") or "").strip()
    root_id = str(request.get("rootConversationId") or request.get("root_conversation_id") or "").strip()
    recipient = str(tool_input.get("Recipient") or tool_input.get("recipient") or "").strip()
    return bool(conv_id and root_id and conv_id != root_id and recipient == root_id)


def _is_truthy_flag(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == 1
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes"}
    return False


def agy_async_tool_reason(
    mapped_name: str,
    tool_input: dict | None = None,
    *,
    agy_acp: bool = False,
    request: dict | None = None,
) -> str | None:
    """Block AGY-native async/daemon tools that die on Loom turn teardown."""
    if not agy_acp:
        return None
    args = tool_input if isinstance(tool_input, dict) else {}
    if mapped_name == "Bash" and (
        _is_truthy_flag(args.get("IsDaemon"))
        or _is_truthy_flag(args.get("is_daemon"))
        or _is_truthy_flag(args.get("isDaemon"))
    ):
        return (
            "[Loom policy] run_command with IsDaemon=true is disabled in Antigravity under Loom: "
            "Loom terminates the agy process tree and Win32 Job Object when your turn ends, "
            "killing background daemons. Run a bounded foreground command (WaitMsBeforeAsync=10000), "
            "use mcp__loom-agent-control__spawn_agent for durable agent work, or declare a service "
            "in exo-extension.json."
        )
    if mapped_name == "invoke_subagent" and is_agy_allowed_specialist_subagent(args):
        return None
    if mapped_name == "send_message" and is_agy_subagent_reply(request, args):
        return None
    if mapped_name in _AGY_NATIVE_SUBAGENT_TOOLS:
        return (
            f"[Loom policy] Native {mapped_name} is disabled in Antigravity under Loom because "
            "provider-native subagents bypass Loom supervision and are killed at turn end. "
            "Use mcp__loom-agent-control__spawn_agent (plus wait_agent/get_agent/send_message) instead."
        )
    if mapped_name == "swarm":
        return (
            "[Loom policy] Antigravity's built-in swarm tool is disabled under Loom because it "
            "bypasses Loom Mycelium and dies at turn end. Use mcp__loom-agent-control__swarm "
            "(or mycelium) instead."
        )
    if mapped_name in _AGY_NATIVE_ASYNC_TOOLS:
        return (
            f"[Loom policy] Native {mapped_name} is disabled in Antigravity under Loom because "
            "Loom kills the agy process tree at turn end and cannot deliver reactive wakeups. "
            "Wait inline for bounded tasks or use Loom's managed tools/extensions."
        )
    return None


def role_lockdown_reason(
    mapped_name: str,
    *,
    preparation: bool = False,
    backstage_parent: bool = False,
    operator_mode: bool = False,
) -> str | None:
    """Return a denial reason when a Loom lockdown forbids ``mapped_name``."""
    if backstage_parent and mapped_name in _LOCKDOWN_DENY_TOOLS:
        return (
            f"Tool {mapped_name} is disabled in Backstage mode. "
            "Use the 'loom-state-cards' MCP tools to manage character and scene data."
        )
    if preparation:
        return (
            f"Tool {mapped_name} is disabled in preparation mode. "
            "Preparation produces text-only continuity state and cannot execute tools."
        )
    if operator_mode and mapped_name in _LOCKDOWN_DENY_TOOLS:
        return (
            f"Tool {mapped_name} is disabled in operator mode. "
            "Use the operator extension's MCP tools instead."
        )
    return None


def _extract_tool_id(request: dict) -> str:
    """Extract a stable tool call identifier across Claude Code, Codex, and agy."""
    for key in ("tool_use_id", "tool_id"):
        val = request.get(key)
        if val not in (None, ""):
            return str(val)
    for container_key in ("tool_call", "toolCall", "tool"):
        container = request.get(container_key)
        if isinstance(container, dict):
            for key in ("tool_use_id", "tool_id", "id"):
                val = container.get(key)
                if val not in (None, ""):
                    return str(val)
    for key in ("stepIdx", "stepIndex"):
        val = request.get(key)
        if val is not None:
            return str(val)
    return "0"


def allow(reason="Auto-approved", event_name="PreToolUse"):
    """Output allow JSON and exit 0."""
    sys.stderr.write(f"[Hook] Allowing: {reason}\n")
    if event_name == "BeforeTool":
        output = {
            "decision": "allow",
            "reason": reason
        }
    elif event_name == "PermissionRequest":
        output = {
            "hookSpecificOutput": {
                "hookEventName": "PermissionRequest",
                "decision": {
                    "behavior": "allow"
                },
            }
        }
    else:
        output = {
            "hookSpecificOutput": {
                "hookEventName": event_name,
                "permissionDecision": "allow",
                "permissionDecisionReason": reason,
            }
        }
    sys.stdout.write(json.dumps(output))
    sys.stdout.flush()
    sys.exit(0)


def deny(reason="Blocked", event_name="PreToolUse"):
    """Output deny JSON and exit."""
    sys.stderr.write(f"[Hook] Denying: {reason}\n")
    if event_name == "BeforeTool":
        output = {
            "decision": "deny",
            "reason": reason
        }
    elif event_name == "PermissionRequest":
        output = {
            "hookSpecificOutput": {
                "hookEventName": "PermissionRequest",
                "decision": {
                    "behavior": "deny",
                    "message": reason,
                },
            }
        }
    else:
        output = {
            "hookSpecificOutput": {
                "hookEventName": event_name,
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }
    sys.stdout.write(json.dumps(output))
    sys.stdout.flush()
    sys.exit(0)


def main():
    if sys.platform == "win32":
        if callable(getattr(sys.stdout, "reconfigure", None)):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if callable(getattr(sys.stderr, "reconfigure", None)):
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    event_name = "PreToolUse"
    explicit_event = False
    if "--event" in sys.argv:
        try:
            idx = sys.argv.index("--event")
            if idx + 1 < len(sys.argv):
                event_name = sys.argv[idx + 1]
                explicit_event = True
        except ValueError:
            pass
    elif len(sys.argv) > 1 and sys.argv[1] in ("PreToolUse", "PermissionRequest", "PostToolUse", "BeforeTool"):
        event_name = sys.argv[1]
        explicit_event = True

    sys.stderr.write(f"[PERM-HOOK] Hook started for event {event_name}\n")
    port = os.environ.get("LOOM_PORT", "3000")
    conv_id = os.environ.get("LOOM_CONV_ID", "")
    permission_scope = os.environ.get("LOOM_PERMISSION_SCOPE", "")
    agent_run_id = os.environ.get("LOOM_AGENT_RUN_ID", "")
    client_instance_id = os.environ.get("LOOM_CLIENT_INSTANCE_ID", "")
    backstage_parent = os.environ.get("LOOM_BACKSTAGE_PARENT_ID", "")
    # Accept the legacy spelling from sessions launched before this refactor.
    operator_mode = os.environ.get("LOOM_OPERATOR_MODE", "") or os.environ.get("LOOM_NROL_OPERATOR", "")
    sys.stderr.write(f"[PERM-HOOK] port={port} conv={conv_id} backstage={backstage_parent} operator={operator_mode}\n")

    if not conv_id:
        # Not running under Loom — pass through
        sys.exit(0)

    # A tool decision requires a readable JSON object, including during lockdown.
    try:
        request = json.loads(sys.stdin.read()) if sys.stdin is not None else None
    except (OSError, ValueError, RecursionError):
        request = None

    if not isinstance(request, dict):
        if event_name == "PostToolUse":
            sys.exit(0)
        # AGY launches PreToolUse hooks with this marker. An invalid payload
        # cannot supply the usual toolCall field to identify its output format.
        if event_name == "PreToolUse" and os.environ.get("LOOM_AGY_ACP") == "1":
            event_name = "BeforeTool"
        deny("Invalid tool hook input. Expected a readable JSON object on stdin.", event_name=event_name)

    # Explicit --event / positional hook invocations enforce the lifecycle phase
    # (e.g. a stdin payload cannot downgrade PreToolUse into PostToolUse).
    if explicit_event:
        if "hook_event_name" in request:
            payload_event = request.get("hook_event_name")
            if payload_event == event_name:
                pass
            elif event_name in ("PreToolUse", "BeforeTool") and payload_event in ("PreToolUse", "BeforeTool"):
                if event_name == "PreToolUse" and payload_event == "BeforeTool":
                    event_name = "BeforeTool"
            else:
                deny_event = (
                    "BeforeTool"
                    if event_name == "PreToolUse"
                    and (isinstance(request.get("toolCall"), dict) or os.environ.get("LOOM_AGY_ACP") == "1")
                    else event_name
                )
                deny(
                    f"Conflicting hook_event_name {payload_event!r} for explicit hook event {event_name!r}.",
                    event_name=deny_event,
                )
    elif isinstance(request.get("hook_event_name"), str) and request["hook_event_name"]:
        event_name = request["hook_event_name"]

    # Current agy uses camelCase envelopes and a top-level decision/reason,
    # unlike Claude's hookSpecificOutput. Keep legacy hooks compatible.
    modern_agy = isinstance(request.get("toolCall"), dict)
    if modern_agy:
        request["tool_call"] = request["toolCall"]
        if event_name == "PreToolUse":
            event_name = "BeforeTool"

    raw_tool = request.get("tool")
    tool_name = (
        request.get("tool_name")
        or request.get("name")
        or (raw_tool if isinstance(raw_tool, str) else "")
        or request.get("command_name")
        or request.get("action")
        or ""
    )
    if not tool_name and isinstance(raw_tool, dict):
        tool_name = raw_tool.get("tool_name") or raw_tool.get("name") or raw_tool.get("type") or ""
    if not tool_name and isinstance(request.get("tool_call"), dict):
        tool_call = request["tool_call"]
        tool_name = tool_call.get("tool_name") or tool_call.get("name") or tool_call.get("type") or ""
    is_agy = modern_agy or tool_name in AGY_TOOLS or os.environ.get("LOOM_AGY_ACP", "") == "1"
    is_codex = event_name == "PermissionRequest" or tool_name == "apply_patch"
    tool_id = _extract_tool_id(request)
    tool_input = (
        request.get("tool_input")
        or request.get("input")
        or request.get("arguments")
        or request.get("args")
        or request.get("params")
        or {}
    )
    if not tool_input and isinstance(request.get("tool_call"), dict):
        tool_call = request["tool_call"]
        tool_input = (
            tool_call.get("tool_input")
            or tool_call.get("input")
            or tool_call.get("arguments")
            or tool_call.get("args")
            or {}
        )
    if not tool_input and isinstance(raw_tool, dict):
        tool_input = (
            raw_tool.get("tool_input")
            or raw_tool.get("input")
            or raw_tool.get("arguments")
            or raw_tool.get("args")
            or {}
        )
    if isinstance(tool_input, str):
        try:
            tool_input = json.loads(tool_input)
        except json.JSONDecodeError:
            tool_input = {"input": tool_input}
    if not isinstance(tool_input, dict):
        tool_input = {}
    if not tool_input and request.get("command"):
        tool_input = {"command": request.get("command")}

    if tool_name == "call_mcp_tool":
        unwrapped_name, unwrapped_input = unwrap_call_mcp_tool(tool_name, tool_input)
        if unwrapped_name != tool_name:
            tool_name = unwrapped_name
            tool_input = unwrapped_input

    # PostToolUse Hook Flow
    if event_name == "PostToolUse":
        # Extract content
        output_content = ""
        for k in ["tool_response", "output", "result", "response", "content"]:
            if k in request:
                output_content = str(request[k])
                break
        
        is_error = False
        if "error" in request and request["error"]:
            output_content = str(request["error"])
            is_error = True
        
        # POST to /api/cc-tool-result
        protocols = ["http", "https"]
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # pqc-allow: loopback self-signed local relay
        
        payload = {
            "loom_conv_id": conv_id,
            "tool_name": normalize_tool_name(tool_name) if is_agy else tool_name,
            "tool_id": tool_id,
            "content": output_content,
            "is_error": is_error
        }
        if permission_scope:
            payload["permission_scope"] = permission_scope
        if agent_run_id:
            payload["agent_run_id"] = agent_run_id
        if client_instance_id:
            payload["client_instance_id"] = client_instance_id
        
        for proto in protocols:
            url = f"{proto}://127.0.0.1:{port}/api/cc-tool-result"
            data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                url, data=data,
                headers={"Content-Type": "application/json"}
            )
            try:
                with urllib.request.urlopen(req, timeout=5, context=ctx) as resp:
                    pass
                break
            except Exception as e:
                sys.stderr.write(f"[Hook] PostToolUse result send failed via {proto}: {e}\n")
        if modern_agy or is_agy:
            sys.stdout.write("{}")
            sys.stdout.flush()
        sys.exit(0)

    # PreToolUse Hook Flow
    # Notify Loom that tool execution has started (useful for read-only tools or tracking)
    mapped_name = normalize_tool_name(tool_name) if (is_agy or is_codex) else tool_name
    mapped_input = normalize_tool_args(tool_name, tool_input) if (is_agy or is_codex) else tool_input
    
    protocols = ["http", "https"]
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # pqc-allow: loopback self-signed local relay

    # When agy runs over ACP (LOOM_AGY_ACP=1), ACP's session/update tool_call
    # already streams tool_start + tool_input_delta directly. Skipping the
    # redundant /api/cc-tool-start POST prevents duplicate start blocks while
    # still enforcing lockdowns and /api/cc-permission below.
    if os.environ.get("LOOM_AGY_ACP") != "1":
        start_payload = {
            "loom_conv_id": conv_id,
            "tool_name": mapped_name,
            "tool_id": tool_id,
            "tool_input": mapped_input
        }
        if permission_scope:
            start_payload["permission_scope"] = permission_scope
        if agent_run_id:
            start_payload["agent_run_id"] = agent_run_id
        if client_instance_id:
            start_payload["client_instance_id"] = client_instance_id

        for proto in protocols:
            url = f"{proto}://127.0.0.1:{port}/api/cc-tool-start"
            data = json.dumps(start_payload).encode("utf-8")
            req = urllib.request.Request(
                url, data=data,
                headers={"Content-Type": "application/json"}
            )
            try:
                with urllib.request.urlopen(req, timeout=3, context=ctx) as resp:
                    pass
                break
            except Exception as e:
                sys.stderr.write(f"[Hook] PreToolUse start send failed via {proto}: {e}\n")

    lockdown = role_lockdown_reason(
        mapped_name,
        preparation=bool(os.environ.get("LOOM_PREPARATION", "")),
        backstage_parent=bool(backstage_parent),
        operator_mode=bool(operator_mode),
    )
    if lockdown:
        deny(lockdown, event_name=event_name)

    agy_async_deny = agy_async_tool_reason(
        mapped_name,
        mapped_input,
        agy_acp=(os.environ.get("LOOM_AGY_ACP") == "1"),
        request=request,
    )
    if agy_async_deny:
        deny(agy_async_deny, event_name=event_name)
    if (
        is_agy
        and mapped_name == "send_message"
        and is_agy_subagent_reply(request, mapped_input)
    ):
        mapped_name = "AgySubagentReply"

    # DENY IMAGE READS:
    # If the tool is reading a file, and the path ends with an image extension, we block it for Llama sessions.
    if os.environ.get("LOOM_USE_LLAMA") == "1" and mapped_name in ("Read", "read_file", "view_file", "read_text_file", "read_many_files"):
        fp = (
            mapped_input.get("file_path")
            or mapped_input.get("filePath")
            or tool_input.get("file_path")
            or tool_input.get("filePath")
            or tool_input.get("AbsolutePath")
            or tool_input.get("TargetFile")
        )
        paths_to_check = []
        if isinstance(fp, str):
            paths_to_check.append(fp)
        elif isinstance(fp, list):
            for item in fp:
                if isinstance(item, str):
                    paths_to_check.append(item)
        elif isinstance(fp, dict):
            for v in fp.values():
                if isinstance(v, str):
                    paths_to_check.append(v)

        for p in paths_to_check:
            p_lower = p.lower()
            if any(p_lower.endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".tiff")):
                deny(
                    f"Reading binary image file '{p}' directly is not allowed. "
                    "Use Loom's system-provided image descriptions (which are automatically generated "
                    "when images are attached or processed) or ask the user for details about the image content.",
                    event_name=event_name,
                )

    # Ordinary tools use Loom's shared live policy, including reads: an
    # outside-workspace Read must not bypass the same boundary Goose sees.

    # Extension MCP tools get no name-based auto-approval here: they go
    # through Loom's shared policy like every other tool. Any server-side
    # gate an extension adds (e.g. a commit approval) is additional.

    request["loom_conv_id"] = conv_id
    request["source"] = "antigravity" if is_agy else "claude_code"
    if permission_scope:
        request["permission_scope"] = permission_scope
    request["tool_name"] = mapped_name # Normalize for Loom API
    request["tool_input"] = mapped_input

    # Try HTTP first, then HTTPS as a fallback
    errors = []
    for proto in protocols:
        url = f"{proto}://127.0.0.1:{port}/api/cc-permission"
        data = json.dumps(request).encode("utf-8")
        req = urllib.request.Request(
            url, data=data,
            headers={"Content-Type": "application/json"}
        )

        try:
            with urllib.request.urlopen(req, timeout=None, context=ctx) as resp:
                response = json.loads(resp.read().decode("utf-8"))
                # Headless CC never honors ExitPlanMode approval in-session:
                # even after a PreToolUse allow, CC runs its built-in plan
                # prompt, which -p mode cannot render, so it auto-denies with
                # the bare title "Exit plan mode?" (reproduced 2026-06-11 on
                # CC 2.1.173 with an unconditional auto-allow hook). Loom's
                # frontend flips the conversation to Act mode on approval, so
                # the honest in-session signal is an explicit message — not a
                # cryptic error the model reads as a rejection.
                if mapped_name == "ExitPlanMode" and not is_agy:
                    if response.get("allow"):
                        decision_source = str(response.get("decision_source") or "")
                        status_word = "APPROVED" if decision_source == "user" else "AUTO-APPROVED"
                        approval_origin = (
                            "by the user in Loom"
                            if decision_source == "user"
                            else "by Loom policy (Full Trust *)"
                        )
                        deny(
                            f"Plan {status_word} {approval_origin}. Headless Claude "
                            "Code cannot exit plan mode mid-session; the next "
                            "turn starts in Act mode with the plan in effect. "
                            "End your turn now — do not retry ExitPlanMode.",
                            event_name=event_name,
                        )
                    deny(
                        ("User requested plan revisions in Loom — stay in plan mode and refine the plan."
                         if response.get("decision_source") == "user"
                         else response.get("message") or "Loom plan approval ended without a user decision."),
                        event_name=event_name,
                    )
                if response.get("allow"):
                    allow(
                        response.get("message")
                        or response.get("feedback")
                        or f"Approved by Loom ({response.get('decision_source') or 'unspecified source'})",
                        event_name=event_name,
                    )
                else:
                    reason = response.get("message", "Loom permission request ended without approval")
                    decision_source = str(response.get("decision_source") or "")
                    if decision_source and decision_source != "user":
                        # Name the refuser: a Loom policy or lifecycle refusal is not a user decision.
                        reason = f"[Loom {decision_source.removeprefix('loom_')}] {reason}"
                    deny(reason, event_name=event_name)
                return
        except Exception as e:
            errors.append(f"{proto}: {e}")

    deny(f"Loom server unreachable on {port}. Errors: {', '.join(errors)}", event_name=event_name)


if __name__ == "__main__":
    main()
