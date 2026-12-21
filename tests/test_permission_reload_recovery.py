"""Exercise reconnect retries through the production chat action loop."""

import json
from types import SimpleNamespace

import pytest
from starlette.websockets import WebSocketDisconnect

from exo.core import database as db
import server
from exo.runtime.event_router import SubscriptionRouter


@pytest.mark.parametrize("action", ["subscribe_run", "request_snapshot", "ping"])
@pytest.mark.parametrize("position", ["draft", "sibling", "descendant"])
async def test_reload_retries_permission_after_old_socket_disconnect(
    tmp_database, monkeypatch, action, position,
):
    conv = await db.create_conversation("Reload approvals", mode="codex")
    prompt = await db.add_message(conv["id"], "user", "work")
    draft = await db.add_message(conv["id"], "assistant", "working", parent_id=prompt["id"])
    sibling = await db.add_message(conv["id"], "user", "other")
    descendant = await db.add_message(conv["id"], "user", "later", parent_id=draft["id"])
    leaf = {"draft": draft, "sibling": sibling, "descendant": descendant}[position]
    await db.select_loom_cursor(conv["id"], "replacement", leaf["loom_thread_id"], leaf["id"])
    await db.save_pending_permission(
        "reload-request", conv["id"], "Bash", {"command": "git status"}, "git status",
        run_id="gen:994", parent_id=prompt["id"], draft_msg_id=draft["id"],
        client_instance_id="old-page", permission_scope="gen:994",
    )
    key = (conv["id"], prompt["id"], 994)
    monkeypatch.setattr(server, "_active_generations", {key: SimpleNamespace(done=lambda: False)})
    monkeypatch.setattr(server, "_generation_snapshots", {key: {
        "parent_id": prompt["id"], "draft_msg_id": draft["id"],
        "loom_thread_id": draft["loom_thread_id"], "client_instance_id": "old-page",
    }})
    monkeypatch.setattr(server, "_pending_hook_permissions", {})
    monkeypatch.setattr(server, "_event_router", SubscriptionRouter())

    class Socket:
        def __init__(self, client_id):
            self._client_instance_id = client_id
            self.events = []
            self.reads = 0

        async def send_json(self, payload):
            self.events.append(payload)

        async def receive_text(self):
            self.reads += 1
            if self.reads == 1:
                # Initial replay ran while the old socket was still registered.
                assert not any(e["type"] == "permission_request" for e in self.events)
                server._active_websockets[conv["id"]].discard(origin)
                return json.dumps({"action": action, "run_id": "gen:994"})
            if self.reads == 2:
                # Heartbeat retries must not re-deliver an already sent prompt.
                return json.dumps({"action": "ping"})
            raise WebSocketDisconnect()

    origin = Socket("old-page")
    replacement = Socket("replacement")
    monkeypatch.setattr(server, "_active_websockets", {conv["id"]: {origin, replacement}})
    server._event_router.register(replacement, conv["id"])
    await server._continue_ws_chat(replacement, conv["id"], "replacement")
    prompts = [e for e in replacement.events if e["type"] == "permission_request"]
    assert len(prompts) == (1 if position == "draft" else 0)
    if prompts:
        assert prompts[0]["request_id"] == "reload-request"
        assert prompts[0]["run_id"] == "gen:994"
        assert prompts[0]["draft_msg_id"] == draft["id"]
    if action == "subscribe_run" and position == "draft":
        kinds = [e["type"] for e in replacement.events]
        assert kinds.index("run_subscription") < kinds.index("permission_request")


async def test_durable_row_without_a_live_request_is_not_replayed_as_pending(
    tmp_database, monkeypatch,
):
    """A row left by a reaped generation must not advertise an approval."""
    conv = await db.create_conversation("Ghost approvals", mode="codex")
    prompt = await db.add_message(conv["id"], "user", "work")
    draft = await db.add_message(conv["id"], "assistant", "working", parent_id=prompt["id"])
    await db.save_pending_permission(
        "ghost-request", conv["id"], "Bash", {"command": "git status"}, "git status",
        run_id="gen:993", parent_id=prompt["id"], draft_msg_id=draft["id"],
        client_instance_id="gone-page", permission_scope="gen:993",
    )
    monkeypatch.setattr(server, "_active_generations", {})
    # The restart left nothing in the live map, so no surface can answer it.
    monkeypatch.setattr(server, "_pending_hook_permissions", {})
    monkeypatch.setattr(server, "_event_router", SubscriptionRouter())

    class Socket:
        _client_instance_id = "current-page"

        def __init__(self):
            self.events = []

        async def send_json(self, payload):
            self.events.append(payload)

        async def receive_text(self):
            raise WebSocketDisconnect()

    page = Socket()
    monkeypatch.setattr(server, "_active_websockets", {conv["id"]: {page}})
    server._event_router.register(page, conv["id"])
    await server._continue_ws_chat(page, conv["id"], "current-page")
    assert not [e for e in page.events if e["type"] == "permission_notice"]
    assert not [e for e in page.events if e["type"] == "permission_request"]
    # The durable row is untouched here; only its unreachable notice is skipped.
    assert [n["request_id"] for n in await db.get_permission_notices()] == ["ghost-request"]


async def test_reaped_orphan_generation_drops_its_pending_permission(
    tmp_database, monkeypatch,
):
    """Reaping a restarted generation must clear the approval it was waiting on."""
    conv = await db.create_conversation("Orphan approvals", mode="codex")
    prompt = await db.add_message(conv["id"], "user", "work")
    draft = await db.add_message(conv["id"], "assistant", "working", parent_id=prompt["id"])
    await db.save_pending_permission(
        "orphan-request", conv["id"], "Bash", {"command": "git status"}, "git status",
        run_id="gen:995", parent_id=prompt["id"], draft_msg_id=draft["id"],
        client_instance_id="old-page", permission_scope="gen:995",
    )
    await db.register_active_generation(
        draft["id"], conv["id"], pid=None, session_id="session", project_dir=".", mode="codex",
    )
    await server._reap_orphan_generations()
    assert await db.get_permission_notices() == []
    assert await db.get_pending_permissions_for_conv(conv["id"]) == []
    assert await db.list_active_generations() == []
