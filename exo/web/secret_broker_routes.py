"""Main-server loopback broker for in-process Admin vault and isolated `exo-secrets` broker."""

from __future__ import annotations

import os
import shlex
import uuid
from pathlib import Path
from typing import Callable

import httpx
from fastapi import APIRouter, Body, HTTPException, Request

from exo.permissions import cc_hook as cc_hook_mod
from exo.secrets_broker import client as isolated_client


def _is_local_model(model: str | None) -> bool:
    raw = str(model or "").strip().lower()
    if not raw:
        return False
    if raw.startswith(("local:", "dream:", "goose:llama:", "goose:auto:llama:")):
        return True
    if raw.endswith((".gguf", "@llama-server")):
        return True
    return False


def create_secret_broker_router(
    *,
    database_fn: Callable,
    loom_auth_fn: Callable,
    get_supervisor_fn: Callable,
    cc_hook_deps_fn: Callable | None = None,
) -> APIRouter:
    """Expose agent-facing metadata listing, legacy approval-gated exec, and isolated submit/poll."""
    router = APIRouter()

    def _admin_port() -> int:
        try:
            return int(os.getenv("ADMIN_PORT", "3002"))
        except (TypeError, ValueError):
            return 3002

    def _require_loopback(request: Request) -> None:
        peer = (request.client.host if request.client else "") or ""
        if not loom_auth_fn().is_loopback(peer):
            raise HTTPException(403, "Secret broker is loopback-only")

    async def _resolve_locality(conv_id: int, run_id: str | None) -> tuple[bool, str | None]:
        db = database_fn()
        conv = await db.get_conversation(conv_id)
        if not conv:
            raise HTTPException(404, "Conversation not found")
        cwd = str(Path(conv.get("project_dir") or ".").expanduser().resolve(strict=False))
        is_local = False
        if run_id:
            sup = get_supervisor_fn()
            if sup is not None:
                try:
                    run = await sup.get_run(run_id)
                except Exception:
                    run = None
                if run and int(run.get("conversation_id") or 0) == conv_id:
                    model = run.get("effective_model") or run.get("requested_model") or ""
                    harness = str(run.get("effective_harness") or run.get("requested_harness") or "").lower()
                    is_local = _is_local_model(model) or harness == "local"
                    return is_local, cwd
        mode = str(conv.get("mode") or "").lower()
        model = str(conv.get("cc_model") or conv.get("model") or "")
        is_local = mode in {"local", "braid", "weave"} or _is_local_model(model)
        return is_local, cwd

    async def _require_human_approval(
        *,
        conv_id: int,
        run_id: str | None,
        cwd: str | None,
        argv: list[str],
        secret_map: dict[str, str],
    ) -> None:
        if cc_hook_deps_fn is None:
            raise HTTPException(403, "Secret execution requires the Loom permission bridge")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
            raise HTTPException(400, "command must be a non-empty list of non-empty strings")
        if not isinstance(secret_map, dict) or not secret_map:
            raise HTTPException(400, "secret_names must be a non-empty mapping of ENV_VAR -> SECRET_NAME")
        secret_names = sorted({str(v).strip().upper() for v in secret_map.values() if str(v).strip()})
        env_vars = sorted(str(k).strip() for k in secret_map.keys() if str(k).strip())
        preview = shlex.join(argv) if os.name != "nt" else " ".join(argv)
        req = {
            "request_id": f"secret-{uuid.uuid4().hex[:16]}",
            "loom_conv_id": conv_id,
            "agent_run_id": run_id or "",
            "tool_name": "run_with_secrets",
            "tool_input": {
                "command": preview,
                "secret_names": secret_names,
                "env_vars": env_vars,
            },
            "cwd": cwd or "",
            "permission_source": "loom_secret_broker",
        }
        decision = await cc_hook_mod.run_cc_permission_hook(req, deps=cc_hook_deps_fn())
        if not decision.get("allow"):
            msg = decision.get("message") or decision.get("feedback") or "Denied by Loom permission bridge"
            raise HTTPException(403, msg)

    async def _relay(path: str, body: dict, *, timeout: float) -> dict:
        port = _admin_port()
        headers = loom_auth_fn().relay_headers()
        from exo.paths import ROOT
        has_ssl = (ROOT / "certs" / "cert.pem").is_file() and (ROOT / "certs" / "key.pem").is_file()
        schemes = ("https",) if has_ssl else ("http",)
        last_err: Exception | None = None
        for scheme in schemes:
            try:
                async with httpx.AsyncClient(timeout=timeout, verify=False, headers=headers) as client:  # pqc-allow: loopback self-signed local relay
                    resp = await client.post(f"{scheme}://127.0.0.1:{port}{path}", json=body)
                if resp.status_code >= 400:
                    try:
                        detail = resp.json().get("detail") or resp.json().get("error")
                    except Exception:
                        detail = resp.text[:300]
                    raise HTTPException(resp.status_code, detail or "Secret broker rejected request")
                return resp.json()
            except HTTPException:
                raise
            except Exception as exc:
                last_err = exc
                continue
        raise HTTPException(503, f"Admin secret vault unavailable: {last_err}")

    # ── Existing Admin-vault endpoints (optional fallback) ──

    @router.post("/api/secrets/list")
    async def api_list_available_secrets(request: Request, payload: dict = Body(...)):
        _require_loopback(request)
        try:
            conv_id = int(payload.get("conv_id"))
        except (TypeError, ValueError):
            raise HTTPException(400, "conv_id is required") from None
        run_id = payload.get("run_id") or None
        is_local, cwd = await _resolve_locality(conv_id, run_id)
        return await _relay(
            "/internal/secrets/list",
            {"conversation_id": conv_id, "is_local": is_local, "cwd": cwd},
            timeout=10.0,
        )

    @router.post("/api/secrets/exec")
    async def api_exec_with_secrets(request: Request, payload: dict = Body(...)):
        _require_loopback(request)
        try:
            conv_id = int(payload.get("conv_id"))
        except (TypeError, ValueError):
            raise HTTPException(400, "conv_id is required") from None
        run_id = payload.get("run_id") or None
        is_local, cwd = await _resolve_locality(conv_id, run_id)
        argv = payload.get("command")
        secret_map = payload.get("secret_names")
        await _require_human_approval(
            conv_id=conv_id,
            run_id=run_id,
            cwd=cwd,
            argv=argv,
            secret_map=secret_map,
        )
        timeout_sec = max(1, min(int(payload.get("timeout_sec") or 60), 300))
        return await _relay(
            "/internal/secrets/exec",
            {
                "conversation_id": conv_id,
                "is_local": is_local,
                "command": argv,
                "secret_names": secret_map,
                "cwd": cwd,
                "timeout_sec": timeout_sec,
            },
            timeout=float(timeout_sec) + 15.0,
        )

    # ── Isolated `exo-secrets` broker endpoints (submit & poll ONLY — NO approve!) ──

    @router.get("/api/broker-client/status")
    async def api_broker_status(request: Request):
        _require_loopback(request)
        return isolated_client.broker_health()

    @router.get("/api/broker-client/aliases")
    async def api_broker_aliases(request: Request):
        _require_loopback(request)
        try:
            return isolated_client.list_broker_ssh_aliases()
        except isolated_client.BrokerClientError as exc:
            raise HTTPException(503, str(exc)) from None

    @router.post("/api/broker-client/http")
    async def api_broker_submit_http(request: Request, payload: dict = Body(...)):
        _require_loopback(request)
        is_local = False
        conv_raw = payload.get("conv_id")
        if conv_raw is not None:
            try:
                is_local, _ = await _resolve_locality(int(conv_raw), payload.get("run_id") or None)
            except Exception:
                is_local = False
        try:
            return isolated_client.submit_request("http", {
                "secret_name": payload.get("secret_name"),
                "method": payload.get("method", "GET"),
                "url": payload.get("url"),
                "headers": payload.get("headers") or {},
                "body": payload.get("body"),
                "auth_mode": payload.get("auth_mode", "bearer"),
                "is_local": is_local,
                "timeout_sec": payload.get("timeout_sec", 30),
            })
        except isolated_client.BrokerClientError as exc:
            raise HTTPException(400, str(exc)) from None

    @router.post("/api/broker-client/ssh")
    async def api_broker_submit_ssh(request: Request, payload: dict = Body(...)):
        _require_loopback(request)
        try:
            return isolated_client.submit_request("ssh", {
                "host_alias": payload.get("host_alias"),
                "remote_command": payload.get("remote_command"),
                "timeout_sec": payload.get("timeout_sec", 60),
            })
        except isolated_client.BrokerClientError as exc:
            raise HTTPException(400, str(exc)) from None

    @router.post("/api/broker-client/poll")
    async def api_broker_poll(request: Request, payload: dict = Body(...)):
        _require_loopback(request)
        req_id = str(payload.get("request_id") or "")
        poll_token = str(payload.get("poll_token") or "")
        try:
            return isolated_client.poll_request(req_id, poll_token)
        except isolated_client.BrokerClientError as exc:
            raise HTTPException(403 if "token" in str(exc).lower() else 400, str(exc)) from None

    return router
