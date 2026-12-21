"""Real Chromium child-panel regression; disposable DB, random port, no provider."""
import asyncio
import contextlib
import json
import time

import pytest
import uvicorn

from exo.core import database as db
from exo.runtime.agent_events import ChildEventWriter
from exo.runtime.event_router import SubscriptionRouter
from tests.browser_diagnostics import record_navigations, write_navigations
from tests.test_fullstack_queue_isolation import _eventually, _free_port
from tests.lifecycle_metrics import browser_delta, browser_sample, observe

playwright = pytest.importorskip("playwright.async_api")


@pytest.fixture
async def activity_browser(tmp_database, tmp_path, monkeypatch, isolate_model_discovery):
    import server
    isolate_model_discovery()
    monkeypatch.setattr(server, '_CASUAL_CHAT_ROOT', tmp_path / 'ExoHome')
    monkeypatch.setattr(server, "_active_generations", {})
    monkeypatch.setattr(server, "_generation_snapshots", {})
    monkeypatch.setattr(server, "_active_websockets", {})
    monkeypatch.setattr(server, "_event_router", SubscriptionRouter())
    conv = await db.create_conversation("Activity fixture", mode="codex", project_dir=str(tmp_path))
    user = await db.add_message(conv["id"], "user", "Keep my branch and edit")
    assistant = await db.add_message(conv["id"], "assistant", "Saved answer", parent_id=user["id"], content_blocks=json.dumps([
        {"type": "tool_use", "name": "Read", "input": "fixture.txt", "result": "saved tool context"},
        {"type": "text", "text": "\n\n".join(f"Saved paragraph {n}" for n in range(60))},
    ]))
    runs = []
    for i in range(4):
        run = await db.create_agent_run(f"activity-{i}", conv["id"], f"Independent task {i}",
                                        requested_harness="codex", parent_message_id=user["id"])
        await db.update_agent_run(run["run_id"], status="running", started_at=time.time())
        runs.append(run)
    port = _free_port()
    uv_server = uvicorn.Server(uvicorn.Config(server.app, host="127.0.0.1", port=port,
                                             ws="websockets-sansio",
                                             log_level="warning", lifespan="off"))
    task = asyncio.create_task(uv_server.serve())
    await _eventually(lambda: uv_server.started)
    try:
        async with playwright.async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            context = await browser.new_context()
            page = await context.new_page()
            navigations = record_navigations(page)
            # Quota monitoring starts during page boot. Mock it before goto,
            # otherwise an in-flight live probe can outrun a test's later route.
            await page.route('**/api/provider-usage', lambda route: route.fulfill(json={'providers': []}))
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            await page.goto(f"http://127.0.0.1:{port}", wait_until="domcontentloaded")
            await page.wait_for_function("typeof loadConversation === 'function' && typeof State !== 'undefined'")
            await page.wait_for_function("!document.body.classList.contains('app-booting')")
            try:
                yield page, conv, user, assistant, runs
            finally:
                write_navigations(navigations, tmp_path)
            await browser.close()
            assert not errors, errors
    finally:
        # Only this fixture's random-port server; never the active Loom host.
        uv_server.should_exit = True
        await asyncio.wait_for(task, timeout=10)


async def open_conversation(page, conv, assistant):
    await page.evaluate("id => loadConversation(id)", conv["id"])
    await page.wait_for_function("State.ws?.readyState === WebSocket.OPEN && !_agentRefreshJob")


async def test_agent_latest_token_report_is_visible(activity_browser):
    import server
    page, conv, user, assistant, runs = activity_browser
    await open_conversation(page, conv, assistant)
    await page.locator('#btn-agent-manager').click()
    event = await db.append_agent_event(runs[0]['run_id'], 'usage', {'output_tokens': 1234})
    await server._publish_agent_event(runs[0], event)
    await page.wait_for_function("document.querySelector('[data-run-id=\"activity-0\"] .agent-elapsed').textContent.includes('1,234 tokens')")
    event = await db.append_agent_event(runs[0]['run_id'], 'usage', {'output_tokens': 1250})
    await server._publish_agent_event(runs[0], event)
    await page.wait_for_function("document.querySelector('[data-run-id=\"activity-0\"] .agent-elapsed').textContent.includes('1,250 tokens')")


async def test_sensitive_release_without_pairing(activity_browser, monkeypatch, tmp_path):
    import server
    page, conv, user, assistant, runs = activity_browser
    # Exercise the normal unpaired browser with its existing network access.
    monkeypatch.setattr(server.loom_auth, 'PAIRING_ENABLED', False)
    monkeypatch.setattr(server.loom_auth, '_browser_session', lambda scope: None)
    ordinary_send = server.api_add_message
    sent = []
    async def save_without_provider(conv_id, data):
        sent.append(data)
        # Preserve real cursor/message insertion; no provider in this UI fixture.
        message = await ordinary_send(conv_id, {**data, 'launch_generation': False})
        message['generation_ids'] = []
        return message
    monkeypatch.setattr(server, 'api_add_message', save_without_provider)
    private = await db.create_agent_run('private-review', conv['id'], 'Private inspection',
        project_dir=str(tmp_path), model_profile='local', parent_message_id=assistant['id'],
        access={'read': ['.'], 'write': [], 'sensitive': True})
    await db.update_agent_run(private['run_id'], status='completed',
                             result={'text': 'Raw private finding: SECRET'})
    await open_conversation(page, conv, assistant)
    await page.locator('#btn-agent-manager').click()
    card = page.locator('[data-run-id="private-review"]')
    assert await card.get_attribute('open') is None
    await card.locator(':scope > summary').click()
    assert await card.locator('.agent-release').get_attribute('open') is None
    await page.evaluate('() => refreshAgentRuns()')
    assert await card.locator('.agent-release').get_attribute('open') is None
    await card.locator('.agent-release > summary').click()
    await card.locator('[data-agent-release]').wait_for(state='visible')
    assert await card.locator('[data-agent-release]').is_disabled()
    assert (await card.locator('.agent-release-text').bounding_box())['height'] >= 220
    assert await card.locator('.agent-full-result').text_content() == 'Raw private finding: SECRET'
    # A native parent still cannot see raw results or release anything itself.
    assert (await server.api_get_agent_run('private-review'))['result'] is None
    await card.locator('[data-agent-use-result]').click()
    assert await card.locator('.agent-release-text').input_value() == 'Raw private finding: SECRET'
    assert await card.locator('.agent-release-preview').text_content() == 'Raw private finding: SECRET'
    assert (await server.api_get_agent_run('private-review'))['result'] is None
    await page.evaluate('() => refreshAgentRuns()')
    assert await card.locator('.agent-release-text').input_value() == 'Raw private finding: SECRET'
    await card.locator('.agent-release-text').fill('Reviewed: inspection passed')
    assert await card.locator('.agent-release-preview').text_content() == 'Reviewed: inspection passed'
    await card.locator('.agent-release-text').scroll_into_view_if_needed()
    await page.locator('#agent-manager-panel').screenshot(path=str(tmp_path / 'handoff-editor.png'))
    await page.set_viewport_size({'width': 390, 'height': 844})
    await page.wait_for_function("""() => {
        const box = document.querySelector('[data-run-id="private-review"] .agent-release-text').getBoundingClientRect();
        return box.x >= 0 && box.right <= innerWidth;
    }""")
    editor_box = await card.locator('.agent-release-text').bounding_box()
    assert editor_box and editor_box['x'] >= 0 and editor_box['x'] + editor_box['width'] <= 390
    await page.set_viewport_size({'width': 1280, 'height': 720})
    await page.locator('#user-input').fill('Unsent composer draft')
    await card.locator('[data-agent-release]').click()
    await page.wait_for_function("State.agentRuns.find(r => r.run_id === 'private-review').released_result === 'Reviewed: inspection passed'")
    projected = await server.api_get_agent_run('private-review')
    assert projected['result'] == {'text': 'Reviewed: inspection passed'}
    assert 'SECRET' not in json.dumps(projected)
    assert sent[-1]['content'] == 'Reviewed: inspection passed' and sent[-1]['launch_generation']
    assert await page.locator('#user-input').input_value() == 'Unsent composer draft'
    # Saved state survives a panel refresh, including the release confirmation.
    await page.evaluate('() => refreshAgentRuns()')
    await page.wait_for_function("!document.querySelector('[data-run-id=\"private-review\"]').dataset.releasing")
    assert await card.locator('.agent-release-status').text_content() == 'Handoff released to parent.'
    assert await card.locator('[data-agent-release]').is_disabled()
    assert await card.locator('.agent-released-text').text_content() == 'Reviewed: inspection passed'
    await card.locator('.agent-release-text').fill('Updated findings')
    async def fail_release(route):
        await route.fulfill(status=503, json={'detail': 'Temporary failure. Try again.'})
    await page.route('**/api/agent-runs/private-review/release', fail_release)
    await card.locator('[data-agent-release]').click()
    await page.wait_for_function("document.querySelector('[data-run-id=\"private-review\"] .agent-release-status').textContent.includes('Temporary failure')")
    assert await card.locator('.agent-release-text').input_value() == 'Updated findings'
    assert (await server.api_get_agent_run('private-review'))['result']['text'] == 'Reviewed: inspection passed'
    await page.unroute('**/api/agent-runs/private-review/release', fail_release)
    await card.locator('[data-agent-release]').click()
    await page.wait_for_function("State.agentRuns.find(r => r.run_id === 'private-review').released_result === 'Updated findings'")
    await page.wait_for_function("!document.querySelector('[data-run-id=\"private-review\"]').dataset.releasing")
    assert len(sent) == 2 and sent[-1]['content'] == 'Updated findings'
    await page.reload(wait_until='domcontentloaded')
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    await open_conversation(page, conv, assistant)
    await page.locator('#btn-agent-manager').click()
    await card.locator(':scope > summary').click()
    assert await card.locator('.agent-release').get_attribute('open') is None
    await card.locator('.agent-release > summary').click()
    await card.locator('.agent-release-text').wait_for(state='visible')
    assert await card.locator('.agent-release-text').input_value() == 'Updated findings'


