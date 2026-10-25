"""Child access declarations and disclosure projections.

Reservations coordinate cooperative agents, not arbitrary processes. Structured
file tools enforce paths; a shell's effects cannot be inferred from its cwd.
"""
import os
import re
from pathlib import Path


def validate(root, value):
    if value is None:
        return None  # legacy whole-scope reservation
    if not isinstance(value, dict) or set(value) - {"read", "write", "sensitive"}:
        raise ValueError("access accepts read, write and sensitive only")
    result = {}
    workspace = Path(root).resolve()
    for key in ("read", "write"):
        paths = value.get(key, [])
        if not isinstance(paths, list) or any(not isinstance(p, str) or not p.strip() for p in paths):
            raise ValueError(f"access.{key} must be a list of nonempty paths")
        normalized = []
        for path in paths:
            resolved = (workspace / path).resolve()
            if resolved != workspace and workspace not in resolved.parents:
                raise ValueError(f"access.{key} escapes workspace")
            normalized.append(str(resolved.relative_to(workspace)))
        result[key] = sorted(set(normalized))
    if not isinstance(value.get("sensitive", False), bool):
        raise ValueError("access.sensitive must be Boolean")
    result["sensitive"] = value.get("sensitive", False)
    return result


def contains(parent, child):
    p = os.path.normcase(os.path.normpath(parent)).split(os.sep)
    c = os.path.normcase(os.path.normpath(child)).split(os.sep)
    return parent == "." or c[:len(p)] == p


def overlap(left, right):
    return any(contains(a, b) or contains(b, a) for a in left for b in right)


def scopes(run):
    access = run.get("access")
    if access is None:
        paths = run.get("path_scope") or ["."]
        return paths, paths
    return access["read"] + access["write"], access["write"]


def conflict_flags(same_workspace, left_write_overlap, right_write_overlap):
    return same_workspace and (left_write_overlap or right_write_overlap)


def conflicts(left, right):
    same = os.path.normcase(os.path.abspath(left.get("project_dir") or ".")) == os.path.normcase(os.path.abspath(right.get("project_dir") or "."))
    lr, lw = scopes(left)
    rr, rw = scopes(right)
    return conflict_flags(same, overlap(lw, rr), overlap(rw, lr))


def narrows(parent, child):
    pr, pw = scopes(parent)
    cr, cw = scopes(child)
    return inherits(sensitive(parent), sensitive(child), True,
                    all(any(contains(p, c) for p in pr) for c in cr),
                    all(any(contains(p, c) for p in pw) for c in cw))


def sensitive(run):
    return bool((run.get("access") or {}).get("sensitive"))


def may_disclose(is_sensitive, human, released):
    return not is_sensitive or human or released


def admitted(conflict, capacity, local_capacity):
    return not conflict and capacity and local_capacity


def inherits(parent_sensitive, child_sensitive, local, read_narrow, write_narrow):
    return read_narrow and write_narrow and (not parent_sensitive or (child_sensitive and local))


def public_model_attestation(value):
    """Model evidence only; session IDs, paths and diagnostics stay private."""
    if not isinstance(value, dict):
        return None
    keys = ("status", "harness", "requested_model", "launch_model", "effective_model",
            "model_provider", "source", "verification_level", "fallback_allowed")
    return {key: value[key] for key in keys if key in value
            and (value[key] is None or isinstance(value[key], (str, bool)))}


FAILURE_KINDS = frozenset({"provider_error", "missing_terminal_result", "worker_error",
                           "teardown_unverified", "repeated_tool_error", "image_validation"})


def release_allowed(run):
    return (sensitive(run) and run.get("pid") is None
            and run.get("status") in {"completed", "failed", "paused"})


def recovery_allowed(run):
    return (run.get("pid") is None and not run.get("cancel_requested")
            and (run.get("status") == "paused"
                 or (run.get("status") == "failed" and not run.get("image_request"))))


def run_metadata(run):
    """Host-owned, content-free lifecycle guidance; never summarize raw errors."""
    status = run.get("status")
    failure = run.get("failure_kind")
    failure = failure if isinstance(failure, str) and failure in FAILURE_KINDS else None
    disclosure = "not_sensitive"
    if sensitive(run):
        disclosure = ("released" if run.get("released_result") else
                      "awaiting_human_release" if release_allowed(run) else "withheld")
    execution = status
    if status == "cancel_requested" or (run.get("pid") is not None and status in {"failed", "paused"}):
        execution = "exit_unverified" if failure == "teardown_unverified" else "stopping"
    # Model identity evidence and worker lifecycle are independent. A worker
    # can produce output without an adapter verifying the effective model.
    return {"disclosure_state": disclosure, "release_allowed": release_allowed(run),
            "recovery_allowed": recovery_allowed(run), "execution_state": execution,
            "failure_kind": failure}


