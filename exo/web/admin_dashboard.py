"""Admin dashboard surface: meta, instance registry, port dots, assets and DBs.

The entry point keeps `_sync_instances` and the reserved-port set because they
own the mutable INSTANCES mapping; routes receive both, plus the instance
registry writer and probe functions, as callables resolved per request.
"""

import asyncio
from collections.abc import Callable
from pathlib import Path

from fastapi import APIRouter, Body
from fastapi.responses import HTMLResponse, JSONResponse, Response

from exo.core import instance_config
# Re-exported so admin_server.py resolves the mounted endpoint from this module.
from exo.web.router_support import endpoint_for


def create_dashboard_router(
    *,
    admin_port: int,
    ttyd_port: int,
    ttyd_host: str,
    static_dir: Path,
    instances: Callable[[], dict],
    llama_port: Callable[[], int],
    dream_port: Callable[[], int],
    ttyd_ssl_files: Callable[[], tuple],
    port_in_use: Callable[[int], bool],
    inspect_ports: Callable[..., dict],
    create_instance: Callable[..., tuple],
    update_instance: Callable[..., dict],
    reserved_ports: Callable[[], set],
    sync_instances: Callable[[], None],
    checkout_root: Callable[[], Path],
) -> APIRouter:
    """Compose the dashboard's meta, instance, port and asset routes."""
    router = APIRouter()

    @router.get("/api/meta")
    async def api_meta():
        """Ports and link targets for the dashboard. The client rebuilds links
        with the page's own hostname so everything works over Tailscale."""
        cert, _ = ttyd_ssl_files()
        live = instances()
        return JSONResponse({
            "admin_port": admin_port,
            "llama_port": llama_port(),
            "main_port": live["main"]["port"],
            "test_port": live["test"]["port"],
            "ttyd": {"port": ttyd_port, "host": ttyd_host, "ssl": bool(cert)},
        })

    @router.get("/api/instances/options")
    async def api_instance_options():
        ports = await asyncio.to_thread(inspect_ports)
        used = reserved_ports()
        return JSONResponse({"available_ports": [p for p in ports["available_ports"] if p not in used],
                             "registry_errors": ports["registry_errors"]})

    @router.post("/api/instances")
    async def api_add_instance(data: dict = Body(...)):
        try:
            port = data.get("port")
            if type(port) is not int or not 1024 <= port <= 65535:
                raise ValueError("Choose a port between 1024 and 65535")
            ports = await asyncio.to_thread(inspect_ports, [port])
            if port not in ports["available_ports"]:
                raise ValueError("Port is occupied, claimed by an extension, or could not be verified")
            task = asyncio.create_task(
                asyncio.to_thread(create_instance, data, reserved_ports())
            )
            try:
                name, info = await asyncio.shield(task)
                instances()[name] = info
                # The OpenRouter guardrail and the llama-server settings are
                # machine-wide and Main's, so a new Loom starts from Main's saved
                # values instead of code defaults (a model nobody configured).
                try:
                    copied = await asyncio.to_thread(
                        instance_config.sync_machine_settings,
                        checkout_root(), info["data_root"],
                    )
                except Exception:
                    copied = {}
                return JSONResponse(
                    {"name": name, **info,
                     "openrouter_settings": "copied" if copied else "unavailable"},
                    status_code=201,
                )
            except asyncio.CancelledError:
                task.add_done_callback(lambda t: sync_instances() if not t.cancelled() and not t.exception() else None)
                raise
        except (ValueError, OSError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @router.put("/api/instances/{name}")
    async def api_edit_instance(name: str, data: dict = Body(...)):
        if name in {"main", "test"}:
            return JSONResponse({"error": "Main and Test retain their built-in identities"}, status_code=400)
        try:
            info = await asyncio.to_thread(update_instance, name, data)
            instances()[name] = info
            return JSONResponse({"name": name, **info})
        except (ValueError, OSError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @router.get("/api/ports-status")
    async def api_ports_status():
        """Cheap TCP liveness probes for the dashboard status dots."""
        live = instances()
        ports = {
            "main": live["main"]["port"],
            "test": live["test"]["port"],
            "llama": llama_port(),
            "ttyd": ttyd_port,
            "dream": dream_port(),
        }
        results = await asyncio.gather(
            *[asyncio.to_thread(port_in_use, p) for p in ports.values()]
        )
        return JSONResponse({name: up for name, up in zip(ports, results)})

    @router.get("/", response_class=HTMLResponse)
    async def dashboard():
        index = static_dir / "index.html"
        if not index.exists():
            return HTMLResponse("<h1>EXO: Admin</h1><p>static/admin/index.html is missing.</p>", status_code=500)
        return HTMLResponse(index.read_text(encoding="utf-8"))

    @router.get("/assets/{filename}")
    async def admin_asset(filename: str):
        """Serve dashboard assets without a StaticFiles mount (keeps deps slim)."""
        safe = Path(filename).name  # strip any path components
        path = static_dir / safe
        if not path.exists() or not path.is_file():
            return JSONResponse({"error": "not found"}, status_code=404)
        media = {
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".html": "text/html; charset=utf-8",
            ".png": "image/png",
            ".svg": "image/svg+xml",
        }.get(path.suffix.lower(), "application/octet-stream")
        return Response(path.read_bytes(), media_type=media)

    @router.get("/api/databases")
    async def api_databases():
        cwd = checkout_root()
        dbs = [db.name for db in sorted(cwd.glob("*.db"))]
        return JSONResponse({"databases": dbs})

    return router
