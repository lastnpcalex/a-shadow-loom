"""Lightweight admin/status server for Loom instances.

Runs on its own port (default 3002) and provides:
  - Status dashboard showing all Loom instances
  - Graceful shutdown for any instance
  - Restart capability (stop + relaunch)
  - Admin tools: auth refresh, VRAM cleanup, etc.

Usage:
    python admin_server.py                  # port 3002
    ADMIN_PORT=3003 python admin_server.py  # custom port
"""

import asyncio
import contextvars
import importlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from exo.core.asyncio_compat import (
    install_windows_accept_retry,
    install_windows_transport_cleanup,
)

install_windows_transport_cleanup()
install_windows_accept_retry()

from fastapi import Body, FastAPI, Request, WebSocket
from fastapi.responses import HTMLResponse, JSONResponse, Response
import uvicorn
import httpx
import io
from exo.extensions.managed_extensions import ExtensionError, ExtensionRegistry
from exo.web import loom_auth
from exo.web import admin_auth, admin_backups, admin_claude_auth, admin_classroom, admin_database, admin_diagnostics, admin_dream, admin_terminal
from exo.web import admin_dashboard, admin_extensions, admin_llama, admin_secrets, admin_sidecar_process, admin_processes, admin_settings, admin_status, admin_supervision, admin_usage
from exo.web import loom_instances
from exo.validation.acceptance_status import evaluate_acceptance, read_published_report, source_identity


