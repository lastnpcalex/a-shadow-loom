"""Admin child controls in Chromium; all HTTP responses are fixture-owned."""
import json
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote

import pytest
from playwright.async_api import async_playwright, expect


@pytest.mark.parametrize("width", [390, 1280])
async def test_admin_child_resume_cancel_and_history_preserve_notes(width):
    root = Path(__file__).resolve().parents[1] / "static" / "admin"
    base = {"kind": "child", "conv_id": 55, "branch_id": 88, "title": "Child <plain text>",
            "project_dir": "fixture", "mode": "local", "model": "Qwen fixture",
            "model_attestation": {"status": "configured", "verification_level": "launch_config"}}
    active = {**base, "run_id": "agent:active-child", "status": "running", "recovery_allowed": False}
    paused = {**base, "run_id": "agent:paused-child", "status": "paused", "recovery_allowed": True,
              "disclosure_state": "awaiting_human_release"}
    permission = {"request_id": "pending-note", "conv_id": 55, "run_id": "agent:active-child", "branch_id": 88,
                  "tool_name": "Read", "tool_input": {"file_path": "fixture"}, "title": "Review",
                  "input_summary": "Review input", "supports_allow_all": False}
    instance = {"instance": "fixture_a", "label": "Fixture A", "scheme": "http", "port": 61011,
                "available": True, "permissions": [permission], "generations": [active], "child_history": [paused]}
    posts, errors = [], []
    async def route_handler(route):
        request = route.request
        path = urlparse(request.url).path
        if path == "/":
            return await route.fulfill(body=(root / "index.html").read_text(encoding="utf-8"), content_type="text/html")
        if path.startswith("/assets/"):
            file = root / path.split("/")[-1]
            return await route.fulfill(body=file.read_text(encoding="utf-8"),
                content_type="text/css" if file.suffix == ".css" else "application/javascript")
        if path == "/api/supervision":
            return await route.fulfill(json={"instances": [instance]})
        if "/agent-runs/" in path:
            posts.append((path, request.post_data_json))
            if path.endswith("/resume"):
                instance["child_history"] = []
                instance["generations"].append({**paused, "status": "queued", "recovery_allowed": False})
                return await route.fulfill(json={"status": "queued"})
            instance["generations"][-1].update(status="cancel_requested", pid=123)
            return await route.fulfill(status=502, json={"detail": "Synthetic uncertain cancellation"})
        if path == "/api/meta":
            return await route.fulfill(json={"admin_port": 61010, "main_port": 61011,
                                            "test_port": 61012, "llama_port": 61111, "ttyd": {"port": 61112}})
        if path == "/api/llama-models":
            return await route.fulfill(json={"models": [], "current": None})
        if path == "/api/memory-services":
            return await route.fulfill(json={"services": []})
        if path.startswith("/api/") or path == "/tools/system-specs":
            return await route.fulfill(json={})
        await route.abort()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width": width, "height": 900})
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        await page.add_init_script("localStorage.setItem('loom-admin-view', 'activity')")
        await page.route("**/*", route_handler)
        try:
            await page.goto("http://admin.fixture/")
            note = page.locator(".permission-card textarea")
            await note.fill("Keep this approval note")
            history = page.locator("#child-history-card")
            await expect(history).to_be_visible()
            link = history.get_by_role("link", name="Chat", exact=True)
            params = parse_qs(urlparse(await link.get_attribute("href")).query)
            assert params["agent_run"] == ["paused-child"] and params["conversation"] == ["55"]
            assert await page.locator("#generations-list [data-kill-instance]").count() == 0
            await history.get_by_role("button", name="Resume child", exact=True).click()
            await page.locator("[data-confirm-ok]").click()
            cancel = page.locator('[data-child-run-id="agent:paused-child"][data-child-action="cancel"]')
            await expect(cancel).to_be_enabled()
            assert await page.evaluate("supervisionChildActions.size") == 0
            # A resume checking entry may outlive a bounded history snapshot.
            # Its later reappearance must clear the entry before controls render.
            await page.evaluate("supervisionChildActions.set(supervisionChildKey('fixture_a', 'agent:paused-child'), {instance:'fixture_a', action:'resume', phase:'checking', inFlight:false})")
            instance["generations"] = [active]
            instance["child_history"] = []
            await page.evaluate("refreshSupervision()")
            instance["generations"] = [active, {**paused, "status": "running", "pid": 123}]
            await page.evaluate("refreshSupervision()")
            await expect(cancel).to_be_enabled()
            assert await page.evaluate("supervisionChildActions.size") == 0
            await cancel.click()
            await page.locator("[data-confirm-ok]").click()
            await expect(page.get_by_role("button", name="Cancel requested…", exact=True)).to_be_disabled()
            await page.evaluate("refreshSupervision()")
            await page.evaluate("refreshSupervision()")
            assert len(posts) == 2 and all(data == {"conv_id": 55} for _, data in posts)
            assert unquote(posts[0][0]).endswith("/agent:paused-child/resume")
            assert unquote(posts[1][0]).endswith("/agent:paused-child/cancel")
            assert await page.evaluate("supervisionCancellations.size") == 0
            await expect(note).to_have_value("Keep this approval note")
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            instance["generations"] = [active]
            instance["child_history"] = [{**paused, "status": "cancelled", "pid": None, "recovery_allowed": False}]
            await page.evaluate("refreshSupervision()")
            assert await page.evaluate("supervisionChildActions.size") == 0
            await expect(history.get_by_role("button", name="Resume child", exact=True)).to_have_count(0)
            assert not errors, errors
        finally:
            await browser.close()
