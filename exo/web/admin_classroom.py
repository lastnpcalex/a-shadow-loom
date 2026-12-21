"""Fixed FacultyOps controller routes and their per-Admin serialization lock."""
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse

_CLASSROOM_FEATURES = {"labs", "radis", "raids"}
_CLASSROOM_ACTIONS = {
    "launch", "shutdown", "restart", "service-start", "service-stop",
    "service-restart", "tunnel-start", "tunnel-stop", "tunnel-restart",
    "provision", "status",
}


class ClassroomService:
    def __init__(self):
        self._classroom_service_lock = asyncio.Lock()

    async def _run_classroom_controller(
        self,
        feature: str | None = None,
        action: str | None = None,
    ) -> JSONResponse:
        """Invoke the fixed FacultyOps controller without importing either app."""
        facultyops_root = Path(os.environ.get("FACULTYOPS_ROOT", r"G:\Work Agents"))
        controller = facultyops_root / "services" / "classroomctl.py"
        if not controller.is_file():
            return JSONResponse(
                {"error": f"Classroom controller is missing: {controller}"},
                status_code=409,
            )
        if feature is not None and feature not in _CLASSROOM_FEATURES:
            return JSONResponse({"error": "Unknown classroom service."}, status_code=404)
        if action is not None and action not in _CLASSROOM_ACTIONS:
            return JSONResponse({"error": "Unknown classroom action."}, status_code=404)

        command = [sys.executable, str(controller)]
        if feature:
            command.extend([feature, action or "status"])
        command.append("--json")
        timeout = 240 if action == "provision" else 45

        async with self._classroom_service_lock:
            try:
                process = await asyncio.create_subprocess_exec(
                    *command,
                    cwd=str(facultyops_root),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=os.environ.copy(),
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
                return JSONResponse(
                    {"error": f"Classroom action timed out after {timeout} seconds."},
                    status_code=504,
                )
            except OSError as exc:
                return JSONResponse(
                    {"error": f"Could not start the classroom controller: {exc}"},
                    status_code=500,
                )

        output = stdout.decode("utf-8", errors="replace").strip()
        error = stderr.decode("utf-8", errors="replace").strip()
        try:
            payload = json.loads(output)
        except json.JSONDecodeError:
            detail = error or output or f"Controller exited with code {process.returncode}"
            return JSONResponse({"error": detail[-3000:]}, status_code=502)
        return JSONResponse(payload, status_code=200 if process.returncode == 0 else 409)

    async def tool_classroom_services_status(self):
        return await self._run_classroom_controller()

    async def tool_classroom_services_action(self, feature: str, action: str):
        return await self._run_classroom_controller(feature.strip().lower(), action.strip().lower())

    async def tool_classroom_tunnel_provision(self, data: dict = Body(...)):
        """Compatibility endpoint for the previous Canvas control script."""
        feature = str(data.get("feature") or "").strip().lower()
        return await self._run_classroom_controller(feature, "provision")

    def router(self) -> APIRouter:
        router = APIRouter()
        router.add_api_route('/tools/classroom-services', self.tool_classroom_services_status, methods=['GET'])
        router.add_api_route('/tools/classroom-services/{feature}/{action}', self.tool_classroom_services_action, methods=['POST'])
        router.add_api_route('/tools/classroom-tunnel-provision', self.tool_classroom_tunnel_provision, methods=['POST'])
        return router