def _run_subprocess(cmd, **kwargs):
    """Wrapper around subprocess.run that suppresses console windows on Windows."""
    if sys.platform == "win32":
        kwargs.setdefault("creationflags", getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    return subprocess.run(cmd, **kwargs)

# Import the same Config the main server uses, so admin spawns Llama Server
# with whatever the operator has saved in config.json. Falls back gracefully
# if the import fails (admin still works, just without config-driven tuning).
try:
    from exo.core.config import config as _loom_config
except Exception as _cfg_err:
    print(f"[ADMIN] Could not import Loom config ({_cfg_err}); using env-only defaults")
    _loom_config = None


ADMIN_PORT = int(os.getenv("ADMIN_PORT", "3002"))

# Known Loom instances to monitor
INSTANCES = {
    "main": {"port": 3000, "label": "Main Loom", "db": "loom.db"},
    "test": {"port": 3001, "label": "Test Server", "db": "loom_test.db"},
}
INSTANCES.update(loom_instances.read_registry())


async def _relay_to_main(path: str, *, method: str = "POST", timeout: float = 3.0) -> dict | None:
    """Relay an HTTP call to the MAIN Loom server process.

    The admin_server is a separate process from the main server, so it can't see
    the main server's in-memory _RUNTIMES (hermes_client.py:917). The
    attendant-clear-on-model-stop binding + the Hermes-management panel both
    relay through here. Best-effort: returns None on any failure (the model stop
    itself must NOT be blocked by a relay hiccup). Tries HTTPS first (main uses
    SSL) then HTTP, mirroring check_instance at admin_server.py:164.

    Port resolution: main reads its port from LOOM_PORT (config.py:102, default
    3000). The INSTANCES table hardcodes 3000, so if main is running on a
    non-default LOOM_PORT the relay would silently miss the _RUNTIMES owner.
    Prefer LOOM_PORT env, then INSTANCES, then 3000.
    """
    try:
        port = int(os.getenv("LOOM_PORT", "") or INSTANCES["main"]["port"])
    except (ValueError, TypeError):
        port = 3000
    for scheme in ("https", "http"):
        try:
            async with httpx.AsyncClient(timeout=timeout, verify=False,  # pqc-allow: loopback self-signed local relay
                                         headers=loom_auth.relay_headers()) as client:
                if method == "POST":
                    resp = await client.post(f"{scheme}://localhost:{port}{path}")
                else:
                    resp = await client.get(f"{scheme}://localhost:{port}{path}")
                if resp.status_code < 500:
                    try:
                        return resp.json()
                    except Exception:
                        return {"status": "ok", "http_status": resp.status_code}
        except Exception:
            continue
    return None


def _load_initial_main_db():
    try:
        config_path = Path(__file__).parent / "config.json"
        if config_path.is_file():
            with open(config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if "db_path" in data and data["db_path"]:
                    INSTANCES["main"]["db"] = data["db_path"]
    except Exception:
        pass


_load_initial_main_db()

_server_ref: list = []
# Track child processes we've launched (for restart)
_child_procs: dict[str, subprocess.Popen] = {}
_extension_registry = ExtensionRegistry()
_extension_locks: dict[str, asyncio.Lock] = {}

@asynccontextmanager
async def _admin_lifespan(app):
    _backup_service.start_scheduler()
    try:
        yield
    finally:
        # Stops scheduling only; a running Backrest stays up like other sidecars.
        await _backup_service.close()
        await _dream_service.close()
        await _claude_auth_service.close()


app = FastAPI(title="EXO: Admin", lifespan=_admin_lifespan)


def _extension_lock(extension_id: str) -> asyncio.Lock:
    lock = _extension_locks.get(extension_id)
    if lock is None:
        lock = asyncio.Lock()
        _extension_locks[extension_id] = lock
    return lock


# The main Loom UI (https://host:3000) calls admin endpoints straight from the
# browser (e.g. Settings -> Apply & Restart llama-server). Without CORS headers
# the POST still executes but the browser can't read the response, so the UI
# reported "error contacting admin" for actions that actually succeeded.
from fastapi.middleware.cors import CORSMiddleware


# Exact instance/Admin process lifetime has one state owner.
_process_service = admin_processes.AdminProcessService(
    instances=lambda: INSTANCES, child_procs=lambda: _child_procs,
    server_ref=lambda: _server_ref, admin_port=lambda: ADMIN_PORT,
    extension_registry=lambda: _extension_registry,
    get_instance=lambda *args, **kwargs: _get_instance(*args, **kwargs),
    post_instance=lambda *args, **kwargs: _post_instance(*args, **kwargs),
)
_ProcessInspectionError = admin_processes._ProcessInspectionError
_InstanceProcessDiscovery = admin_processes._InstanceProcessDiscovery
_admin_port_is_free = _process_service._admin_port_is_free
_admin_restart_status = _process_service._admin_restart_status
_assert_safe_lifecycle_target = _process_service._assert_safe_lifecycle_target
_collect_instance_processes = _process_service._collect_instance_processes
_force_terminate_process_trees = _process_service._force_terminate_process_trees
_identity_alive = _process_service._identity_alive
_instance_db_path = _process_service._instance_db_path
_instance_lifecycle_lock = _process_service._instance_lifecycle_lock
_process_identity = _process_service._process_identity
_run_admin_restart_helper = _process_service._run_admin_restart_helper
_start_instance_locked = _process_service._start_instance_locked
_stop_instance_and_verify = _process_service._stop_instance_and_verify
_terminate_exact_process = _process_service._terminate_exact_process
_wait_for_identity_exit_blocking = _process_service._wait_for_identity_exit_blocking
_wait_for_instance_exit = _process_service._wait_for_instance_exit
action_restart = _process_service.action_restart
action_shutdown = _process_service.action_shutdown
action_start = _process_service.action_start
admin_restart = _process_service.admin_restart
admin_shutdown = _process_service.admin_shutdown
check_instance = _process_service.check_instance
app.include_router(_process_service.router())


_CORS_REQUEST_HOST = contextvars.ContextVar("admin_cors_request_host", default=None)


class InstanceCORSMiddleware(CORSMiddleware):
    """Admit only Loom instance pages served from the host this request targets."""

    async def __call__(self, scope, receive, send):
        host = None
        if scope.get("type") == "http":
            raw = dict(scope.get("headers") or []).get(b"host", b"").decode("latin-1")
            from urllib.parse import urlsplit
            try:
                host = urlsplit(f"//{raw}").hostname if raw else None
            except ValueError:
                host = None
        token = _CORS_REQUEST_HOST.set(host)
        try:
            await super().__call__(scope, receive, send)
        finally:
            _CORS_REQUEST_HOST.reset(token)

    def is_allowed_origin(self, origin):
        from urllib.parse import urlsplit
        try:
            parsed = urlsplit(origin)
            request_host = _CORS_REQUEST_HOST.get()
            return (parsed.scheme in {"https", "http"} and bool(parsed.hostname)
                    and not parsed.username and not parsed.password
                    # Same host only: a foreign site on an instance port is not Loom.
                    and request_host is not None
                    and parsed.hostname.casefold() == request_host.casefold()
                    and parsed.port in ({int(p) for p in _CORS_PORTS} | {int(i["port"]) for i in INSTANCES.values()}))
        except ValueError:
            return False
# Only Loom instance pages (same host, instance ports) may call the admin API,
# and they must send the independent Admin cookie (credentials: 'include').
_CORS_PORTS = sorted({str(info["port"]) for info in INSTANCES.values()}
                     | {os.getenv("LOOM_PORT", "3000")})
app.add_middleware(
    InstanceCORSMiddleware,
    allow_origin_regex=rf"^https?://[^/:]+:({'|'.join(_CORS_PORTS)})$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# Installed after CORS so it is the outermost layer: network gate first, then
# independent password + TOTP sessions for every admin route.
admin_auth.install(app, instance_ports=lambda: {int(p) for p in _CORS_PORTS} | {i["port"] for i in INSTANCES.values()})


# ---------------------------------------------------------------------------
# Admin tools — each returns {status, output} JSON
# ---------------------------------------------------------------------------

# Claude OAuth tools own their pending process and reader.
_claude_auth_service = admin_claude_auth.ClaudeAuthService(
    run_subprocess=lambda *args, **kwargs: _run_subprocess(*args, **kwargs),
)
app.include_router(_claude_auth_service.router())
tool_auth_status = _claude_auth_service.tool_auth_status
tool_auth_refresh = _claude_auth_service.tool_auth_refresh
tool_auth_login_status = _claude_auth_service.tool_auth_login_status
tool_auth_submit_code = _claude_auth_service.tool_auth_submit_code


# Llama planning and process controls share one owner; config/registry remain live.
_sidecar_launcher = admin_sidecar_process.SidecarLauncher(reload_config=lambda: _reload_config())
_llama_service = admin_llama.LlamaService(
    config=lambda: _loom_config, child_procs=lambda: _child_procs,
    run_subprocess=lambda *args, **kwargs: _run_subprocess(*args, **kwargs),
    spawn=lambda *args, **kwargs: _spawn_detached(*args, **kwargs),
)
_reload_config = _llama_service.reload_config
_get_llama_port = _llama_service.port
_spawn_detached = _sidecar_launcher.spawn
app.include_router(_llama_service.router())
tool_clear_vram = _llama_service.tool_clear_vram
tool_llama_status = _llama_service.tool_llama_status
tool_llama_models = _llama_service.tool_llama_models
api_llama_models = _llama_service.api_llama_models
tool_llama_start = _llama_service.tool_llama_start
tool_llama_stop = _llama_service.tool_llama_stop
tool_llama_restart = _llama_service.tool_llama_restart
tool_llama_unload = _llama_service.tool_llama_unload
tool_llama_reload = _llama_service.tool_llama_reload


# Service owners retain their state; the entry point composes the existing routes.
_dream_service = admin_dream.DreamService(
    config=lambda: _loom_config, child_procs=lambda: _child_procs,
    run_subprocess=lambda *args, **kwargs: _run_subprocess(*args, **kwargs),
    spawn=lambda *args, **kwargs: _spawn_detached(*args, **kwargs),
    llama_port=lambda: _get_llama_port(),
)
_classroom_service = admin_classroom.ClassroomService()
_diagnostics_service = admin_diagnostics.DiagnosticsService(
    run_subprocess=lambda *args, **kwargs: _run_subprocess(*args, **kwargs),
)
_terminal_service = admin_terminal.TerminalService(
    child_procs=lambda: _child_procs,
    run_subprocess=lambda *args, **kwargs: _run_subprocess(*args, **kwargs),
)
TTYD_PORT = _terminal_service.port
TTYD_HOST = _terminal_service.host
app.include_router(_dream_service.router())
tool_dream_start = _dream_service.tool_dream_start
tool_dream_restart = _dream_service.tool_dream_restart
tool_dream_stop = _dream_service.tool_dream_stop
tool_dream_unload = _dream_service.tool_dream_unload
tool_dream_flush_ram = _dream_service.tool_dream_flush_ram
api_dream_models = _dream_service.api_dream_models
api_memory_services = _dream_service.api_memory_services
tool_dream_status = _dream_service.tool_dream_status
app.include_router(_classroom_service.router())
tool_classroom_services_status = _classroom_service.tool_classroom_services_status
tool_classroom_services_action = _classroom_service.tool_classroom_services_action
tool_classroom_tunnel_provision = _classroom_service.tool_classroom_tunnel_provision
app.include_router(_diagnostics_service.router())
tool_disk_usage = _diagnostics_service.tool_disk_usage
tool_system_specs = _diagnostics_service.tool_system_specs
app.include_router(_terminal_service.router())
# Optional Backrest backups: one machine-level coordinator for every instance.
_backup_service = admin_backups.BackupService(
    list_instances=lambda: INSTANCES,
    get_instance=lambda port, path, **kw: _get_instance(port, path, **kw),
)
app.include_router(_backup_service.router())
terminal_ws = _terminal_service.terminal_ws
api_ttyd_status = _terminal_service.api_ttyd_status
tool_ttyd_start = _terminal_service.tool_ttyd_start
tool_ttyd_stop = _terminal_service.tool_ttyd_stop


# ---------------------------------------------------------------------------
# Dashboard surface; instance registry and probes resolve per request.
_ADMIN_STATIC = Path(__file__).parent / "static" / "admin"

_dashboard_router = admin_dashboard.create_dashboard_router(
    admin_port=ADMIN_PORT,
    ttyd_port=TTYD_PORT,
    ttyd_host=TTYD_HOST,
    static_dir=_ADMIN_STATIC,
    instances=lambda: INSTANCES,
    llama_port=lambda: _get_llama_port(),
    dream_port=lambda: _dream_service._dream_port(),
    ttyd_ssl_files=lambda: _terminal_service._ttyd_ssl_files(),
    port_in_use=lambda port: _terminal_service._port_in_use(port),
    inspect_ports=lambda *ports: _extension_registry.inspect_ports(*ports),
    create_instance=lambda data, occupied: loom_instances.create_instance(data, occupied_ports=occupied),
    update_instance=lambda name, data: loom_instances.update_instance(name, data),
    reserved_ports=lambda: _reserved_instance_ports(),
    sync_instances=lambda: _sync_instances(),
    checkout_root=lambda: Path(__file__).parent,
)
# Registry reconciliation and the reserved-port set stay here; the routes call
# back into them, so the INSTANCES mapping keeps a single owner.
def _sync_instances():
    """Sync in-memory INSTANCES with the on-disk registry so that background
    or asynchronous additions/modifications are immediately reflected."""
    try:
        registered = loom_instances.read_registry()
        for name, info in registered.items():
            if name not in INSTANCES:
                INSTANCES[name] = info
            else:
                for k in ("label", "port", "theme", "enable_braid", "enable_weave", "data_root", "workspace_root", "db"):
                    if k in info:
                        INSTANCES[name][k] = info[k]
        for name in list(INSTANCES.keys()):
            if name not in ("main", "test") and name not in registered:
                del INSTANCES[name]
    except Exception:
        pass


def _reserved_instance_ports():
    _sync_instances()
    return {info["port"] for info in INSTANCES.values()} | {
        ADMIN_PORT, _get_llama_port(), TTYD_PORT, _dream_service._dream_port()}


api_meta = admin_dashboard.endpoint_for(_dashboard_router, "/api/meta")
api_instance_options = admin_dashboard.endpoint_for(_dashboard_router, "/api/instances/options")
api_add_instance = admin_dashboard.endpoint_for(_dashboard_router, "/api/instances")
api_edit_instance = admin_dashboard.endpoint_for(_dashboard_router, "/api/instances/{name}", method="PUT")
api_ports_status = admin_dashboard.endpoint_for(_dashboard_router, "/api/ports-status")
dashboard = admin_dashboard.endpoint_for(_dashboard_router, "/")
admin_asset = admin_dashboard.endpoint_for(_dashboard_router, "/assets/{filename}")
api_databases = admin_dashboard.endpoint_for(_dashboard_router, "/api/databases")
app.include_router(_dashboard_router)


_database_service = admin_database.DatabaseSelectionService(
    instances=lambda: INSTANCES, child_procs=lambda: _child_procs,
    restart=lambda name: _process_service.action_restart(name),
)
app.include_router(_database_service.router())
api_change_db = _database_service.api_change_db


from exo.network.tls import tls_runtime_status

# Status routes resolve instances and probes at request time, including rebinding.
_status_router = admin_status.create_status_router(
    admin_identity=lambda: {"admin_port": ADMIN_PORT, "admin_pid": os.getpid(),
                            "admin_restart": _process_service._admin_restart_status(),
                            "tls": tls_runtime_status()},
    list_instances=lambda: INSTANCES,
    check_instance=lambda name, info: _process_service.check_instance(name, info),
    get_instance=lambda port, path, *, timeout=2.0: _get_instance(port, path, timeout=timeout),
    source_identity=lambda: source_identity(),
    read_published_report=lambda: read_published_report(),
    evaluate_acceptance=lambda *a: evaluate_acceptance(*a),
    sync_instances=lambda: _sync_instances(),
)
# The original callables stay meaningful names for existing callers and tests;
# they are the mounted endpoints, not a second copy of the bodies.
api_admin_status = admin_status.endpoint_for(_status_router, "/api/admin-status")
api_status = admin_status.endpoint_for(_status_router, "/api/status")
api_acceptance = admin_status.endpoint_for(_status_router, "/api/acceptance")
api_generations_proxy = admin_status.endpoint_for(_status_router, "/api/generations-proxy")
app.include_router(_status_router)


# Resolve root-owned state and transports at request time, including rebinding.
app.include_router(admin_usage.create_router(
    get_main_instance=lambda: INSTANCES.get("main"),
    get_instance=lambda port, path, *, timeout=2.0: _get_instance(port, path, timeout=timeout),
    post_instance=lambda port, path: _post_instance(port, path),
    put_instance=lambda port, path, data: _put_instance(port, path, data),
))


# Registry state and per-extension locks resolve at request time.
app.include_router(admin_extensions.create_extensions_router(
    registry=lambda: _extension_registry,
    lock_for=_extension_lock,
))


# Visual profile, machine tuning and OpenRouter relays; Main is resolved per request.
_settings_router = admin_settings.create_settings_router(
    get_main_instance=lambda: INSTANCES.get("main"),
    get_instances=lambda: INSTANCES,
    get_instance=lambda port, path, **kw: _get_instance(port, path, **kw),
    post_instance=lambda port, path, payload=None: _post_instance(port, path, payload),
    put_instance=lambda port, path, payload: _put_instance(port, path, payload),
)
# The original callables stay meaningful names for existing callers and tests;
# they are the mounted endpoints, not a second copy of the bodies.
api_visual_settings = admin_settings.endpoint_for(_settings_router, "/api/visual-settings")
api_save_visual_settings = admin_settings.endpoint_for(_settings_router, "/api/visual-settings", method="POST")
api_machine_settings = admin_settings.endpoint_for(_settings_router, "/api/machine-settings")
api_save_machine_settings = admin_settings.endpoint_for(_settings_router, "/api/machine-settings", method="POST")
api_openrouter_settings = admin_settings.endpoint_for(_settings_router, "/api/openrouter/settings")
api_post_openrouter_settings = admin_settings.endpoint_for(_settings_router, "/api/openrouter/settings", method="POST")
api_post_openrouter_secrets_proxy = admin_settings.endpoint_for(_settings_router, "/api/openrouter/secrets", method="POST")
api_get_openrouter_models = admin_settings.endpoint_for(_settings_router, "/api/models/openrouter")
api_post_openrouter_models_proxy = admin_settings.endpoint_for(_settings_router, "/api/models/openrouter", method="POST")
api_subagent_models = admin_settings.endpoint_for(_settings_router, "/api/subagent/models")
api_put_subagent_order = admin_settings.endpoint_for(_settings_router, "/api/subagent/order", method="PUT")
app.include_router(_settings_router)


# Supervision and cron relays; the scheme cache stays here so fixtures can rebind it.
_supervision_schemes: dict[str, str] = {}


# Instances, the scheme cache and instance transports resolve per request.
_supervision_router = admin_supervision.create_supervision_router(
    instances=lambda: INSTANCES,
    schemes=lambda: _supervision_schemes,
    get_instance=lambda port, path, **kw: _get_instance(port, path, **kw),
    put_instance=lambda port, path, data: _put_instance(port, path, data),
    delete_instance=lambda port, path: _delete_instance(port, path),
)
# The original callables stay meaningful names for existing callers and tests;
# they are the mounted endpoints, not a second copy of the bodies.
api_supervision = admin_supervision.endpoint_for(_supervision_router, "/api/supervision")
api_supervision_permission = admin_supervision.endpoint_for(
    _supervision_router, "/api/supervision/{instance}/permissions/{request_id}")
api_supervision_kill = admin_supervision.endpoint_for(
    _supervision_router, "/api/supervision/{instance}/generations/{draft_id}/kill")
api_supervision_child_action = admin_supervision.endpoint_for(
    _supervision_router, "/api/supervision/{instance}/agent-runs/{run_id}/{action}")
api_generations_kill_proxy = admin_supervision.endpoint_for(
    _supervision_router, "/api/generations-proxy/{draft_msg_id}/kill")
api_cron_help_proxy = admin_supervision.endpoint_for(_supervision_router, "/api/cron-help-proxy")
api_cron_proxy = admin_supervision.endpoint_for(_supervision_router, "/api/cron-proxy")
api_cron_update_proxy = admin_supervision.endpoint_for(
    _supervision_router, "/api/cron-proxy/{job_id}", method="PUT")
api_cron_archive_proxy = admin_supervision.endpoint_for(
    _supervision_router, "/api/cron-proxy/{job_id}", method="DELETE")
app.include_router(_supervision_router)
app.include_router(admin_secrets.create_admin_secrets_router(
    instances=lambda: INSTANCES,
    get_instance=lambda port, path, **kw: _get_instance(port, path, **kw),
))

async def _supervision_snapshot(name: str, info: dict) -> dict:
    """Relay snapshot under its pre-router name for direct callers and fixtures."""
    return await admin_supervision.supervision_snapshot(
        name, info,
        schemes=lambda: _supervision_schemes,
        get_instance=lambda port, path, **kw: _get_instance(port, path, **kw),
    )


async def _post_instance(port: int, path: str, payload: dict | None = None) -> httpx.Response:
    """POST to an instance (JSON body when a payload is given), trying HTTPS then HTTP."""
    for scheme in ("https", "http"):
        try:
            async with httpx.AsyncClient(timeout=5.0, verify=False,  # pqc-allow: loopback self-signed local relay
                                         headers=loom_auth.relay_headers()) as client:
                return await client.post(f"{scheme}://localhost:{port}{path}", json=payload)
        except Exception:
            continue
    raise ConnectionError(f"Cannot reach localhost:{port}")


async def _get_instance(port: int, path: str, *, timeout: float = 2.0) -> httpx.Response:
    """GET from an instance, trying HTTPS then HTTP."""
    for scheme in ("https", "http"):
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=2.0), verify=False,  # pqc-allow: loopback self-signed local relay
                                         headers=loom_auth.relay_headers()) as client:
                return await client.get(f"{scheme}://localhost:{port}{path}")
        except Exception:
            continue
    raise ConnectionError(f"Cannot reach localhost:{port}")


async def _put_instance(port: int, path: str, payload: dict) -> httpx.Response:
    """PUT JSON to an instance, trying HTTPS then HTTP."""
    for scheme in ("https", "http"):
        try:
            async with httpx.AsyncClient(timeout=5.0, verify=False,  # pqc-allow: loopback self-signed local relay
                                         headers=loom_auth.relay_headers()) as client:
                return await client.put(f"{scheme}://localhost:{port}{path}", json=payload)
        except Exception:
            continue
    raise ConnectionError(f"Cannot reach localhost:{port}")


async def _delete_instance(port: int, path: str) -> httpx.Response:
    """DELETE from an instance, trying HTTPS then HTTP."""
    for scheme in ("https", "http"):
        try:
            async with httpx.AsyncClient(timeout=5.0, verify=False,  # pqc-allow: loopback self-signed local relay
                                         headers=loom_auth.relay_headers()) as client:
                return await client.delete(f"{scheme}://localhost:{port}{path}")
        except Exception:
            continue
    raise ConnectionError(f"Cannot reach localhost:{port}")


def _run_admin_server() -> None:
    base_dir = Path(__file__).resolve().parent
    ssl_cert = os.getenv("LOOM_SSL_CERT", str(base_dir / "certs" / "cert.pem"))
    ssl_key = os.getenv("LOOM_SSL_KEY", str(base_dir / "certs" / "key.pem"))
    print(f"[ADMIN] Checking certs at: {ssl_cert}")
    ssl_kwargs = {}
    if os.path.exists(ssl_cert) and os.path.exists(ssl_key):
        print(f"[ADMIN] SSL enabled — cert={ssl_cert}")
        ssl_kwargs = {"ssl_certfile": ssl_cert, "ssl_keyfile": ssl_key}
    else:
        print(f"[ADMIN] SSL NOT enabled — files missing")

    print(f"[ADMIN] Starting admin server on :{ADMIN_PORT}")
    scheme = "https" if ssl_kwargs else "http"
    print(f"[ADMIN] Dashboard: {scheme}://localhost:{ADMIN_PORT}")

    uv_config = uvicorn.Config(
        app, host="0.0.0.0", port=ADMIN_PORT,
        log_level="warning",
        ws="websockets-sansio",
        proxy_headers=False,
        **ssl_kwargs
    )
    from exo.network.tls import configure_uvicorn_tls

    tls_info = configure_uvicorn_tls(uv_config)
    if tls_info["enabled"]:
        pq_label = tls_info["pq_kex"] or f"unavailable on {tls_info['openssl']}"
        print(f"[ADMIN] TLS 1.3 minimum enforced; PQ key exchange={pq_label}")
    server = uvicorn.Server(uv_config)
    _server_ref.append(server)
    from exo.runtime.windows_shutdown import windows_shutdown_guard

    with windows_shutdown_guard(lambda _ctrl: setattr(server, "should_exit", True)):
        server.run()


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--restart-admin-after-pid":
        raise SystemExit(
            _run_admin_restart_helper(
                (int(sys.argv[2]), float(sys.argv[3])),
                port=int(sys.argv[4]),
            )
        )
    _run_admin_server()
