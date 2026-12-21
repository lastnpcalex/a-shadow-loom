"""Child access declarations and disclosure projections.

Reservations coordinate cooperative agents, not arbitrary processes. Structured
file tools enforce paths; a shell's effects cannot be inferred from its cwd.
"""
import os
import re
from pathlib import Path

from exo.permissions.permission_policy import is_native_image_gen_tool, is_push_airlock_tool
from exo.runtime.airlock_scanner import AIRLOCK_MODES


def validate(root, value):
    if value is None:
        return None  # legacy whole-scope reservation
    if not isinstance(value, dict) or set(value) - {"read", "write", "sensitive", "execute"}:
        raise ValueError("access accepts read, write, execute and sensitive only")
    result = {}
    workspace = Path(root).resolve()
    sensitive = value.get("sensitive", False)
    if not isinstance(sensitive, bool):
        raise ValueError("access.sensitive must be Boolean")
    result["sensitive"] = sensitive
    for key in ("read", "write"):
        paths = value.get(key, [])
        if not isinstance(paths, list) or any(not isinstance(p, str) or not p.strip() for p in paths):
            raise ValueError(f"access.{key} must be a list of nonempty paths")
        normalized = []
        for path in paths:
            candidate = Path(path)
            if candidate.is_absolute():
                # Explicit outside-workspace grants are only for private work:
                # a cloud-visible child must not reach the rest of the disk.
                if not sensitive:
                    raise ValueError(
                        f"access.{key} absolute paths require access.sensitive=true")
                normalized.append(str(candidate.resolve()))
                continue
            resolved = (workspace / path).resolve()
            if resolved != workspace and workspace not in resolved.parents:
                raise ValueError(f"access.{key} escapes workspace")
            normalized.append(str(resolved.relative_to(workspace)))
        result[key] = sorted(set(normalized))
    execute = value.get("execute")
    if execute is not None and not isinstance(execute, bool):
        raise ValueError("access.execute must be Boolean")
    if execute:
        result["execute"] = True
    return result


def contains(parent, child):
    p = os.path.normcase(os.path.normpath(parent)).split(os.sep)
    c = os.path.normcase(os.path.normpath(child)).split(os.sep)
    return parent == "." or c[:len(p)] == p


def overlap(left, right):
    return any(contains(a, b) or contains(b, a) for a in left for b in right)


def scopes(run):
    access = run.get("access")
    root = run.get("project_dir") or "."
    if access is None:
        paths = run.get("path_scope") or ["."]
        absolute = [_absolute(root, p) for p in paths]
        return absolute, absolute
    return ([_absolute(root, p) for p in access["read"] + access["write"]],
            [_absolute(root, p) for p in access["write"]])


def _absolute(root, entry):
    """Resolve a declared path for comparison.

    Workspace-relative entries resolve against the run's project directory;
    explicitly granted absolute entries stay absolute. Reservation math and the
    tool guard therefore share one representation.
    """
    path = Path(entry)
    return str(path if path.is_absolute() else (Path(root) / entry).resolve())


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
                    all(any(contains(p, c) for p in pw) for c in cw)) \
        and (not can_execute(child) or can_execute(parent))


_LOCAL_PROVIDERS = frozenset({"llama-server", "llama", "local"})


def sensitive(run):
    acc = run.get("access")
    return bool(acc.get("sensitive")) if isinstance(acc, dict) else False


def can_execute(run):
    """Whether this child may run commands.

    ``execute`` is separate from ``write`` so a task that runs a reviewed
    program without writing workspace files is expressible. Legacy callers
    that only declared ``write`` keep their previous behaviour.
    """
    access = run.get("access")
    if access is None:
        return True  # legacy path_scope reservations keep their existing shell
    return bool(access.get("execute") or access.get("write"))


def local_identity_verified(run):
    """Return True only when local selectors match and runtime model attestation verified a local provider without fallback."""
    if not isinstance(run, dict):
        return False
    eff = str(run.get("effective_harness") or "").strip().lower()
    req = str(run.get("requested_harness") or "").strip().lower()
    prof = str(run.get("model_profile") or "").strip().lower()
    if not (any(v == "local" for v in (eff, req, prof)) and all(v in {"", "local"} for v in (eff, req, prof))):
        return False
    att = run.get("model_attestation")
    if not isinstance(att, dict):
        return False
    if att.get("status") != "verified":
        return False
    if att.get("fallback_allowed") is not False:
        return False
    if att.get("verification_level") not in {"provider_response", "harness"}:
        return False
    provider = str(att.get("model_provider") or "").strip().lower()
    return provider in _LOCAL_PROVIDERS


def may_disclose(is_sensitive, human, released):
    return not is_sensitive or human or released


