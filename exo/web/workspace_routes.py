"""Read-only workspace browsing and project-file preview HTTP routes.

These handlers only read: the conversation's stored project directory, the
filesystem within it and the shared database. Live run authority (chat-item
publication), permissions and generation state stay in Main.

The database and the named-instance registry are supplied by the caller and
resolved per request, so an instance switch or a database rebind takes effect
without rebuilding the router. Containment, extension allow-lists, sandbox
headers and no-store caching are unchanged from the original handlers.
"""

import asyncio
import os
import string
import subprocess
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, JSONResponse


_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico"}
_MIME_MAP = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".bmp": "image/bmp",
    ".ico": "image/x-icon",
}

_PREVIEW_TEXT_EXTENSIONS = {".md", ".markdown", ".txt"}


def _project_file_servable(relative: Path) -> bool:
    """Images and plan/task previews only; never dotfiles such as .env or .git.

    Hidden folders are refused except Claude Code plan files (.claude/plans/*.md),
    which the artifacts panel links to.
    """
    parts = relative.parts
    if not parts:
        return False
    suffix = relative.suffix.lower()
    if suffix not in _IMAGE_EXTENSIONS and suffix not in _PREVIEW_TEXT_EXTENSIONS:
        return False
    hidden = [p for p in parts if p.startswith(".")]
    if not hidden:
        return True
    return (len(parts) == 3 and [p.lower() for p in parts[:2]] == [".claude", "plans"]
            and suffix in _PREVIEW_TEXT_EXTENSIONS and not parts[2].startswith("."))


def create_workspace_router(*, database, instances) -> APIRouter:
    """Compose read-only workspace routes over the shared database and registry."""
    router = APIRouter()

    @router.get("/api/browse-dirs")
    async def api_browse_dirs(path: str = ""):
        """List subdirectories of a given path for the folder picker UI."""
        instance = instances.current_instance()
        if instance:
            path = path or instance["workspace_root"]
        if path:
            try:
                path = instances.require_workspace(path, browsing=True)
            except ValueError as exc:
                raise HTTPException(403, str(exc)) from exc

        if not path:
            # Return drive roots on Windows, or / on Unix
            if os.name == "nt":
                drives = []
                for letter in string.ascii_uppercase:
                    drive = f"{letter}:\\"
                    if os.path.isdir(drive):
                        drives.append({"name": f"{letter}:", "path": drive})
                return {"parent": None, "dirs": drives, "current": ""}
            else:
                path = "/"

        path = os.path.abspath(path)
        if not os.path.isdir(path):
            raise HTTPException(400, "Not a directory")

        parent = os.path.dirname(path) if path != os.path.dirname(path) else None
        if instance and Path(path).resolve() == Path(instance["workspace_root"]).resolve():
            parent = None

        try:
            entries = []
            for entry in sorted(os.scandir(path), key=lambda e: e.name.lower()):
                if entry.is_dir() and not entry.name.startswith("."):
                    try:
                        instances.require_workspace(entry.path, browsing=True)
                    except ValueError:
                        continue
                    entries.append({"name": entry.name, "path": entry.path})
            return {"parent": parent, "dirs": entries, "current": path}
        except PermissionError:
            return {
                "parent": parent,
                "dirs": [],
                "current": path,
                "error": "Permission denied",
            }

    @router.get("/api/conversations/{conv_id}/file")
    async def serve_project_file(conv_id: int, path: str = ""):
        """Serve a file from a conversation's project directory (scoped, images only by default)."""
        conv = await database.get_conversation(conv_id)
        if not conv:
            raise HTTPException(404, "Conversation not found")
        project_dir = conv.get("project_dir")
        if not project_dir:
            raise HTTPException(400, "No project directory set")

        base = Path(project_dir).resolve()
        target = (base / path).resolve()

        # Component-aware containment: "C:\proj" must not contain "C:\proj-other".
        if not target.is_relative_to(base):
            raise HTTPException(403, "Path traversal blocked")
        if not _project_file_servable(target.relative_to(base)):
            raise HTTPException(403, "Only images and markdown/text previews are served")
        if not target.exists() or not target.is_file():
            raise HTTPException(404, "File not found")

        suffix = target.suffix.lower()
        media_type = _MIME_MAP.get(suffix) or "text/plain"

        # Agent-written files (e.g. an SVG with a script) must never run with
        # Loom's origin when opened directly.
        return FileResponse(
            target,
            media_type=media_type,
            filename=target.name,
            content_disposition_type="inline",
            headers={"Content-Security-Policy": "sandbox; default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'",
                     "X-Content-Type-Options": "nosniff"},
        )

    @router.get("/api/conversations/{conv_id}/artifacts")
    async def serve_project_artifacts(conv_id: int):
        """Scan conversation's project directory for planning and artifact files."""
        conv = await database.get_conversation(conv_id)
        if not conv:
            raise HTTPException(404, "Conversation not found")
        project_dir = conv.get("project_dir")
        if not project_dir:
            raise HTTPException(400, "No project directory set")

        base = Path(project_dir).resolve()
        if not base.exists() or not base.is_dir():
            return {"artifacts": []}

        # Files we want to check for in the workspace
        standard_files = ["CLAUDE.md", "task.md", "tasks.md", "walkthrough.md", "implementation_plan.md"]
        artifacts = []

        # 1. Check standard root files
        for filename in standard_files:
            target = base / filename
            if target.exists() and target.is_file():
                artifacts.append({
                    "name": filename,
                    "path": filename,
                    "size": target.stat().st_size,
                    "modified": target.stat().st_mtime
                })

        # 2. Check files inside .claude/plans/
        plans_dir = base / ".claude" / "plans"
        if plans_dir.is_dir():
            try:
                for p in plans_dir.glob("*.md"):
                    if p.is_file():
                        rel_path = f".claude/plans/{p.name}"
                        artifacts.append({
                            "name": p.name,
                            "path": rel_path,
                            "size": p.stat().st_size,
                            "modified": p.stat().st_mtime
                        })
            except Exception:
                pass

        # Sort by name
        artifacts.sort(key=lambda x: x["name"].lower())
        return {"artifacts": artifacts}

    @router.get("/api/conversations/{conv_id}/workspace-files")
    async def api_workspace_files(conv_id: int, path: str = ""):
        from exo.workspace.workspace_browser import WorkspaceBrowseError, list_workspace_directory
        conv = await database.get_conversation(conv_id)
        if not conv:
            raise HTTPException(404, "Conversation not found")
        if not conv.get("project_dir"):
            raise HTTPException(400, "No working directory selected")
        try:
            result = await asyncio.to_thread(list_workspace_directory, conv["project_dir"], path)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except (WorkspaceBrowseError, OSError) as exc:
            raise HTTPException(400, "Workspace directory unavailable") from exc

    @router.get("/api/conversations/{conv_id}/workspace-git")
    async def api_workspace_git(conv_id: int):
        from exo.workspace.workspace_browser import WorkspaceBrowseError, git_workspace_summary
        conv = await database.get_conversation(conv_id)
        if not conv:
            raise HTTPException(404, "Conversation not found")
        if not conv.get("project_dir"):
            raise HTTPException(400, "No working directory selected")
        try:
            result = await asyncio.to_thread(git_workspace_summary, conv["project_dir"])
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except (WorkspaceBrowseError, OSError, subprocess.TimeoutExpired) as exc:
            raise HTTPException(400, "Git information unavailable") from exc

    return router
