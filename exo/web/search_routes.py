"""Conversation search, Search Space, and agent history retrieval HTTP routes.

Main injects the database, search index accessor, database source-id accessor,
and client WebSocket lookup so per-test monkeypatches on `server._search_index`
or `server._search_source_id` take effect immediately without router rebuilds.
"""

import asyncio
import os
from urllib.parse import urlsplit

from fastapi import APIRouter, Body, HTTPException, Request

from search_space import (
    SearchBackendUnavailable,
    SearchOperator,
    SearchPolicyError,
    canonical_workspace,
    workspace_key,
)
from search_space.chat import SearchChat
from search_space.policy import Policy, may_read
from search_space.scopes import resolve_scope
from search_space.service import SearchService


def create_search_router(
    *,
    database,
    search_index_fn,
    search_source_id_fn,
    find_client_websocket_fn,
) -> APIRouter:
    """Compose conversation search, Search Space, and `/api/history/{tool}` routes."""
    router = APIRouter()

    async def _search_workspace_catalog() -> list[dict]:
        index = search_index_fn()
        conversations = await database.list_workspace_conversations()
        grouped: dict[str, dict] = {}
        for row in conversations:
            try:
                key = workspace_key(row["project_dir"])
            except ValueError:
                continue
            item = grouped.setdefault(
                key,
                {
                    "workspace_key": key,
                    "project_dir": row["project_dir"],
                    "canonical_path": canonical_workspace(row["project_dir"]),
                    "conversation_ids": [],
                    "conversation_count": 0,
                    "message_count": 0,
                    "updated_at": 0,
                    "titles": [],
                },
            )
            item["conversation_ids"].append(int(row["conversation_id"]))
            item["conversation_count"] += 1
            item["message_count"] += int(row.get("message_count") or 0)
            item["updated_at"] = max(
                float(item["updated_at"]), float(row.get("updated_at") or 0)
            )
            if len(item["titles"]) < 4:
                item["titles"].append(row.get("conversation_title") or "Untitled")
        policies = {
            row["workspace_key"]: row["policy"]
            for row in await asyncio.to_thread(index.policies)
        }
        for key, item in grouped.items():
            item["policy"] = policies.get(key, "excluded")
        return sorted(grouped.values(), key=lambda row: row["updated_at"], reverse=True)

    async def _sync_search_workspaces(keys: list[str]) -> list[dict]:
        catalog = {row["workspace_key"]: row for row in await _search_workspace_catalog()}
        missing = [key for key in keys if key not in catalog]
        if missing:
            raise HTTPException(
                404, f"Unknown workspace key(s): {', '.join(missing[:3])}"
            )
        try:
            await SearchService(
                search_index_fn(), search_source_id_fn(), keys, local=True
            ).sync()
        except SearchPolicyError as exc:
            raise HTTPException(409, str(exc)) from exc
        return [catalog[key] for key in dict.fromkeys(keys)]

    def _search_chat() -> SearchChat:
        return SearchChat(search_index_fn(), search_source_id_fn())

    async def _history_service(request: Request) -> tuple[SearchService, object]:
        index = search_index_fn()
        source_id = search_source_id_fn()
        scope = resolve_scope(request.headers.get("x-loom-history", ""))
        same_source = scope is not None and scope.source_id == source_id
        if not scope or not same_source:
            raise HTTPException(
                403,
                "History capability is missing, expired or belongs to another Loom database",
            )
        conv = await database.get_conversation(scope.conversation_id)
        if not conv or conv.get("backstage_parent_id") or conv.get("nrol_operator"):
            raise HTTPException(403, "History is unavailable to this role")
        assigned_dir = conv.get("project_dir")
        if scope.run_id and not scope.run_id.startswith("gen:"):
            run = await database.get_agent_run(scope.run_id.removeprefix("agent:"))
            if (
                not run
                or run["conversation_id"] != scope.conversation_id
                or run["status"] != "running"
            ):
                raise HTTPException(403, "History run is no longer active")
            assigned_dir = run["project_dir"]
        assigned = bool(
            assigned_dir and workspace_key(assigned_dir) == scope.workspace_key
        )
        policy_name = index.policy_for(assigned_dir) if assigned else "excluded"
        policy = {"cloud": Policy.CLOUD, "sensitive": Policy.SENSITIVE}.get(
            policy_name, Policy.EXCLUDED
        )
        if not may_read(
            active=True,
            assigned=assigned,
            same_source=same_source,
            policy=policy,
            local=scope.local,
        ):
            if not assigned:
                detail = (
                    f"History scope changed since this run started (assigned={assigned_dir!r}). "
                    "Tell the user why it was blocked: history search is scoped to the original "
                    "workspace and cannot be widened."
                )
            elif policy is Policy.EXCLUDED:
                detail = (
                    f"Search Space policy for '{assigned_dir}' is 'excluded' (the default for "
                    "unclassified folders). Tell the user why it was blocked and that they can "
                    f"open Search Space -> Search scope and set '{assigned_dir}' to "
                    "'Cloud search' (or 'Sensitive · local only' for local models)."
                )
            elif policy is Policy.SENSITIVE and not scope.local:
                detail = (
                    f"Search Space policy for '{assigned_dir}' is 'sensitive' (local-only), "
                    "and this run is using a cloud agent. Tell the user why it was blocked: "
                    "either switch to a local agent/model or set "
                    f"'{assigned_dir}' to 'Cloud search' in Search Space -> Search scope."
                )
            else:
                detail = (
                    "History scope is excluded, changed, or requires a local agent. "
                    "Tell the user why it was blocked."
                )
            raise HTTPException(403, detail)
        return (
            SearchService(
                index, source_id, [scope.workspace_key], local=scope.local
            ),
            scope,
        )

    def _history_origin(request: Request, scope) -> str:
        # Prefer the actual browser connection which launched this run. This gives
        # remote users their Tailscale URL rather than an MCP loopback URL.
        websocket = (
            find_client_websocket_fn(scope.conversation_id, scope.client_instance_id)
            if scope.client_instance_id
            else None
        )
        if websocket is not None:
            url = urlsplit(str(websocket.url))
            return f"{'https' if url.scheme == 'wss' else 'http'}://{url.netloc}"
        public = os.environ.get("LOOM_PUBLIC_URL", "").strip().rstrip("/")
        if public.startswith(("https://", "http://")):
            return public
        return str(request.base_url).rstrip("/")

    @router.get("/api/search")
    async def api_search(q: str = ""):
        if len(q) < 2:
            return []
        return await database.search_conversations(q)

    @router.post("/api/search-space/sessions")
    async def api_search_session_create(data: dict = Body(...)):
        keys = data.get("workspace_keys")
        if (
            not isinstance(keys, list)
            or not 1 <= len(keys) <= 32
            or not all(isinstance(k, str) for k in keys)
        ):
            raise HTTPException(400, "Select at least one workspace")
        await _sync_search_workspaces(keys)
        return _search_chat().create(list(dict.fromkeys(keys)))

    @router.get("/api/search-space/sessions/{session_id}")
    async def api_search_session_get(session_id: str):
        session = _search_chat().get(session_id)
        if not session:
            raise HTTPException(
                404, "Search conversation no longer exists or has expired"
            )
        try:
            SearchOperator(
                search_index_fn(), source_id=search_source_id_fn()
            ).plan(session["workspace_keys"])
        except SearchPolicyError as exc:
            raise HTTPException(409, str(exc)) from exc
        return session

    @router.get("/api/search-space/sessions")
    async def api_search_sessions_list():
        return []

    @router.post("/api/search-space/sessions/{session_id}/messages")
    async def api_search_session_ask(session_id: str, data: dict = Body(...)):
        try:
            return await _search_chat().ask(session_id, data.get("question"))
        except SearchPolicyError as exc:
            raise HTTPException(409, str(exc)) from exc
        except SearchBackendUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.delete("/api/search-space/sessions/{session_id}")
    async def api_search_session_delete(session_id: str):
        _search_chat().delete(session_id)
        return {"deleted": True}

    @router.post("/api/history/{tool}")
    async def api_history_tool(tool: str, request: Request, data: dict = Body(...)):
        service, scope = await _history_service(request)
        try:
            result = await service.call(tool, data)
            # Recheck the capability and assignment after asynchronous retrieval.
            await _history_service(request)
        except SearchPolicyError as exc:
            raise HTTPException(403, str(exc)) from exc
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, str(exc)) from exc
        origin = _history_origin(request, scope)

        def links(value):
            if isinstance(value, dict):
                return {
                    key: origin + item
                    if key == "url"
                    and isinstance(item, str)
                    and item.startswith("/?conversation=")
                    else links(item)
                    for key, item in value.items()
                }
            if isinstance(value, list):
                return [links(item) for item in value]
            return value

        return links(result)

    @router.get("/api/search-space/workspaces")
    async def api_search_space_workspaces():
        return await _search_workspace_catalog()

    @router.post("/api/search-space/branches")
    async def api_search_space_branches(data: dict = Body(...)):
        keys = data.get("workspace_keys", [])
        query = data.get("query", "")
        if (
            not isinstance(keys, list)
            or not all(isinstance(key, str) for key in keys)
            or not isinstance(query, str)
            or len(query) > 200
        ):
            raise HTTPException(status_code=400, detail="Invalid branch search")
        selected = set(keys)
        conversation_ids = [
            conv_id
            for workspace in await _search_workspace_catalog()
            if workspace["workspace_key"] in selected
            and workspace["policy"] != "excluded"
            for conv_id in workspace["conversation_ids"]
        ]
        return await database.find_workspace_branches(conversation_ids, query.strip())

    @router.put("/api/search-space/workspaces/policy")
    async def api_search_space_policy(data: dict = Body(...)):
        project_dir = str(data.get("project_dir") or "").strip()
        policy = str(data.get("policy") or "").strip().lower()
        catalog = await _search_workspace_catalog()
        known = {row["workspace_key"]: row for row in catalog}
        try:
            key = workspace_key(project_dir)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if key not in known:
            raise HTTPException(404, "Workspace is not used by a Loom conversation")
        try:
            result = await asyncio.to_thread(
                search_index_fn().set_policy, known[key]["project_dir"], policy
            )
            if policy == "excluded":
                _search_chat().discard_workspace(key)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return result

    @router.post("/api/search-space/index")
    async def api_search_space_index(data: dict = Body(...)):
        keys = data.get("workspace_keys") or []
        if not isinstance(keys, list) or not keys:
            raise HTTPException(400, "workspace_keys must be a non-empty list")
        return {"workspaces": await _sync_search_workspaces([str(key) for key in keys])}

    @router.post("/api/search-space/query")
    async def api_search_space_query(data: dict = Body(...)):
        question = str(data.get("question") or "").strip()
        keys = data.get("workspace_keys") or []
        if len(question) < 2 or not isinstance(keys, list) or not keys:
            raise HTTPException(
                400, "A question and at least one workspace are required"
            )
        normalized = [str(key) for key in keys]
        await _sync_search_workspaces(normalized)
        operator = SearchOperator(
            search_index_fn(), source_id=search_source_id_fn()
        )
        try:
            return await operator.ask(
                question, normalized, limit=int(data.get("limit") or 24)
            )
        except SearchPolicyError as exc:
            raise HTTPException(409, str(exc)) from exc
        except SearchBackendUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.post("/api/search-space/retrieve")
    async def api_search_space_retrieve(data: dict = Body(...)):
        query = str(data.get("query") or "").strip()
        keys = data.get("workspace_keys") or []
        if len(query) < 2 or not isinstance(keys, list) or not keys:
            raise HTTPException(
                400, "A query and at least one workspace are required"
            )
        normalized = [str(key) for key in keys]
        await _sync_search_workspaces(normalized)
        try:
            plan = SearchOperator(
                search_index_fn(), source_id=search_source_id_fn()
            ).plan(normalized)
        except SearchPolicyError as exc:
            raise HTTPException(409, str(exc)) from exc
        matches = await asyncio.to_thread(
            search_index_fn().search,
            [query],
            normalized,
            int(data.get("limit") or 24),
            search_source_id_fn(),
        )
        return {**plan, "sources": matches}

    @router.get("/api/conversations/{conv_id}/search")
    async def api_search_conversation(conv_id: int, q: str = ""):
        if len(q) < 2:
            return []
        return await database.search_conversation_messages(conv_id, q)

    router._search_workspace_catalog = _search_workspace_catalog
    router._sync_search_workspaces = _sync_search_workspaces
    router._search_chat = _search_chat
    router._history_service = _history_service
    router._history_origin = _history_origin
    return router