async def test_failed_child_resume_updates_without_refresh_or_cursor_move(activity_browser, monkeypatch):
    import server
    from exo.runtime.agent_supervisor import AgentSupervisor
    page, conv, user, assistant, runs = activity_browser
    run = runs[0]
    await db.update_agent_run(run["run_id"], pid=123456789)
    monkeypatch.setattr(server, "_agent_supervisor", AgentSupervisor())  # no dispatcher/provider
    await open_conversation(page, conv, assistant)
    await page.locator("#btn-agent-manager").click()
    card = page.locator('.agent-run-card').filter(has_text='Independent task 0')
    await card.locator(':scope > summary').click()
    before = await page.evaluate("JSON.stringify({branch:State.activeBranchId,conv:State.currentConvId,cursor:State.loomCursor})")
    snapshot_ready, snapshot_release = asyncio.Event(), asyncio.Event()
    async def stale_snapshot(route):
        response = await route.fetch()
        snapshot_ready.set()
        await snapshot_release.wait()
        await route.fulfill(response=response)
    await page.route("**/api/conversations/*/agent-runs*", stale_snapshot)
    await page.evaluate("() => { void refreshAgentRuns(); }")
    await asyncio.wait_for(snapshot_ready.wait(), 10)
    await db.update_agent_run(run["run_id"], pid=None)  # provider teardown precedes terminal emission
    terminal = await db.append_agent_event(run["run_id"], "agent_failed", {"status":"failed", "error":"lost tool reply", "pid":None},
                                           run_state={"status":"failed", "error":"lost tool reply"})
    await server._publish_agent_event(run, terminal)
    resume = card.locator('[data-agent-resume]')
    await resume.wait_for(state='visible')
    snapshot_release.set()
    await page.wait_for_function("!_agentRefreshJob")
    await page.unroute("**/api/conversations/*/agent-runs*", stale_snapshot)
    assert await resume.is_visible()  # stale running PID must not hide recovery again
    await resume.click()
    await page.wait_for_function("State.agentRuns.find(r => r.run_id === 'activity-0').status === 'queued'")
    assert not await resume.is_visible()
    assert (await db.get_agent_run(run["run_id"]))["status"] == "queued"
    assert before == await page.evaluate("JSON.stringify({branch:State.activeBranchId,conv:State.currentConvId,cursor:State.loomCursor})")


