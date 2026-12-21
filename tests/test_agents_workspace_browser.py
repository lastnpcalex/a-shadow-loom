"""Docked Subagents Workspace pane and iframe-free Canvas UI regressions."""
import asyncio
import json
import time
from urllib.parse import urljoin
from exo.core import database as db
from tests.test_agent_activity_browser import activity_browser, open_conversation


async def test_subagents_workspace_docked_resize_expand_and_mutual_exclusion(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    await page.set_viewport_size({'width': 1920, 'height': 1080})
    await open_conversation(page, conv, assistant)
    await page.evaluate("switchView('chat'); workspaceSetOpen('right', true, false)")

    assert await page.locator('#agent-manager-anchor').evaluate('(el) => el.parentNode.id') == 'workspace-controls-right'
    await page.locator('#btn-agent-manager').click()
    await page.locator('#workspace-agents-pane').wait_for(state='visible')
    assert await page.locator('#workspace-right').evaluate('(el) => el.hidden')

    pane_box = await page.locator('#workspace-agents-pane').bounding_box()
    msg_box = await page.locator('#messages').bounding_box()
    assert pane_box and msg_box
    assert pane_box['x'] >= msg_box['x'] + msg_box['width'] - 1

    # Resize wider and verify width persists across closing/reopening.
    divider = await page.locator('#workspace-agents-resizer').bounding_box()
    await page.mouse.move(divider['x'] + 4, divider['y'] + 120)
    await page.mouse.down()
    await page.mouse.move(divider['x'] - 140, divider['y'] + 120)
    await page.mouse.up()
    resized = (await page.locator('#workspace-agents-pane').bounding_box())['width']
    assert resized > pane_box['width'] + 80
    saved = await page.evaluate("Number(localStorage.getItem('exo-agents-pane-width'))")
    assert saved > pane_box['width'] + 80

    # Expand toggle grows pane width and restores cleanly.
    await page.locator('#agent-pane-expand').click()
    assert await page.locator('#agent-pane-expand').get_attribute('aria-pressed') == 'true'
    expanded = (await page.locator('#workspace-agents-pane').bounding_box())['width']
    assert expanded >= resized
    await page.locator('#agent-pane-expand').click()
    assert await page.locator('#agent-pane-expand').get_attribute('aria-pressed') == 'false'

    # Mutual exclusion with Tree View and Mycelium pane.
    await page.locator('#workspace-tree').click()
    await page.locator('#workspace-tree-pane').wait_for(state='visible')
    assert await page.locator('#workspace-agents-pane').evaluate('(el) => el.hidden')

    await page.locator('#btn-agent-manager').click()
    await page.locator('#workspace-agents-pane').wait_for(state='visible')
    assert await page.locator('#workspace-tree-pane').evaluate('(el) => el.hidden')

    await page.locator('#agent-open-mycelial').click()
    await page.locator('#workspace-mycelial-pane').wait_for(state='visible')
    assert await page.locator('#workspace-agents-pane').evaluate('(el) => el.hidden')

    # Narrow desktop resize switches pane to full-width overlay without losing open state;
    # Studio ghost keeps translucent blur + backgroundImage none on #agent-manager-panel.
    await page.locator('#btn-agent-manager').click()
    await page.locator('#workspace-agents-pane').wait_for(state='visible')
    await page.evaluate("EXOAppearance.apply({...EXOAppearance.snapshot(), theme:'studio', surface:'ghost', ambience:'flat'})")
    studio_styles = await page.locator('#agent-manager-panel').evaluate('''el => ({
        background: getComputedStyle(el).backgroundImage,
        blur: getComputedStyle(el).backdropFilter,
    })''')
    assert studio_styles['background'] == 'none', studio_styles
    assert 'blur(' in studio_styles['blur'], studio_styles
    await page.set_viewport_size({'width': 390, 'height': 844})
    await page.wait_for_function("document.getElementById('workspace-agents-pane').classList.contains('agents-pane-overlay')")
    assert await page.locator('#workspace-agents-pane').is_visible()
    assert not await page.locator('#workspace-agents-resizer').is_visible()
    narrow_header = await page.evaluate("""() => {
        const pane = document.getElementById('workspace-agents-pane');
        const summary = document.getElementById('agent-pane-summary').getBoundingClientRect();
        const actions = document.querySelector('#workspace-agents-pane .agent-manager-header-actions').getBoundingClientRect();
        const pr = pane.getBoundingClientRect();
        return {
            bg: getComputedStyle(pane).backgroundColor,
            summaryLeft: summary.left, summaryRight: summary.right, summaryBottom: summary.bottom,
            actionsLeft: actions.left, actionsTop: actions.top,
            paneLeft: pr.left, paneRight: pr.right,
        };
    }""")
    assert narrow_header['bg'] not in ('', 'transparent', 'rgba(0, 0, 0, 0)'), narrow_header
    assert narrow_header['summaryLeft'] >= narrow_header['paneLeft'] - 1, narrow_header
    assert (narrow_header['summaryRight'] <= narrow_header['actionsLeft'] + 1
            or narrow_header['summaryBottom'] <= narrow_header['actionsTop'] + 1), narrow_header


async def test_subagents_workspace_search_filters_nesting_and_no_20_cap(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    parent_id = runs[0]['run_id']
    child = await db.create_agent_run(
        'nested-child-1', conv['id'], 'Inspect database schema migrations',
        parent_run_id=parent_id, requested_harness='codex', requested_model='gpt-5.4',
    )
    await db.update_agent_run(child['run_id'], status='completed', result={'text': 'Schema verified cleanly.'})
    await db.update_agent_run(runs[1]['run_id'], status='failed', error='Permission denied by fixture')
    for i in range(50):
        extra = await db.create_agent_run(f'bulk-worker-{i}', conv['id'], f'Bulk worker task {i}')
        await db.update_agent_run(extra['run_id'], status='completed')

    await page.set_viewport_size({'width': 1600, 'height': 960})
    await open_conversation(page, conv, assistant)
    await page.locator('#btn-agent-manager').click()
    await page.locator('#workspace-agents-pane').wait_for(state='visible')
    await page.wait_for_function("!_agentRefreshJob")

    cards = page.locator('#agent-activity-list .agent-run-card')
    initial_count = await cards.count()
    assert 18 <= initial_count < 55, initial_count  # Viewport-sized first page, not all 55 at once
    child_card = page.locator('[data-run-id="nested-child-1"]')
    assert await child_card.get_attribute('data-depth') == '1'

    # Parent appears immediately before its nested child in DFS order.
    ids = await page.evaluate(
        "[...document.querySelectorAll('#agent-activity-list .agent-run-card')].map(el => el.dataset.runId)"
    )
    assert ids.index(parent_id) + 1 == ids.index('nested-child-1'), ids

    # Scrolling to bottom incrementally loads the remaining runs beyond initial page size.
    for _ in range(5):
        if await cards.count() >= 55:
            break
        await page.evaluate("() => { const l = document.getElementById('agent-activity-list'); l.scrollTop = l.scrollHeight; }")
        await page.wait_for_timeout(150)
    assert await cards.count() == 55

    # Filter counts reflect full run inventory and filter cards cleanly.
    failed_pill = page.locator('.agent-filter-pill[data-agent-filter="failed"]')
    assert '(1)' in await failed_pill.inner_text()
    await failed_pill.click()
    await page.wait_for_function("document.querySelectorAll('#agent-activity-list .agent-run-card').length === 1")
    assert await page.locator('#agent-activity-list .agent-run-card').first.get_attribute('data-run-id') == runs[1]['run_id']

    await page.locator('.agent-filter-pill[data-agent-filter="all"]').click()
    await page.wait_for_function("document.querySelectorAll('#agent-activity-list .agent-run-card').length >= 18")
    await page.locator('#agent-search-input').fill('database schema')
    await page.wait_for_function("document.querySelectorAll('#agent-activity-list .agent-run-card').length === 1")
    assert await child_card.is_visible()


async def test_subagents_workspace_compact_k_counts_and_braille_infinite_scroll(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    conn = await db.get_db()
    now = time.time() - 500
    rows = [
        (
            f'bulk-k-{i:04d}', conv['id'], None, assistant['id'], None,
            f'Archive worker {i}', None, 'codex', 'gpt-5.4', None, None, 'codex', 'gpt-5.4', None,
            None, '[]', None, None, None, None, 'completed', None, None, None, None,
            json.dumps({'text': f'Finished {i}'}), None, 0, now - (1246 - i), now - (1246 - i), now, now,
        )
        for i in range(1246)
    ]
    await conn.executemany(
        """INSERT INTO agent_runs (
               run_id, conversation_id, parent_run_id, parent_message_id, loom_thread_id,
               task, image_request, requested_harness, requested_model, requested_effort,
               model_profile, effective_harness, effective_model, model_attestation,
               project_dir, path_scope, access, queue_reason, released_result, failure_kind,
               status, pid, pid_create_time, provider_session_id, client_instance_id,
               result, error, cancel_requested, created_at, started_at, heartbeat_at, completed_at
           ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        rows,
    )
    await conn.commit()

    await page.set_viewport_size({'width': 1600, 'height': 960})
    await open_conversation(page, conv, assistant)
    await page.locator('#btn-agent-manager').click()
    await page.locator('#workspace-agents-pane').wait_for(state='visible')
    await page.wait_for_function("!_agentRefreshJob")

    cards = page.locator('#agent-activity-list .agent-run-card')
    initial_count = await cards.count()
    assert 18 <= initial_count < 80, initial_count

    all_pill = page.locator('.agent-filter-pill[data-agent-filter="all"]')
    done_pill = page.locator('.agent-filter-pill[data-agent-filter="completed"]')
    summary_el = page.locator('#agent-pane-summary')
    assert '1.2k' in await all_pill.inner_text()
    assert '1,250' in (await all_pill.get_attribute('title') or '')
    assert '1.2k' in await done_pill.inner_text()
    assert '1.2k done' in await summary_el.inner_text()
    assert '1,246 done' in (await summary_el.get_attribute('title') or '')
    assert '1.2k' in await page.locator('#agent-dock-status .agent-dock-completed').inner_text()

    # Hold next paged scroll request briefly to assert visible in-panel braille loading state.
    page_req_entered = asyncio.Event()
    page_req_release = asyncio.Event()
    async def delay_next_page(route):
        if 'paged=1' in route.request.url and 'offset=0' not in route.request.url and not page_req_entered.is_set():
            page_req_entered.set()
            await page_req_release.wait()
        await route.continue_()

    await page.route('**/api/conversations/*/agent-runs*', delay_next_page)
    await page.evaluate("() => { const l = document.getElementById('agent-activity-list'); l.scrollTop = l.scrollHeight; }")
    await asyncio.wait_for(page_req_entered.wait(), timeout=5)
    await page.locator('#workspace-agents-pane .agent-scroll-loader.is-loading .agent-braille-spinner').wait_for(state='visible')
    page_req_release.set()
    await page.wait_for_function(f"document.querySelectorAll('#agent-activity-list .agent-run-card').length > {initial_count}")
    await page.unroute('**/api/conversations/*/agent-runs*', delay_next_page)


async def test_sensitive_local_agent_exposes_model_visible_id_disclosure_and_search(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    buried_uuid = 'a4f9c210-8e3b-4c21-9b12-deadbeef1234'
    parent_uuid = 'b7c8d9e0-1122-3344-5566-77889900aabb'
    parent_row = await db.create_agent_run(
        parent_uuid, conv['id'], 'Coordinator parent run',
        requested_harness='codex', requested_model='gpt-5.4', parent_message_id=assistant['id'],
    )
    await db.update_agent_run(parent_row['run_id'], status='completed', started_at=100.0, completed_at=105.0)
    private_row = await db.create_agent_run(
        buried_uuid, conv['id'], 'Inspect private env secrets',
        parent_run_id=parent_uuid, requested_harness='local', requested_model='qwen3',
        model_profile='local', parent_message_id=assistant['id'],
        access={'read': ['.'], 'write': [], 'sensitive': True},
    )
    await db.update_agent_run(
        private_row['run_id'], status='completed', pid=None,
        started_at=110.0, completed_at=120.0, result={'text': 'SECRET_PAYLOAD'},
    )
    conn = await db.get_db()
    newer_rows = [
        (
            f'newer-filler-{i:03d}', conv['id'], None, assistant['id'], None,
            f'Newer non-sensitive task {i}', None, 'codex', 'gpt-5.4', None, None, 'codex', 'gpt-5.4', None,
            None, '[]', None, None, None, None, 'completed', None, None, None, None,
            json.dumps({'text': f'Public {i}'}), None, 0, 1000.0 + i, 1000.0 + i, 1001.0 + i, 1002.0 + i,
        )
        for i in range(45)
    ]
    await conn.executemany(
        """INSERT INTO agent_runs (
               run_id, conversation_id, parent_run_id, parent_message_id, loom_thread_id,
               task, image_request, requested_harness, requested_model, requested_effort,
               model_profile, effective_harness, effective_model, model_attestation,
               project_dir, path_scope, access, queue_reason, released_result, failure_kind,
               status, pid, pid_create_time, provider_session_id, client_instance_id,
               result, error, cancel_requested, created_at, started_at, heartbeat_at, completed_at
           ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        newer_rows,
    )
    await conn.commit()

    await page.set_viewport_size({'width': 1600, 'height': 960})
    await open_conversation(page, conv, assistant)
    await page.locator('#btn-agent-manager').click()
    await page.locator('#workspace-agents-pane').wait_for(state='visible')
    await page.wait_for_function("!_agentRefreshJob")

    # Sensitive run at old timestamp is beyond page 0 initially.
    assert await page.locator(f'[data-run-id="{buried_uuid}"]').count() == 0
    # Hyphenated non-UUID IDs keep prefix + identifier instead of collapsing to the first word.
    assert await page.locator('[data-run-id="newer-filler-044"] .agent-run-id').inner_text() == 'newer-filler-0'

    search = page.locator('#agent-search-input')
    card = page.locator(f'[data-run-id="{buried_uuid}"]')
    spurious_appends = []
    delayed_first_search = False
    async def guard_search_scroll_race(route):
        nonlocal delayed_first_search
        url = route.request.url
        if 'paged=1' in url and 'q=' in url:
            if 'offset=0' not in url:
                spurious_appends.append(url)
            elif not delayed_first_search and 'q=a4f9c210' in url:
                delayed_first_search = True
                await asyncio.sleep(0.15)
        await route.continue_()

    await page.route('**/api/conversations/*/agent-runs*', guard_search_scroll_race)
    for query in ['a4f9c210', '#a4f9c210', f'agent:{buried_uuid}', 'awaiting_human_release']:
        await search.fill(query)
        await card.wait_for(state='visible')
        assert await card.locator('.agent-run-id').inner_text() == 'a4f9c210'
        assert await card.locator('.agent-sensitive-pill').inner_text() == 'Sensitive'
        assert await card.locator('.agent-disclosure-pill').inner_text() == 'Awaiting release'
    await page.unroute('**/api/conversations/*/agent-runs*', guard_search_scroll_race)
    assert spurious_appends == [], spurious_appends

    await card.locator('> summary').click()
    await card.locator('.agent-identity-bar').wait_for(state='visible')
    assert await card.locator('.agent-full-id').inner_text() == buried_uuid
    assert await card.locator('[data-agent-copy-id]').is_visible()
    assert 'b7c8d9e0' in await card.locator('.agent-parent-id').inner_text()
    assert 'awaiting_human_release' in await card.locator('.agent-model-view-state').inner_text()

    # Non-browser caller (human=False) cannot match or extract withheld private text via backend search.
    secret_res = await page.context.request.get(
        urljoin(page.url, f'/api/conversations/{conv["id"]}/agent-runs?paged=1&q=SECRET_PAYLOAD')
    )
    assert secret_res.status == 200
    secret_body = await secret_res.json()
    assert secret_body['runs'] == [] and secret_body['filtered_total'] == 0

    id_res = await page.context.request.get(
        urljoin(page.url, f'/api/conversations/{conv["id"]}/agent-runs?paged=1&q=a4f9c210')
    )
    assert id_res.status == 200
    id_body = await id_res.json()
    assert len(id_body['runs']) == 1
    assert id_body['runs'][0]['run_id'] == buried_uuid
    assert id_body['runs'][0]['task'] == 'Sensitive local task'
    assert id_body['runs'][0]['disclosure_state'] == 'awaiting_human_release'
    assert id_body['runs'][0]['result'] is None

    legacy_res = await page.context.request.get(
        urljoin(page.url, f'/api/conversations/{conv["id"]}/agent-runs')
    )
    assert isinstance(await legacy_res.json(), list)


async def test_subagents_workspace_rich_card_tools_thinking_markdown_and_lazy_replay(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    done_run = await db.create_agent_run(
        'rich-done-1', conv['id'], 'Summarize verification matrix',
        requested_harness='claude', requested_model='claude-opus-4-6',
    )
    await db.append_agent_events(done_run['run_id'], [
        {'event_kind': 'agent_launch_info', 'payload': {'effective_harness': 'claude', 'effective_model': 'claude-opus-4-6'}},
        {'event_kind': 'thinking_delta', 'payload': {'text': 'Checking edge cases first.'}},
        {'event_kind': 'tool_start', 'payload': {'tool_id': 't1', 'name': 'Read'}},
        {'event_kind': 'tool_input_chunk', 'payload': {'tool_id': 't1', 'json': '{"file_path":"server.py"}'}},
        {'event_kind': 'tool_result', 'payload': {'tool_id': 't1', 'content': 'ok lines 1-20', 'is_error': False}},
        {'event_kind': 'usage', 'payload': {'input_tokens': 410, 'output_tokens': 250}},
        {'event_kind': 'text_delta', 'payload': {'text': '# Report\n\n- **All checks green**'}},
        {'event_kind': 'agent_completed', 'payload': {'status': 'completed', 'result': {'text': '# Report\n\n- **All checks green**'}}},
    ], run_state={'status': 'completed', 'result': {'text': '# Report\n\n- **All checks green**'}})

    await page.set_viewport_size({'width': 1600, 'height': 960})
    await open_conversation(page, conv, assistant)
    await page.locator('#btn-agent-manager').click()
    card = page.locator('[data-run-id="rich-done-1"]')
    await card.wait_for(state='visible')

    # Historical replay waits until the user expands the completed card.
    assert await page.evaluate("State.agentRuns.find(r => r.run_id === 'rich-done-1')._eventsLoaded") is False
    await card.locator('> summary').click()
    await page.wait_for_function("State.agentRuns.find(r => r.run_id === 'rich-done-1')._eventsLoaded === true")

    await card.locator('.agent-tools-details').wait_for(state='visible')
    await card.locator('.agent-tools-details > summary').click()
    assert 'Read' in await card.locator('.agent-tool-name').inner_text()
    assert 'server.py' in await card.locator('.agent-tool-args-preview').inner_text()
    await card.locator('.agent-thinking-details > summary').click()
    assert 'Checking edge cases first.' in await card.locator('.agent-thinking-text').inner_text()
    await card.locator('.agent-result-details > summary').click()
    assert await card.locator('.agent-full-result h1').inner_text() == 'Report'
    assert await card.locator('.agent-full-result strong').inner_text() == 'All checks green'
    assert not await card.locator('.agent-output').is_visible()


async def test_subagent_attention_popup_and_iframe_free_canvas_ui(activity_browser, monkeypatch):
    import server
    page, conv, user, assistant, runs = activity_browser
    await db.update_conversation_fields(conv['id'], permission_profile='strict')
    monkeypatch.setattr(server, '_pending_hook_permissions', {})
    await page.set_viewport_size({'width': 1600, 'height': 960})
    await open_conversation(page, conv, assistant)

    # All Canvas iframes and fullview controls are gone from chat/tree/right sidebar.
    for selector in [
        '.canvas-node-iframe', '#workspace-canvas-iframe', '#workspace-canvas-pane-iframe',
        '#canvas-fullview-iframe', '#btn-canvas-focus', '#workspace-toggle-canvas', '#workspace-canvas-pane',
    ]:
        assert await page.locator(selector).count() == 0, selector

    # Right sidebar shows Canvas off -> Enable Canvas works and displays clean Canvas links without iframe.
    await page.evaluate("workspaceSetOpen('right', true, false)")
    await page.locator('#workspace-canvas-disabled').wait_for(state='visible')
    assert await page.locator('#workspace-canvas-enable').is_visible()
    await page.locator('#workspace-canvas-enable').click()
    await page.wait_for_function('Boolean(State.currentConv.canvas_enabled)')
    await page.locator('#workspace-canvas-links').wait_for(state='visible')
    assert await page.locator('#workspace-canvas-link').get_attribute('href') == f"/api/canvas/{conv['id']}/index.html"
    assert await page.locator('#workspace-canvas-copy').is_visible()
    assert await page.locator('#canvas-slug-pill').is_visible()

    # Subagent permission popup still appears above the composer independently of Subagents pane.
    req = asyncio.create_task(server.handle_cc_permission({
        'loom_conv_id': conv['id'], 'agent_run_id': runs[0]['run_id'],
        'tool_name': 'SensitiveWrite', 'tool_input': {'file_path': 'out.txt'},
    }))
    try:
        await page.locator('#subagent-attention-bar').wait_for(state='visible')
        assert await page.locator('#workspace-agents-pane').evaluate('(el) => el.hidden')
        await page.locator('#subagent-attention-review').click()
        await page.locator('#subagent-attention-drawer [data-action="allow"]').first.click()
        result = await asyncio.wait_for(req, 5)
        assert result['allow'] is True
    finally:
        if not req.done():
            req.cancel()
        await asyncio.gather(req, return_exceptions=True)


async def test_cooperative_airlock_policy_queue_redaction_and_composer_bar(activity_browser, tmp_path):
    page, conv, user, assistant, runs = activity_browser
    ws_dir = str(tmp_path)
    await db.update_conversation_fields(conv['id'], project_dir=ws_dir)
    await db.update_agent_run(runs[0]['run_id'], status='completed', result={'text': 'ok'})
    await db.update_agent_run(runs[1]['run_id'], status='completed', result={'text': 'ok'})

    # Seed: 2 clean awaiting-release, 1 zero-width PII-flagged awaiting-release, 1 auto-released guarded run.
    for rid, task_txt, scan_clean, result_txt in [
        ('airlock-clean-1', 'Check clean module A', True, 'Module A passed checks.'),
        ('airlock-clean-2', 'Check clean module B', True, 'Module B passed checks.'),
        ('airlock-flagged-1', 'Audit contact list', False, 'Found a\u200blice@example.com in draft.'),
    ]:
        await db.create_agent_run(
            rid, conv['id'], task_txt, project_dir=ws_dir, requested_harness='local',
            model_profile='local', parent_message_id=assistant['id'],
            access={'read': ['.'], 'write': [], 'sensitive': True},
        )
        scan = (
            {'clean': True, 'finding_count': 0, 'categories': [], 'findings': []}
            if scan_clean
            else {'clean': False, 'finding_count': 1, 'categories': ['obfuscated_email'],
                  'findings': [{'category': 'obfuscated_email', 'start': 6, 'end': 24, 'replacement': '[REDACTED:EMAIL]', 'match_preview': '[obfuscated email]'}]}
        )
        await db.update_agent_run(rid, status='completed', pid=None, result={'text': result_txt}, airlock_scan=scan)

    await db.create_agent_run(
        'airlock-auto-1', conv['id'], 'Guarded auto summary', project_dir=ws_dir,
        requested_harness='local', model_profile='local', parent_message_id=assistant['id'],
        access={'read': ['.'], 'write': [], 'sensitive': True},
    )
    await db.update_agent_run(
        'airlock-auto-1', status='completed', pid=None,
        result={'text': 'Zero findings auto.'}, released_result='Zero findings auto.',
        release_source='auto_guarded',
        airlock_scan={'clean': True, 'finding_count': 0, 'categories': [], 'findings': []},
    )

    await page.set_viewport_size({'width': 1600, 'height': 960})
    await open_conversation(page, conv, assistant)

    # Panel is closed: awaiting private handoffs still surface in the composer attention bar.
    await page.locator('#subagent-attention-bar').wait_for(state='visible')
    assert '3 private handoffs' in await page.locator('#subagent-attention-summary').inner_text()
    await page.locator('#subagent-attention-review').click()
    await page.locator('#subagent-attention-drawer [data-airlock-run-id="airlock-flagged-1"]').wait_for(state='visible')

    # Open Subagents pane, test Airlock policy mode toggle + blocklist persistence across reload.
    await page.locator('#btn-agent-manager').click()
    await page.locator('#workspace-agents-pane').wait_for(state='visible')
    await page.locator('#agent-airlock-queue').wait_for(state='visible')
    assert 'Auto-released' in await page.locator('[data-run-id="airlock-auto-1"] .agent-disclosure-pill').inner_text()

    await page.locator('[data-airlock-mode="guarded"]').click()
    await page.wait_for_function("document.querySelector('[data-airlock-mode=\"guarded\"]').classList.contains('active')")
    await page.locator('#agent-airlock-blocklist-toggle').click()
    await page.locator('#agent-airlock-blocklist-input').fill('Project Nightingale')
    await page.locator('#agent-airlock-blocklist-save').click()
    await page.wait_for_function("document.getElementById('agent-airlock-blocklist-toggle').textContent.includes('(1)')")

    await page.reload(wait_until='domcontentloaded')
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    await open_conversation(page, conv, assistant)
    await page.locator('#btn-agent-manager').click()
    await page.locator('#workspace-agents-pane').wait_for(state='visible')
    await page.wait_for_function("document.querySelector('[data-airlock-mode=\"guarded\"]').classList.contains('active')")
    assert await page.locator('#agent-airlock-blocklist-input').input_value() == 'Project Nightingale'

    # 1-click Redact & release on the obfuscated flagged item (and double-click only dispatches 1 /release), then batch Approve all clean.
    release_posts = []
    page.on('request', lambda req: release_posts.append(req.url) if '/release' in req.url and req.method == 'POST' and '/airlock/' not in req.url else None)
    await page.evaluate("""() => {
        const btn = document.querySelector('#agent-airlock-queue [data-airlock-redact-release="airlock-flagged-1"]');
        btn.click();
        btn.click();
    }""")
    await page.wait_for_function("document.querySelectorAll('#agent-airlock-queue .agent-airlock-item').length === 2")
    flagged_row = await db.get_agent_run('airlock-flagged-1')
    assert flagged_row['released_result'] == 'Found [REDACTED:EMAIL] in draft.'
    assert len(release_posts) == 1

    await page.locator('#agent-airlock-queue [data-airlock-approve-clean]').click()
    await page.locator('#agent-airlock-queue').wait_for(state='hidden')
    assert (await db.get_agent_run('airlock-clean-1'))['released_result'] == 'Module A passed checks.'
    assert (await db.get_agent_run('airlock-clean-2'))['released_result'] == 'Module B passed checks.'


async def test_airlock_recency_branch_scope_and_dismiss_persistence(activity_browser, tmp_path):
    page, conv, user, assistant, runs = activity_browser
    ws_dir = str(tmp_path)
    await db.update_conversation_fields(conv['id'], project_dir=ws_dir)
    for r in runs:
        await db.update_agent_run(r['run_id'], status='completed', result={'text': 'ok'})

    now = time.time()
    side_branch = await db.add_message(conv['id'], 'assistant', 'Alternate branch', parent_id=user['id'])

    # Old (>24h), empty failed, and off-branch runs must not flood the composer bar.
    await db.create_agent_run(
        'hist-old', conv['id'], 'Old private run', project_dir=ws_dir,
        requested_harness='local', model_profile='local', parent_message_id=assistant['id'],
        access={'read': ['.'], 'write': [], 'sensitive': True},
    )
    await db.update_agent_run(
        'hist-old', status='completed', pid=None, completed_at=now - 26 * 3600,
        result={'text': 'Ancient output'},
        airlock_scan={'clean': True, 'finding_count': 0, 'categories': [], 'findings': []},
    )
    await db.create_agent_run(
        'empty-failed', conv['id'], 'Empty failure', project_dir=ws_dir,
        requested_harness='local', model_profile='local', parent_message_id=assistant['id'],
        access={'read': ['.'], 'write': [], 'sensitive': True},
    )
    await db.update_agent_run('empty-failed', status='failed', pid=None, completed_at=now, result={'error': 'crashed'})
    await db.create_agent_run(
        'other-branch-fresh', conv['id'], 'Other branch private task', project_dir=ws_dir,
        requested_harness='local', model_profile='local', parent_message_id=side_branch['id'],
        access={'read': ['.'], 'write': [], 'sensitive': True},
    )
    await db.update_agent_run(
        'other-branch-fresh', status='completed', pid=None, completed_at=now,
        result={'text': 'Side branch summary'},
        airlock_scan={'clean': True, 'finding_count': 0, 'categories': [], 'findings': []},
    )

    # Fresh run on the active branch DOES surface and can be 1-click dismissed while keeping card release intact.
    await db.create_agent_run(
        'active-branch-fresh', conv['id'], 'Active branch private audit', project_dir=ws_dir,
        requested_harness='local', model_profile='local', parent_message_id=assistant['id'],
        access={'read': ['.'], 'write': [], 'sensitive': True},
    )
    await db.update_agent_run(
        'active-branch-fresh', status='completed', pid=None, completed_at=now,
        result={'text': 'Active branch findings'},
        airlock_scan={'clean': True, 'finding_count': 0, 'categories': [], 'findings': []},
    )

    async def open_assistant_branch():
        await page.evaluate("id => loadConversation(id, { view: 'chat' })", conv['id'])
        await page.wait_for_function("State.ws?.readyState === WebSocket.OPEN && !_agentRefreshJob")
        await page.evaluate("id => switchToBranch(id, id, { exact: true })", assistant['id'])
        await page.wait_for_function(
            "id => Array.isArray(State.messages) && State.messages.some(m => String(m.id) === String(id))",
            arg=assistant['id'],
        )

    await open_assistant_branch()
    await page.locator('#subagent-attention-bar').wait_for(state='visible')
    summary_text = await page.locator('#subagent-attention-summary').inner_text()
    assert 'Active branch private audit' in summary_text
    assert 'Other branch private task' not in summary_text
    await page.locator('#subagent-attention-dismiss').wait_for(state='visible')

    # Dismissing hides the composer bar and persists across reload.
    await page.locator('#subagent-attention-dismiss').click()
    await page.locator('#subagent-attention-bar').wait_for(state='hidden')
    await page.reload(wait_until='domcontentloaded')
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    await open_assistant_branch()
    assert await page.locator('#subagent-attention-bar').is_hidden()

    # Inside Agents panel, manual .agent-release on the dismissed card still works; Dismiss all clears remaining queue.
    await page.locator('#btn-agent-manager').click()
    await page.locator('#workspace-agents-pane').wait_for(state='visible')
    await page.locator('#agent-airlock-queue [data-airlock-dismiss="other-branch-fresh"]').click()
    await page.locator('#agent-airlock-queue').wait_for(state='hidden')
    card = page.locator('[data-run-id="active-branch-fresh"]')
    await card.locator(':scope > summary').click()
    await card.locator('.agent-release').wait_for(state='visible')
    await card.locator('.agent-release > summary').click()
    await card.locator('[data-agent-use-result]').click()
    await card.locator('[data-agent-release-only]').click()
    await page.wait_for_function("() => State.agentRuns.find(r => r.run_id === 'active-branch-fresh')?.released_result === 'Active branch findings'")
