"""HTTP routes for workspace-scoped Mycelium Swarms and the Mycelium UI."""

from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException, Request

from exo.runtime.swarm_manager import normalize_workspace_key
from exo.web import loom_instances


def _parse_int(value, field_name: str, default: int | None = None) -> int | None:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise HTTPException(status_code=400, detail=f"Invalid integer for '{field_name}'")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid integer for '{field_name}'") from exc


def _parse_float(value, field_name: str) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise HTTPException(status_code=400, detail=f"Invalid number for '{field_name}'")
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid number for '{field_name}'") from exc


def _enforce_workspace_allowed(path_str: str) -> None:
    if not path_str or path_str == ".":
        if loom_instances.current_instance():
            try:
                loom_instances.require_workspace(None)
            except ValueError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
        return
    if loom_instances._managed_swarm_sandbox(path_str) is not None:
        return
    try:
        loom_instances.require_workspace(path_str)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


def create_swarm_router(*, swarm_manager_fn, database_fn, loom_auth_fn=None) -> APIRouter:
    router = APIRouter()

    def _is_browser_human(request: Request | None) -> bool:
        if not request or not loom_auth_fn:
            return False
        try:
            return bool(loom_auth_fn().browser_request(request.scope))
        except Exception:
            return False

    async def _resolve_workspace_for_conv(conv_id: int | None, project_dir: str | None) -> str:
        clean_proj = str(project_dir).strip() if project_dir and str(project_dir).strip() else None
        if conv_id is not None:
            conv = await database_fn().get_conversation(int(conv_id))
            if not conv:
                raise HTTPException(status_code=404, detail="Conversation not found")
            conv_dir = str(conv.get("project_dir") or ".")
            _enforce_workspace_allowed(conv_dir)
            if clean_proj and loom_instances._managed_swarm_sandbox(clean_proj) is None:
                if normalize_workspace_key(clean_proj) != normalize_workspace_key(conv_dir):
                    raise HTTPException(
                        status_code=403,
                        detail="Requested project_dir does not match conversation workspace",
                    )
            return conv_dir
        if clean_proj:
            _enforce_workspace_allowed(clean_proj)
            return clean_proj
        if loom_instances.current_instance():
            return loom_instances.require_workspace(None)
        return "."

    @router.get("/api/swarms")
    async def api_get_workspace_swarm(
        conv_id: int | None = None,
        conversation_id: int | None = None,
        project_dir: str | None = None,
        swarm_id: str | None = None,
    ):
        mgr = swarm_manager_fn()
        effective_conv_id = conv_id if conv_id is not None else conversation_id
        has_scope = effective_conv_id is not None or bool(project_dir and str(project_dir).strip())
        effective_dir = await _resolve_workspace_for_conv(effective_conv_id, project_dir)
        swarms = await mgr.list_swarms(effective_dir)
        target = None
        if swarm_id:
            target = await mgr.get_swarm(swarm_id)
            if not target:
                raise HTTPException(status_code=404, detail="Swarm not found")
            _enforce_workspace_allowed(target.get("project_dir") or "")
            if has_scope and target.get("workspace_key") != normalize_workspace_key(effective_dir):
                raise HTTPException(status_code=403, detail="Swarm belongs to a different workspace")
        else:
            target = await mgr.get_workspace_swarm(effective_dir, conversation_id=effective_conv_id, create=False)
        if not target:
            return {
                "status": "empty",
                "swarm_id": None,
                "project_dir": effective_dir,
                "title": "",
                "latest_seq": 0,
                "members": [],
                "channels": [],
                "posts": [],
                "view": {},
                "graph": {"nodes": [], "edges": [], "clusters": []},
                "swarms": swarms,
            }
        bundle = await mgr.get_full_mycelial_bundle(target["swarm_id"])
        bundle["swarms"] = swarms
        return bundle

    @router.get("/api/swarms/models")
    async def api_get_swarm_models(conv_id: int | None = None, all: bool = False):
        mgr = swarm_manager_fn()
        conv = await database_fn().get_conversation(int(conv_id)) if conv_id is not None else None
        return await mgr.build_pareto_quota_models(all_models=bool(all), conversation=conv)

    @router.get("/api/swarms/{swarm_id}/bundle")
    async def api_get_swarm_bundle(swarm_id: str):
        mgr = swarm_manager_fn()
        target = await mgr.get_swarm(swarm_id)
        if not target:
            raise HTTPException(status_code=404, detail="Swarm not found")
        _enforce_workspace_allowed(target.get("project_dir") or "")
        bundle = await mgr.get_full_mycelial_bundle(swarm_id)
        if bundle.get("status") == "not_found":
            raise HTTPException(status_code=404, detail="Swarm not found")
        return bundle

    @router.post("/api/swarms/action")
    async def api_swarm_action(request: Request, data: dict = Body(...)):
        mgr = swarm_manager_fn()
        action = str(data.get("action") or "status").strip().lower()
        raw_conv = data.get("conv_id") if data.get("conv_id") is not None else data.get("conversation_id")
        conv_id = _parse_int(raw_conv, "conv_id")
        project_dir = await _resolve_workspace_for_conv(conv_id, data.get("project_dir"))
        run_id = data.get("run_id")
        if run_id:
            caller = None
        elif _is_browser_human(request):
            caller = "user"
        else:
            caller = data.get("caller")
        try:
            return await mgr.swarm_action(
                action,
                data,
                conversation_id=conv_id,
                project_dir=project_dir,
                run_id=run_id,
                swarm_id=data.get("swarm_id"),
                caller=caller,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/swarms/post")
    async def api_swarm_post(request: Request, data: dict = Body(...)):
        mgr = swarm_manager_fn()
        raw_conv = data.get("conv_id") if data.get("conv_id") is not None else data.get("conversation_id")
        conv_id = _parse_int(raw_conv, "conv_id")
        project_dir = await _resolve_workspace_for_conv(conv_id, data.get("project_dir"))
        run_id = data.get("run_id")
        if run_id:
            sender = None
        elif _is_browser_human(request):
            sender = "user"
        else:
            sender = data.get("sender")
        try:
            return await mgr.post_message(
                str(data.get("text") or data.get("message") or ""),
                channel=str(data.get("channel") or "main"),
                swarm_id=data.get("swarm_id"),
                conversation_id=conv_id,
                project_dir=project_dir,
                run_id=run_id,
                sender=sender,
                kind=str(data.get("kind") or ("feedback" if sender == "user" else "post")),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/swarms/read")
    async def api_swarm_read(data: dict = Body(...)):
        mgr = swarm_manager_fn()
        raw_conv = data.get("conv_id") if data.get("conv_id") is not None else data.get("conversation_id")
        conv_id = _parse_int(raw_conv, "conv_id")
        since = _parse_int(data.get("since"), "since", default=0) or 0
        limit = _parse_int(data.get("limit"), "limit", default=200) or 200
        project_dir = await _resolve_workspace_for_conv(conv_id, data.get("project_dir"))
        run_id = data.get("run_id")
        try:
            return await mgr.read_board(
                since=since,
                limit=limit,
                channel=data.get("channel", "main"),
                status=bool(data.get("status")),
                swarm_id=data.get("swarm_id"),
                conversation_id=conv_id,
                project_dir=project_dir,
                run_id=run_id,
                reader=None if run_id else data.get("reader"),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/swarms/wait")
    async def api_swarm_wait(data: dict = Body(...)):
        mgr = swarm_manager_fn()
        raw_conv = data.get("conv_id") if data.get("conv_id") is not None else data.get("conversation_id")
        conv_id = _parse_int(raw_conv, "conv_id")
        since = _parse_int(data.get("since"), "since", default=0) or 0
        timeout_sec = _parse_float(data.get("timeout_sec"), "timeout_sec")
        project_dir = await _resolve_workspace_for_conv(conv_id, data.get("project_dir"))
        run_id = data.get("run_id")
        try:
            return await mgr.swarm_wait(
                since=since,
                mentions_only=bool(data.get("mentions_only", True)),
                timeout_sec=timeout_sec,
                swarm_id=data.get("swarm_id"),
                conversation_id=conv_id,
                project_dir=project_dir,
                run_id=run_id,
                caller=None if run_id else data.get("caller"),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return router
