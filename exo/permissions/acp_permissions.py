"""Decode ACP approvals using protocol identity, never human-readable titles.

Goose 1.45 emits identity on the initial tool_call, but only an `other` kind
on request_permission. Keep that evidence per native run and join by call ID.
No global cache, filesystem effects, native grants, or title-based inference.
"""
from copy import deepcopy
import json


def _arguments(call):
    for key in ("rawInput", "raw_input", "arguments", "args", "input"):
        value = call.get(key)
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                continue
        if isinstance(value, dict):
            return deepcopy(value)
    return None


_NON_GOOSE_ACP_NAMES = {
    "view_file": "Read",
    "read_file": "Read",
    "read_many_files": "Read",
    "write_to_file": "Write",
    "write_file": "Write",
    "replace_file_content": "Edit",
    "multi_replace_file_content": "Edit",
    "edit_file": "Edit",
    "terminal": "Bash",
    "shell": "Bash",
    "run_command": "Bash",
    "execute_command": "Bash",
    "run_shell_command": "Bash",
    "grep_search": "Grep",
    "list_dir": "Glob",
    "list_directory": "Glob",
    "glob": "Glob",
    "find_by_name": "Glob",
    "web_search": "WebSearch",
    "search_web": "WebSearch",
    "google_web_search": "WebSearch",
    "web_fetch": "WebFetch",
    "read_url_content": "WebFetch",
    "manage_task": "Task",
    "apply_patch": "apply_patch",
    "Bash": "Bash",
    "Write": "Write",
    "Edit": "Edit",
    "MultiEdit": "MultiEdit",
    "NotebookEdit": "NotebookEdit",
    "PowerShell": "PowerShell",
    "Replace": "Replace",
    "Agent": "Agent",
    "Task": "Task",
    "KillShell": "KillShell",
    "SlashCommand": "SlashCommand",
    "AskUserQuestion": "AskUserQuestion",
    "ask_question": "AskUserQuestion",
    "EnterPlanMode": "EnterPlanMode",
    "enter_plan_mode": "EnterPlanMode",
    "ExitPlanMode": "ExitPlanMode",
    "exit_plan_mode": "ExitPlanMode",
    "generate_image": "generate_image",
    "invoke_subagent": "invoke_subagent",
    "define_subagent": "define_subagent",
    "manage_subagents": "manage_subagents",
    "run_workflow": "run_workflow",
    "swarm": "swarm",
    "schedule": "schedule",
    "send_message": "send_message",
}


def _unwrap_call_mcp_tool(native_name: str, args: dict) -> tuple[str, dict]:
    from exo.paths import ROOT
    import sys

    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from cc_permission_hook import unwrap_call_mcp_tool

    return unwrap_call_mcp_tool(native_name, args)


def _normalize_non_goose_args(name: str, args: dict) -> dict:
    """Copy Antigravity PascalCase/ACP keys to canonical policy fields."""
    payload = {**args}
    for key in ("file_path", "Path", "AbsolutePath", "TargetFile", "FilePath", "filePath", "path"):
        val = args.get(key)
        if isinstance(val, str) and val and "file_path" not in payload and name in {"Read", "Write", "Edit", "MultiEdit", "Replace", "NotebookEdit"}:
            payload["file_path"] = val
            break
    if name in {"Glob", "Grep"}:
        for key in ("path", "Path", "DirectoryPath", "SearchDirectory", "SearchPath", "dir"):
            val = args.get(key)
            if isinstance(val, str) and val and "path" not in payload:
                payload["path"] = val
                break
    if name in {"Bash", "PowerShell"}:
        cmd = args.get("command") or args.get("CommandLine")
        if cmd and "command" not in payload:
            payload["command"] = cmd
    if name == "Write" and "content" not in payload:
        for key in ("CodeContent", "Content"):
            if key in args:
                payload["content"] = args[key]
                break
    if name == "Edit":
        if "old_string" not in payload:
            for key in ("TargetContent", "Target"):
                if key in args:
                    payload["old_string"] = args[key]
                    break
        if "new_string" not in payload:
            for key in ("ReplacementContent", "Replacement"):
                if key in args:
                    payload["new_string"] = args[key]
                    break
    if "cwd" not in payload and isinstance(args.get("Cwd"), str) and args["Cwd"]:
        payload["cwd"] = args["Cwd"]
    return payload


def remember_tool_call(state, call):
    call_id = str(call.get("toolCallId") or call.get("tool_call_id") or call.get("id") or "")
    if call_id:
        state.setdefault("permission_tool_calls", {})[call_id] = deepcopy(call)


def update_remembered_tool_call(state, call):
    """Fill missing name or empty placeholder arguments from a streaming update."""
    call_id = str(call.get("toolCallId") or call.get("tool_call_id") or call.get("id") or "")
    if not call_id or not isinstance(call, dict):
        return
    calls = state.get("permission_tool_calls")
    if not isinstance(calls, dict) or call_id not in calls:
        return
    existing = calls[call_id]
    if not isinstance(existing, dict):
        return
    if not (existing.get("name") or existing.get("toolName")):
        new_name = call.get("name") or call.get("toolName")
        if new_name:
            existing["name"] = new_name
    existing_args = _arguments(existing)
    if not existing_args:
        updated_args = _arguments(call)
        if updated_args:
            existing["rawInput"] = updated_args
            existing.pop("args", None)
            existing.pop("arguments", None)