async def test_child_bursts_preserve_dom_editor_scroll_and_hidden_panel(activity_browser, record_property):
    import server
    page, conv, user, assistant, runs = activity_browser
    frames = []
    page.on("websocket", lambda ws: ws.on("framereceived", lambda payload: frames.append(payload)))
    load_started = time.perf_counter()
    await open_conversation(page, conv, assistant)
    screen_load_ms = (time.perf_counter() - load_started) * 1000
    cdp = await page.context.new_cdp_session(page)
    await cdp.send("Performance.enable")
    await page.locator("#btn-agent-manager").click()
    await page.wait_for_selector(".agent-run-card")
    writers = [ChildEventWriter(run, server._publish_agent_event, server._publish_agent_events) for run in runs]
    try:
        for _ in range(80):
            await writers[0].emit("text_delta", {"text": "initial line\n"})
        await writers[0].flush()
        await page.wait_for_function("State.agentRuns.find(r => r.run_id === 'activity-0')._lastSequence === 80 && _agentRenderTimer == null")
        await page.evaluate("id => editMessage(id)", user["id"])
        # Finish the existing editor's deferred auto-size before measuring;
        # scroll instantly so CSS smooth-scrolling isn't the change under test.
        await page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        await page.evaluate("""() => {
            const card = document.querySelector('[data-run-id="activity-0"]');
            card.open = true;
            const tool = document.querySelector('.tool-block'); tool.classList.add('expanded');
            const editor = document.querySelector('.edit-message-input');
            editor.value = 'unsaved user edit'; editor.focus(); editor.setSelectionRange(3, 8);
            const output = card.querySelector('.agent-output'); output.scrollTop = 20;
            const list = document.getElementById('agent-activity-list'); list.scrollTop = 15;
            const messages = document.getElementById('messages-container'); messages.scrollTo({top:80, behavior:'instant'});
            window.activityBefore = {card, tool, editor, output, list, messages,
                cursor: JSON.stringify(State.loomCursor), branch: State.activeBranchId,
                msgScroll: messages.scrollTop, listScroll: list.scrollTop, outputScroll: output.scrollTop};
            window.childPaints = 0; const render = renderAgentActivity;
            renderAgentActivity = () => { window.childPaints++; return render(); };
        }""")
        async def burst(writer):
            for _ in range(200):
                await writer.emit("text_delta", {"text": "next\n"})
            await writer.flush()
        before = await browser_sample(cdp)
        burst_started = time.perf_counter()
        await asyncio.gather(*(burst(writer) for writer in writers))
        await page.wait_for_function("State.agentRuns.every(r => r._lastSequence >= 200) && _agentRenderTimer == null")
        burst_ms = (time.perf_counter() - burst_started) * 1000
        resource_metrics = browser_delta(before, await browser_sample(cdp))
        preserved = await page.evaluate("""() => {
            const b = activityBefore;
            return {card: b.card === document.querySelector('[data-run-id="activity-0"]'),
                open: b.card.open, tool: b.tool.isConnected && b.tool.classList.contains('expanded'),
                editor: b.editor.isConnected && b.editor.value === 'unsaved user edit',
                focus: document.activeElement === b.editor, caret: [b.editor.selectionStart, b.editor.selectionEnd],
                cursor: JSON.stringify(State.loomCursor) === b.cursor, branch: State.activeBranchId === b.branch,
                msgScroll: b.messages.scrollTop === b.msgScroll, listScroll: Math.abs(b.list.scrollTop - b.listScroll) < 2,
                outputScroll: b.output.scrollTop === b.outputScroll, paints: childPaints};
        }""")
        assert all(value is True for key, value in preserved.items() if key not in {"caret", "paints"}), json.dumps(preserved)
        assert preserved["caret"] == [3, 8]
        assert preserved["paints"] < 30, preserved
        batches = [json.loads(frame) for frame in frames if json.loads(frame).get("type") == "agent_event_batch"]
        assert len(batches) < 30
        assert sum(len(frame["events"]) for frame in batches) >= 800

        # Closed and background panels must not repaint, but state still lands.
        await page.evaluate("""() => {
            _closeAgentManager(); window.panelMutations = 0;
            window.panelObserver = new MutationObserver(rows => panelMutations += rows.length);
            panelObserver.observe(document.getElementById('agent-activity-list'), {childList:true, subtree:true, characterData:true});
        }""")
        await burst(writers[0])
        await page.wait_for_function("State.agentRuns.find(r => r.run_id === 'activity-0')._lastSequence === 480 && _agentRenderTimer == null")
        assert await page.evaluate("panelMutations") == 0
        # Emulate the visibility signal deterministically in headless Chromium.
        await page.evaluate("""() => {
            window.fixtureHidden = true;
            Object.defineProperty(document, 'hidden', {configurable:true, get:() => fixtureHidden});
            window.hiddenPaints = childPaints;
        }""")
        hidden_before = await browser_sample(cdp)
        await burst(writers[0])
        await page.wait_for_function("State.agentRuns.find(r => r.run_id === 'activity-0')._lastSequence === 680")
        # Include a bounded idle interval so timer cost isn't hidden by a short burst.
        await page.wait_for_timeout(1000)
        hidden_metrics = browser_delta(hidden_before, await browser_sample(cdp))
        # Calling the renderer's visibility guard is not a paint. Observe the
        # panel itself so an early return cannot count as hidden DOM work.
        assert await page.evaluate("panelMutations") == 0
        await page.evaluate("""() => { fixtureHidden = false; document.dispatchEvent(new Event('visibilitychange')); }""")
        await page.locator("#btn-agent-manager").click()
        assert await page.locator('[data-run-id="activity-0"] .agent-output').text_content() == await page.evaluate("State.agentRuns.find(r => r.run_id === 'activity-0').last_output")
        assert await page.evaluate("JSON.stringify(State.loomCursor) === activityBefore.cursor")
        # A real socket reconnect is independent of the visibility simulation:
        # preserve the active editor and expanded chat tool, not just our panel.
        reconnect_started = time.perf_counter()
        await page.evaluate("() => { window.previousSocket = State.ws; State.ws.close(); }")
        await page.wait_for_function("State.ws !== previousSocket && State.ws?.readyState === WebSocket.OPEN && !State.ws._needsSync && !_agentRefreshJob")
        assert await page.evaluate("activityBefore.editor.isConnected && activityBefore.editor.value === 'unsaved user edit'")
        assert await page.evaluate("activityBefore.tool.isConnected && activityBefore.tool.classList.contains('expanded')")
        assert await page.evaluate("activityBefore.card === document.querySelector('[data-run-id=\"activity-0\"]') && activityBefore.card.open")
        assert await page.evaluate("JSON.stringify(State.loomCursor) === activityBefore.cursor")
        observe(record_property, "child_burst", **resource_metrics,
                burst_events=800, burst_batches=len(batches), burst_paints=preserved["paints"], burst_ms=burst_ms,
                hidden_task_ms=hidden_metrics["task_ms"], hidden_wall_ms=hidden_metrics["wall_ms"],
                reconnect_ms=(time.perf_counter() - reconnect_started) * 1000, screen_load_ms=screen_load_ms,
                raytracer_canvas=await page.locator('#blackhole-container canvas').count())
    finally:
        for writer in writers:
            await writer.close()


async def test_paginated_replay_does_not_lose_live_tail_or_resurrect_completed_run(activity_browser):
    import server
    page, conv, user, assistant, runs = activity_browser
    run = runs[0]
    await db.append_agent_events(run["run_id"], [
        {"event_kind": "agent_started", "payload": {"task": run["task"]}},
        *[{"event_kind": "text_delta", "payload": {"text": f"{i},"}} for i in range(1200)],
    ])
    entered, release = asyncio.Event(), asyncio.Event()
    requests = []
    async def delay_first_page(route):
        requests.append(route.request.url)
        if "activity-0/events?after_sequence=0&" in route.request.url and not entered.is_set():
            entered.set()
            await release.wait()
        await route.continue_()
    await page.route("**/api/agent-runs/*/events?*", delay_first_page)
    await page.evaluate("id => loadConversation(id)", conv["id"])
    await asyncio.wait_for(entered.wait(), timeout=10)
    await page.wait_for_function("_subscribedRunIds.has('agent:activity-0')")
    terminal = await db.append_agent_event(run["run_id"], "agent_completed", {"status":"completed", "result":{"text":"complete"}},
                                           run_state={"status":"completed", "result":{"text":"complete"}})
    await server._publish_agent_event(run, terminal)
    await page.wait_for_function("State.agentRuns.find(r => r.run_id === 'activity-0').status === 'completed'")
    release.set()
    await page.wait_for_function("State.agentRuns.find(r => r.run_id === 'activity-0')._lastSequence === 1202 && !_agentRefreshJob")
    result = await page.evaluate("""() => { const r = State.agentRuns.find(r => r.run_id === 'activity-0');
        return {status:r.status, text:r.last_output, pending:r._pendingEvents?.size || 0}; }""")
    assert result == {"status":"completed", "text":"".join(f"{i}," for i in range(1200))[-12000:], "pending":0}
    assert len(requests) == 3, requests
    assert "after_sequence=500" in requests[1] and "after_sequence=1000" in requests[2]
    await page.evaluate("() => Promise.all([refreshAgentRuns(), refreshAgentRuns()])")
    assert len(requests) == 3  # No fetch from zero, no duplicate replay.
    await server._publish_agent_event(run, terminal)
    assert await page.evaluate("State.agentRuns.find(r => r.run_id === 'activity-0').status") == "completed"

    # An HTTP list captured before completion must not overwrite the newer
    # terminal state delivered on the socket while that response was delayed.
    snapshot_ready, snapshot_release = asyncio.Event(), asyncio.Event()
    async def stale_snapshot(route):
        response = await route.fetch()
        snapshot_ready.set()
        await snapshot_release.wait()
        await route.fulfill(response=response)
    await page.route("**/api/conversations/*/agent-runs*", stale_snapshot)
    await page.evaluate("() => { void refreshAgentRuns(); }")
    await asyncio.wait_for(snapshot_ready.wait(), timeout=10)
    other = runs[1]
    terminal = await db.append_agent_event(other["run_id"], "agent_completed", {"status":"completed"},
                                           run_state={"status":"completed"})
    await server._publish_agent_event(other, terminal)
    await page.wait_for_function("State.agentRuns.find(r => r.run_id === 'activity-1').status === 'completed'")
    snapshot_release.set()
    await page.wait_for_function("!_agentRefreshJob")
    assert await page.evaluate("State.agentRuns.find(r => r.run_id === 'activity-1').status") == "completed"

    # A delayed terminal from a previous attempt cannot dismiss the permission
    # of a newer attempt that reused the durable child ID.
    started = await db.append_agent_event(other["run_id"], "agent_started", {}, run_state={"status":"running"})
    await server._publish_agent_event(other, started)
    await page.wait_for_function("State.agentRuns.find(r => r.run_id === 'activity-1').status === 'running'")
    await page.evaluate("convId => handleWSMessage({scope:'run', run_id:'agent:activity-1', conv_id:convId, type:'permission_request', request_id:'fixture-new-attempt', tool_name:'FixtureReview'})", conv["id"])
    await server._publish_agent_event(other, terminal)
    await page.evaluate("() => new Promise(resolve => setTimeout(resolve, 100))")
    assert await page.evaluate("State.agentRuns.find(r => r.run_id === 'activity-1')._permissionPending")


