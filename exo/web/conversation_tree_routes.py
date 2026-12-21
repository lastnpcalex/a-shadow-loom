"""Main conversation, casual-chat, Weave memory, tree, branch, thread, cursor,
message, generation-queue, regenerate, stop, redescribe and fork routes.

Extracted from server.py so Main composes these endpoints through a single
router while preserving exact route order, paths and response contracts.
Dependencies are injected as keyword-only arguments. Bare-name dependencies
(``database``, ``config`` and the other shared objects) are zero-argument
callables returning the live object, so a test or entry point that replaces
the server-level binding is observed at request time.
"""

import asyncio
import json
import os
import sqlite3
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import JSONResponse

from exo.paths import ROOT

GREEK = [
    "α",
    "β",
    "γ",
    "δ",
    "ε",
    "ζ",
    "η",
    "θ",
    "ι",
    "κ",
    "λ",
    "μ",
    "ν",
    "ξ",
    "ο",
    "π",
    "ρ",
    "σ",
    "τ",
    "υ",
    "φ",
    "χ",
    "ψ",
    "ω",
]


def _compute_branch_names(tree: list[dict]) -> dict[int, str]:
    """Compute branch position labels (matching tree.js UI) for all nodes."""
    node_map = {n["id"]: n for n in tree}
    children_map: dict[int | None, list[int]] = {}
    roots = []
    for n in tree:
        pid = n.get("parent_id")
        if pid is None:
            roots.append(n["id"])
        else:
            children_map.setdefault(pid, []).append(n["id"])
    # Sort children by id (creation order) to match JS
    for k in children_map:
        children_map[k].sort()
    roots.sort()

    names = {}

    def _get_label(depth):
        return GREEK[depth] if depth < len(GREEK) else f"branch{depth}"

    def walk(node_id, prefix, pos, fork_depth):
        label = f"{prefix}{pos}" if prefix else f"{pos}"
        names[node_id] = label
        kids = children_map.get(node_id, [])
        if len(kids) == 1:
            walk(kids[0], prefix, pos + 1, fork_depth)
        elif len(kids) > 1:
            for i, kid in enumerate(kids):
                fl = _get_label(i)
                new_prefix = f"{prefix}{pos}.{fl}" if prefix else f"{pos}.{fl}"
                walk(kid, new_prefix, 1, fork_depth + 1)

    for i, root in enumerate(roots):
        root_label = _get_label(i) if len(roots) > 1 else ""
        walk(root, root_label, 1, 0)
    return names


