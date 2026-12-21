"""HTTP adapters for existing interval jobs; Main injects the service and DB."""
from pathlib import Path
from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import JSONResponse
from exo.runtime.cron import (CRON_ALLOWED_SUFFIXES, CRON_MIN_INTERVAL_SECONDS,
                              CRON_DENY_PATTERNS, interval_from_payload, validate_script)


def _validated(function, *args):
    try:
        return function(*args)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


HELP = {
    "purpose": "Create simple persisted interval jobs for scripts inside a Loom conversation workspace.",
    "create_endpoint": "POST /api/conversations/{conv_id}/cronjobs",
    "list_endpoint": "GET /api/cron/jobs?include_archived=false",
    "archive_endpoint": "DELETE /api/cron/jobs/{job_id}",
    "example": {
        "script": "scripts/pull_bluesky.py",
        "description": "Pull Bluesky profile data and update the conversation workspace cache.",
        "every_seconds": 3600,
        "enabled": True,
    },
    "rules": [
        "script must be a relative path inside the conversation workspace",
        f"script suffix must be one of {sorted(CRON_ALLOWED_SUFFIXES)}",
        f"minimum interval is {CRON_MIN_INTERVAL_SECONDS} seconds",
        "jobs skip overlapping runs by default",
        "delete archives and disables the job; archived jobs remain visible to admin",
        "scripts inherit the Loom server environment, so API keys should come from .env or process env",
    ],
    "rejected_patterns": list(CRON_DENY_PATTERNS),
}


def create_cron_router(*, service, database):
    router = APIRouter()
    @router.get("/api/cron/help")
    async def api_cron_help():
        """LLM-facing reference for creating Loom cron jobs."""
        return HELP


    @router.get("/api/cron/jobs")
    async def api_cron_jobs(include_archived: bool = False):
        return await service.list_jobs(include_archived=include_archived)


    @router.get("/api/conversations/{conv_id}/cronjobs")
    async def api_conversation_cron_jobs(conv_id: int, include_archived: bool = False):
        conv = await database.get_conversation(conv_id)
        if not conv:
            raise HTTPException(status_code=404, detail="conversation not found")
        return await service.list_jobs(include_archived=include_archived, conv_id=conv_id)


    @router.post("/api/conversations/{conv_id}/cronjobs")
    async def api_create_conversation_cron_job(conv_id: int, data: dict = Body(...)):
        conv = await database.get_conversation(conv_id)
        if not conv:
            raise HTTPException(status_code=404, detail="conversation not found")
        workspace = conv.get("project_dir") or "."
        if workspace == ".":
            raise HTTPException(status_code=400, detail="conversation has no dedicated workspace directory")
        every_seconds = _validated(interval_from_payload, data)
        _, script = _validated(validate_script, data.get("script", ""), workspace)
        description = str(data.get("description") or "").strip()
        if len(description) > 2000:
            raise HTTPException(status_code=400, detail="description must be 2000 characters or fewer")
        enabled = bool(data.get("enabled", True))
        job = await service.create_job(conv_id, str(Path(workspace).resolve()), script, description, every_seconds, enabled)
        return JSONResponse(job, status_code=201)


    @router.put("/api/cron/jobs/{job_id}")
    async def api_update_cron_job(job_id: int, data: dict = Body(...)):
        if "enabled" not in data:
            raise HTTPException(status_code=400, detail="only enabled can be updated for now")
        ok = await service.set_enabled(job_id, bool(data.get("enabled")))
        if not ok:
            raise HTTPException(status_code=404, detail="cron job not found")
        jobs = await service.list_jobs(include_archived=True)
        return next((j for j in jobs if j["id"] == job_id), {"status": "ok"})


    @router.delete("/api/cron/jobs/{job_id}")
    async def api_archive_cron_job(job_id: int):
        ok = await service.archive_job(job_id)
        if not ok:
            raise HTTPException(status_code=404, detail="cron job not found")
        return {"status": "archived", "id": job_id}


    return router