@pytest.mark.parametrize('size', [(1280, 720), (390, 844)])
async def test_dock_approval_preserves_large_inputs_note_and_cursor(activity_browser, monkeypatch, tmp_path, size):
    import server
    page, conv, user, assistant, runs = activity_browser
    await page.set_viewport_size({'width': size[0], 'height': size[1]})
    await db.update_conversation_fields(conv["id"], permission_profile="strict")
    monkeypatch.setattr(server, "_pending_hook_permissions", {})
    # An older permission owner must remain reachable beyond the ordinary cap.
    for i in range(25):
        row = await db.create_agent_run(f'newer-{i}', conv['id'], f'Newer task {i}')
        await db.update_agent_run(row['run_id'], status='running')
    await open_conversation(page, conv, assistant)
    before = await page.evaluate("JSON.stringify({cursor:State.loomCursor, branch:State.activeBranchId})")
    request = asyncio.create_task(server.handle_cc_permission({
        "loom_conv_id": conv["id"], "agent_run_id": runs[0]["run_id"],
        "tool_name": "SensitiveRead", "tool_input": {"file_path": "fixture.txt", "detail": "large input " * 3000},
    }))
    try:
        await page.locator('#agent-dock-attention').wait_for(state='visible')
        await page.locator('#subagent-attention-bar').wait_for(state='visible')
        assert not await page.locator('#agent-manager-panel').is_visible()
        assert not await page.locator('#subagent-attention-drawer').is_visible()
        await page.locator('#subagent-attention-review').click()
        await page.locator('#subagent-attention-drawer').wait_for(state='visible')
        assert not await page.locator('#agent-manager-panel').is_visible()
        bounds = await page.locator('#subagent-attention-drawer').bounding_box()
        assert bounds['x'] >= 0 and bounds['x'] + bounds['width'] <= size[0] + 1
        card = page.locator('#subagent-attention-drawer .agent-attention-item').first
        await card.locator('.agent-request-arguments > summary').click()
        assert len(await card.locator('.agent-request-arguments pre').text_content()) > 30000
        await card.locator('.permission-feedback-input').fill('Use a local fixture')
        await page.evaluate('renderAgentActivity()')
        assert await card.locator('.permission-feedback-input').input_value() == 'Use a local fixture'
        await page.screenshot(path=str(tmp_path / 'agent-dock.png'))
        await card.locator('[data-action="deny"]').click()
        result = await asyncio.wait_for(request, 5)
        assert result['allow'] is False and result['feedback'] == 'Use a local fixture'
        await page.locator('#agent-dock-attention').wait_for(state='hidden')
        await page.locator('#subagent-attention-bar').wait_for(state='hidden')
        assert before == await page.evaluate("JSON.stringify({cursor:State.loomCursor, branch:State.activeBranchId})")
        assert not await page.locator('#notif-dropdown').is_visible()
    finally:
        if not request.done(): request.cancel()
        await asyncio.gather(request, return_exceptions=True)


async def test_pending_permission_answers_from_strip_above_composer(activity_browser, monkeypatch, tmp_path):
    import server
    page, conv, user, assistant, runs = activity_browser
    await db.update_conversation_fields(conv["id"], permission_profile="strict")
    monkeypatch.setattr(server, "_pending_hook_permissions", {})
    await open_conversation(page, conv, assistant)
    request = asyncio.create_task(server.handle_cc_permission({
        "loom_conv_id": conv["id"], "agent_run_id": runs[0]["run_id"],
        "tool_name": "SensitiveRead", "tool_input": {"file_path": "fixture.txt"},
    }))
    try:
        # Subagent requests never expand inside the composer; they appear in the quiet top pill.
        assert not await page.locator('#agent-attention-strip').is_visible()
        await page.locator('#subagent-attention-bar').wait_for(state='visible')
        await page.locator('#agent-dock-attention').wait_for(state='visible')
        composer_before = await page.locator('#input-area').bounding_box()
        await page.locator('#agent-dock-attention').click()
        drawer = page.locator('#subagent-attention-drawer')
        await drawer.wait_for(state='visible')
        # Reviewing a subagent approval does not force-open the Subagents manager panel.
        assert not await page.locator('#agent-manager-panel').is_visible()
        composer_after = await page.locator('#input-area').bounding_box()
        assert abs(composer_before['height'] - composer_after['height']) < 2
        assert await drawer.locator('[data-action="deny"]').count() == 1
        await page.screenshot(path=str(tmp_path / 'agent-panel-attention.png'))
        await drawer.locator('[data-action="deny"]').click()
        result = await asyncio.wait_for(request, 5)
        assert result['allow'] is False
        await page.locator('#agent-dock-attention').wait_for(state='hidden')
        await page.locator('#subagent-attention-bar').wait_for(state='hidden')
    finally:
        if not request.done(): request.cancel()
        await asyncio.gather(request, return_exceptions=True)


async def test_attention_allow_deny_visible_without_scrolling(activity_browser, monkeypatch):
    import server
    page, conv, user, assistant, runs = activity_browser
    await db.update_conversation_fields(conv["id"], permission_profile="strict")
    monkeypatch.setattr(server, "_pending_hook_permissions", {})
    await open_conversation(page, conv, assistant)
    await page.set_viewport_size({"width": 1280, "height": 720})
    # A long multi-line command is the case that pushed Allow/Deny below the fold.
    long_command = "\n".join(f"echo fixture line {n}" for n in range(60))
    request = asyncio.create_task(server.handle_cc_permission({
        "loom_conv_id": conv["id"], "agent_run_id": runs[0]["run_id"],
        "tool_name": "Bash", "tool_input": {"command": long_command},
    }))
    try:
        await page.locator('#subagent-attention-bar').wait_for(state='visible')
        await page.locator('#subagent-attention-review').click()
        await page.locator('#subagent-attention-drawer').wait_for(state='visible')
        allow = page.locator('#subagent-attention-drawer [data-action="allow"]').first
        await allow.wait_for(state='visible')
        geometry = await page.evaluate("""() => {
            const bottom = selector => document.querySelector(selector).getBoundingClientRect().bottom;
            return {
                allow: bottom('#subagent-attention-drawer [data-action="allow"]'),
                drawer: bottom('#subagent-attention-drawer'),
                viewport: window.innerHeight,
            };
        }""")
        # Allow must sit inside the review drawer without scrolling.
        assert geometry['allow'] <= geometry['drawer'] <= geometry['viewport'], geometry
        await page.locator('#subagent-attention-drawer [data-action="deny"]').first.click()
        result = await asyncio.wait_for(request, 5)
        assert result['allow'] is False
    finally:
        if not request.done(): request.cancel()
        await asyncio.gather(request, return_exceptions=True)