def create_conversation_tree_router(
    *,
    database,
    config,
    model_registry,
    loom_instances,
    openrouter_client,
    codex_client,
    permission_policy_model,
    agent_workspace_modes,
    truthy_setting_fn,
    operator_block_reason_fn,
    state_path_fn,
    mode_for_cc_model_fn,
    is_umans_model_fn,
    reject_disabled_umans_fn,
    load_character_fn,
    load_persona_fn,
    load_lore_entry_fn,
    casual_chat_root_fn,
    is_codex_model_fn,
    models_match_fn,
    generate_canvas_slug_fn,
    get_db_fn,
    ws_send_fn,
    prune_client_generation_subscriptions_fn,
    resolve_queue_target_fn,
    single_lane_queue_barrier_draft_id_fn,
    application_tasks_fn,
    dispatch_ready_queued_generations_fn,
    find_client_websocket_fn,
    launch_generation_task_fn,
    stop_active_generations_fn,
    parse_image_paths_fn,
    describe_image_fn,
) -> APIRouter:
    """Compose the Main conversation, tree, message and generation-control routes."""
    router = APIRouter()

    @router.get("/api/conversations")
    async def api_list_conversations():
        db = database()
        return await db.list_conversations()

    @router.post("/api/conversations")
    async def api_create_conversation(data: dict = None):
        db = database()
        cfg = config()
        models = model_registry()
        instances = loom_instances()
        openrouter = openrouter_client()
        data = data or {}
        title = data.get("title", "New Conversation")
        character_id = data.get("character_id")
        persona_id = data.get("persona_id")
        lore_ids = data.get("lore_ids", [])
        style_nudge = data.get("style_nudge", "Natural")
        mode = data.get("mode", "claude" if instances.current_instance() else "weave")
        if reason := models.retirement_reason(mode, data.get("cc_model")):
            raise HTTPException(410, reason)
        project_dir = data.get("project_dir")
        try:
            instances.require_mode(mode)
            project_dir = instances.require_workspace(project_dir) if project_dir or instances.current_instance() else project_dir
        except ValueError as exc:
            raise HTTPException(403, str(exc)) from exc
        # `operator_mode` is the generic name; `nrol_operator` is the historical
        # alias and the stored column. Either enables operator mode.
        operator_mode = 1 if (data.get("operator_mode") or data.get("nrol_operator")) else 0
        nrol_operator = operator_mode  # provider-adapter compatibility plumbing
        parallel_agents_enabled = 1 if truthy_setting_fn(data.get("parallel_agents_enabled")) else 0
        if operator_mode:
            # Refuse before creating any workspace or row: operator mode needs an
            # approved operator profile and a provider that profile covers.
            blocked = operator_block_reason_fn(data.get("cc_model", "sonnet"))
            if blocked:
                raise HTTPException(status_code=400, detail=blocked)
            # Operator conversations are CC sessions launched from a neutral
            # workspace — never the Loom repo or an extension's repo — so any
            # file path the session touches is outside its project boundary.
            mode = "claude"
            if not project_dir:
                instance = instances.current_instance()
                operator_dir = (Path(instance["workspace_root"]) / "operator" if instance
                                else state_path_fn("operator-workspace"))
                operator_dir.mkdir(parents=True, exist_ok=True)
                project_dir = str(operator_dir)

        first_turn = data.get("first_turn", "character")  # "character" or "user"
        custom_scene = data.get("custom_scene")

        cc_model = data.get("cc_model", "sonnet")
        cc_effort = data.get("cc_effort", "high")
        local_model = data.get("local_model")
        system_only = truthy_setting_fn(data.get("system_only")) and mode == "weave"
        system_prompt = data.get("system_prompt")
        if system_only:
            character_id = None
            persona_id = None
            lore_ids = []
            custom_scene = None
            first_turn = "user"

        if mode == "claude":
            resolved_mode = mode_for_cc_model_fn(cc_model)
            if resolved_mode is None:
                raise HTTPException(
                    status_code=400,
                    detail=f"Unknown model selector '{cc_model}'; refresh the picker or choose an available model",
                )
            mode = resolved_mode
            is_umans = is_umans_model_fn(cc_model)
            is_openrouter = openrouter.is_openrouter_model(cc_model)
            if is_umans or is_openrouter:
                reject_disabled_umans_fn(cc_model)

        if parallel_agents_enabled:
            if nrol_operator:
                raise HTTPException(400, "Parallel agents are not available for operator conversations")
            if mode not in agent_workspace_modes():
                raise HTTPException(400, "Parallel agents are only available for agent conversations")
            if not project_dir:
                raise HTTPException(400, "Parallel agents require a working directory")

        try:
            instances.require_mode(mode)
        except ValueError as exc:
            raise HTTPException(403, str(exc)) from exc
        conv = await db.create_conversation(
            title, character_id, mode=mode, project_dir=project_dir
        )

        # Store additional fields
        fields = dict(
            persona_id=persona_id,
            lore_ids=json.dumps(lore_ids),
            style_nudge=style_nudge,
            custom_scene=custom_scene,
            cc_model=cc_model,
            cc_effort=cc_effort,
            ooda_enabled=0 if system_only else (1 if mode == "weave" else 0),
            system_only=1 if system_only else 0,
            minimal_ooda_enabled=int(truthy_setting_fn(data.get("minimal_ooda_enabled", True))),
            system_prompt=(system_prompt.strip() if isinstance(system_prompt, str) and system_prompt.strip() else None),
            parallel_agents_enabled=parallel_agents_enabled,
        )
        if nrol_operator:
            fields["nrol_operator"] = 1
        if mode in ("local", "weave") and (local_model or (mode == "local" and cc_model)):
            fields["local_model"] = local_model or cc_model
        await db.update_conversation_fields(conv["id"], **fields)
        # Refresh conv data
        conv = await db.get_conversation(conv["id"])

        # Auto-seed state cards for OODA-enabled Weave conversations
        if mode == "weave" and character_id:
            global_cards = await db.get_character_state_cards(character_id)
            if global_cards:
                await db.copy_character_state_to_conversation(character_id, conv["id"])
            else:
                char = load_character_fn(
                    os.path.join(cfg.characters_dir, f"{character_id}.md")
                )
                if char:
                    await db.create_state_card(
                        conv["id"],
                        "character_state",
                        char.get("name", "Character"),
                        {
                            "personality": char.get("personality", ""),
                            "appearance": "",
                            "current_mood": "",
                            "current_goal": "",
                            "physical_state": "",
                            "speech_pattern": "",
                            "relationship_to_player": "",
                            "secrets": "",
                        },
                    )
                    if char.get("scenario"):
                        await db.create_state_card(
                            conv["id"],
                            "scene_state",
                            "current",
                            {
                                "location": "",
                                "time_of_day": "",
                                "atmosphere": "",
                                "characters_present": "",
                                "recent_events": char["scenario"],
                                "tension_level": "",
                            },
                        )
            if persona_id:
                persona = load_persona_fn(os.path.join("personas", f"{persona_id}.md"))
                if persona:
                    await db.create_state_card(
                        conv["id"],
                        "persona_state",
                        persona["name"],
                        {
                            "description": persona.get("content", ""),
                            "appearance": "",
                            "goals": "",
                        },
                    )
            if lore_ids:
                for lid in lore_ids:
                    entry = load_lore_entry_fn(os.path.join("lore", f"{lid}.md"))
                    if entry:
                        await db.create_state_card(
                            conv["id"],
                            "lore",
                            entry["name"],
                            {
                                "content": entry["content"],
                            },
                            is_readonly=True,
                        )

        # If character goes first:
        #   - Custom scene → add it as a user message so the model responds to it
        #   - No custom scene + greeting exists → use the static greeting
        #   - No custom scene + no greeting → leave empty, client triggers generation
        if first_turn == "character" and character_id:
            char = load_character_fn(os.path.join(cfg.characters_dir, f"{character_id}.md"))
            if custom_scene:
                # Add custom scene as a user message for the model to respond to
                scene_msg = await db.add_message(conv["id"], "user", custom_scene)
                await db.set_active_branch(conv["id"], scene_msg["id"])
            elif char and char.get("greeting"):
                greeting_msg = await db.add_message(
                    conv["id"], "assistant", char["greeting"]
                )
                await db.set_active_branch(conv["id"], greeting_msg["id"])

        return conv

    @router.post("/api/casual-chats")
    async def api_create_casual_chat(data: dict = Body(...)):
        """Explicit casual intent; leave ordinary conversation defaults untouched."""
        db = database()
        models = model_registry()
        openrouter = openrouter_client()
        instances = loom_instances()
        request_id = str(data.get("request_id") or "").strip()
        model = str(data.get("cc_model") or "").strip()
        effort = str(data.get("cc_effort") or "high").strip()
        if not request_id or len(request_id) > 128:
            raise HTTPException(400, "A bounded chat request ID is required")
        mode = mode_for_cc_model_fn(model)
        if mode is None or models.retirement_reason(mode, model):
            raise HTTPException(400, "Choose an available agent model for the new chat")
        if is_umans_model_fn(model) or openrouter.is_openrouter_model(model):
            reject_disabled_umans_fn(model)
        workspace = Path(casual_chat_root_fn())
        try:
            instances.require_workspace(str(workspace))
        except ValueError as exc:
            raise HTTPException(403, str(exc)) from exc
        if workspace.is_symlink() or workspace.is_junction():
            raise HTTPException(400, "ExoHome must be an ordinary workspace directory")
        try:
            workspace.mkdir(exist_ok=True)
        except OSError as exc:
            raise HTTPException(400, "ExoHome is unavailable; check its directory permissions") from exc
        try:
            return await db.create_casual_conversation(
                request_id, str(data.get("title") or "New chat")[:120], mode,
                str(workspace.resolve()), model, effort,
            )
        except db.DeletedCasualChatRequest as exc:
            raise HTTPException(410, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/api/conversations/{conv_id}/codex-goal")
    async def api_update_codex_goal(conv_id: int, data: dict):
        db = database()
        cfg = config()
        codex = codex_client()
        conv = await db.get_conversation(conv_id)
        if not conv:
            raise HTTPException(404, "Conversation not found")
        if conv.get("mode") != "codex" or not is_codex_model_fn(conv.get("cc_model") or ""):
            raise HTTPException(
                400, "Codex goal /goal is only available for Codex conversations"
            )

        action = (data.get("action") or "get").lower()
        objective = data.get("objective")
        status = data.get("status")
        token_budget = data.get("token_budget")

        if action == "set" and status is None:
            status = "active"

        if action == "pause":
            action = "set"
            status = "paused"
        elif action == "resume":
            action = "set"
            status = "active"

        def _loom_goal():
            return {
                "objective": conv.get("codex_goal_objective"),
                "status": conv.get("codex_goal_status"),
                "tokenBudget": conv.get("codex_goal_token_budget"),
                "tokensUsed": conv.get("codex_goal_tokens_used") or 0,
                "timeUsedSeconds": conv.get("codex_goal_time_used_seconds") or 0,
            }

        session_id = conv.get("claude_session_id")

        if action == "get" and not session_id:
            return {"source": "loom", "goal": _loom_goal()}

        operator_mode = bool(conv.get("nrol_operator"))
        if operator_mode:
            blocked = operator_block_reason_fn(conv.get("cc_model") or "")
            if blocked:
                raise HTTPException(400, blocked)
        cwd = conv.get("project_dir") or str(ROOT / "workspaces" / "codex")
        Path(cwd).mkdir(parents=True, exist_ok=True)

        from exo.extensions.managed_extensions import ExtensionError
        try:
            result = await codex.manage_codex_goal(
                action=action,
                cwd=cwd,
                conv_id=conv_id,
                server_port=cfg.port,
                model=conv.get("cc_model") or "Codex (GPT-4o)",
                permission_mode=conv.get("cc_permission_mode") or "default",
                resume_session_id=session_id,
                objective=objective,
                status=status,
                token_budget=token_budget,
                nrol_operator=operator_mode,
            )
        except (ExtensionError, ValueError) as exc:
            raise HTTPException(400, str(exc)) from exc

        goal = result.get("goal") or {}
        thread_id = result.get("thread_id")
        await db.update_conversation_fields(
            conv_id,
            claude_session_id=thread_id,
            codex_goal_objective=goal.get("objective"),
            codex_goal_status=goal.get("status"),
            codex_goal_token_budget=goal.get("tokenBudget"),
            codex_goal_tokens_used=goal.get("tokensUsed"),
            codex_goal_time_used_seconds=goal.get("timeUsedSeconds"),
            codex_goal_updated_at=time.time(),
        )
        return result

    @router.get("/api/conversations/{conv_id}")
    async def api_get_conversation(conv_id: int):
        db = database()
        cfg = config()
        conv = await db.get_conversation(conv_id)
        if not conv:
            raise HTTPException(404, "Conversation not found")
        # Lazy-migrate legacy local model names to loaded model filenames if they match
        if conv.get("local_model") and cfg.llama_model:
            local_model = conv["local_model"]
            if models_match_fn(local_model, cfg.llama_model):
                if local_model != cfg.llama_model:
                    conv["local_model"] = cfg.llama_model
                    await db.update_conversation_fields(conv_id, local_model=cfg.llama_model)
        # Lazy-migrate legacy local model names in cc_model to loaded model filenames if they match
        if conv.get("cc_model") and cfg.llama_model:
            cc_model = conv["cc_model"]
            is_api = any(
                cc_model.startswith(prefix)
                for prefix in ("claude-", "fable", "sonnet", "haiku", "opus", "gemini", "Gemini", "gpt", "GPT", "goose:", "openrouter:", "dream:", "umans-", "codex", "o3", "o4")
            )
            if not is_api and models_match_fn(cc_model, cfg.llama_model):
                if cc_model != cfg.llama_model:
                    conv["cc_model"] = cfg.llama_model
                    await db.update_conversation_fields(conv_id, cc_model=cfg.llama_model)
        if conv.get("cc_model") and (conv.get("mode") or "").lower() in {"claude", "codex", "gemini", "goose", "umans", "openrouter"}:
            expected_mode = mode_for_cc_model_fn(conv.get("cc_model"))
            if expected_mode and expected_mode != conv.get("mode"):
                conv["mode"] = expected_mode
                await db.update_conversation_fields(conv_id, mode=expected_mode)
        # Lazy-mint a slug for conversations that had canvas enabled before
        # the canvas_slug column existed.
        if conv.get("canvas_enabled") and not conv.get("canvas_slug"):
            for _ in range(5):
                candidate = generate_canvas_slug_fn()
                if not await db.get_conversation_by_canvas_slug(candidate):
                    conv["canvas_slug"] = candidate
                    await db.update_conversation_fields(conv_id, canvas_slug=candidate)
                    break
        return conv

    @router.get("/api/conversations/{conv_id}/continuity")
    async def api_continuity_preview(
        conv_id: int, model: str = "", parent_id: int | None = None
    ):
        """Read-only preview of the next turn's session continuity.

        The composer warns before a send when the selected model would rebuild
        history. The classification comes from the same resume rule the turn
        runs, never from a second model-name classifier in JavaScript. It is
        advisory: the turn still performs its own admission and launch checks.
        """
        db = database()
        conv = await db.get_conversation(conv_id)
        if not conv:
            raise HTTPException(404, "Conversation not found")
        cc_model = model or conv.get("cc_model") or ""
        if reason := model_registry().retirement_reason(None, cc_model):
            raise HTTPException(410, reason)
        if parent_id is not None:
            parent = await db.get_message(parent_id)
            if not parent or parent.get("conversation_id") != conv_id:
                raise HTTPException(404, "Message not found in this conversation")
        else:
            parent = await db.get_active_leaf(conv_id)
        branch = await db.get_branch_to_root(parent["id"]) if parent else []
        in_flight = {
            int(row["draft_msg_id"]) for row in await db.list_active_generations()
            if str(row.get("conv_id")) == str(conv_id) and row.get("draft_msg_id") is not None
        }
        from exo.context.continuity_preview import preview_continuity

        return preview_continuity(branch, cc_model, in_flight_ids=in_flight)

    @router.put("/api/conversations/{conv_id}")
    async def api_update_conversation(conv_id: int, data: dict):
        """Update conversation settings (style_nudge, persona_id, lore_ids, etc.)."""
        db = database()
        models = model_registry()
        instances = loom_instances()
        policy_model = permission_policy_model()
        fields = {}
        conv = await db.get_conversation(conv_id)
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found")
        for key in ("operator_mode", "nrol_operator"):
            # Operator mode is conversation identity: fixed at creation, and
            # echoing the current value back (as a settings round-trip does) is fine.
            if key in data and int(truthy_setting_fn(data[key])) != int(conv.get("nrol_operator") or 0):
                raise HTTPException(400, "Operator mode is fixed when the conversation is created")
        if "style_nudge" in data:
            fields["style_nudge"] = data["style_nudge"]
        if "persona_id" in data:
            fields["persona_id"] = data["persona_id"]
        if "lore_ids" in data:
            fields["lore_ids"] = json.dumps(data["lore_ids"])
        if "title" in data:
            fields["title"] = data["title"]
        if "custom_scene" in data:
            fields["custom_scene"] = data["custom_scene"]
        if "starred" in data:
            fields["starred"] = int(data["starred"])
        if "nsfw" in data:
            fields["nsfw"] = int(data["nsfw"])
        if "cc_model" in data:
            cc_model = data["cc_model"]
            if reason := models.retirement_reason(None, cc_model):
                raise HTTPException(410, reason)
            resolved_mode = mode_for_cc_model_fn(cc_model)
            if resolved_mode is None:
                raise HTTPException(
                    status_code=400,
                    detail=f"Unknown model selector '{cc_model}'; refresh the picker or choose an available model",
                )
            fields["cc_model"] = cc_model
            fields["mode"] = resolved_mode
            if resolved_mode == "local" and "local_model" not in data:
                fields["local_model"] = cc_model
            try:
                instances.require_mode(resolved_mode)
            except ValueError as exc:
                raise HTTPException(403, str(exc)) from exc
        if "cc_effort" in data:
            fields["cc_effort"] = data["cc_effort"]
        if "cc_permission_mode" in data:
            fields["cc_permission_mode"] = data["cc_permission_mode"]
        if "permission_profile" in data:
            if not isinstance(data["permission_profile"], str) or data["permission_profile"] not in {p.value for p in policy_model.PermissionProfile}:
                raise HTTPException(400, "Unknown Loom permission profile")
            fields["permission_profile"] = data["permission_profile"]
        if "local_model" in data:
            fields["local_model"] = data["local_model"]
        if "ooda_enabled" in data:
            conv = await db.get_conversation(conv_id)
            fields["ooda_enabled"] = 0 if conv and truthy_setting_fn(conv.get("system_only")) else int(truthy_setting_fn(data["ooda_enabled"]))
        if "system_only" in data:
            fields["system_only"] = int(truthy_setting_fn(data["system_only"]))
            if fields["system_only"]:
                fields["ooda_enabled"] = 0
        if "minimal_ooda_enabled" in data:
            fields["minimal_ooda_enabled"] = int(truthy_setting_fn(data["minimal_ooda_enabled"]))
        if "system_prompt" in data:
            value = data["system_prompt"]
            fields["system_prompt"] = value.strip() if isinstance(value, str) and value.strip() else None
        if "weave_settings" in data:
            from exo.roleplay import weave_settings
            try:
                fields["weave_settings"] = json.dumps(weave_settings.validate(data["weave_settings"]))
            except (ValueError, TypeError) as exc:
                raise HTTPException(422, str(exc))
        if "folder" in data:
            fields["folder"] = data["folder"]
        if "parallel_agents_enabled" in data:
            desired = 1 if truthy_setting_fn(data.get("parallel_agents_enabled")) else 0
            if desired:
                mode = fields.get("mode") or conv.get("mode")
                if conv.get("nrol_operator"):
                    raise HTTPException(400, "Parallel agents are not available for operator conversations")
                if mode not in agent_workspace_modes():
                    raise HTTPException(400, "Parallel agents are only available for agent conversations")
                if not conv.get("project_dir"):
                    raise HTTPException(400, "Parallel agents require a working directory")
            fields["parallel_agents_enabled"] = desired
        if fields:
            await db.update_conversation_fields(conv_id, **fields)
        return await db.get_conversation(conv_id)

    @router.delete("/api/conversations/{conv_id}")
    async def api_delete_conversation(conv_id: int):
        db = database()
        await db.delete_conversation(conv_id)
        return {"ok": True}

    @router.get("/api/conversations/{conv_id}/weave/capabilities")
    async def api_weave_capabilities(conv_id: int):
        from exo.providers import llama_client
        from exo.roleplay.weave_runtime import WeaveRun
        from exo.roleplay import weave_settings
        db = database()
        cfg = config()
        conv = await db.get_conversation(conv_id)
        if not conv:
            raise HTTPException(404, "Conversation not found")
        model = conv.get("local_model") or cfg.llama_model
        if not model or llama_client._is_dream_model(model) or llama_client.openrouter_client.is_openrouter_model(model):
            return {"local": False, "capabilities": {}, "effective": weave_settings.resolve(conv)}
        try:
            response = await llama_client._client().get(llama_client._chat_host_for_model(model) + "/props",
                                                        params={"model": llama_client._resolve_model(model)}, timeout=10)
            response.raise_for_status()
            from exo.roleplay import weave_capabilities
            props = response.json()
            caps = WeaveRun.capabilities(props)
            verified = await weave_capabilities.saved(llama_client._chat_host_for_model(model), llama_client._resolve_model(model), props)
            if verified.get("verified"):
                caps["reasoning_budget"] = True
            return {"local": True, "capabilities": caps,
                    "effective": weave_settings.resolve(conv, thinking_supported=caps["thinking"])}
        except Exception as exc:
            return {"local": True, "capabilities": {}, "error": str(exc), "effective": weave_settings.resolve(conv)}

    @router.post("/api/conversations/{conv_id}/weave/verify-budget")
    async def api_weave_verify_budget(conv_id: int):
        from exo.providers import llama_client
        from exo.roleplay import weave_capabilities
        db = database()
        cfg = config()
        conv = await db.get_conversation(conv_id)
        if not conv:
            raise HTTPException(404, "Conversation not found")
        model = conv.get("local_model") or cfg.llama_model
        if not model or llama_client._is_dream_model(model) or llama_client.openrouter_client.is_openrouter_model(model):
            raise HTTPException(422, "Budget verification requires llama-server")
        try:
            return await weave_capabilities.verify(llama_client._client(), llama_client._chat_host_for_model(model), llama_client._resolve_model(model))
        except Exception as exc:
            raise HTTPException(422, str(exc))

    @router.get("/api/conversations/{conv_id}/weave/memory")
    async def api_weave_memory(conv_id: int, leaf_id: int):
        from exo.context.continuity_engine import BranchSnapshot
        from exo.roleplay import weave_store
        db = database()
        branch = await db.get_branch_to_root(leaf_id)
        if not branch or branch[0]["conversation_id"] != conv_id:
            raise HTTPException(404, "Branch not found")
        return await weave_store.state(BranchSnapshot.from_messages(branch))

    @router.put("/api/conversations/{conv_id}/weave/memory")
    async def api_correct_weave_memory(conv_id: int, data: dict):
        from exo.context.continuity_engine import BranchSnapshot
        from exo.roleplay import weave_store
        from exo.roleplay import weave_settings
        db = database()
        conv = await db.get_conversation(conv_id)
        branch = await db.get_branch_to_root(data.get("leaf_id")) if type(data.get("leaf_id")) is int else []
        if not conv or not branch or branch[0]["conversation_id"] != conv_id:
            raise HTTPException(404, "Branch not found")
        try:
            snapshot = BranchSnapshot.from_messages(branch)
            await weave_store.correct(snapshot, data.get("revision"), data.get("changes", []), weave_settings.resolve(conv))
            return await weave_store.state(snapshot)
        except (ValueError, TypeError) as exc:
            raise HTTPException(409, str(exc))

    # ── Tree ──

    @router.get("/api/conversations/{conv_id}/tree")
    async def api_get_tree(conv_id: int):
        db = database()
        tree = await db.get_conversation_tree(conv_id)
        return tree

    @router.get("/api/conversations/{conv_id}/tree/map")
    async def api_get_tree_map(conv_id: int):
        """Return tree with branch position labels and session info for debugging."""
        db = database()
        d = await db.get_db()
        rows = await d.execute_fetchall(
            """SELECT id, parent_id, role, cc_session_id,
                      length(content) as content_len,
                      length(content_blocks) as blocks_len,
                      summary
               FROM messages WHERE conversation_id = ?
               ORDER BY created_at""",
            (conv_id,),
        )
        nodes = [dict(r) for r in rows]
        names = _compute_branch_names(nodes)
        result = []
        for n in nodes:
            sess = n.get("cc_session_id")
            result.append(
                {
                    "pos": names.get(n["id"], "?"),
                    "id": n["id"],
                    "parent": n.get("parent_id"),
                    "role": n["role"][0],  # u/a
                    "session": sess[:8] if sess else None,
                    "content": n.get("content_len") or 0,
                    "blocks": n.get("blocks_len") or 0,
                    "summary": (n.get("summary") or "")[:50],
                }
            )
        return result

    @router.put("/api/conversations/{conv_id}/messages/{msg_id}")
    async def api_update_message(conv_id: int, msg_id: int, data: dict):
        """Update a user message's content in-place (no new branch)."""
        db = database()
        existing = await db.get_message(msg_id)
        if not existing or int(existing.get("conversation_id") or 0) != int(conv_id):
            raise HTTPException(404, "Message not found in this conversation")
        content = data.get("content", "").strip()
        if not content:
            return {"ok": False, "error": "Content cannot be empty"}
        image_path = data.get("image_path")
        await db.update_message_content(msg_id, content=content)
        if image_path is not None:
            d = await get_db_fn()
            ip = json.dumps(image_path) if isinstance(image_path, list) else image_path
            await d.execute("UPDATE messages SET image_path = ? WHERE id = ?", (ip, msg_id))
            await d.commit()
        msg = await db.get_message(msg_id)
        return msg

    @router.delete("/api/conversations/{conv_id}/messages/{msg_id}")
    async def api_delete_branch(conv_id: int, msg_id: int):
        """Delete a message and its entire subtree."""
        db = database()
        existing = await db.get_message(msg_id)
        if not existing or int(existing.get("conversation_id") or 0) != int(conv_id):
            raise HTTPException(404, "Message not found in this conversation")
        queued_before_ids = {
            item["user_msg_id"]
            for item in await db.list_queued_generations(conv_id)
        }
        result = await db.delete_branch(msg_id)
        if result["deleted"] == 0:
            return {"ok": False, "error": "Message not found"}

        # If we deleted part of the active branch, re-activate from parent or first remaining root
        if result.get("parent_id"):
            await db.set_active_branch(conv_id, result["parent_id"])
        else:
            # Deleted a root — try to activate another root if any exist
            tree = await db.get_conversation_tree(conv_id)
            if tree:
                # Find a leaf to activate
                ids = {n["id"] for n in tree}
                parent_ids = {n["parent_id"] for n in tree if n["parent_id"]}
                leaves = ids - parent_ids
                if leaves:
                    await db.set_active_branch(conv_id, next(iter(leaves)))

        queued_after_ids = {
            item["user_msg_id"]
            for item in await db.list_queued_generations(conv_id)
        }
        removed_queue_ids = sorted(queued_before_ids - queued_after_ids)
        if removed_queue_ids:
            await ws_send_fn(
                conv_id,
                {
                    "type": "queue_changed",
                    "queued": False,
                    "user_msg_id": removed_queue_ids[0],
                    "user_msg_ids": removed_queue_ids,
                },
            )

        return {"ok": True, "deleted": result["deleted"]}

    # ── Branch ──

    @router.get("/api/conversations/{conv_id}/branch/{leaf_id}")
    async def api_get_branch(conv_id: int, leaf_id: int, tail: int | None = None, meta: bool = False,
                             before: int | None = None):
        """Root->leaf branch. ``tail`` limits the window to the newest N messages;
        the headers then report the full size so a client can page older history.
        ``before`` (with ``tail``) pages back: the N messages immediately older than
        that message on this branch."""
        db = database()
        leaf = await db.get_message(leaf_id)
        if not leaf or int(leaf.get("conversation_id") or 0) != int(conv_id):
            raise HTTPException(404, "Branch message not found in this conversation")
        if tail is not None and tail < 1:
            raise HTTPException(400, "tail must be at least 1")
        if before is not None and not tail:
            raise HTTPException(400, "before requires tail")
        anchor_depth = None
        if before is not None:
            anchor_depth = await db.get_branch_depth(leaf_id, before)
            if anchor_depth is None:
                raise HTTPException(404, "before is not on this branch")
        branch = await db.get_branch_to_root(leaf_id, tail=tail, before=before)
        if not tail:
            return branch
        total = await db.count_branch_to_root(leaf_id)
        # Messages above the window's first entry: all of them unpaged, or all
        # those above ``before`` when paging back.
        older = total if anchor_depth is None else total - anchor_depth - 1
        truncated = older > len(branch)
        if meta:
            return JSONResponse({"messages": branch, "total": total, "truncated": truncated},
                                headers={"Cache-Control": "no-store"})
        return JSONResponse(branch, headers={
            "X-Loom-Branch-Total": str(total),
            "X-Loom-Branch-Truncated": "true" if truncated else "false",
            "Cache-Control": "no-store",
        })

    @router.post("/api/conversations/{conv_id}/switch-branch/{leaf_id}")
    async def api_switch_branch(conv_id: int, leaf_id: int):
        db = database()
        leaf = await db.get_message(leaf_id)
        if not leaf or int(leaf.get("conversation_id") or 0) != int(conv_id):
            raise HTTPException(404, "Branch message not found in this conversation")
        # Walk down from clicked node to deepest descendant (follow first/latest child)
        current = leaf_id
        while True:
            children = await db.get_children(current)
            if not children:
                break
            current = max(children, key=lambda c: c.get("created_at", 0))["id"]
        await db.set_active_branch(conv_id, current)
        branch = await db.get_active_branch(conv_id)
        return branch

    # ── Messages ──

    @router.get("/api/conversations/{conv_id}/threads")
    async def api_list_loom_threads(conv_id: int):
        db = database()
        conv = await db.get_conversation(conv_id)
        if not conv:
            raise HTTPException(404, "Conversation not found")
        return await db.list_loom_threads(conv_id)

    @router.get("/api/conversations/{conv_id}/cursor/{client_instance_id}")
    async def api_get_loom_cursor(conv_id: int, client_instance_id: str):
        db = database()
        cursor = await db.get_client_loom_cursor(conv_id, client_instance_id)
        if not cursor:
            raise HTTPException(404, "No Loom cursor exists for this browser page")
        return cursor

    @router.post("/api/conversations/{conv_id}/cursor")
    async def api_select_loom_cursor(conv_id: int, data: dict):
        db = database()
        try:
            cursor = await db.select_loom_cursor(
                conv_id,
                str(data.get("client_instance_id") or ""),
                str(data.get("loom_thread_id") or ""),
                data.get("leaf_message_id"),
                expected_revision=data.get("expected_revision"),
            )
            await prune_client_generation_subscriptions_fn(
                conv_id, str(data.get("client_instance_id") or "")
            )
            return cursor
        except db.LoomCursorConflict as exc:
            raise HTTPException(409, str(exc))
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    @router.post("/api/conversations/{conv_id}/threads")
    async def api_create_loom_thread(conv_id: int, data: dict):
        """Create an empty thread and supersede this page's older cursor."""
        db = database()
        conv = await db.get_conversation(conv_id)
        if not conv:
            raise HTTPException(404, "Conversation not found")
        client_instance_id = str(data.get("client_instance_id") or "").strip()
        if not client_instance_id:
            raise HTTPException(400, "client_instance_id is required")
        existing_cursor = await db.get_client_loom_cursor(conv_id, client_instance_id)
        expected_revision = data.get("expected_revision")
        if expected_revision is not None:
            try:
                expected_revision = int(expected_revision)
            except (TypeError, ValueError):
                raise HTTPException(400, "expected_revision must be an integer")
        if existing_cursor and (
            expected_revision is None
            or int(existing_cursor["revision"]) != int(expected_revision)
        ):
            raise HTTPException(409, "The Loom cursor changed before the new thread was created")
        thread = await db.create_loom_thread(
            conv_id, client_instance_id=client_instance_id
        )
        try:
            cursor = await db.select_loom_cursor(
                conv_id,
                client_instance_id,
                thread["thread_id"],
                None,
                expected_revision=expected_revision,
            )
        except db.LoomCursorConflict as exc:
            connection = await db.get_db()
            await connection.execute(
                "DELETE FROM loom_threads WHERE thread_id = ? AND root_message_id IS NULL",
                (thread["thread_id"],),
            )
            await connection.commit()
            raise HTTPException(409, str(exc))
        await prune_client_generation_subscriptions_fn(conv_id, client_instance_id)
        return {"thread": thread, "cursor": cursor}

    @router.post("/api/conversations/{conv_id}/messages")
    async def api_add_message(conv_id: int, data: dict):
        db = database()
        models = model_registry()
        role = data.get("role", "user")
        content = data.get("content", "")
        raw_image_path = data.get("image_path")
        # ``parent_id`` is an explicit topology value. Omitting it is never an
        # instruction to consult the conversation-global active branch.
        parent_id_provided = "parent_id" in data
        parent_id = data.get("parent_id")
        target_anchor_id = parent_id
        client_instance_id = str(data.get("client_instance_id") or "").strip() or None
        requested_send_intent = str(data.get("send_intent") or "continue").strip().lower()
        topology_intent = str(data.get("topology_intent") or "").strip().lower()
        if requested_send_intent not in {"continue", "parallel", "new_thread"}:
            raise HTTPException(400, "send_intent must be 'continue', 'parallel', or 'new_thread'")
        if topology_intent and topology_intent not in {"continue", "branch", "new_thread"}:
            raise HTTPException(400, "topology_intent must be 'continue', 'branch', or 'new_thread'")
        is_new_thread = requested_send_intent == "new_thread" or topology_intent == "new_thread"
        send_intent = "new_thread" if is_new_thread else requested_send_intent
        if is_new_thread and (not parent_id_provided or parent_id is not None):
            raise HTTPException(400, "A new thread requires an explicit null parent_id")

        # Normalize image_path: accept string, list, or null → store as JSON array or null
        if isinstance(raw_image_path, list):
            image_path = json.dumps(raw_image_path) if raw_image_path else None
        elif raw_image_path:
            image_path = raw_image_path  # legacy single string
        else:
            image_path = None

        if not content.strip() and not image_path:
            raise HTTPException(400, "Message content required")

        conv = await db.get_conversation(conv_id)
        if not conv:
            raise HTTPException(404, "Conversation not found")
        client_request_id = str(data.get("client_request_id") or "").strip() or None
        if reason := models.retirement_reason(
            conv.get("mode"), data.get("cc_model") or conv.get("cc_model")
        ):
            raise HTTPException(410, reason)
        if client_request_id and len(client_request_id) > 128:
            raise HTTPException(400, "client_request_id is too long")
        if role == "user" and client_request_id:
            existing_message = await db.get_message_by_client_request(
                conv_id, client_request_id
            )
            if existing_message:
                # Idempotency is checked before cursor validation: a successful
                # first attempt already advanced that cursor, so its network retry
                # must return the original row rather than fail stale or relaunch.
                existing_message["idempotent_replay"] = True
                existing_message["generation_ids"] = []
                queued_rows = await db.list_queued_generations(conv_id)
                queued_row = next(
                    (
                        item for item in queued_rows
                        if int(item.get("user_msg_id")) == int(existing_message["id"])
                    ),
                    None,
                )
                existing_message["queued"] = bool(queued_row)
                if queued_row:
                    existing_message["queue_after_draft_id"] = queued_row.get(
                        "wait_for_draft_id"
                    )
                    existing_message["queue_status"] = queued_row.get("status")
                return existing_message
        parallel_enabled = truthy_setting_fn(conv.get("parallel_agents_enabled"))
        if role == "user" and send_intent == "parallel" and not parallel_enabled:
            raise HTTPException(
                409,
                "Parallel message launches are disabled for this conversation",
            )
        if not parent_id_provided:
            raise HTTPException(
                400,
                "parent_id is required; Loom never infers a message target from the active branch",
            )

        # An explicit null is a root request. User roots additionally require the
        # new-thread cursor contract below; internal/system callers still have to
        # say null rather than inheriting mutable global state.
        if parent_id is not None:
            parent = await db.get_message(parent_id)
            if not parent or parent.get("conversation_id") != conv_id:
                raise HTTPException(400, "parent_id does not belong to this conversation")

        cursor_contract = None
        loom_thread_id = str(data.get("loom_thread_id") or "").strip() or None
        launch_generation = role == "user" and bool(data.get("launch_generation", False))
        if role == "user":
            required = [
                key
                for key in (
                    "loom_thread_id",
                    "cursor_id",
                    "cursor_revision",
                    "expected_leaf_id",
                    "topology_intent",
                )
                if key not in data
            ]
            if required or not client_instance_id:
                missing = required + ([] if client_instance_id else ["client_instance_id"])
                raise HTTPException(
                    409,
                    "This browser is using Loom's legacy message contract; reload before sending "
                    f"(missing: {', '.join(missing)})",
                )
            expected_leaf_id = data.get("expected_leaf_id")
            same_expected_parent = (
                (expected_leaf_id is None and parent_id is None)
                or str(expected_leaf_id) == str(parent_id)
            )
            if not same_expected_parent:
                raise HTTPException(409, "The requested parent does not match this tab's expected leaf")
            try:
                cursor_revision = int(data.get("cursor_revision"))
            except (TypeError, ValueError):
                raise HTTPException(400, "cursor_revision must be an integer")
            cursor_contract = await db.get_loom_cursor(str(data.get("cursor_id")))
            cursor_leaf_matches = bool(
                cursor_contract
                and (
                    (cursor_contract.get("leaf_message_id") is None and expected_leaf_id is None)
                    or str(cursor_contract.get("leaf_message_id")) == str(expected_leaf_id)
                )
            )
            if not cursor_contract or not (
                int(cursor_contract["conversation_id"]) == int(conv_id)
                and str(cursor_contract["client_instance_id"]) == str(client_instance_id)
                and str(cursor_contract["thread_id"]) == str(loom_thread_id)
                and int(cursor_contract["revision"]) == cursor_revision
                and cursor_leaf_matches
            ):
                raise HTTPException(409, "The Loom thread cursor changed; no message was attached")
            thread = await db.get_loom_thread(loom_thread_id)
            if not thread or int(thread["conversation_id"]) != int(conv_id):
                raise HTTPException(400, "loom_thread_id does not belong to this conversation")
            if parent_id is not None and str(parent.get("loom_thread_id") or "") != loom_thread_id:
                raise HTTPException(409, "The selected leaf belongs to a different Loom thread")
            if is_new_thread:
                if thread.get("root_message_id") is not None:
                    raise HTTPException(409, "This standalone Loom thread already has a root message")
            elif parent_id is None:
                raise HTTPException(409, "Only an explicit new_thread action may create a root message")

        # Normal sends continue the branch selected by this request. If that exact
        # branch has an active assistant draft, the user message belongs after the
        # draft and its generation intent is persisted below. An explicit parallel
        # send deliberately keeps the supplied anchor and creates a sibling branch.
        queue_after_draft_id = None
        if role == "user" and send_intent == "continue" and topology_intent != "branch":
            queue_after_draft_id = await resolve_queue_target_fn(
                conv_id,
                parent_id,
                data.get("queue_after_draft_id"),
            )
            if queue_after_draft_id is not None:
                parent_id = queue_after_draft_id

        # An ordinary UI send persists the message and starts its run in this one
        # server request. The browser is not the owner of a second, reconnectable
        # "generate" command that could later target whichever conversation is
        # current. Queued continuations use their durable scheduler instead.
        reserved_lease_id = None
        if launch_generation and queue_after_draft_id is None:
            mode = mode_for_cc_model_fn(data.get("cc_model")) or conv.get("mode", "weave")
            serial_lane = mode in agent_workspace_modes() and not parallel_enabled
            if serial_lane:
                reserved_lease_id = uuid.uuid4().hex
                acquired = await db.try_acquire_generation_lease(
                    conv_id,
                    reserved_lease_id,
                    user_msg_id=None,
                    draft_parent_id=None,
                    client_instance_id=client_instance_id,
                )
                if not acquired:
                    reserved_lease_id = None
                    queue_after_draft_id = await single_lane_queue_barrier_draft_id_fn(
                        conv_id
                    )
                    if queue_after_draft_id is None:
                        raise HTTPException(
                            409,
                            "The active agent has not exposed one durable draft yet; retry this send in a moment",
                        )
                    # The draft may have appeared AFTER resolve_queue_target_fn's
                    # preflight. Reconcile topology at the reservation boundary
                    # too, but never reparent a new root or an explicit branch.
                    if send_intent == "continue" and topology_intent != "branch" and parent_id is not None:
                        barrier = await db.get_message(queue_after_draft_id)
                        if barrier and parent_id in {barrier["id"], barrier.get("parent_id")}:
                            parent_id = barrier["id"]

        if queue_after_draft_id is not None:
            existing_queue = await db.list_queued_generations(conv_id)
            if any(
                str(item.get("wait_for_draft_id")) == str(queue_after_draft_id)
                for item in existing_queue
            ):
                raise HTTPException(
                    409,
                    "This running agent already has a queued message; edit or cancel it before adding another",
                )

        describe_context = data.get("describe_context", "").strip() or None
        try:
            msg = await db.add_message(
                conv_id, role, content, parent_id=parent_id, image_path=image_path,
                describe_context=describe_context,
                origin_client_id=client_instance_id,
                target_anchor_id=target_anchor_id,
                send_intent=send_intent,
                loom_thread_id=loom_thread_id,
                client_request_id=client_request_id,
            )
        except (sqlite3.IntegrityError, ValueError) as exc:
            if reserved_lease_id:
                await db.release_generation_lease(reserved_lease_id, "launch_failed")
            if client_request_id:
                existing_message = await db.get_message_by_client_request(
                    conv_id, client_request_id
                )
                if existing_message:
                    existing_message["idempotent_replay"] = True
                    existing_message["generation_ids"] = []
                    return existing_message
            if role == "user" and is_new_thread:
                raise HTTPException(
                    409, "This standalone Loom thread already received its root message"
                ) from exc
            raise
        if queue_after_draft_id is not None:
            generation_settings = {
                key: data[key]
                for key in ("cc_model", "cc_effort", "cc_permission_mode")
                if data.get(key) is not None
            }
            try:
                await db.enqueue_generation(
                    msg["id"],
                    conv_id,
                    queue_after_draft_id,
                    client_instance_id=client_instance_id,
                    loom_thread_id=loom_thread_id,
                    settings=generation_settings,
                    generation_count=data.get("generation_count", 1),
                )
            except sqlite3.IntegrityError:
                # A competing window won the one-continuation slot after our
                # preflight check. Remove only the row created by this request.
                await db.delete_branch(msg["id"])
                raise HTTPException(
                    409,
                    "This running branch already has a queued continuation; edit or cancel it before adding another",
                )
            msg["queued"] = True
            msg["queue_after_draft_id"] = queue_after_draft_id
        else:
            msg["queued"] = False
        if cursor_contract is not None:
            try:
                advanced_cursor = await db.advance_loom_cursor(
                    cursor_contract["cursor_id"],
                    conversation_id=conv_id,
                    client_instance_id=client_instance_id,
                    thread_id=loom_thread_id,
                    expected_leaf_id=data.get("expected_leaf_id"),
                    expected_revision=int(data.get("cursor_revision")),
                    new_leaf_id=msg["id"],
                )
            except db.LoomCursorConflict as exc:
                await db.delete_branch(msg["id"])
                if reserved_lease_id:
                    await db.release_generation_lease(
                        reserved_lease_id, "launch_failed"
                    )
                raise HTTPException(409, str(exc))
            msg["loom_cursor"] = advanced_cursor
        await db.set_active_branch(conv_id, msg["id"])
        if queue_after_draft_id is not None:
            await ws_send_fn(
                conv_id,
                {
                    "type": "queue_changed",
                    "queued": True,
                    "user_msg_id": msg["id"],
                    "wait_for_draft_id": queue_after_draft_id,
                },
            )
            # Covers the race where the assistant finished between queue-target
            # resolution and the durable insert.
            application_tasks_fn().spawn(
                dispatch_ready_queued_generations_fn(conv_id),
                f"queue dispatch {conv_id}",
            )
        elif launch_generation:
            generation_data = {
                key: data[key]
                for key in ("cc_model", "cc_effort", "cc_permission_mode")
                if data.get(key) is not None
            }
            generation_data.update(
                {
                    "action": "generate",
                    "parent_id": msg["id"],
                    "client_instance_id": client_instance_id,
                    "loom_thread_id": msg["loom_thread_id"],
                }
            )
            count = max(1, min(5, int(data.get("generation_count") or 1)))
            if conv.get("mode") != "weave":
                count = 1
            websocket = find_client_websocket_fn(conv_id, client_instance_id)
            launched = []
            for _ in range(count):
                try:
                    gen_key, _task = await launch_generation_task_fn(
                        websocket,
                        conv_id,
                        generation_data,
                        client_instance_id,
                        preacquired_lease_id=reserved_lease_id,
                    )
                except Exception:
                    if reserved_lease_id:
                        await db.release_generation_lease(
                            reserved_lease_id, "launch_failed"
                        )
                    raise
                reserved_lease_id = None
                launched.append(gen_key[2])
            msg["generation_ids"] = launched
        return msg

    @router.get("/api/conversations/{conv_id}/generation-queue")
    async def api_generation_queue(conv_id: int, loom_thread_id: str | None = None):
        db = database()
        if not await db.get_conversation(conv_id):
            raise HTTPException(404, "Conversation not found")
        items = await db.list_queued_generations(conv_id)
        if loom_thread_id:
            items = [
                item for item in items
                if str(item.get("loom_thread_id") or "") == str(loom_thread_id)
            ]
        return items

    @router.post(
        "/api/conversations/{conv_id}/generation-queue/{user_msg_id}/resume"
    )
    async def api_resume_queued_generation(conv_id: int, user_msg_id: int):
        db = database()
        models = model_registry()
        message = await db.get_message(user_msg_id)
        if not message or int(message.get("conversation_id")) != int(conv_id):
            raise HTTPException(404, "Queued message not found")
        conv = await db.get_conversation(conv_id)
        if reason := models.retirement_reason((conv or {}).get("mode"), (conv or {}).get("cc_model")):
            raise HTTPException(410, reason)
        if not await db.resume_queued_generation(user_msg_id):
            raise HTTPException(409, "Queued message is not paused")
        application_tasks_fn().spawn(
            dispatch_ready_queued_generations_fn(conv_id), f"queue dispatch {conv_id}"
        )
        await ws_send_fn(
            conv_id,
            {
                "type": "queue_changed",
                "queued": True,
                "status": "queued",
                "user_msg_id": user_msg_id,
            },
        )
        return {"ok": True, "user_msg_id": user_msg_id, "status": "queued"}

    @router.get("/api/conversations/{conv_id}/messages/{msg_id}/siblings")
    async def api_get_siblings(conv_id: int, msg_id: int):
        db = database()
        siblings = await db.get_siblings(msg_id)
        return siblings

    @router.get("/api/conversations/{conv_id}/messages/{msg_id}/children")
    async def api_get_children(conv_id: int, msg_id: int):
        db = database()
        children = await db.get_children(msg_id)
        return children

    # ── Regenerate (branch) ──

    @router.post("/api/conversations/{conv_id}/regenerate/{msg_id}")
    async def api_regenerate(conv_id: int, msg_id: int):
        """Create a branch point: new sibling of msg_id from the same parent."""
        db = database()
        msg = await db.get_message(msg_id)
        if not msg:
            raise HTTPException(404, "Message not found")
        # Return parent info so client knows where to generate from
        return {"parent_id": msg["parent_id"], "original_id": msg_id}

    @router.post("/api/conversations/{conv_id}/stop")
    async def api_stop_generation(conv_id: int, body: dict):
        """Stop one exact generation when the page's WebSocket is unavailable.

        The selector is mandatory: an HTTP retry from a stale page must never
        become the legacy cancel-all. A run that already ended answers
        ``not_active`` so retries are idempotent and cannot reach a newer run.
        """
        db = database()
        action = body.get("action")
        if action not in {"cancel", "interrupt"}:
            raise HTTPException(400, "action must be 'cancel' or 'interrupt'")
        gen_id = body.get("gen_id")
        draft_msg_id = body.get("draft_msg_id")
        if gen_id is None and draft_msg_id is None:
            raise HTTPException(400, "gen_id or draft_msg_id is required")
        for selector in (gen_id, draft_msg_id):
            if selector is not None and (
                isinstance(selector, bool)
                or not (isinstance(selector, int)
                        or (isinstance(selector, str) and selector.isdigit()))
            ):
                raise HTTPException(400, "gen_id and draft_msg_id must be integers")
        if not await db.get_conversation(conv_id):
            raise HTTPException(404, "Conversation not found")
        outcome = await stop_active_generations_fn(
            conv_id, action, gen_id=gen_id, draft_msg_id=draft_msg_id,
        )
        return {"action": action, "gen_id": gen_id,
                "draft_msg_id": draft_msg_id, **outcome}

    @router.post("/api/conversations/{conv_id}/redescribe/{msg_id}")
    async def api_redescribe(conv_id: int, msg_id: int):
        """Re-describe all images attached to a user message.

        Emits describe_start/describe_done WebSocket events so the UI can show
        a spinner and updated description.
        """
        db = database()
        cfg = config()
        msg = await db.get_message(msg_id)
        if not msg or not msg.get("image_path"):
            raise HTTPException(404, "Message not found or has no images")

        img_paths = parse_image_paths_fn(msg["image_path"])
        desc_map: dict[str, str] = {}
        _describe_model = cfg.vision_model or cfg.llama_model

        # Get describe context from the message
        _ctx = msg.get("describe_context") or None

        await ws_send_fn(conv_id, {
            "type": "describe_start",
            "parent_msg_id": msg_id,
            "image_count": len(img_paths),
            "model": _describe_model,
            "started_at": time.time()
        })

        _desc_start = time.time()
        for ip in img_paths:
            src = Path(ip).resolve()
            try:
                desc = await asyncio.wait_for(describe_image_fn(str(src), model=cfg.vision_model or None, context=_ctx), timeout=120)
                desc_map[src.name] = desc
            except asyncio.TimeoutError:
                print(f"[DESCRIBE] Timed out describing {src.name}")
            except Exception as e:
                print(f"[DESCRIBE] Failed to describe image {src.name}: {e}")

        _elapsed = (time.time() - _desc_start) * 1000

        if desc_map:
            try:
                await db.update_message_image_alt(msg_id, json.dumps(desc_map))

                _describe_content = f"[Image description — {_describe_model}]\n\n" + "\n\n".join(desc_map.values())
                _db = await db.get_db()
                existing_rows = await _db.execute_fetchall(
                    "SELECT id FROM messages WHERE conversation_id=? AND role='system' AND parent_id=? AND content LIKE ?",
                    (conv_id, msg_id, "[Image description —%")
                )
                if existing_rows:
                    await _db.execute("UPDATE messages SET content=? WHERE id=?", (_describe_content, existing_rows[0]["id"]))
                else:
                    await db.add_message(conv_id, "system", _describe_content, parent_id=msg_id)
            except Exception as e:
                print(f"[DESCRIBE] Failed to persist descriptions: {e}")

        await ws_send_fn(conv_id, {
            "type": "describe_done",
            "parent_msg_id": msg_id,
            "descriptions": desc_map,
            "model": _describe_model,
            "elapsed_ms": _elapsed
        })

        return {"descriptions": desc_map, "elapsed_ms": _elapsed, "model": _describe_model}

    @router.post("/api/conversations/{conv_id}/fork/{msg_id}")
    async def api_fork_conversation(conv_id: int, msg_id: int):
        """Fork a conversation from a specific message, creating a new conversation."""
        db = database()
        new_conv = await db.fork_conversation(conv_id, msg_id)
        if not new_conv:
            raise HTTPException(404, "Conversation not found")
        return new_conv

    return router