def tool_input_json(call):
    """Arguments are JSON, not content blocks (a `content` argument is data)."""
    arguments = _arguments(call)
    return json.dumps(arguments, ensure_ascii=False) if arguments is not None else ""


def permission_action(params, *, state=None, cwd="", harness="goose"):
    call = params.get("toolCall") or params.get("tool_call") or params.get("tool") or {}
    if not isinstance(call, dict):
        call = {}
    call_id = str(call.get("toolCallId") or call.get("tool_call_id") or call.get("id") or "")
    initial = (state or {}).get("permission_tool_calls", {}).get(call_id, {})
    args = _arguments(call)
    initial_args = _arguments(initial)
    initial_name = initial.get("name") or initial.get("toolName") if isinstance(initial, dict) else None
    call_name = call.get("name") or call.get("toolName")
    # A changed payload must not inherit the authorization identity of a
    # different operation, even if the upstream reused a call ID. Empty initial
    # placeholders (`{}`) on non-Goose ACP streams fill in before permission.
    name_conflict = bool(initial_name and call_name and initial_name != call_name)
    args_conflict = bool(
        initial and args is not None and initial_args is not None and args != initial_args
        and (harness == "goose" or bool(initial_args))
    )
    conflict = name_conflict or args_conflict
    evidence = call if not initial else initial
    if args is None and initial:
        args = initial_args
    args = args if args is not None else {}
    name = "Unknown"
    identity_source = "unrecognized_acp"
    if harness != "goose" and not conflict:
        native_name = call.get("name") or call.get("toolName") or evidence.get("name")
        if native_name == "call_mcp_tool":
            unwrapped_name, unwrapped_args = _unwrap_call_mcp_tool(native_name, args)
            if unwrapped_name != "call_mcp_tool":
                name = unwrapped_name
                args = unwrapped_args
                identity_source = "acp_tool_name"
        elif isinstance(native_name, str) and native_name.startswith("mcp__"):
            name = native_name
            identity_source = "acp_tool_name"
        elif isinstance(native_name, str):
            name = _NON_GOOSE_ACP_NAMES.get(native_name, "Unknown")
            if name != "Unknown":
                identity_source = "acp_tool_name"
                args = _normalize_non_goose_args(name, args)
    if harness == "goose":
        meta = evidence.get("_meta") or {}
        goose = meta.get("goose") if isinstance(meta, dict) else None
        identity = goose.get("toolCall") if isinstance(goose, dict) else None
        if isinstance(identity, dict) and not conflict:
            native_name = identity.get("toolName")
            extension = identity.get("extensionName")
            if isinstance(native_name, str) and native_name.startswith("developer__"):
                if extension in (None, "developer"):
                    extension, native_name = "developer", native_name.removeprefix("developer__")
            if extension == "developer" and isinstance(native_name, str):
                name = {"read": "Read", "write": "Write", "edit": "Edit",
                        "shell": "Bash", "tree": "Glob"}.get(native_name, "Unknown")
                identity_source = "goose_tool_metadata"
            elif extension == "loom-agent-control" and native_name in {
                "retrieve_context", "loom-agent-control__retrieve_context",
                "search_conversations", "loom-agent-control__search_conversations",
                "read_conversation_context", "loom-agent-control__read_conversation_context",
                "get_conversation_details", "loom-agent-control__get_conversation_details",
            }:
                # This exact Loom endpoint is read-only and validates a live,
                # revision-bound capability. Never infer it from a title.
                name = "LoomContextRead"
                identity_source = "goose_tool_metadata"
            elif extension == "loom-agent-control" and isinstance(native_name, str):
                push_tool = native_name.removeprefix("loom-agent-control__")
                if push_tool in {"list_push_destinations", "push_files"}:
                    name = f"mcp__loom-agent-control__{push_tool}"
                    identity_source = "goose_tool_metadata"
    # Typed ACP categories support other harnesses and future Goose versions.
    # `other`, display titles and arbitrary extension names cannot auto-allow.
    if name == "Unknown" and not conflict:
        kind = call.get("kind") or evidence.get("kind")
        name = {"read": "Read", "edit": "Edit", "execute": "Bash",
                "fetch": "WebFetch"}.get(kind, "Unknown") if isinstance(kind, str) else "Unknown"
        # ACP search does not distinguish local file search from network search.
        # Require explicit local-path evidence before treating it as Grep.
        if kind == "search" and any(isinstance(args.get(k), str) and args[k] for k in ("path", "file_path")):
            name = "Grep"
        if name != "Unknown":
            identity_source = "acp_kind"
    if name in {"Read", "Write", "Edit"} and not any(
        isinstance(args.get(k), str) and args[k]
        for k in ("path", "file_path", "filePath", "Path", "AbsolutePath", "TargetFile", "FilePath")
    ):
        name = "Unknown"
    if name == "Bash":
        command = args.get("command") or args.get("CommandLine")
        if not ((isinstance(command, str) and command.strip()) or
                (isinstance(command, list) and command and all(isinstance(v, str) and v for v in command))):
            name = "Unknown"
    payload = {**args}
    if harness != "goose" and "command" not in payload and isinstance(payload.get("CommandLine"), str):
        payload["command"] = payload["CommandLine"]
    if cwd and not any(payload.get(k) for k in ("cwd", "workdir", "working_directory")):
        payload["cwd"] = cwd
    payload["acp_identity"] = {"tool_call_id": call_id, "source": identity_source,
                               "conflict": conflict, "title": str(call.get("title") or "")}
    return name, payload
