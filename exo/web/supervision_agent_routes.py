"""Main shutdown, generation, admin supervision, child-run and debug HTTP routes.

Main injects its live process state, child supervisor and provider helpers as
getter, setter or helper callables. Route bodies keep their original contracts,
while `server.py` remains the owner of process globals and provider wiring.
"""

import asyncio
import hashlib
import os
import time
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import JSONResponse

from exo.runtime import airlock_scanner


def create_supervision_agent_router(
    *,
    # State getters (zero-argument callables returning live objects).
    database_fn,
    config_fn,
    loom_auth_fn,
    loom_instances_fn,
    agent_access_fn,
    subagent_models_fn,
    image_generation_fn,
    chat_presentations_fn,
    server_ref_fn,
    startup_source_identity_fn,
    active_generations_fn,
    generation_snapshots_fn,
    pending_hook_permissions_fn,
    active_goose_procs_fn,
    active_claude_procs_fn,
    active_websockets_fn,
    stream_state_fn,
    event_router_fn,
    # Child supervisor state accessors.
    get_agent_supervisor_fn,
    set_agent_supervisor_fn,
    # Helpers (called directly).
    request_generation_shutdown_fn,
    require_admin_relay_fn,
    admin_child_metadata_fn,
    scrub_surrogates_fn,
    answer_pending_permission_fn,
    canonical_picker_catalog_fn,
    create_agent_supervisor_fn,
    resolve_parent_run_context_fn,
    resolve_agent_target_fn,
    agent_inheritance_context_fn,
    find_client_websocket_fn,
    publish_agent_event_fn,
    child_control_lock_fn,
    add_message_fn,
    pid_alive_fn,
    kill_pid_fn,
    wait_for_pid_exit_fn,
    active_generation_keys_for_cancel_fn,
    pause_serial_queue_for_cancel_fn,
    request_generation_stop_fn,
    send_generation_idle_if_quiescent_fn,
    subagent_order_fn=None,
    subagent_preferences_fn=None,
) -> APIRouter:
    """Compose shutdown, generation, admin supervision, child-run and debug routes."""
    router = APIRouter()

    def _browser_human(request) -> bool:
        return bool(request and loom_auth_fn().browser_request(request.scope))

    def _require_browser_human(request) -> None:
        if not _browser_human(request):
            raise HTTPException(status_code=403, detail="Browser session required for airlock actions")

    async def _conv_workspace(conv_id: int) -> tuple[dict, str]:
        conv = await database_fn().get_conversation(conv_id)
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found")
        return conv, str(Path(conv.get("project_dir") or ".").expanduser().resolve(strict=False))

    async def _ensure_agent_supervisor() -> None:
        if get_agent_supervisor_fn() is None:
            supervisor = create_agent_supervisor_fn()
            set_agent_supervisor_fn(supervisor)
            await supervisor.start()

    # ── Shutdown & Generations ──

    @router.post("/shutdown")
    async def shutdown():
        """Ask Uvicorn to exit without blocking the admin's HTTP timeout.

        New admissions are rejected synchronously. Lifespan teardown waits behind
        any launch already holding the admission lock before it drains providers.
        """
        request_generation_shutdown_fn()
        server_ref = server_ref_fn()
        if server_ref:
            server_ref[0].should_exit = True
            return JSONResponse({"status": "shutting down"})
        # Fallback: signal the process
        import signal

        os.kill(os.getpid(), signal.SIGINT)
        return JSONResponse({"status": "shutting down (signal)"})

    @router.get("/api/generations")
    async def api_list_generations():
        """List currently tracked generations (for admin dashboard)."""
        db = database_fn()
        rows = await db.list_active_generations()
        active_generations = active_generations_fn()
        generation_snapshots = generation_snapshots_fn()
        # Annotate each with liveness + in-memory status
        for r in rows:
            r["pid_alive"] = pid_alive_fn(r.get("pid")) if r.get("pid") else False
            draft_id = r.get("draft_msg_id")
            r["in_memory"] = any(
                not t.done() and (
                    generation_snapshots.get(k, {}).get("draft_msg_id") == draft_id
                    or getattr(t, "_draft_msg_id", None) == draft_id
                    or (draft_id is None and k[0] == r.get("conv_id"))
                )
                for k, t in active_generations.items()
            )
        return rows

    @router.get("/api/build-identity")
    async def api_build_identity():
        """Identity captured when this Main process loaded its source."""
        return JSONResponse(
            {"source": startup_source_identity_fn()},
            headers={"Cache-Control": "no-store"},
        )

    # ── Admin Supervision & Permissions ──

    @router.get("/api/admin/supervision")
    async def api_admin_supervision(request: Request):
        """Small metadata projection; no transcripts, cursor writes or PID scans."""
        require_admin_relay_fn(request)
        db = database_fn()
        active_generations = active_generations_fn()
        generation_snapshots = generation_snapshots_fn()
        rows = await db.list_active_generations()
        runs = {r["draft_msg_id"]: {
            "conv_id": r["conv_id"], "draft_msg_id": r["draft_msg_id"],
            "branch_id": r["draft_msg_id"], "run_id": None, "kind": "generation",
            "mode": r.get("mode"), "project_dir": r.get("project_dir"),
            "started_at": r.get("started_at"), "pid": r.get("pid"),
            "status": "tracked", "loom_thread_id": r.get("loom_thread_id"),
        } for r in rows}
        for key, task in list(active_generations.items()):
            if task.done():
                continue
            snap = generation_snapshots.get(key) or {}
            draft = snap.get("draft_msg_id")
            attestation = snap.get("model_attestation") or {}
            item = runs.setdefault(draft or f"gen:{key[2]}", {})
            item.update({"conv_id": key[0], "run_id": f"gen:{key[2]}",
                         "kind": "generation", "draft_msg_id": draft,
                         "branch_id": draft or snap.get("parent_id") or key[1],
                         "mode": attestation.get("harness") or item.get("mode"),
                         "model": attestation.get("effective_model") or attestation.get("launch_model"),
                         "status": "cancelling" if getattr(task, "_stop_disposition", None)
                         else ("running" if draft else "preparing")})
            if snap.get("started_at"):
                item.setdefault("started_at", snap["started_at"])
        for child in await db.list_agent_runs(statuses=["queued", "launching", "running", "cancel_requested", "needs_relaunch"]):
            run_id = f"agent:{child['run_id']}"
            runs[run_id] = admin_child_metadata_fn(child)
        try:
            child_history = [admin_child_metadata_fn(child) for child in await db.list_agent_runs(
                statuses=["failed", "paused", "cancelled", "completed"], limit=30, recently_finished=True)
                if child.get("status") in {"failed", "paused", "cancelled", "completed"}]
        except Exception as exc:
            print(f"[ADMIN] Child history unavailable ({type(exc).__name__})")
            child_history = None  # Optional history cannot take live approvals down.
        permissions = []
        public_fields = ("conv_id", "run_id", "parent_id", "draft_msg_id", "permission_scope",
                         "tool_name", "tool_input", "input_summary", "source", "approval_method",
                         "risk_level", "risk_reason", "rule_preview", "supports_allow_all", "started_at")
        for request_id, pending in list(pending_hook_permissions_fn().items()):
            if pending.get("response") is not None:
                continue
            item = {name: pending.get(name) for name in public_fields}
            if pending.get("push_request") is not None:
                item["push_request"] = pending["push_request"]
            item["request_id"] = request_id
            owner = next((r for r in runs.values() if r.get("run_id") == item.get("run_id")
                          and r["conv_id"] == item["conv_id"]), None) if item.get("run_id") else None
            item["branch_id"] = item.get("draft_msg_id") or item.get("parent_id") or (owner or {}).get("branch_id")
            item["profile"] = (pending.get("policy") or {}).get("profile")
            if owner:
                if owner["status"] not in {"cancelling", "cancel_requested"}:
                    owner["status"] = "awaiting_permission"
                item["project_dir"] = owner.get("project_dir")
                item["mode"] = owner.get("mode")
                item["model"] = owner.get("model")
            permissions.append(item)
        conversations = {}
        for item in [*runs.values(), *permissions, *(child_history or [])]:
            cid = item["conv_id"]
            if cid not in conversations:
                conversations[cid] = await db.get_conversation(cid) or {}
            conv = conversations[cid]
            item["title"] = conv.get("title") or f"Conversation #{cid}"
            item["project_dir"] = item.get("project_dir") or conv.get("project_dir") or ""
            item["mode"] = item.get("mode") or item.get("source") or conv.get("mode")
            # A model selected for the NEXT turn is not evidence about this run.
            if not item.get("model") and item.get("status") == "preparing" and conv.get("cc_model"):
                item["model"] = "Selected: " + conv["cc_model"]
        # A final draft can be persisted before provider teardown finishes. Keep
        # such turns out of the inbox until their owning task has actually ended.
        live_drafts = {item.get("draft_msg_id") for item in runs.values() if item.get("draft_msg_id")}
        try:
            landed = await db.list_landed_generations()
            # Recheck after the read's await boundary as new tasks may have started.
            live_drafts.update(getattr(task, "_draft_msg_id", None)
                               for task in active_generations_fn().values() if not task.done())
            live_drafts.discard(None)  # children have no draft of their own
            landed = [item for item in landed if item.get("draft_msg_id") not in live_drafts]
        except Exception as exc:
            # Optional history must never take working approvals/active tracking down.
            print(f"[ADMIN] Completion history unavailable ({type(exc).__name__})")
            landed = None
        return JSONResponse(scrub_surrogates_fn({"generations": list(runs.values()), "permissions": permissions,
                                                 "child_history": child_history,
                                                 "landed": landed, "landed_limit": 100}),
                            headers={"Cache-Control": "no-store"})

    @router.post("/api/admin/permissions/{request_id}")
    async def api_admin_permission_response(request_id: str, request: Request, data: dict = Body(...)):
        require_admin_relay_fn(request)
        if type(data.get("allow")) is not bool or type(data.get("always", False)) is not bool:
            raise HTTPException(422, "Approval choices must be booleans")
        pending = pending_hook_permissions_fn().get(request_id)
        if not pending or pending.get("response") is not None:
            raise HTTPException(409, "Request already resolved or no longer active")
        if (data.get("conv_id") != pending.get("conv_id")
                or data.get("run_id") != pending.get("run_id")):
            raise HTTPException(409, "Permission owner changed; refresh the request")
        if data.get("always") and not pending.get("supports_allow_all"):
            raise HTTPException(422, "This request supports one-time approval only")
        if (pending.get("approval_method") == "loom_file_push" and data.get("allow")
                and data.get("always") and "grant_dir" in data):
            options = (pending.get("push_request") or {}).get("grant_scope_options") or []
            raw_grant = data["grant_dir"]
            if not isinstance(raw_grant, str) or (grant_dir := raw_grant.strip()) not in options:
                raise HTTPException(422, "Invalid push grant destination")
            data["grant_dir"] = grant_dir
        if not await answer_pending_permission_fn(request_id, data, channel="admin"):
            raise HTTPException(409, "Request already resolved or no longer active")
        return {"resolved": True, "allowed": data["allow"]}

    # ── Context Retrieval ──

    @router.post("/api/conversations/{conv_id}/context-retrieval")
    async def api_context_retrieval(conv_id: int, data: dict = Body(...)):
        from exo.context.context_checkpoints import retrieve
        try:
            return await retrieve(data.get("token"), conv_id, message_id=data.get("message_id"),
                                  offset=data.get("offset", 0), limit=data.get("limit", 8000))
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    @router.post("/api/agent-runs/{run_id}/context-retrieval")
    async def api_child_context_retrieval(run_id: str, data: dict = Body(...)):
        from exo.context.child_context import retrieve
        try:
            return await retrieve(data.get("token"), run_id, message_id=data.get("message_id"),
                                  offset=data.get("offset", 0), limit=data.get("limit", 8000))
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    # ── Agent Models & Child Runs ──

    @router.get("/api/agent-models")
    async def api_agent_models(harness: str = "", usage: bool = False,
                               include_disabled: bool = False):
        """Launchable child model names, in the saved subagent order.

        Disabled models and harnesses are hidden from agents and refused at
        launch; disfavored harnesses sort last. ``include_disabled=1`` is the
        Admin view: the full catalog plus the saved preference lists.
        ``usage=1`` adds a compact, cached provider-quota block and excludes
        unavailable or exhausted harnesses from recommendations and listings.
        It never starts a model turn.
        """
        subagent_models = subagent_models_fn()
        groups = await canonical_picker_catalog_fn()
        order = subagent_order_fn() if subagent_order_fn else None
        prefs = subagent_preferences_fn() if subagent_preferences_fn else {}
        options = {
            "disabled_models": prefs.get("disabled_models") or [],
            "disabled_harnesses": prefs.get("disabled_harnesses") or [],
            "disfavored_harnesses": prefs.get("disfavored_harnesses") or [],
            "include_disabled": include_disabled,
        }
        usage_payload = None
        if usage:
            try:
                from exo.runtime.subagent_usage import snapshot as usage_snapshot

                usage_payload = await usage_snapshot()
            except Exception as exc:  # a quota probe must never hide the names
                usage_payload = {"status": "unavailable", "error": str(exc)[:200]}
        payload = subagent_models.describe(
            subagent_models.catalog(groups), harness, order=order,
            usage=usage_payload, **options)
        if usage_payload is not None:
            payload["usage"] = usage_payload
        return payload

    @router.post("/api/conversations/{conv_id}/agent-runs")
    async def api_spawn_agent_run(conv_id: int, data: dict = Body(...)):
        """Queue a Loom-managed child run without creating a tree message."""
        db = database_fn()
        agent_access = agent_access_fn()
        loom_instances = loom_instances_fn()
        image_generation = image_generation_fn()
        subagent_models = subagent_models_fn()
        conv = await db.get_conversation(conv_id)
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found")
        await _ensure_agent_supervisor()
        parent_run_id = str(data.get("parent_run_id") or "").strip() or None
        if parent_run_id and parent_run_id.startswith("agent:"):
            parent_run_id = parent_run_id.split(":", 1)[1]
        inferred_parent_message_id = None
        parent = None
        if parent_run_id:
            parent = await resolve_parent_run_context_fn(conv_id, parent_run_id)
            if not parent:
                synthetic_generation = str(parent_run_id).startswith("gen:")
                if not synthetic_generation:
                    raise HTTPException(status_code=400, detail="parent_run_id does not belong to this conversation")
            if parent:
                inferred_parent_message_id = parent.get("parent_message_id")
        project_dir = data.get("project_dir") or (parent or {}).get("project_dir") or conv.get("project_dir") or "."
        try:
            project_dir = loom_instances.require_workspace(project_dir)
            access = agent_access.validate(project_dir, data.get("access"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if parent and agent_access.sensitive(parent):
            if access is None:
                access = parent["access"]
            if not access.get("sensitive"):
                raise HTTPException(status_code=400, detail="Sensitive descendants cannot broaden disclosure")
        path_scope = data.get("path_scope") or []
        if not isinstance(path_scope, list) or any(not isinstance(item, str) for item in path_scope):
            raise HTTPException(status_code=400, detail="path_scope must be a list of paths")
        workspace_root = Path(project_dir).resolve()
        image_request = data.get("image_request")
        if image_request is not None:
            try:
                image_request = await asyncio.to_thread(
                    image_generation.prepare_image_request, workspace_root, image_request,
                )
            except (ValueError, OSError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            data = {
                **data, "harness": "agy", "profile": None,
                "model": data.get("model") or image_generation.DEFAULT_AGENT_MODEL,
                "task": image_generation.image_task(image_request),
            }
            path_scope = image_generation.image_scope(image_request)
        parent_message_id = data.get("parent_message_id") or inferred_parent_message_id
        if parent_message_id is not None:
            parent_message = await db.get_message(parent_message_id)
            if not parent_message or int(parent_message.get("conversation_id")) != int(conv_id):
                raise HTTPException(status_code=400, detail="parent_message_id does not belong to this conversation")
        normalized_scope = []
        for raw_path in path_scope:
            candidate = Path(raw_path)
            resolved = (candidate if candidate.is_absolute() else workspace_root / candidate).resolve()
            if resolved != workspace_root and workspace_root not in resolved.parents:
                raise HTTPException(status_code=400, detail=f"path_scope escapes project_dir: {raw_path}")
            normalized_scope.append(str(resolved.relative_to(workspace_root)) if resolved != workspace_root else ".")
        explicit_model = str(data.get("model") or "").strip()
        if explicit_model:
            # Refuse an invented or retired name before a child run row exists.
            requested_harness = "local" if data.get("profile") == "local" else (
                data.get("harness") or (conv or {}).get("mode") or "claude")
            try:
                picker_groups = await canonical_picker_catalog_fn()
            except Exception:
                picker_groups = []  # Discovery trouble must not block a spawn.
            refusal = subagent_models.check(
                str(requested_harness), explicit_model, subagent_models.catalog(picker_groups))
            if refusal:
                raise HTTPException(status_code=400, detail=refusal)
        try:
            harness, model = resolve_agent_target_fn(
                {"requested_harness": data.get("harness"), "requested_model": data.get("model"),
                 "model_profile": data.get("profile")},
                agent_inheritance_context_fn(conv, parent),
            )
            prefs = subagent_preferences_fn() if subagent_preferences_fn else {}
            disabled_refusal = subagent_models.preference_refusal(
                str(harness or ""), str(model or ""),
                disabled_harnesses=prefs.get("disabled_harnesses") or [],
                disabled_models=prefs.get("disabled_models") or [],
            )
            if disabled_refusal:
                raise ValueError(disabled_refusal)
            if access and access.get("sensitive") and harness != "local":
                raise ValueError("Sensitive children require profile=local")
            run = await get_agent_supervisor_fn().spawn(
                conv_id,
                str(data.get("task") or ""),
                parent_run_id=parent_run_id,
                parent_message_id=parent_message_id,
                harness=harness,
                model=model,
                profile=data.get("profile"),
                effort=data.get("effort"),
                project_dir=str(project_dir),
                path_scope=normalized_scope,
                client_instance_id=str(data.get("client_instance_id") or "").strip() or None,
                defer_start=True,
                image_request=image_request,
                access=access,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        client_id = str(run.get("client_instance_id") or "").strip()
        if client_id:
            websocket = find_client_websocket_fn(conv_id, client_id)
            if websocket:
                event_router_fn().subscribe(websocket, run["run_id"])
        queued_event = await db.append_agent_event(
            run["run_id"], "agent_queued", {"task": run["task"], "status": "queued"}
        )
        await publish_agent_event_fn(run, queued_event)
        get_agent_supervisor_fn().wake()
        return run

    @router.get("/api/conversations/{conv_id}/agent-runs")
    async def api_list_agent_runs(
        conv_id: int,
        parent_run_id: str | None = None,
        paged: bool = False,
        limit: int = 30,
        offset: int = 0,
        status: str = "all",
        q: str = "",
        request: Request = None,
    ):
        db = database_fn()
        agent_access = agent_access_fn()
        if not await db.get_conversation(conv_id):
            raise HTTPException(status_code=404, detail="Conversation not found")
        human = _browser_human(request)
        if paged:
            page = await db.list_agent_runs_page(
                conv_id,
                status_filter=status,
                query=q,
                limit=limit,
                offset=offset,
                human=human,
            )
            page["runs"] = [agent_access.public_run(run, human=human) for run in page["runs"]]
            if human and "airlock_queue" in page:
                page["airlock_queue"] = [agent_access.public_run(run, human=True) for run in page["airlock_queue"]]
            else:
                page.pop("airlock_queue", None)
            return page
        return [agent_access.public_run(run, human=human)
                for run in await db.list_agent_runs(conv_id, parent_run_id=parent_run_id)]

    @router.get("/api/agent-runs/{run_id}")
    async def api_get_agent_run(run_id: str, request: Request = None):
        db = database_fn()
        agent_access = agent_access_fn()
        chat_presentations = chat_presentations_fn()
        run = await db.get_agent_run(run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Agent run not found")
        if not agent_access.sensitive(run):
            run['chat_items'] = await chat_presentations.run_items(f'agent:{run_id}')
        return agent_access.public_run(run, human=_browser_human(request))

    @router.get("/api/agent-runs/{run_id}/events")
    async def api_list_agent_events(run_id: str, after_sequence: int = 0, limit: int = 500, request: Request = None):
        db = database_fn()
        agent_access = agent_access_fn()
        run = await db.get_agent_run(run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Agent run not found")
        if agent_access.sensitive(run) and not _browser_human(request):
            raise HTTPException(status_code=403, detail="Sensitive logs are available in the browser Agents panel")
        return await db.list_agent_events(run_id, after_sequence=after_sequence, limit=limit)

    @router.post("/api/agent-runs/{run_id}/release")
    async def api_release_agent_result(run_id: str, data: dict, request: Request):
        async with child_control_lock_fn(run_id):
            return await _release_agent_result(run_id, data, request)

    async def _release_agent_result(run_id: str, data: dict, request: Request):
        db = database_fn()
        agent_access = agent_access_fn()
        if not loom_auth_fn().browser_request(request.scope):
            raise HTTPException(status_code=403, detail="Release sensitive output from the browser Agents panel")
        run = await db.get_agent_run(run_id)
        if not run or not agent_access.release_allowed(run):
            raise HTTPException(status_code=409, detail="Release requires a stopped completed, failed or paused sensitive child")
        raw_text = data.get("text")
        if not isinstance(raw_text, str) or not (text := raw_text.strip()) or len(text) > airlock_scanner.MAX_HANDOFF_CHARS:
            raise HTTPException(status_code=400, detail=f"Release must contain 1–{airlock_scanner.MAX_HANDOFF_CHARS} characters")
        continuation = data.get("continuation")
        message = None
        if continuation is not None:
            if not isinstance(continuation, dict):
                raise HTTPException(400, "continuation must be a message target")
            target = continuation.get("parent_id")
            ancestors = await db.get_message_ancestor_ids(run["conversation_id"], target)
            if not ancestors or (run.get("parent_message_id") and run["parent_message_id"] not in ancestors):
                raise HTTPException(409, "Open the parent agent's branch before sharing this handoff")
            # Reuse the ordinary atomic send/queue path and its cursor contract.
            # Retries of the same release cannot create a second user turn.
            message_data = {key: continuation[key] for key in (
                "parent_id", "loom_thread_id", "cursor_id", "cursor_revision",
                "expected_leaf_id", "client_instance_id", "queue_after_draft_id",
                "cc_model", "cc_effort", "cc_permission_mode",
            ) if key in continuation}
            message_data.update(
                role="user", content=text, topology_intent="continue", send_intent="continue",
                launch_generation=True, generation_count=1,
                client_request_id="handoff-" + hashlib.sha256(f"{run_id}\0{text}\0{continuation.get('client_request_id', '')}".encode()).hexdigest(),
            )
            message = await add_message_fn(run["conversation_id"], message_data)
        update_fields = {"released_result": text, "release_source": "human"}
        if run.get("airlock_scan") is None:
            policy = await db.get_workspace_airlock_policy(run.get("project_dir") or ".")
            raw_result_text = str((run.get("result") or {}).get("text") or "")
            if len(raw_result_text) > airlock_scanner.MAX_HANDOFF_CHARS:
                scan = {
                    "clean": False,
                    "finding_count": 1,
                    "categories": ["oversized"],
                    "findings": [],
                    "truncated": False,
                    "oversized": True,
                    "scanned_at": time.time(),
                }
            else:
                scan = await asyncio.to_thread(
                    airlock_scanner.scan_handoff,
                    raw_result_text,
                    workspace_root=run.get("project_dir"),
                    blocklist=policy["blocklist"],
                )
            scan["policy_mode"] = policy["mode"]
            update_fields["airlock_scan"] = scan
        updated_run = await db.update_agent_run(run_id, **update_fields) or run
        released_event = await db.append_agent_event(
            run_id,
            "agent_released",
            {
                "status": updated_run.get("status") or run.get("status"),
                "disclosure_state": "released",
                "release_source": "human",
            },
        )
        await publish_agent_event_fn(updated_run, released_event)
        return {"released": True, "release_source": "human", "message": message}

    @router.get("/api/conversations/{conv_id}/airlock-policy")
    async def api_get_airlock_policy(conv_id: int, request: Request = None):
        _require_browser_human(request)
        _conv, workspace = await _conv_workspace(conv_id)
        return await database_fn().get_workspace_airlock_policy(workspace)

    @router.put("/api/conversations/{conv_id}/airlock-policy")
    async def api_set_airlock_policy(conv_id: int, data: dict = Body(...), request: Request = None):
        _require_browser_human(request)
        if not isinstance(data, dict):
            raise HTTPException(status_code=400, detail="Airlock policy payload must be an object")
        _conv, workspace = await _conv_workspace(conv_id)
        try:
            mode = data.get("mode")
            blocklist = data.get("blocklist") if "blocklist" in data else None
            return await database_fn().set_workspace_airlock_policy(
                workspace, mode=mode, blocklist=blocklist,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/agent-runs/{run_id}/scan")
    async def api_scan_agent_run(run_id: str, data: dict = Body(default={}), request: Request = None):
        _require_browser_human(request)
        db = database_fn()
        run = await db.get_agent_run(run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Agent run not found")
        if isinstance(data, dict) and "text" in data and data.get("text") is not None:
            if not isinstance(data.get("text"), str):
                raise HTTPException(status_code=400, detail="text must be a string")
            text = data["text"]
        else:
            raw_val = (run.get("result") or {}).get("text")
            text = raw_val if isinstance(raw_val, str) else ""
        if len(text) > airlock_scanner.MAX_HANDOFF_CHARS:
            raise HTTPException(
                status_code=413,
                detail=f"Text exceeds {airlock_scanner.MAX_HANDOFF_CHARS} characters",
            )
        policy = await db.get_workspace_airlock_policy(run.get("project_dir") or ".")
        scan, redacted_text, redacted_clean = await asyncio.to_thread(
            airlock_scanner.scan_and_redact,
            text,
            workspace_root=run.get("project_dir"),
            blocklist=policy["blocklist"],
        )
        scan["policy_mode"] = policy["mode"]
        return {
            "scan": scan,
            "redacted_text": redacted_text,
            "redacted_clean": redacted_clean,
        }

    @router.post("/api/conversations/{conv_id}/airlock/release-batch")
    async def api_release_airlock_batch(conv_id: int, data: dict = Body(...), request: Request = None):
        _require_browser_human(request)
        if not isinstance(data, dict):
            raise HTTPException(status_code=400, detail="Batch release payload must be an object")
        raw_ids = data.get("run_ids")
        if not isinstance(raw_ids, list) or not raw_ids or len(raw_ids) > 50:
            raise HTTPException(status_code=400, detail="run_ids must contain 1–50 run IDs")
        unique_ids: list[str] = []
        seen_ids: set[str] = set()
        for item in raw_ids:
            if not isinstance(item, str) or not item.strip():
                raise HTTPException(status_code=400, detail="Each run_id must be a non-empty string")
            rid = item.strip()
            if rid not in seen_ids:
                seen_ids.add(rid)
                unique_ids.append(rid)

        only_clean = data.get("only_clean", True)
        redact_flagged = data.get("redact_flagged", False)
        if type(only_clean) is not bool or type(redact_flagged) is not bool:
            raise HTTPException(status_code=422, detail="only_clean and redact_flagged must be booleans")
        continuation = data.get("continuation")
        db = database_fn()
        conv, workspace = await _conv_workspace(conv_id)
        ancestors = None
        if continuation is not None:
            if not isinstance(continuation, dict):
                raise HTTPException(status_code=400, detail="continuation must be a message target")
            target = continuation.get("parent_id")
            ancestors = await db.get_message_ancestor_ids(conv["id"], target)
            if not ancestors:
                raise HTTPException(status_code=409, detail="Open the parent agent's branch before sharing this handoff")

        policy_cache: dict[str, dict] = {}
        default_ws = str(workspace)
        released_entries: list[tuple[str, str]] = []
        skipped: list[dict] = []
        for rid in unique_ids:
            async with child_control_lock_fn(rid):
                run = await db.get_agent_run(rid)
                if not run or int(run.get("conversation_id") or 0) != int(conv_id):
                    skipped.append({"run_id": rid, "reason": "not_found"})
                    continue
                if not agent_access_fn().release_allowed(run):
                    skipped.append({"run_id": rid, "reason": "not_releasable"})
                    continue
                if run.get("released_result"):
                    skipped.append({"run_id": rid, "reason": "already_released"})
                    continue
                if ancestors is not None and run.get("parent_message_id") and run["parent_message_id"] not in ancestors:
                    skipped.append({"run_id": rid, "reason": "wrong_branch"})
                    continue
                raw_val = (run.get("result") or {}).get("text")
                raw_text = raw_val.strip() if isinstance(raw_val, str) else ""
                if not raw_text or len(raw_text) > airlock_scanner.MAX_HANDOFF_CHARS:
                    skipped.append({"run_id": rid, "reason": "invalid_text"})
                    continue
                run_ws = str(run.get("project_dir") or default_ws)
                run_policy = policy_cache.get(run_ws)
                if run_policy is None:
                    run_policy = await db.get_workspace_airlock_policy(run_ws)
                    policy_cache[run_ws] = run_policy
                scan, redacted_text, redacted_clean = await asyncio.to_thread(
                    airlock_scanner.scan_and_redact,
                    raw_text,
                    workspace_root=run.get("project_dir"),
                    blocklist=run_policy["blocklist"],
                )
                scan["policy_mode"] = run_policy["mode"]
                if only_clean and not scan["clean"]:
                    skipped.append({"run_id": rid, "reason": "flagged"})
                    continue
                if redact_flagged and not scan["clean"]:
                    if not redacted_clean:
                        skipped.append({"run_id": rid, "reason": "redaction_incomplete"})
                        continue
                    text = redacted_text.strip()
                else:
                    text = raw_text
                if not text or len(text) > airlock_scanner.MAX_HANDOFF_CHARS:
                    skipped.append({"run_id": rid, "reason": "invalid_text"})
                    continue
                updated_run = await db.update_agent_run(
                    rid, released_result=text, release_source="human", airlock_scan=scan,
                ) or run
                released_event = await db.append_agent_event(
                    rid,
                    "agent_released",
                    {
                        "status": updated_run.get("status") or run.get("status"),
                        "disclosure_state": "released",
                        "release_source": "human",
                    },
                )
                await publish_agent_event_fn(updated_run, released_event)
                released_entries.append((rid, text))

        message = None
        if continuation is not None and released_entries:
            combined = "\n\n".join(f"[{rid[:8]}]\n{text}" for rid, text in released_entries)
            if len(combined) > airlock_scanner.MAX_HANDOFF_CHARS:
                combined = combined[:airlock_scanner.MAX_HANDOFF_CHARS - 56].rstrip() + "\n\n…(truncated; open individual runs for full text)"
            message_data = {key: continuation[key] for key in (
                "parent_id", "loom_thread_id", "cursor_id", "cursor_revision",
                "expected_leaf_id", "client_instance_id", "queue_after_draft_id",
                "cc_model", "cc_effort", "cc_permission_mode",
            ) if key in continuation}
            batch_key = "|".join(rid for rid, _ in released_entries)
            message_data.update(
                role="user", content=combined, topology_intent="continue", send_intent="continue",
                launch_generation=True, generation_count=1,
                client_request_id="handoff-batch-" + hashlib.sha256(f"{batch_key}\0{combined}\0{continuation.get('client_request_id', '')}".encode()).hexdigest(),
            )
            message = await add_message_fn(conv_id, message_data)

        return {
            "released_ids": [rid for rid, _ in released_entries],
            "skipped": skipped,
            "message": message,
        }

    @router.post("/api/conversations/{conv_id}/airlock/dismiss")
    async def api_dismiss_airlock_runs(conv_id: int, data: dict = Body(...), request: Request = None):
        _require_browser_human(request)
        if not isinstance(data, dict):
            raise HTTPException(status_code=400, detail="Dismiss payload must be an object")
        await _conv_workspace(conv_id)
        dismiss_all = data.get("all", False)
        if type(dismiss_all) is not bool:
            raise HTTPException(status_code=422, detail="all must be a boolean")
        db = database_fn()
        if dismiss_all:
            dismissed = await db.dismiss_airlock_runs(conv_id, dismiss_all=True)
            return {"dismissed_ids": dismissed}
        raw_ids = data.get("run_ids")
        if not isinstance(raw_ids, list) or not raw_ids or len(raw_ids) > 200:
            raise HTTPException(status_code=400, detail="run_ids must contain 1–200 run IDs")
        unique_ids: list[str] = []
        seen: set[str] = set()
        for item in raw_ids:
            if not isinstance(item, str) or not item.strip():
                raise HTTPException(status_code=400, detail="Each run_id must be a non-empty string")
            rid = item.strip()
            if rid not in seen:
                seen.add(rid)
                unique_ids.append(rid)
        dismissed = await db.dismiss_airlock_runs(conv_id, unique_ids)
        return {"dismissed_ids": dismissed}

    @router.post("/api/agent-runs/{run_id}/cancel")
    async def api_cancel_agent_run(run_id: str, request: Request = None):
        async with child_control_lock_fn(run_id):
            return await _cancel_agent_run(run_id, request)

    async def _cancel_agent_run(run_id: str, request: Request = None):
        db = database_fn()
        agent_access = agent_access_fn()
        if not await db.get_agent_run(run_id):
            raise HTTPException(status_code=404, detail="Agent run not found")
        supervisor = get_agent_supervisor_fn()
        if supervisor is not None:
            run = await supervisor.cancel(run_id)
        else:
            run = await db.request_agent_cancel(run_id)
        return agent_access.public_run(run, human=_browser_human(request))

    @router.post("/api/agent-runs/{run_id}/resume")
    async def api_resume_agent_run(run_id: str, request: Request = None):
        async with child_control_lock_fn(run_id):
            return await _resume_agent_run(run_id, request)

    async def _resume_agent_run(run_id: str, request: Request = None):
        """Explicit recovery from owned evidence, only after verified provider exit."""
        db = database_fn()
        agent_access = agent_access_fn()
        existing = await db.get_agent_run(run_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Agent run not found")
        if not db.agent_run_can_resume(existing):
            raise HTTPException(status_code=409, detail="Child must be stopped and paused/failed, without cancellation, before recovery")
        await _ensure_agent_supervisor()
        try:
            run = await get_agent_supervisor_fn().resume(run_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        return agent_access.public_run(run, human=_browser_human(request))

    @router.post("/api/admin/agent-runs/{run_id}/{action}")
    async def api_admin_child_action(run_id: str, action: str, request: Request, data: dict = Body(...)):
        """Human Admin relay only; reuse child ownership and verified teardown."""
        require_admin_relay_fn(request)
        db = database_fn()
        if action not in {"cancel", "resume"}:
            raise HTTPException(422, "Child action must be cancel or resume")
        run_id = run_id.removeprefix("agent:")
        run = await db.get_agent_run(run_id)
        if not run:
            raise HTTPException(404, "Agent run not found")
        if type(data.get("conv_id")) is not int or data["conv_id"] != run["conversation_id"]:
            raise HTTPException(409, "Child owner changed; refresh before acting")
        if action == "cancel":
            await api_cancel_agent_run(run_id)
        else:
            await api_resume_agent_run(run_id)
        return admin_child_metadata_fn(await db.get_agent_run(run_id))

    # ── Generation Kill ──

    @router.post("/api/generations/{draft_msg_id}/kill")
    async def api_kill_generation(draft_msg_id: int):
        """Cancel exactly one generation and retain its lane until provider exit."""
        db = database_fn()
        rows = await db.list_active_generations()
        row = next((r for r in rows if r.get("draft_msg_id") == draft_msg_id), None)
        if not row:
            return JSONResponse({"error": "not tracked"}, status_code=404)
        pid = row.get("pid")
        conv_id = int(row.get("conv_id"))
        generation_lease = await db.get_live_generation_lease(conv_id)
        if (
            generation_lease
            and generation_lease.get("draft_msg_id") is not None
            and int(generation_lease["draft_msg_id"]) != int(draft_msg_id)
        ):
            generation_lease = None
        matching_keys = active_generation_keys_for_cancel_fn(
            conv_id, draft_msg_id=draft_msg_id
        )
        active_generations = active_generations_fn()
        matching_tasks = [
            active_generations[key]
            for key in matching_keys
            if key in active_generations
        ]
        await pause_serial_queue_for_cancel_fn(conv_id, draft_msg_id=draft_msg_id)
        for task in matching_tasks:
            request_generation_stop_fn(task, "cancel")

        # Let the provider adapter perform graceful, tree-aware teardown first.
        # If it does not finish, force-kill only this exact provider process tree.
        # Never cancel sibling tasks merely because they share a conversation.
        if matching_tasks:
            done, pending = await asyncio.wait(matching_tasks, timeout=12.0)
            if done:
                await asyncio.gather(*done, return_exceptions=True)
        else:
            pending = set()
        killed = False
        if pid and pid_alive_fn(pid):
            killed = kill_pid_fn(pid)
            await wait_for_pid_exit_fn(pid, timeout=8.0)
            if pending:
                done_after_kill, pending = await asyncio.wait(pending, timeout=4.0)
                if done_after_kill:
                    await asyncio.gather(*done_after_kill, return_exceptions=True)
        pid_alive = bool(pid and pid_alive_fn(pid))
        # Mark draft as errored if still empty
        try:
            m = await db.get_message(draft_msg_id)
            if m and m.get("role") == "assistant" and not (m.get("content") or "").strip():
                await db.update_message_content(
                    draft_msg_id,
                    content="[Error: generation killed by admin]",
                )
        except Exception:
            pass
        task_alive = any(not task.done() for task in matching_tasks)
        if pid_alive or task_alive:
            return JSONResponse(
                {
                    "status": "cancelling",
                    "pid": pid,
                    "pid_killed": killed,
                    "pid_alive": pid_alive,
                },
                status_code=202,
            )
        # A live handler normally removes its own row in `finally`. If the server
        # no longer owns a task, cleanup is safe only after the PID is gone.
        await db.unregister_active_generation(draft_msg_id)
        if generation_lease:
            await db.release_generation_lease(
                generation_lease["lease_id"], "killed"
            )
        await db.update_message_content(draft_msg_id, turn_lifecycle_state="cancelled")
        await send_generation_idle_if_quiescent_fn(conv_id)
        return {
            "status": "killed",
            "pid": pid,
            "pid_killed": killed,
            "pid_alive": False,
        }

    # ── Debug ──

    @router.get("/api/debug/state")
    async def api_debug_state(request: Request):
        """Read-only diagnostic endpoint — localhost only."""
        from exo.providers import llama_client

        if not request.client or request.client.host not in ("127.0.0.1", "localhost", "::1"):
            raise HTTPException(status_code=403, detail="Localhost access only")

        db = database_fn()
        config = config_fn()

        # Active generations (in-memory task dict)
        gen_memory = []
        for k, t in active_generations_fn().items():
            gen_memory.append({
                "conv_id": k[0],
                "parent_id": k[1],
                "seq": k[2],
                "done": t.done(),
            })

        # Active generations (SQLite DB tracking)
        gen_db = await db.list_active_generations()

        goose_procs = []
        for cid, proc in active_goose_procs_fn().items():
            goose_procs.append({
                "conv_id": cid,
                "pid": proc.pid,
                "alive": pid_alive_fn(proc.pid) if proc.pid else False,
            })

        # Llama model name map
        model_map = dict(getattr(llama_client, "_model_name_map", {}))

        # Llama config values
        llama_cfg = {
            "llama_model": config.llama_model,
            "llama_models_dir": config.llama_models_dir,
        }

        return {
            "active_generations_memory": gen_memory,
            "active_generations_db": gen_db,
            "active_goose_procs": goose_procs,
            "model_name_map": model_map,
            "llama_config": llama_cfg,
        }

    @router.get("/api/debug/stream-state/{conv_id}")
    async def api_debug_stream_state(conv_id: int, request: Request):
        """Per-conv 'is this thing actually streaming right now' diagnostic.

        Use when a generation looks frozen in the UI: tells you whether the
        backend is still sending events, when the last one fired, what type it
        was, and how many WS clients were attached at that send. Lets you
        distinguish "server stopped generating" from "UI is dropping chunks".
        Localhost only.
        """
        if not request.client or request.client.host not in ("127.0.0.1", "localhost", "::1"):
            raise HTTPException(status_code=403, detail="Localhost access only")

        db = database_fn()
        now = time.time()
        state = stream_state_fn().get(conv_id, {})
        last_at = state.get("last_event_at")
        in_memory_gens = [
            {"conv_id": k[0], "parent_id": k[1], "seq": k[2], "done": t.done()}
            for k, t in active_generations_fn().items() if k[0] == conv_id
        ]
        db_gens = [r for r in await db.list_active_generations() if r.get("conv_id") == conv_id]
        cc_proc = active_claude_procs_fn().get(conv_id)
        goose_proc = active_goose_procs_fn().get(conv_id)
        clients = active_websockets_fn().get(conv_id)

        return {
            "conv_id": conv_id,
            "now": now,
            "last_stream_event_at": last_at,
            "seconds_since_last_event": (now - last_at) if last_at else None,
            "last_event_type": state.get("last_event_type"),
            "events_sent_this_session": state.get("events_sent", 0),
            "clients_at_last_send": state.get("clients_at_send"),
            "connections_at_last_send": state.get("connections_at_send"),
            "recipients_at_last_send": state.get("clients_at_send"),
            "ws_clients_now": len(clients) if clients else 0,
            "active_generations_in_memory": in_memory_gens,
            "active_generations_db": db_gens,
            "claude_subprocess_pid": cc_proc.pid if cc_proc else None,
            "claude_subprocess_alive": pid_alive_fn(cc_proc.pid) if cc_proc and cc_proc.pid else False,
            "goose_subprocess_pid": goose_proc.pid if goose_proc else None,
            "goose_subprocess_alive": pid_alive_fn(goose_proc.pid) if goose_proc and goose_proc.pid else False,
        }

    # Helpers re-exported by server.py for callers that import them by name.
    router._release_agent_result = _release_agent_result
    router._cancel_agent_run = _cancel_agent_run
    router._resume_agent_run = _resume_agent_run

    return router