async def test_attention_pill_width_does_not_depend_on_request_count(activity_browser, monkeypatch, tmp_path):
    import server
    page, conv, user, assistant, runs = activity_browser
    await db.update_conversation_fields(conv["id"], permission_profile="strict")
    monkeypatch.setattr(server, "_pending_hook_permissions", {})
    await open_conversation(page, conv, assistant)
    await page.set_viewport_size({"width": 1280, "height": 720})
    pill_width = "() => document.querySelector('#subagent-attention-bar .subagent-attention-pill').getBoundingClientRect().width"
    summary = page.locator('#subagent-attention-summary')
    requests = []
    try:
        # One request names its task; two collapse to a short count. The pill must not jump between them.
        requests.append(asyncio.create_task(server.handle_cc_permission({
            "loom_conv_id": conv["id"], "agent_run_id": runs[0]["run_id"],
            "tool_name": "SensitiveRead", "tool_input": {"file_path": "one.txt"},
        })))
        await page.locator('#subagent-attention-bar').wait_for(state='visible')
        await page.wait_for_function("() => document.getElementById('subagent-attention-summary').textContent.startsWith('Subagent needs SensitiveRead approval')")
        single = await page.evaluate(pill_width)
        await page.screenshot(path=str(tmp_path / 'pill-single.png'))
        requests.append(asyncio.create_task(server.handle_cc_permission({
            "loom_conv_id": conv["id"], "agent_run_id": runs[1]["run_id"],
            "tool_name": "SensitiveRead", "tool_input": {"file_path": "two.txt"},
        })))
        await page.wait_for_function("() => document.getElementById('subagent-attention-summary').textContent.startsWith('2 subagents')")
        double = await page.evaluate(pill_width)
        await page.screenshot(path=str(tmp_path / 'pill-double.png'))
        assert abs(single - double) < 1, (single, double)
        # A truncated summary stays readable on hover.
        assert await summary.get_attribute('title') == await summary.text_content()
        await page.locator('#subagent-attention-review').click()
        for remaining in range(len(requests), 0, -1):
            await page.wait_for_function(f"() => document.querySelectorAll('#subagent-attention-drawer [data-action=\"deny\"]').length === {remaining}")
            await page.locator('#subagent-attention-drawer [data-action="deny"]').first.click()
        results = await asyncio.wait_for(asyncio.gather(*requests), 5)
        assert all(result['allow'] is False for result in results)
        await page.locator('#subagent-attention-bar').wait_for(state='hidden')
    finally:
        for request in requests:
            if not request.done(): request.cancel()
        await asyncio.gather(*requests, return_exceptions=True)