def public_run(run, *, human=False):
    if may_disclose(sensitive(run), human, False):
        return {**run, **run_metadata(run), "human_review_available": human}
    # Allowlist, never redact an evolving raw record by removing known fields.
    safe = {k: run.get(k) for k in ("run_id", "conversation_id", "parent_run_id", "status",
                                  "created_at", "started_at", "completed_at", "queue_reason",
                                  "pid", "requested_harness", "requested_model", "model_profile",
                                  "effective_harness", "effective_model", "requested_effort")}
    safe["model_attestation"] = public_model_attestation(run.get("model_attestation"))
    safe.update(task="Sensitive local task", sensitive=True,
                result={"text": run["released_result"]} if run.get("released_result") else None)
    safe.update(run_metadata(run))
    safe["human_review_available"] = False
    return safe


def event_status(payload):
    # A provider's free-form diagnostic is not public lifecycle metadata.
    statuses = {"queued", "launching", "running", "completed", "failed", "paused", "cancelled", "cancel_requested"}
    reasons = {"workspace_conflict", "inference_capacity", "worker_capacity"}
    def allowed(key, values):
        value = payload.get(key)
        return value if isinstance(value, str) and value in values else None
    return {"status": allowed("status", statuses), "queue_reason": allowed("queue_reason", reasons),
            "failure_kind": allowed("failure_kind", FAILURE_KINDS)}


def tool_error(run, name, arguments, effect):
    access = run.get("access")
    if access is None:
        return ""  # preserve legacy callers
    controls = ("list_agents", "get_agent", "wait_agent", "cancel_agent", "resume_agent", "spawn_agent", "retrieve_context", "attach_to_chat", "link_file")
    if any(name == prefix + verb for prefix in ("mcp__loom-agent-control__", "mcp__loom_agent_control__") for verb in controls):
        return ""  # server admission and disclosure still validate these calls
    # Sensitivity controls inference/disclosure, not execution authority. Shell,
    # network and external tools continue through the normal permission bridge.
    if not access["write"] and effect in {"unknown", "external_mutation"}:
        # Exact control tools manage runs, not workspace files.
        return "Read-only children cannot use unclassified or mutating tools."
    if effect == "execute" and not access["write"]:
        return "Read-only children cannot execute commands."
    if effect not in {"read", "sensitive_read", "workspace_write"}:
        return ""
    args = arguments if isinstance(arguments, dict) else {}
    path = next((args[k] for k in ("file_path", "path", "target_file", "AbsolutePath", "directory", "dir") if isinstance(args.get(k), str) and args[k]), None)
    if name.lower() == "glob" and isinstance(args.get("pattern"), str):
        # Glob's pattern can carry the directory even when path is omitted or
        # explicitly '.'. Check its literal prefix, not the whole workspace.
        parts = Path(args["pattern"]).parts
        if re.search(r"(^|[/\\{},])\.\.($|[/\\{},])", args["pattern"]):
            return "Glob parent traversal is outside its declared access; use an explicit directory."
        prefix = []
        for part in parts:
            if any(char in part for char in "*?[{"):
                break
            prefix.append(part)
        if prefix:
            path = str(Path(path or ".") / Path(*prefix))
    if not path and name.lower() in {"glob", "grep", "list_dir", "list_directory"}:
        path = "."
    if not path:
        # Read-only control/metadata tools do not address filesystem paths.
        if effect == "workspace_write":
            return "Scoped writes require a structured file path."
        return ""
    root = Path(run["project_dir"]).resolve()
    target = (root / (args.get("cwd") or ".") / path).resolve()
    if target != root and root not in target.parents:
        return "Child file access escapes its workspace."
    relative = str(target.relative_to(root))
    allowed = access["write"] if effect == "workspace_write" else access["read"] + access["write"]
    if not any(contains(p, relative) for p in allowed):
        return "Child file access is outside its declared access. Use an explicit path within the declared read/write paths."
    return ""
