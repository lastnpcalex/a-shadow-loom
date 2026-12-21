"""Admin HTTP routes for the shared secrets vault and loopback-only blind broker."""

from __future__ import annotations

import asyncio
from typing import Callable

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import JSONResponse

from exo.core import secret_vault
from exo.core.secret_vault import SecretVaultError


def _no_store(data: dict | list, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})


def create_admin_secrets_router(
    *,
    instances: Callable[[], dict],
    get_instance: Callable,
) -> APIRouter:
    """Mount Admin human CRUD/reveal routes and loopback relay broker endpoints."""
    router = APIRouter()

    # ── Human Admin UI routes (protected by AdminGate) ──

    @router.get("/api/secrets")
    async def api_list_secrets():
        items = await asyncio.to_thread(secret_vault.list_metadata)
        protection = await asyncio.to_thread(secret_vault.key_protection_status)
        return _no_store({"cipher": "AES-256-GCM", "key_protection": protection, "secrets": items})

    @router.get("/api/secrets/broker-status")
    async def api_isolated_broker_status():
        from exo.secrets_broker import client as isolated_client
        return _no_store(await asyncio.to_thread(isolated_client.broker_health))

    @router.get("/api/secrets/trees")
    async def api_list_secret_trees():
        """Fetch unique repo paths and conversation trees from reachable Main instance(s)."""
        trees = []
        repos = []
        seen_trees = set()
        seen_repos = set()
        for inst_name, info in instances().items():
            port = info.get("port")
            if not port:
                continue
            try:
                resp = await get_instance(int(port), "/api/conversations", timeout=2.5)
                if resp.status_code != 200:
                    continue
                rows = resp.json()
                if not isinstance(rows, list):
                    continue
                for row in rows:
                    cid = row.get("id")
                    project_dir = str(row.get("project_dir") or "").strip()
                    if project_dir:
                        norm = secret_vault.normalize_repo_path(project_dir)
                        if norm not in seen_repos:
                            seen_repos.add(norm)
                            repos.append(project_dir)
                    if cid is None:
                        continue
                    key = (inst_name, int(cid))
                    if key in seen_trees:
                        continue
                    seen_trees.add(key)
                    trees.append({
                        "instance": inst_name,
                        "id": int(cid),
                        "title": str(row.get("title") or f"Conversation {cid}")[:120],
                        "project_dir": project_dir[:160],
                    })
            except Exception:
                continue
        trees.sort(key=lambda r: r["id"], reverse=True)
        repos.sort(key=lambda p: p.lower())
        return _no_store({"trees": trees, "repos": repos})

    @router.get("/api/secrets/{name}/reveal")
    async def api_reveal_secret(name: str):
        try:
            entry = await asyncio.to_thread(secret_vault.reveal_secret, name)
        except SecretVaultError as exc:
            raise HTTPException(404 if "not found" in str(exc).lower() else 400, str(exc)) from None
        return _no_store(entry)

    @router.post("/api/secrets")
    async def api_create_secret(payload: dict = Body(...)):
        try:
            entry = await asyncio.to_thread(
                secret_vault.upsert_secret,
                name=payload.get("name", ""),
                value=payload.get("value"),
                description=payload.get("description", ""),
                kind=payload.get("kind", "env"),
                scope=payload.get("scope", "wide"),
                allowed_repos=payload.get("allowed_repos"),
                allowed_trees=payload.get("allowed_trees"),
                allowed_commands=payload.get("allowed_commands"),
                allowed_hosts=payload.get("allowed_hosts"),
                allow_create=True,
            )
        except SecretVaultError as exc:
            raise HTTPException(400, str(exc)) from None
        return _no_store(entry, status=201)

    @router.put("/api/secrets/{name}")
    async def api_update_secret(name: str, payload: dict = Body(...)):
        try:
            entry = await asyncio.to_thread(
                secret_vault.upsert_secret,
                name=name,
                value=payload.get("value"),
                description=payload.get("description", ""),
                kind=payload.get("kind", "env"),
                scope=payload.get("scope", "wide"),
                allowed_repos=payload.get("allowed_repos"),
                allowed_trees=payload.get("allowed_trees"),
                allowed_commands=payload.get("allowed_commands"),
                allowed_hosts=payload.get("allowed_hosts"),
                allow_create=False,
            )
        except SecretVaultError as exc:
            raise HTTPException(404 if "not found" in str(exc).lower() else 400, str(exc)) from None
        return _no_store(entry)

    @router.delete("/api/secrets/{name}")
    async def api_delete_secret(name: str):
        try:
            deleted = await asyncio.to_thread(secret_vault.delete_secret, name)
        except SecretVaultError as exc:
            raise HTTPException(400, str(exc)) from None
        if not deleted:
            raise HTTPException(404, f"Secret '{name}' not found")
        return _no_store({"deleted": True, "name": name.strip().upper()})

    # ── Loopback-only relay endpoints (authenticated by x-loom-relay in AdminGate) ──

    @router.post("/internal/secrets/list")
    async def internal_list_secrets(payload: dict = Body(...)):
        conv_id = payload.get("conversation_id")
        is_local = bool(payload.get("is_local", False))
        workspace_dir = payload.get("cwd") or None
        try:
            cid = int(conv_id) if conv_id is not None else None
        except (TypeError, ValueError):
            raise HTTPException(400, "Invalid conversation_id") from None
        items = await asyncio.to_thread(
            secret_vault.list_for_agent,
            conversation_id=cid,
            is_local=is_local,
            workspace_dir=workspace_dir,
        )
        return _no_store({"secrets": items})

    @router.post("/internal/secrets/exec")
    async def internal_exec_with_secrets(payload: dict = Body(...)):
        conv_id = payload.get("conversation_id")
        is_local = bool(payload.get("is_local", False))
        try:
            cid = int(conv_id) if conv_id is not None else None
        except (TypeError, ValueError):
            raise HTTPException(400, "Invalid conversation_id") from None
        try:
            result = await asyncio.to_thread(
                secret_vault.exec_with_secrets,
                conversation_id=cid,
                is_local=is_local,
                argv=payload.get("command"),
                secret_map=payload.get("secret_names"),
                cwd=payload.get("cwd"),
                timeout_sec=payload.get("timeout_sec", 60),
            )
        except SecretVaultError as exc:
            msg = str(exc).lower()
            status = 403 if ("not authorized" in msg or "not allowed" in msg) else 400
            raise HTTPException(status, str(exc)) from None
        return _no_store(result)

    return router
