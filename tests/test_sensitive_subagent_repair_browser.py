"""Real Chromium failure handoff and headerless-browser negative controls."""
import json
from urllib.parse import urljoin, urlparse

import pytest

from exo.core import database as db
from tests.test_agent_activity_browser import activity_browser, open_conversation


@pytest.mark.parametrize("status", ["failed", "paused"])
@pytest.mark.parametrize("no_referrer", [False, True])
async def test_stopped_failure_handoff_with_no_result(activity_browser, monkeypatch, tmp_path, status, no_referrer):
    import server
    page, conv, user, assistant, runs = activity_browser
    monkeypatch.setattr(server.loom_auth, "PAIRING_ENABLED", False)
    monkeypatch.setattr(server.loom_auth, "_browser_session", lambda scope: None)
    ordinary_send = server.api_add_message
    sent = []
    async def save_without_provider(conv_id, data):
        sent.append(data)
        message = await ordinary_send(conv_id, {**data, "launch_generation": False})
        message["generation_ids"] = []
        return message
    monkeypatch.setattr(server, "api_add_message", save_without_provider)
    row = await db.create_agent_run("failure-handoff", conv["id"], "SECRET private task",
        project_dir=str(tmp_path), parent_message_id=assistant["id"],
        access={"read": [], "write": [], "sensitive": True})
    await db.update_agent_run(row["run_id"], status="running", pid=123456789)
    requests = []
    page.on("request", lambda request: requests.append(request)
            if urlparse(request.url).path.endswith(f'/api/conversations/{conv["id"]}/agent-runs') else None)
    if no_referrer:
        await page.evaluate("""() => {
            const meta = document.createElement('meta'); meta.name = 'referrer';
            meta.content = 'no-referrer'; document.head.appendChild(meta);
        }""")
    await open_conversation(page, conv, assistant)
    await page.locator("#btn-agent-manager").click()
    card = page.locator('[data-run-id="failure-handoff"]')
    await card.locator(":scope > summary").click()
    assert await card.locator(".agent-release").is_hidden()
    await db.update_agent_run(row["run_id"], status=status, pid=None, error="SECRET failure")
    event = await db.append_agent_event(row["run_id"], "agent_" + status,
        {"status": status, "pid": None, "error": "SECRET failure"})
    await server._publish_agent_event(row, event)
    await card.locator(".agent-release").wait_for(state="visible")
    await card.locator(".agent-release > summary").click()
    assert await card.locator("[data-agent-use-result]").is_disabled()
    await card.locator(".agent-release-text").fill("Reviewed failure: use the smaller input")
    await page.locator("#user-input").fill("Unsent draft stays here")
    await page.evaluate("() => refreshAgentRuns()")
    assert await card.locator(".agent-release-text").input_value() == "Reviewed failure: use the smaller input"
    if no_referrer:
        assert requests and not requests[-1].headers.get("referer")
        assert not requests[-1].headers.get("origin")
    # Native APIRequestContext deliberately lacks browser Fetch Metadata.
    native = await page.context.request.get(urljoin(page.url, f'/api/agent-runs/{row["run_id"]}'))
    assert native.status == 200
    assert "SECRET" not in json.dumps(await native.json())
    logs = await page.context.request.get(urljoin(page.url, f'/api/agent-runs/{row["run_id"]}/events'))
    assert logs.status == 403
    await card.locator("[data-agent-release]").click()
    await page.wait_for_function("State.agentRuns.find(r => r.run_id === 'failure-handoff').released_result === 'Reviewed failure: use the smaller input'")
    assert len(sent) == 1 and sent[0]["content"] == "Reviewed failure: use the smaller input"
    assert await page.locator("#user-input").input_value() == "Unsent draft stays here"
    assert (await db.get_agent_run(row["run_id"]))["status"] == status
    projected = await server.api_get_agent_run(row["run_id"])
    assert projected["result"] == {"text": "Reviewed failure: use the smaller input"}
    assert "SECRET" not in json.dumps(projected)


async def test_missing_browser_proof_shows_recovery_notice(activity_browser, monkeypatch, tmp_path):
    import server
    page, conv, user, assistant, runs = activity_browser
    row = await db.create_agent_run("redacted-browser", conv["id"], "SECRET private task",
        project_dir=str(tmp_path), access={"read": [], "write": [], "sensitive": True})
    await db.update_agent_run(row["run_id"], status="failed", error="SECRET diagnostic")
    monkeypatch.setattr(server.loom_auth, "browser_request", lambda scope: False)
    await open_conversation(page, conv, assistant)
    await page.locator("#btn-agent-manager").click()
    card = page.locator('[data-run-id="redacted-browser"]')
    await card.locator(":scope > summary").click()
    assert "Private details are unavailable" in await card.locator(".agent-review-notice").text_content()
    assert await card.locator(".agent-release").is_hidden()
    assert "SECRET" not in await card.text_content()


async def test_child_deep_link_opens_exact_history_card_beyond_display_limit(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    await db.create_agent_run("old-linked-child", conv["id"], "Older reviewed task", parent_message_id=assistant["id"])
    await db.update_agent_run("old-linked-child", status="completed", result={"text": "Retained result"})
    for n in range(22):
        await db.create_agent_run(f"recent-child-{n}", conv["id"], "Recent task")
        await db.update_agent_run(f"recent-child-{n}", status="completed")
    url = urljoin(page.url, f'/?conversation={conv["id"]}&view=chat&branch={assistant["id"]}&agent_run=old-linked-child')
    await page.goto(url, wait_until="domcontentloaded")
    card = page.locator('[data-run-id="old-linked-child"]')
    await card.wait_for(state="visible")
    assert await card.get_attribute("open") is not None
    assert await card.locator(".agent-full-result").text_content() == "Retained result"
    cursor = await page.evaluate("State.loomCursor.leaf_message_id")
    assert cursor == assistant["id"]
    before = await page.evaluate("JSON.stringify(State.loomCursor)")
    assert not await page.evaluate("openAgentRun('unrelated-child-id')")
    assert before == await page.evaluate("JSON.stringify(State.loomCursor)")