async def test_attention_uses_theme_warning_token(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    await open_conversation(page, conv, assistant)
    # Every approval signal reads the one warning token, so a theme that alters it recolors them all.
    await page.evaluate("document.documentElement.style.setProperty('--warning', 'rgb(18, 52, 86)')")
    # The card label for a waiting run is the same signal, so it follows the token too.
    await page.locator('#btn-agent-manager').click()
    await page.wait_for_function("() => document.querySelector('[data-run-id=\"activity-0\"]')")
    await page.evaluate("State.agentRuns.find(r => r.run_id === 'activity-0')._permissionPending = true; renderAgentActivity()")
    dock = await page.locator('#agent-dock-attention').evaluate('(el) => getComputedStyle(el).color')
    assert dock == 'rgb(18, 52, 86)'
    card_status = page.locator('[data-run-id="activity-0"] .agent-status')
    await card_status.wait_for(state='visible')
    assert await page.locator('[data-run-id="activity-0"]').get_attribute('data-status') == 'permission'
    assert await card_status.evaluate('(el) => getComputedStyle(el).color') == 'rgb(18, 52, 86)'
    await page.evaluate("document.documentElement.style.removeProperty('--warning'); State.agentRuns.find(r => r.run_id === 'activity-0')._permissionPending = false; renderAgentActivity()")


async def test_late_child_approval_reaches_agent_pill_without_refresh(activity_browser, monkeypatch):
    import server
    page, conv, user, assistant, runs = activity_browser
    await db.update_conversation_fields(conv["id"], permission_profile="strict")
    monkeypatch.setattr(server, "_pending_hook_permissions", {})
    await open_conversation(page, conv, assistant)
    # A child that starts after the page loaded is not subscribed until the run list refreshes.
    late = await db.create_agent_run("late-child", conv["id"], "Late child task",
                                     requested_harness="codex", parent_message_id=user["id"])
    await db.update_agent_run(late["run_id"], status="running", started_at=time.time())
    request = asyncio.create_task(server.handle_cc_permission({
        "loom_conv_id": conv["id"], "agent_run_id": late["run_id"],
        "tool_name": "SensitiveRead", "tool_input": {"file_path": "late.txt"},
    }))
    try:
        # The approval must reach the Agents pill with no hard refresh.
        await page.wait_for_function(
            "() => document.getElementById('agent-dock-attention')?.classList.contains('has-approvals')",
            timeout=5000)
    finally:
        if not request.done(): request.cancel()
        await asyncio.gather(request, return_exceptions=True)


async def test_child_approval_from_launching_page_reaches_pill_without_refresh(activity_browser, monkeypatch):
    import server
    page, conv, user, assistant, runs = activity_browser
    await db.update_conversation_fields(conv["id"], permission_profile="strict")
    monkeypatch.setattr(server, "_pending_hook_permissions", {})
    await open_conversation(page, conv, assistant)
    # Let the initial run-list load settle, so the child below really is created after it.
    await page.wait_for_function("Array.isArray(State.agentRuns) && !_agentRefreshJob")
    # The page that launched the child is its origin: the request is unicast there before the
    # run list reloads, and the bell entry it creates must not suppress the run-list refresh.
    client_id = await page.evaluate("_loomClientInstanceId")
    late = await db.create_agent_run("launched-child", conv["id"], "Launched child task",
                                     requested_harness="codex", parent_message_id=user["id"],
                                     client_instance_id=client_id)
    await db.update_agent_run(late["run_id"], status="running", started_at=time.time())
    assert not await page.evaluate("State.agentRuns.some(run => run.run_id === 'launched-child')")
    request = asyncio.create_task(server.handle_cc_permission({
        "loom_conv_id": conv["id"], "agent_run_id": late["run_id"],
        "tool_name": "SensitiveRead", "tool_input": {"file_path": "launched.txt"},
    }))
    try:
        await page.wait_for_function(
            "() => document.getElementById('agent-dock-attention')?.classList.contains('has-approvals')",
            timeout=5000)
        # The approval must not rest on a placeholder: the real run is listed and subscribed.
        await page.wait_for_function(
            "() => State.agentRuns.some(run => run.run_id === 'launched-child' && run.status === 'running')",
            timeout=5000)
    finally:
        if not request.done(): request.cancel()
        await asyncio.gather(request, return_exceptions=True)


async def test_parent_prompt_appears_inline_on_page_opened_mid_stream(activity_browser, monkeypatch):
    import server
    from pathlib import Path
    page, conv, user, assistant, runs = activity_browser
    workspace = Path(conv["project_dir"])
    await db.update_conversation_fields(conv["id"], permission_profile="strict")
    monkeypatch.setattr(server, "_pending_hook_permissions", {})
    class Live:
        def done(self):
            return False
    key = (conv["id"], user["id"], 41)
    monkeypatch.setattr(server, "_active_generations", {key: Live()})
    monkeypatch.setattr(server, "_generation_snapshots", {key: {"draft_msg_id": assistant["id"], "project_dir": str(workspace)}})
    # The page is open on the conversation while the reply streams, but it does not follow the
    # run, so the request arrives only as a notice. The approval must still show inline.
    await open_conversation(page, conv, assistant)
    # A live snapshot carries the thread it was launched in; the page's durable cursor must share it.
    cursor = await db.get_client_loom_cursor(conv["id"], await page.evaluate("_loomClientInstanceId"))
    server._generation_snapshots[key]["loom_thread_id"] = cursor["thread_id"]
    request = asyncio.create_task(server.handle_cc_permission({
        "loom_conv_id": conv["id"], "tool_name": "Bash", "tool_input": {"command": "ls"},
    }))
    try:
        # The approval must show inline in the reply, not only in the bell.
        await page.wait_for_function("() => document.querySelectorAll('.permission-prompt').length === 1", timeout=5000)
    finally:
        if not request.done(): request.cancel()
        await asyncio.gather(request, return_exceptions=True)


async def test_attention_opens_paused_worker_beyond_list_limit(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    await db.update_agent_run(runs[0]['run_id'], status='paused', pid=None, error='Waiting for a prerequisite')
    for i in range(25):
        row = await db.create_agent_run(f'busy-{i}', conv['id'], f'Newer task {i}')
        await db.update_agent_run(row['run_id'], status='running')
    await open_conversation(page, conv, assistant)
    before = await page.evaluate('JSON.stringify(State.loomCursor)')
    await page.locator('#agent-dock-attention').click()
    card = page.locator('[data-run-id="activity-0"]')
    await card.locator('[data-agent-resume]').wait_for(state='visible')
    assert await card.get_attribute('open') is not None
    assert await card.locator('.agent-error').text_content() == 'Waiting for a prerequisite'
    assert before == await page.evaluate('JSON.stringify(State.loomCursor)')


async def test_attention_decision_preserves_expansion_state(activity_browser, monkeypatch):
    import server
    page, conv, user, assistant, runs = activity_browser
    await db.update_conversation_fields(conv["id"], permission_profile="strict")
    monkeypatch.setattr(server, "_pending_hook_permissions", {})
    await open_conversation(page, conv, assistant)
    panel = page.locator('#agent-manager-panel')
    attention_btn = page.locator('#agent-dock-attention')

    # Case 1: Subagent approval uses flag tab state and composer-attached pill without shifting messages/composer or opening Subagents panel
    assert not await panel.is_visible()
    baseline = await page.evaluate("""() => ({
        inputTop: document.getElementById('input-area').getBoundingClientRect().top,
        inputHeight: document.getElementById('input-area').getBoundingClientRect().height,
        messagesTop: document.getElementById('messages-container').getBoundingClientRect().top,
    })""")
    req1 = asyncio.create_task(server.handle_cc_permission({
        "loom_conv_id": conv["id"], "agent_run_id": runs[0]["run_id"],
        "tool_name": "SensitiveRead", "tool_input": {"file_path": "fixture1.txt", "long_command": "a" * 300},
    }))
    try:
        await attention_btn.wait_for(state='visible')
        await page.locator('#input-area #subagent-attention-bar').wait_for(state='visible')
        pill_geom = await page.evaluate("""() => {
            const inputEl = document.getElementById('input-area');
            const input = inputEl.getBoundingClientRect();
            const inputRadius = parseFloat(getComputedStyle(inputEl).borderTopLeftRadius) || 0;
            const mc = document.getElementById('messages-container').getBoundingClientRect();
            const pillEl = document.querySelector('#subagent-attention-bar .subagent-attention-pill');
            const pill = pillEl.getBoundingClientRect();
            const radius = parseFloat(getComputedStyle(pillEl).borderTopLeftRadius) || 0;
            const reviewBtnRadius = parseFloat(getComputedStyle(document.getElementById('subagent-attention-review')).borderTopLeftRadius) || 0;
            return { inputTop: input.top, inputHeight: input.height, inputWidth: input.width, inputRadius, messagesTop: mc.top, pillBottom: pill.bottom, pillTop: pill.top, pillWidth: pill.width, pillHeight: pill.height, radius, reviewBtnRadius };
        }""")
        assert abs(pill_geom["inputHeight"] - baseline["inputHeight"]) < 1
        assert abs(pill_geom["messagesTop"] - baseline["messagesTop"]) < 1
        assert pill_geom["pillWidth"] < pill_geom["inputWidth"]
        assert pill_geom["pillHeight"] <= 28, pill_geom
        assert abs(pill_geom["radius"] - pill_geom["inputRadius"]) <= 2, pill_geom
        assert 4 <= pill_geom["radius"] <= 10, pill_geom
        assert 4 <= pill_geom["reviewBtnRadius"] <= 8, pill_geom
        assert 0 <= pill_geom["inputTop"] - pill_geom["pillBottom"] <= 12
        # Notification bell displays the subagent flag indicator when subagent permissions are pending
        bell_flag = await page.evaluate("""() => {
            const bell = document.getElementById('notif-bell');
            return {
                hasSubagent: bell.classList.contains('notif-has-subagent'),
                afterContent: getComputedStyle(bell, '::after').content,
            };
        }""")
        assert bell_flag["hasSubagent"] and '\u2691' in bell_flag["afterContent"], bell_flag
        # Browser tab shows distinct subagent_permission state (flag glyph), keeping 'permission' (!) for main chat
        await page.wait_for_function("() => !document.title.startsWith('(!)') && _browserTabState === 'subagent_permission'")
        favicon_href = await page.locator('#loom-favicon').get_attribute('href') or ''
        assert '%E2%9A%91' in favicon_href  # encoded ⚑
        # Dedicated attention indicator on dock uses flag + warning styling
        assert await attention_btn.is_visible()
        assert (await attention_btn.inner_text()).startswith('\u2691')
        assert 'has-approvals' in (await attention_btn.get_attribute('class') or '')
        await page.locator('#subagent-attention-review').click()
        drawer = page.locator('#subagent-attention-drawer')
        await drawer.wait_for(state='visible')
        assert not await panel.is_visible()
        expanded_geom = await page.evaluate("""() => {
            const input = document.getElementById('input-area').getBoundingClientRect();
            const pill = document.querySelector('#subagent-attention-bar .subagent-attention-pill').getBoundingClientRect();
            const drawer = document.getElementById('subagent-attention-drawer').getBoundingClientRect();
            return { inputTop: input.top, inputHeight: input.height, pillTop: pill.top, pillBottom: pill.bottom, drawerBottom: drawer.bottom };
        }""")
        assert abs(expanded_geom["inputHeight"] - baseline["inputHeight"]) < 1
        assert 0 <= expanded_geom["inputTop"] - expanded_geom["pillBottom"] <= 12
        assert expanded_geom["drawerBottom"] <= expanded_geom["pillTop"] + 1
        item = drawer.locator('.agent-attention-item').first
        # Command and summary text must extend into the container width instead of being crammed at 280px
        summary = item.locator('.notif-perm-summary').first
        await summary.wait_for(state='visible')
        summary_width = await summary.evaluate('(el) => el.getBoundingClientRect().width')
        assert summary_width > 400, f"Expected summary to extend into the container width (>400px), got {summary_width}px"
        # Notification bell distinguishes subagent requests from main requests
        await page.locator('#notif-bell').click()
        await page.locator('#notif-dropdown .notif-subagent-permission .notif-perm-badge-subagent').first.wait_for(state='visible')
        await page.locator('#notif-bell').click()
        await item.locator('[data-action="deny"]').click()
        res1 = await asyncio.wait_for(req1, 5)
        assert res1['allow'] is False
        await page.locator('#subagent-attention-bar').wait_for(state='hidden')
        assert not await panel.is_visible()
        await page.wait_for_function("() => _browserTabState !== 'subagent_permission' && _browserTabState !== 'permission'")
        assert not await attention_btn.is_visible()
    finally:
        if not req1.done(): req1.cancel()
        await asyncio.gather(req1, return_exceptions=True)

    # Case 2: Panel manually opened before decision -> stays open after decision (and shows Needs you inside panel)
    await page.locator('#btn-agent-manager').click()
    await panel.wait_for(state='visible')
    req2 = asyncio.create_task(server.handle_cc_permission({
        "loom_conv_id": conv["id"], "agent_run_id": runs[0]["run_id"],
        "tool_name": "SensitiveRead", "tool_input": {"file_path": "fixture2.txt"},
    }))
    try:
        await page.locator('#agent-attention').wait_for(state='visible')
        assert not await page.locator('#subagent-attention-bar').is_visible()
        item2 = page.locator('#agent-attention .agent-attention-item').first
        await item2.locator('[data-action="deny"]').click()
        res2 = await asyncio.wait_for(req2, 5)
        assert res2['allow'] is False
        await asyncio.sleep(0.2)
        assert await panel.is_visible()
    finally:
        if not req2.done(): req2.cancel()
        await asyncio.gather(req2, return_exceptions=True)

    # Case 3: Parent permission still uses 'permission' (!) and takes priority over subagent flag; bell distinguishes both
    await page.locator('#agent-manager-close').click()
    parent_req = asyncio.create_task(server.handle_cc_permission({
        "loom_conv_id": conv["id"], "tool_name": "Bash", "tool_input": {"command": "echo hi"},
    }))
    child_req = asyncio.create_task(server.handle_cc_permission({
        "loom_conv_id": conv["id"], "agent_run_id": runs[0]["run_id"],
        "tool_name": "SensitiveRead", "tool_input": {"file_path": "fixture3.txt"},
    }))
    try:
        await page.wait_for_function("() => _browserTabState === 'permission'")
        parent_href = await page.locator('#loom-favicon').get_attribute('href') or ''
        assert '>!<'.replace('<', '%3C') not in parent_href and '!' in parent_href
        await page.locator('#notif-bell').click()
        await page.locator('#notif-dropdown .notif-parent-permission .notif-perm-badge-parent').first.wait_for(state='visible')
        await page.locator('#notif-dropdown .notif-subagent-permission .notif-perm-badge-subagent').first.wait_for(state='visible')
        await page.locator('#notif-bell').click()
    finally:
        for req in (parent_req, child_req):
            if not req.done(): req.cancel()
        await asyncio.gather(parent_req, child_req, return_exceptions=True)


async def test_agent_counter_pill_is_compact_without_resizing_on_alert(activity_browser, monkeypatch):
    import server
    page, conv, user, assistant, runs = activity_browser
    await db.update_conversation_fields(conv["id"], permission_profile="strict")
    monkeypatch.setattr(server, "_pending_hook_permissions", {})
    await page.set_viewport_size({"width": 1440, "height": 900})
    await open_conversation(page, conv, assistant)
    await page.evaluate("switchView('chat')")
    await page.evaluate("() => document.fonts ? document.fonts.ready : Promise.resolve()")

    # Seed completed, failed, and 1 active run so all three dock badges sit side-by-side.
    await page.evaluate("""() => {
        const seed = [];
        for (let i = 0; i < 12; i++) seed.push({run_id: 'done-' + i, conversation_id: State.currentConvId, status: 'completed'});
        for (let i = 0; i < 4; i++) seed.push({run_id: 'fail-' + i, conversation_id: State.currentConvId, status: 'failed'});
        seed.push({run_id: 'activity-0', conversation_id: State.currentConvId, status: 'running', task: 'Compact counter test'});
        State.agentRuns = seed;
        renderAgentActivity();
    }""")
    await page.wait_for_function("document.getElementById('agent-manager-count').textContent === '1'")

    async def measure():
        return await page.evaluate("""() => {
            const box = sel => {
                const el = document.querySelector(sel);
                if (!el) return null;
                const r = el.getBoundingClientRect();
                return { x: r.x, y: r.y, width: r.width, height: r.height, right: r.right };
            };
            return {
                btn: box('#btn-agent-manager'),
                completed: box('.agent-dock-completed'),
                failed: box('.agent-dock-failed'),
                slot: box('.agent-manager-badge-slot'),
                count: box('#agent-manager-count'),
                attention: box('#agent-dock-attention'),
                model: box('#cc-model-inline'),
                canvas: box('#btn-canvas-toggle'),
            };
        }""")

    m_running = await measure()
    # Single-digit counter pill matches the compact completed/failed badge proportions instead of a wide 38px lozenge.
    assert m_running["count"]["width"] <= 22, m_running
    assert abs(m_running["count"]["height"] - m_running["failed"]["height"]) <= 1, m_running

    req = asyncio.create_task(server.handle_cc_permission({
        "loom_conv_id": conv["id"], "agent_run_id": "activity-0",
        "tool_name": "SensitiveRead", "tool_input": {"file_path": "compact.txt"},
    }))
    try:
        await page.locator('#agent-dock-attention').wait_for(state='visible')
        m_approval = await measure()
        assert abs(m_approval["btn"]["width"] - m_running["btn"]["width"]) < 0.5, (m_running, m_approval)
        assert abs(m_approval["model"]["x"] - m_running["model"]["x"]) < 0.5, (m_running, m_approval)
        assert abs(m_approval["canvas"]["x"] - m_running["canvas"]["x"]) < 0.5, (m_running, m_approval)
        # Alert flag fits inside the Agents button without covering the adjacent failed count badge.
        assert m_approval["attention"]["right"] <= m_approval["btn"]["right"] + 1, m_approval
        assert m_approval["attention"]["x"] >= m_approval["failed"]["right"] - 1, m_approval
    finally:
        if not req.done():
            req.cancel()
        await asyncio.gather(req, return_exceptions=True)


async def test_subagent_review_actions_avoid_cancel_button_and_double_click_cancel(activity_browser, monkeypatch):
    import server
    page, conv, user, assistant, runs = activity_browser
    await db.update_conversation_fields(conv["id"], permission_profile="strict")
    monkeypatch.setattr(server, "_pending_hook_permissions", {})
    await page.set_viewport_size({"width": 1280, "height": 720})
    await open_conversation(page, conv, assistant)
    await page.evaluate("""() => {
        window._testSentWs = [];
        window._testOrigWsSend = State.ws.send.bind(State.ws);
        State.ws.send = payload => {
            window._testSentWs.push(JSON.parse(payload));
            return window._testOrigWsSend(payload);
        };
        State.isStreaming = true;
        State._streamIsOurBranch = true;
        State._followingGenId = 'gen-double-click-guard';
        appendStreamingMessage();
        _removeStreamWaiting();
    }""")
    req = asyncio.create_task(server.handle_cc_permission({
        "loom_conv_id": conv["id"], "agent_run_id": runs[0]["run_id"],
        "tool_name": "Bash", "tool_input": {"command": "echo safe"},
    }))
    try:
        await page.locator('#subagent-attention-bar').wait_for(state='visible')
        await page.locator('#subagent-attention-review').click()
        await page.locator('#subagent-attention-drawer').wait_for(state='visible')
        allow_btn = page.locator('#subagent-attention-drawer [data-action="allow"]').first
        await allow_btn.wait_for(state='visible')
        geom = await page.evaluate("""() => {
            const rect = sel => document.querySelector(sel).getBoundingClientRect();
            const allow = rect('#subagent-attention-drawer [data-action="allow"]');
            const deny = rect('#subagent-attention-drawer [data-action="deny"]');
            const cancel = rect('.cancel-draft-btn');
            return {
                allowX: allow.x, denyX: deny.x,
                cancelX: cancel.x, cancelRight: cancel.right,
                cancelCenterX: cancel.x + cancel.width / 2,
                cancelCenterY: cancel.y + cancel.height / 2,
            };
        }""")
        assert geom["allowX"] > geom["cancelRight"] + 100, geom
        assert geom["denyX"] > geom["cancelRight"] + 100, geom

        await allow_btn.click()
        await page.locator('#subagent-attention-bar').wait_for(state='hidden')
        # Immediate stray click on Cancel right after dismissal must not cancel the turn.
        await page.mouse.click(geom["cancelCenterX"], geom["cancelCenterY"])
        sent_after_immediate = await page.evaluate("() => window._testSentWs.filter(m => m.action === 'cancel').length")
        assert sent_after_immediate == 0
        res = await asyncio.wait_for(req, 5)
        assert res["allow"] is True

        await page.wait_for_timeout(550)
        await page.locator('.cancel-draft-btn').click()
        sent_after_delay = await page.evaluate("() => window._testSentWs.filter(m => m.action === 'cancel').length")
        assert sent_after_delay == 1
    finally:
        await page.evaluate("if (window._testOrigWsSend && State.ws) State.ws.send = window._testOrigWsSend; removeStreamingMessage(); _clearTerminalStreamState();")
        if not req.done():
            req.cancel()
        await asyncio.gather(req, return_exceptions=True)


async def test_wide_subagent_actions_flank_centered_pill_and_jump_button_stays_clear(activity_browser, monkeypatch):
    import server
    page, conv, user, assistant, runs = activity_browser
    await db.update_conversation_fields(conv["id"], permission_profile="strict")
    monkeypatch.setattr(server, "_pending_hook_permissions", {})
    await page.set_viewport_size({"width": 1520, "height": 900})
    await open_conversation(page, conv, assistant)
    await page.evaluate("""() => {
        document.getElementById('workspace-left-close')?.click();
        document.getElementById('workspace-right-close')?.click();
        State.isStreaming = true;
        State._streamIsOurBranch = true;
        State._followingGenId = 'gen-flank-pill-check';
        appendStreamingMessage();
        _removeStreamWaiting();
        const mc = document.getElementById('messages-container');
        if (mc) { mc.style.scrollBehavior = 'auto'; mc.scrollTop = 100; }
    }""")
    req = asyncio.create_task(server.handle_cc_permission({
        "loom_conv_id": conv["id"], "agent_run_id": runs[0]["run_id"],
        "tool_name": "PowerShell", "tool_input": {"command": "Write-Output ok"},
    }))
    try:
        await page.locator('#subagent-attention-bar').wait_for(state='visible')
        await page.wait_for_timeout(150)
        # Collapsed pill keeps clear gap below #jump-to-latest
        collapsed_geom = await page.evaluate("""() => {
            const r = sel => document.querySelector(sel)?.getBoundingClientRect();
            return { pill: r('.subagent-attention-pill'), jump: r('#jump-to-latest') };
        }""")
        assert collapsed_geom["jump"]["bottom"] <= collapsed_geom["pill"]["top"] - 4, collapsed_geom

        await page.locator('#subagent-attention-review').click()
        await page.locator('#subagent-attention-drawer').wait_for(state='visible')
        await page.locator('#subagent-attention-drawer [data-action="allow"]').wait_for(state='visible')
        await page.wait_for_function("() => parseFloat(getComputedStyle(document.getElementById('jump-to-latest')).opacity) === 0")
        geom = await page.evaluate("""() => {
            const r = sel => document.querySelector(sel)?.getBoundingClientRect();
            const jumpCs = getComputedStyle(document.getElementById('jump-to-latest'));
            return {
                drawer: r('#subagent-attention-drawer'),
                note: r('#subagent-attention-drawer .permission-feedback-input'),
                allow: r('#subagent-attention-drawer [data-action="allow"]'),
                deny: r('#subagent-attention-drawer [data-action="deny"]'),
                pill: r('.subagent-attention-pill'),
                cancel: r('.cancel-draft-btn'),
                jumpStyleOpacity: parseFloat(jumpCs.opacity),
                jumpPointerEvents: jumpCs.pointerEvents,
            };
        }""")
        # Option A: centered popover capped at 680px above the pill, with inline note + cohesive [Allow ... Deny] cluster.
        assert geom["drawer"]["width"] <= 682, geom
        drawer_center = geom["drawer"]["left"] + geom["drawer"]["width"] / 2
        pill_center = geom["pill"]["left"] + geom["pill"]["width"] / 2
        assert abs(drawer_center - pill_center) <= 2, geom
        assert abs(geom["note"]["top"] - geom["allow"]["top"]) <= 4, geom
        assert geom["note"]["right"] <= geom["allow"]["left"] - 4, geom
        assert geom["allow"]["right"] < geom["deny"]["left"], geom
        assert geom["deny"]["left"] - geom["allow"]["right"] <= 200, geom
        assert geom["allow"]["left"] > geom["cancel"]["right"] + 90, geom
        assert geom["jumpStyleOpacity"] == 0 and geom["jumpPointerEvents"] == 'none', geom

        # Subagents panel actions also stay right-aligned away from bottom-left Cancel
        await page.locator('#btn-agent-manager').click()
        await page.locator('#agent-manager-panel').wait_for(state='visible')
        panel_geom = await page.evaluate("""() => {
            const r = sel => document.querySelector(sel)?.getBoundingClientRect();
            return {
                allow: r('#agent-attention [data-action="allow"]'),
                cancel: r('.cancel-draft-btn'),
            };
        }""")
        assert panel_geom["allow"]["left"] > panel_geom["cancel"]["right"] + 100, panel_geom
    finally:
        await page.evaluate("removeStreamingMessage(); _clearTerminalStreamState();")
        if not req.done():
            req.cancel()
        await asyncio.gather(req, return_exceptions=True)