def auto_release_allowed(mode, is_sensitive, local_verified, completed_stopped, not_cancelled, text_valid, scan_clean):
    """Mirror Formal.AgentAccess.autoRelease (returns False on unknown modes)."""
    if mode not in AIRLOCK_MODES:
        return False
    if not (is_sensitive and local_verified and completed_stopped and not_cancelled and text_valid):
        return False
    if mode == "strict":
        return False
    if mode == "guarded":
        return bool(scan_clean)
    return True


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
    raw_source = run.get("release_source")
    release_source = raw_source if raw_source in {"human", "auto_guarded", "auto_trusted"} else None
    execution = status
    if status == "cancel_requested" or (run.get("pid") is not None and status in {"failed", "paused"}):
        execution = "exit_unverified" if failure == "teardown_unverified" else "stopping"
    # Model identity evidence and worker lifecycle are independent. A worker
    # can produce output without an adapter verifying the effective model.
    return {"disclosure_state": disclosure, "release_source": release_source,
            "release_allowed": release_allowed(run),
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
    disclosures = {"not_sensitive", "withheld", "awaiting_human_release", "released"}
    sources = {"human", "auto_guarded", "auto_trusted"}
    def allowed(key, values):
        value = payload.get(key)
        return value if isinstance(value, str) and value in values else None
    result = {"status": allowed("status", statuses), "queue_reason": allowed("queue_reason", reasons),
              "failure_kind": allowed("failure_kind", FAILURE_KINDS)}
    if "disclosure_state" in payload:
        result["disclosure_state"] = allowed("disclosure_state", disclosures)
    if "release_source" in payload:
        result["release_source"] = allowed("release_source", sources)
    return result


def tool_error(run, name, arguments, effect):
    access = run.get("access")
    if access is None:
        return ""  # preserve legacy callers
    swarm_controls = ("swarm", "mycelium", "post_message", "read_board", "swarm_wait")
    if any(
        name == prefix + verb
        for prefix in (
            "mcp__loom-agent-control__",
            "mcp__loom_agent_control__",
            "loom-agent-control.",
            "loom-agent-control__",
        )
        for verb in swarm_controls
    ):
        if sensitive(run):
            return "Sensitive child runs cannot access shared workspace swarm tools."
        if effect == "execute" and not can_execute(run):
            return ("This child has no execute grant. Declare access.execute=true to run "
                    "commands, or access.write to grant both writes and execution.")
        return ""  # server admission and swarm role checks validate board operations
    if is_push_airlock_tool(name):
        if sensitive(run):
            return "Sensitive child runs cannot push files or inspect external push destinations."
        return ""  # the push endpoint checks the child's read scope for each source
    controls = (
        "list_agents", "get_agent", "wait_agent", "cancel_agent", "resume_agent",
        "spawn_agent", "list_subagent_models", "retrieve_context",
        "attach_to_chat", "link_file",
    )
    if any(
        name == prefix + verb
        for prefix in (
            "mcp__loom-agent-control__",
            "mcp__loom_agent_control__",
            "loom-agent-control.",
            "loom-agent-control__",
        )
        for verb in controls
    ):
        return ""  # server admission and disclosure still validate these calls
    # Sensitivity controls inference/disclosure, not execution authority. Shell,
    # network and external tools continue through the normal permission bridge.
    if not access["write"] and effect in {"unknown", "external_mutation"}:
        # Exact control tools manage runs, not workspace files.
        return ("This child has no write grant, so it cannot use unclassified or "
                "mutating tools. Declare access.write for the paths it may change.")
    if effect == "execute" and not can_execute(run):
        return ("This child has no execute grant. Declare access.execute=true to run "
                "commands, or access.write to grant both writes and execution.")
    if is_native_image_gen_tool(name, arguments):
        if not access["write"]:
            return ("This child has no write grant, so it cannot invoke native image "
                    "generation. Declare access.write for the paths it may change.")
        args = arguments if isinstance(arguments, dict) else {}
        root = Path(run["project_dir"]).resolve()
        allowed_read = access["read"] + access["write"]
        for key in ("image_path", "image_paths", "ImagePaths"):
            val = args.get(key)
            ref_paths = [val] if isinstance(val, str) and val else (
                [v for v in val if isinstance(v, str) and v] if isinstance(val, list) else []
            )
            for ref_path in ref_paths:
                target = (root / (args.get("cwd") or ".") / ref_path).resolve()
                if not any(contains(_absolute(root, p), str(target)) for p in allowed_read):
                    return ("Child file access is outside its declared access. Declare the exact "
                            "path in access.read/write; external paths require access.sensitive=true.")
        return ""
    if effect not in {"read", "sensitive_read", "workspace_write"}:
        return ""
    args = arguments if isinstance(arguments, dict) else {}
    path = next((args[k] for k in ("file_path", "image_path", "path", "target_file", "AbsolutePath", "directory", "dir") if isinstance(args.get(k), str) and args[k]), None)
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
    allowed = access["write"] if effect == "workspace_write" else access["read"] + access["write"]
    if not any(contains(_absolute(root, p), str(target)) for p in allowed):
        return ("Child file access is outside its declared access. Declare the exact "
                "path in access.read/write; external paths require access.sensitive=true.")
    return ""
