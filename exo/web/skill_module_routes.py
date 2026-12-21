"""Skill discovery, CC hooks, Codex diagnostics, and module registry routes."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, HTTPException

from exo.providers import codex_client, gemini_client
from exo.workspace.skill_scanner import get_all_skills, scan_skills_dir

_INVALID_SKILL_NAME_CHARS = frozenset('/\\:*?"<>|')
_WINDOWS_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})


def _validate_skill_name(skill_name: str) -> str:
    """Validate a single-segment custom skill directory name."""
    if not isinstance(skill_name, str) or not skill_name or skill_name != skill_name.strip():
        raise HTTPException(400, "Invalid skill name")
    if "\x00" in skill_name or any(ord(ch) < 32 or ord(ch) == 127 for ch in skill_name):
        raise HTTPException(400, "Invalid skill name")
    if any(ch in _INVALID_SKILL_NAME_CHARS for ch in skill_name):
        raise HTTPException(400, "Invalid skill name")
    if (
        skill_name in (".", "..")
        or ".." in skill_name
        or skill_name.startswith(".")
        or skill_name.endswith(".")
    ):
        raise HTTPException(400, "Invalid skill name")
    if skill_name.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        raise HTTPException(400, "Invalid skill name")
    segment = Path(skill_name)
    if (
        segment.is_absolute()
        or bool(segment.drive)
        or bool(segment.root)
        or bool(segment.anchor)
        or segment.parts != (skill_name,)
    ):
        raise HTTPException(400, "Invalid skill name")
    return skill_name


def _resolve_skill_dir(project_dir: str, skill_name: str) -> Path:
    """Resolve <project_dir>/.claude/skills/<skill_name> with strict containment."""
    valid_name = _validate_skill_name(skill_name)
    project_root = Path(project_dir).resolve()
    skills_root = (project_root / ".claude" / "skills").resolve()
    if not skills_root.is_relative_to(project_root):
        raise HTTPException(400, "Skills directory escapes project directory")
    candidate = skills_root / valid_name
    if candidate.is_symlink() or candidate.is_junction():
        raise HTTPException(400, "Skill directory cannot be a symlink or junction")
    resolved = candidate.resolve()
    if (
        resolved == skills_root
        or resolved.parent != skills_root
        or not resolved.is_relative_to(skills_root)
    ):
        raise HTTPException(400, "Skill path escapes skills directory")
    return resolved


def create_skill_module_router(
    *,
    database: Any,
    instances: Any,
    codex_client_mod: Any = codex_client,
    operator_mcp_names_fn: Callable[[], list[str]],
) -> APIRouter:
    router = APIRouter()

    @router.get("/api/skills")
    async def list_skills(conv_id: int = None):
        """List available skills for a conversation (or globally).
        Scans both built-in skills and .claude/skills/ in the project directory.
        """
        project_dir = None
        agent = "claude"
        if conv_id:
            conv = await database.get_conversation(conv_id)
            if conv:
                project_dir = conv.get("project_dir")
                cc_model = (conv.get("cc_model") or "").lower()
                mode = (conv.get("mode") or "").lower()
                if mode == "codex" or codex_client.is_codex_model(conv.get("cc_model") or ""):
                    agent = "codex"
                elif mode == "gemini" or gemini_client.is_gemini_model(conv.get("cc_model") or "") or "antigravity" in cc_model:
                    agent = "agy"
        skills = get_all_skills(project_dir, agent=agent)
        return skills

    @router.get("/api/cc-hooks")
    async def get_cc_hooks():
        """Read CC hooks from settings files and return them."""
        hooks = {}
        paths = [
            Path.home() / ".claude" / "settings.json",
            Path.home() / ".claude" / "settings.local.json",
            Path(".claude") / "settings.json",
            Path(".claude") / "settings.local.json",
        ]
        for p in paths:
            try:
                if p.is_file():
                    data = json.loads(p.read_text(encoding="utf-8"))
                    file_hooks = data.get("hooks", {})
                    if file_hooks:
                        hooks[str(p)] = file_hooks
            except Exception:
                pass
        return {"hooks": hooks, "paths": [str(p) for p in paths]}

    @router.get("/api/codex-diagnostics")
    async def codex_diagnostics(conv_id: int = None, project_dir: str = None):
        """Report Codex state that can surprise Loom users across arbitrary folders."""
        target_dir = project_dir
        nrol_operator = False
        if conv_id:
            conv = await database.get_conversation(conv_id)
            if conv:
                target_dir = conv.get("project_dir") or target_dir
                nrol_operator = bool(conv.get("nrol_operator"))
        try:
            target_path = Path(instances.require_workspace(target_dir))
        except ValueError as exc:
            raise HTTPException(403, str(exc)) from exc

        config_path = Path.home() / ".codex" / "config.toml"
        config_text = ""
        stale_global_entries: list[str] = []
        if config_path.is_file():
            try:
                config_text = config_path.read_text(encoding="utf-8", errors="replace")
            except Exception as e:
                config_text = f"<read failed: {e}>"
        for marker in ("loom-file-edits", "loom-actions", "mcp_loom_file_edits", "mcp_loom_actions"):
            if marker in config_text:
                stale_global_entries.append(marker)

        project_hook_path = target_path / ".codex" / "hooks.json"
        project_hooks = None
        if project_hook_path.is_file():
            try:
                project_hooks = json.loads(project_hook_path.read_text(encoding="utf-8"))
            except Exception as e:
                project_hooks = {"error": str(e)}

        expected_approval, expected_sandbox = codex_client_mod._codex_launch_policies(
            "default", nrol_operator
        )
        return {
            "target_dir": str(target_path),
            "expected_launch": {
                "surface": "app-server",
                "approval_policy": expected_approval,
                "sandbox": expected_sandbox,
                "writable_roots": [] if nrol_operator else [str(target_path)],
                "hook_scope": "disabled",
                "mcp_servers": operator_mcp_names_fn() if nrol_operator else ["loom-agent-control"],
            },
            "project_hook": {
                "path": str(project_hook_path),
                "exists": project_hook_path.is_file(),
                "scope": "project-local" if project_hook_path.is_file() else None,
                "ignored_by_loom_codex": True,
                "reason": "Codex app-server launches use --disable hooks; approval requests come from app-server JSON-RPC.",
                "hooks": project_hooks,
            },
            "global_config": {
                "path": str(config_path),
                "exists": config_path.is_file(),
                "stale_loom_entries": stale_global_entries,
            },
            "warnings": [
                *(
                    ["Project-local .codex/hooks.json exists; Loom disables Codex hooks for app-server launches so stale repo hooks are ignored."]
                    if project_hook_path.is_file()
                    else []
                ),
                *(
                    [f"Global Codex config contains stale Loom markers: {', '.join(stale_global_entries)}"]
                    if stale_global_entries
                    else []
                ),
            ],
        }

    @router.get("/api/modules")
    async def list_modules(module_type: str = None):
        """List registered modules from the database."""
        return await database.get_modules(module_type=module_type)

    @router.post("/api/modules/sync")
    async def sync_modules(conv_id: int = None):
        """Sync skills from filesystem into the modules database.
        Call this after changing project_dir or adding new skills.
        """
        project_dir = None
        if conv_id:
            conv = await database.get_conversation(conv_id)
            if conv:
                project_dir = conv.get("project_dir")
        skills = get_all_skills(project_dir)
        synced = []
        for skill in skills:
            module = await database.upsert_module(
                module_id=skill["id"],
                name=skill["name"],
                module_type="skill",
                description=skill.get("description", ""),
                source=skill.get("source_path", "builtin"),
                config={
                    "command": skill.get("command", ""),
                    "prompt_template": skill.get("prompt_template", ""),
                },
            )
            synced.append(module)
        return {"synced": len(synced), "modules": synced}

    @router.put("/api/modules/{module_id}/enabled")
    async def toggle_module(module_id: str, data: dict):
        """Enable or disable a module."""
        enabled = data.get("enabled", True)
        await database.set_module_enabled(module_id, enabled)
        return {"ok": True}

    @router.post("/api/skills/create")
    async def create_user_skill(data: dict):
        """Create a custom user skill by writing a SKILL.md file.

        Expects: { conv_id, name, description, prompt_template }
        Writes to: <project_dir>/.claude/skills/<name>/SKILL.md
        """
        conv_id = data.get("conv_id")
        raw_name = data.get("name", "")
        if not isinstance(raw_name, str):
            raise HTTPException(400, "Skill name is required")
        name = raw_name.strip().lower().replace(" ", "-")
        description = data.get("description", "")
        prompt_template = data.get("prompt_template", "")

        if not name:
            raise HTTPException(400, "Skill name is required")
        _validate_skill_name(name)
        if not prompt_template:
            raise HTTPException(400, "Prompt template is required")

        project_dir = "."
        if conv_id:
            conv = await database.get_conversation(int(conv_id))
            if conv and conv.get("project_dir"):
                project_dir = conv["project_dir"]

        skills_dir = _resolve_skill_dir(project_dir, name)
        skills_dir.mkdir(parents=True, exist_ok=True)
        skill_md = skills_dir / "SKILL.md"
        if skill_md.is_symlink() or not skill_md.resolve().is_relative_to(skills_dir):
            raise HTTPException(400, "Skill file escapes skill directory")

        content = f"---\ndescription: {description}\n---\n\n{prompt_template}\n"
        skill_md.write_text(content, encoding="utf-8")

        return {
            "ok": True,
            "path": str(skill_md),
            "skill": {
                "id": f"skill:custom:{name}",
                "name": name,
                "command": f"/{name}",
                "description": description,
                "prompt_template": prompt_template,
            },
        }

    @router.get("/api/skills/user")
    async def list_user_skills(conv_id: int = None):
        """List only user-created custom skills (from .claude/skills/)."""
        project_dir = "."
        if conv_id:
            conv = await database.get_conversation(conv_id)
            if conv and conv.get("project_dir"):
                project_dir = conv["project_dir"]
        return scan_skills_dir(project_dir)

    @router.delete("/api/skills/user/{skill_name}")
    async def delete_user_skill(skill_name: str, conv_id: int = None):
        """Delete a user-created skill by removing its directory."""
        _validate_skill_name(skill_name)
        project_dir = "."
        if conv_id:
            conv = await database.get_conversation(conv_id)
            if conv and conv.get("project_dir"):
                project_dir = conv["project_dir"]
        skills_dir = _resolve_skill_dir(project_dir, skill_name)
        if not skills_dir.is_dir():
            raise HTTPException(404, f"Skill '{skill_name}' not found")
        shutil.rmtree(skills_dir)
        return {"ok": True, "deleted": skill_name}

    return router
