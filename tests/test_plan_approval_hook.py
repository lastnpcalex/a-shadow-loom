"""ExitPlanMode through the permission hook.

Headless CC cannot exit plan mode in-session: even after a PreToolUse allow,
CC's built-in plan prompt cannot render in -p mode and auto-denies with the
bare title "Exit plan mode?" (reproduced 2026-06-11, CC 2.1.173, with an
unconditional auto-allow hook). The hook therefore translates the user's
Loom decision into an explicit message instead of passing allow through —
approval reads as approval, not as a cryptic error.
"""

import asyncio
import io
import json
import sys

import pytest


class _FakeResponse:
    def __init__(self, body=b"{}"):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self._body


def _run_hook(monkeypatch, tool_name, loom_allows, decision_source="user", message=None):
    import cc_permission_hook

    def fake_urlopen(req, timeout=None, context=None):
        if req.full_url.endswith("/api/cc-permission"):
            body = {"allow": loom_allows, "decision_source": decision_source}
            if message is not None:
                body["message"] = message
            return _FakeResponse(json.dumps(body).encode("utf-8"))
        return _FakeResponse()

    stdin = io.StringIO(json.dumps({
        "hook_event_name": "PreToolUse",
        "tool_name": tool_name,
        "tool_input": {"plan": "test plan"},
    }))
    stdout = io.StringIO()

    monkeypatch.setenv("LOOM_CONV_ID", "42")
    monkeypatch.setenv("LOOM_PORT", "3000")
    pass
    monkeypatch.delenv("LOOM_OPERATOR_MODE", raising=False)
    monkeypatch.delenv("LOOM_BACKSTAGE_PARENT_ID", raising=False)
    monkeypatch.delenv("LOOM_PREPARATION", raising=False)
    monkeypatch.delenv("LOOM_AGY_ACP", raising=False)
    monkeypatch.setattr(sys, "argv", ["cc_permission_hook.py", "--event", "PreToolUse"])
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(cc_permission_hook.urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(SystemExit):
        cc_permission_hook.main()

    return json.loads(stdout.getvalue())["hookSpecificOutput"]


def _run_hook_raw(monkeypatch, payload, *, event_name="PreToolUse", loom_allows=True,
                  decision_source="user", message=None, env_overrides=None):
    import cc_permission_hook

    posted = []

    def fake_urlopen(req, timeout=None, context=None):
        if req.full_url.endswith("/api/cc-permission"):
            posted.append(json.loads(req.data.decode("utf-8")))
            body = {"allow": loom_allows, "decision_source": decision_source}
            if message is not None:
                body["message"] = message
            return _FakeResponse(json.dumps(body).encode("utf-8"))
        return _FakeResponse()

    stdin = io.StringIO(json.dumps(payload))
    stdout = io.StringIO()

    monkeypatch.setenv("LOOM_CONV_ID", "42")
    monkeypatch.setenv("LOOM_PORT", "3000")
    pass
    monkeypatch.delenv("LOOM_OPERATOR_MODE", raising=False)
    monkeypatch.delenv("LOOM_BACKSTAGE_PARENT_ID", raising=False)
    monkeypatch.delenv("LOOM_PREPARATION", raising=False)
    monkeypatch.delenv("LOOM_AGY_ACP", raising=False)
    for k, v in (env_overrides or {}).items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(sys, "argv", ["cc_permission_hook.py", "--event", event_name])
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(cc_permission_hook.urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(SystemExit) as exc:
        cc_permission_hook.main()
    assert exc.value.code == 0
    return json.loads(stdout.getvalue()), posted


def test_plan_approval_reads_as_approval_not_cryptic_error(monkeypatch):
    out = _run_hook(monkeypatch, "ExitPlanMode", loom_allows=True)
    # Deny at the hook level (CC would auto-deny anyway), but with a message
    # the model reads as approval + next-turn instructions.
    assert out["permissionDecision"] == "deny"
    assert "APPROVED" in out["permissionDecisionReason"]
    assert "do not retry ExitPlanMode" in out["permissionDecisionReason"]


def test_plan_revision_request_says_stay_in_plan_mode(monkeypatch):
    out = _run_hook(monkeypatch, "ExitPlanMode", loom_allows=False)
    assert out["permissionDecision"] == "deny"
    assert "revisions" in out["permissionDecisionReason"]
    assert "stay in plan" in out["permissionDecisionReason"]


def test_non_plan_tools_still_pass_allow_through(monkeypatch):
    out = _run_hook(monkeypatch, "Write", loom_allows=True)
    assert out["permissionDecision"] == "allow"


@pytest.mark.parametrize("source", ["loom_policy", "loom_lifecycle", "loom_timeout", "bridge_error"])
def test_plan_cancellation_does_not_impersonate_user_revisions(monkeypatch, source):
    out = _run_hook(monkeypatch, "ExitPlanMode", loom_allows=False, decision_source=source)
    assert "without a user decision" in out["permissionDecisionReason"]
    assert "revisions" not in out["permissionDecisionReason"]


def test_read_hook_consults_shared_policy_instead_of_auto_allowing(monkeypatch):
    out = _run_hook(monkeypatch, "Read", loom_allows=False, decision_source="loom_lifecycle")
    assert out["permissionDecision"] == "deny"
    assert "user" not in out["permissionDecisionReason"].lower()


def test_policy_refusal_is_tagged_so_it_is_not_read_as_a_user_denial(monkeypatch):
    out = _run_hook(monkeypatch, "Read", loom_allows=False, decision_source="loom_policy",
                    message="Choose a workspace inside this Loom's workspace folder.")
    assert out["permissionDecision"] == "deny"
    assert out["permissionDecisionReason"].startswith("[Loom policy] Choose a workspace")


def test_user_denial_keeps_its_plain_reason(monkeypatch):
    out = _run_hook(monkeypatch, "Write", loom_allows=False, decision_source="user",
                    message="Denied by user in Loom UI")
    assert out["permissionDecisionReason"] == "Denied by user in Loom UI"


def test_plan_policy_auto_approval_for_claude_and_agy_hooks(monkeypatch):
    # Headless CC still needs the turn-end guidance, without claiming user approval.
    cc_out = _run_hook(monkeypatch, "ExitPlanMode", loom_allows=True, decision_source="loom_policy")
    assert cc_out["permissionDecision"] == "deny"
    assert "AUTO-APPROVED by Loom policy" in cc_out["permissionDecisionReason"]
    assert "by the user" not in cc_out["permissionDecisionReason"]
    assert "do not retry ExitPlanMode" in cc_out["permissionDecisionReason"]

    # Antigravity BeforeTool hooks pass allow directly so agy exits plan mode in-session.
    for tool_name in ("enter_plan_mode", "exit_plan_mode"):
        agy_out, posted = _run_hook_raw(
            monkeypatch,
            {"toolCall": {"id": f"call-{tool_name}", "name": tool_name, "arguments": {}}},
            event_name="PreToolUse",
            loom_allows=True,
            decision_source="loom_policy",
            message="Allowed by Loom trust_review policy.",
            env_overrides={"LOOM_AGY_ACP": "1"},
        )
        assert agy_out["decision"] == "allow"
        assert posted[0]["source"] == "antigravity"
        assert posted[0]["tool_name"] == tool_name


@pytest.mark.parametrize("tool_name", ["EnterPlanMode", "enter_plan_mode", "ExitPlanMode", "exit_plan_mode"])
async def test_plan_mode_auto_allowed_under_trust_review(tmp_path, monkeypatch, tool_name):
    from exo.core import database as db
    import server

    conv = await db.create_conversation("Plan trust review test", mode="claude", project_dir=str(tmp_path))
    await db.update_conversation_fields(conv["id"], permission_profile="trust_review")
    root = await db.add_message(conv["id"], "user", "plan test")
    draft = await db.add_message(conv["id"], "assistant", "plan test", parent_id=root["id"])
    monkeypatch.setattr(server, "_generation_snapshots", {
        (conv["id"], root["id"], 8844): {"parent_id": root["id"], "draft_msg_id": draft["id"]},
    })
    monkeypatch.setattr(server, "_pending_hook_permissions", {})

    res_plan = await asyncio.wait_for(server.handle_cc_permission({
        "loom_conv_id": conv["id"],
        "permission_scope": "gen:8844",
        "tool_name": tool_name,
        "tool_input": {"plan": "My Plan"} if "exit" in tool_name.lower() else {},
    }), 2)
    assert res_plan.get("allow") is True
    assert res_plan.get("always") is False
    assert res_plan.get("decision_source") == "loom_policy"
    assert not server._pending_hook_permissions


@pytest.mark.parametrize("profile", ["strict", "balanced", "trusted"])
@pytest.mark.parametrize("tool_name", ["EnterPlanMode", "enter_plan_mode", "ExitPlanMode", "exit_plan_mode"])
async def test_plan_mode_still_prompts_under_other_profiles(tmp_path, monkeypatch, profile, tool_name):
    from exo.core import database as db
    import server

    conv = await db.create_conversation("Plan prompt test", mode="claude", project_dir=str(tmp_path))
    await db.update_conversation_fields(conv["id"], permission_profile=profile)
    root = await db.add_message(conv["id"], "user", "plan test")
    draft = await db.add_message(conv["id"], "assistant", "plan test", parent_id=root["id"])
    monkeypatch.setattr(server, "_generation_snapshots", {
        (conv["id"], root["id"], 8845): {"parent_id": root["id"], "draft_msg_id": draft["id"]},
    })
    monkeypatch.setattr(server, "_pending_hook_permissions", {})

    task = asyncio.create_task(server.handle_cc_permission({
        "loom_conv_id": conv["id"],
        "permission_scope": "gen:8845",
        "tool_name": tool_name,
        "tool_input": {"plan": "My Plan"} if "exit" in tool_name.lower() else {},
    }))
    try:
        async with asyncio.timeout(2):
            while not server._pending_hook_permissions:
                await asyncio.sleep(0.01)
            assert not task.done()
            req_id = next(iter(server._pending_hook_permissions))
            pending = server._pending_hook_permissions[req_id]
            assert pending["tool_name"] == tool_name
            assert pending["supports_allow_all"] is False
            assert await server._answer_pending_permission(req_id, {"allow": True}) is True
            res_plan = await task
            assert res_plan.get("allow") is True
            assert res_plan.get("decision_source") == "user"
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_acp_permissions_normalizes_plan_mode_tools(tmp_path):
    from exo.permissions import acp_permissions

    for raw, expected in (
        ("EnterPlanMode", "EnterPlanMode"),
        ("enter_plan_mode", "EnterPlanMode"),
        ("ExitPlanMode", "ExitPlanMode"),
        ("exit_plan_mode", "ExitPlanMode"),
    ):
        name, payload = acp_permissions.permission_action(
            {"toolCall": {"toolCallId": f"id-{raw}", "name": raw, "kind": "other", "rawInput": {}}},
            cwd=str(tmp_path),
            harness="antigravity",
        )
        assert name == expected
        assert payload["acp_identity"]["source"] == "acp_tool_name"


async def test_plan_ready_notifications_suppressed_under_trust_review(tmp_path):
    from types import SimpleNamespace
    from exo.core import database as db
    from exo.generation.claude_turn import _emit_plan_ready_if_review_required

    sent = []
    broadcast = []

    async def ws_send(conv_id, payload):
        sent.append((conv_id, payload))

    async def ws_broadcast_all(payload):
        broadcast.append(payload)

    deps = SimpleNamespace(ws_send=ws_send, ws_broadcast_all=ws_broadcast_all)
    conv = await db.create_conversation("Plan notif test", mode="gemini", project_dir=str(tmp_path))
    evt = {"plan": "Step 1", "plan_file": "plan.md", "tool_id": "t1"}

    await db.update_conversation_fields(conv["id"], permission_profile="trust_review")
    await _emit_plan_ready_if_review_required(deps, conv["id"], conv, evt)
    assert sent == []
    assert broadcast == []

    await db.update_conversation_fields(conv["id"], permission_profile="trusted")
    await _emit_plan_ready_if_review_required(deps, conv["id"], conv, evt)
    assert [p["type"] for _, p in sent] == ["plan_ready"]
    assert [p["type"] for p in broadcast] == ["plan_landed"]
