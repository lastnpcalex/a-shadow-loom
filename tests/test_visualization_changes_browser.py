"""Navigation, grouped workspace lists and themed information in Chromium."""
import re
from pathlib import Path

from tests.test_agent_activity_browser import activity_browser, open_conversation


async def test_describe_focus_aligns_with_composer_at_wide_and_mobile_widths(activity_browser):
    page, conv, _, assistant, _ = activity_browser
    await open_conversation(page, conv, assistant)
    await page.evaluate("document.getElementById('describe-context-bar').classList.remove('hidden')")
    for width in (1560, 1280, 390, 320):
        await page.set_viewport_size({'width': width, 'height': 900})
        await page.evaluate('syncWorkspaceLayout()')
        bar = page.locator('#describe-context-bar')
        parent_box = await page.locator('#input-area').bounding_box()
        bar_box = await bar.bounding_box()
        # Commit adc1e73 keeps the collapsed describe bar fit-content aligned
        # with the model picker inside #input-area; it expands when opened.
        if width >= 768:
            row_box = await page.locator('#input-row').bounding_box()
            assert bar_box['x'] >= row_box['x'] - 2, (width, row_box, bar_box)
            assert bar_box['x'] + bar_box['width'] <= row_box['x'] + row_box['width'] + 2, (width, row_box, bar_box)
        else:
            assert bar_box['x'] >= parent_box['x'] - 2, (width, parent_box, bar_box)
            assert bar_box['x'] + bar_box['width'] <= parent_box['x'] + parent_box['width'] + 2, (width, parent_box, bar_box)
        assert not await page.locator('#describe-context').is_visible()
        await bar.locator('summary').click()
        await page.locator('#describe-context').fill('Keep the focus draft')
        open_box = await bar.bounding_box()
        textarea = await page.locator('#describe-context').bounding_box()
        assert textarea['x'] >= open_box['x']
        assert textarea['x'] + textarea['width'] <= open_box['x'] + open_box['width'] + 1
        assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        await bar.locator('summary').click()
        assert await page.locator('#describe-context').input_value() == 'Keep the focus draft'


async def test_reconstructed_wait_keeps_startup_status_until_model_output(activity_browser):
    page, conv, user, assistant, _ = activity_browser
    await open_conversation(page, conv, assistant)
    result = await page.evaluate('''() => {
        const status = 'Provider response started · Max effort · waiting for model output…';
        const snap = {cc_model: 'claude-haiku-5-5', content_blocks: [], full_text: '',
            status_text: status, time_to_first_token_ms: null};
        _reconstructFromSnapshot(snap);
        const waiting = streamingDiv.querySelector('.stream-waiting-text').textContent;
        _reconstructFromSnapshot({...snap, time_to_first_token_ms: 0,
            content_blocks: [{type: 'thinking', text: 'A received summary'}]});
        const afterOutput = streamingDiv.querySelector('.turn-lifecycle-text').textContent;
        removeStreamingMessage();
        _clearTerminalStreamState();
        return {waiting, afterOutput};
    }''')
    assert result['waiting'] == 'Provider response started · Max effort · waiting for model output…'
    assert result['afterOutput'] == 'Reconnected — streaming in progress'


async def test_turn_status_keeps_one_surface_and_one_clock(activity_browser):
    page, conv, user, assistant, _ = activity_browser
    await open_conversation(page, conv, assistant)
    result = await page.evaluate("""() => {
        _streamStartTime = Date.now() - 90000;   // the turn has been running a while
        _reconstructFromSnapshot({cc_model: 'claude-haiku-5-5', content_blocks: [],
            full_text: '', status_text: 'Connecting live updates…', time_to_first_token_ms: null});
        const footer = streamingDiv.querySelector('.stream-thinking-footer');
        const read = el => { const s = getComputedStyle(el);
            return {family: s.fontFamily, size: s.fontSize, color: s.color,
                    opacity: s.opacity, order: s.order, basis: s.flexBasis}; };
        const waiting = footer.querySelector('.stream-waiting');
        const life = footer.querySelector('.turn-lifecycle-status');
        const waitingStyle = read(waiting);
        waiting.style.display = 'none';
        life.classList.remove('hidden');
        const lifeStyle = read(life);
        waiting.style.display = '';
        life.classList.add('hidden');
        return {waitingStyle, lifeStyle};
    }""")
    assert result['waitingStyle'] == result['lifeStyle'], result

    await page.wait_for_timeout(5200)   # the old line only printed seconds after 4s
    text = await page.evaluate(
        "() => streamingDiv.querySelector('.stream-waiting-text').textContent")
    assert 'Connecting live updates' in text
    # The turn clock lives in .gen-timer; the status line must not start a second.
    assert not re.search(r'\b\d+s\b', text), text
    await page.evaluate("removeStreamingMessage(); _clearTerminalStreamState()")


async def test_post_output_status_mutates_looming_inline(activity_browser):
    page, conv, user, assistant, _ = activity_browser
    await open_conversation(page, conv, assistant)
    result = await page.evaluate("""() => {
        appendStreamingMessage();
        _removeStreamWaiting();
        showGenStatus('Working — executing tool(s)...');
        const footer = streamingDiv.querySelector('.stream-thinking-footer');
        const phase = footer.querySelector('.looming-phase');
        const text = phase.querySelector('.looming-text').textContent;
        const ellipsisHidden = phase.querySelector('.looming-ellipsis').classList.contains('hidden');
        const lifeVisible = getComputedStyle(footer.querySelector('.turn-lifecycle-status')).display !== 'none';
        const cancelBox = footer.querySelector('.cancel-draft-btn').getBoundingClientRect();
        const phaseBox = phase.getBoundingClientRect();
        const timerBox = footer.querySelector('.gen-timer').getBoundingClientRect();

        showGenStatus('Reconnected — streaming in progress', true);
        const reconnectText = phase.querySelector('.looming-text').textContent;
        const reconnectEllipsisHidden = phase.querySelector('.looming-ellipsis').classList.contains('hidden');

        hideGenStatus();
        const resetText = phase.querySelector('.looming-text').textContent;
        const resetEllipsisHidden = phase.querySelector('.looming-ellipsis').classList.contains('hidden');
        const resetHasStatus = phase.classList.contains('has-status');
        removeStreamingMessage();
        _clearTerminalStreamState();
        return {
            text, ellipsisHidden, lifeVisible,
            sameRowAsCancel: Math.abs(phaseBox.y - cancelBox.y) < 10,
            sameRowAsTimer: Math.abs(phaseBox.y - timerBox.y) < 10,
            reconnectText, reconnectEllipsisHidden,
            resetText, resetEllipsisHidden, resetHasStatus,
        };
    }""")
    assert result == {
        "text": "Working — executing tool(s)",
        "ellipsisHidden": False,
        "lifeVisible": False,
        "sameRowAsCancel": True,
        "sameRowAsTimer": True,
        "reconnectText": "Reconnected — streaming in progress",
        "reconnectEllipsisHidden": True,
        "resetText": "Looming",
        "resetEllipsisHidden": False,
        "resetHasStatus": False,
    }, result


async def test_visualization_changes(activity_browser):
    page, conv, user, assistant, _ = activity_browser
    dialogs = []
    page.on('dialog', lambda dialog: dialogs.append(dialog.message))
    await open_conversation(page, conv, assistant)
    await page.evaluate('''() => {
        State.conversations = [
            {id:901,title:'Star fixture',starred:true,folder:'Research'},
            {id:902,title:'Private fixture',nsfw:true,folder:'Research'},
            {id:903,title:'Work fixture',folder:'Writing'},
            {id:904,title:'Loose fixture'}];
        State.convFolderCollapsed = {};
        setWorkspaceLeftMode(true); renderChatWorkspace();
    }''')
    assert await page.locator('.workspace-conversation-group summary').all_text_contents() == [
        'Pins (1)', 'Not for Work (1)', 'Research (2)', 'Writing (1)', 'Unfiled (1)']
    assert await page.locator('.workspace-conversation-group').evaluate_all('(nodes)=>nodes.map(n=>n.open)') == [True,False,False,False,False]
    await page.locator('.workspace-conversation-group summary').filter(has_text='Writing').click()
    # The native details toggle event persists the choice asynchronously.
    await page.wait_for_function("State.convFolderCollapsed['Writing'] === false")
    await page.evaluate('renderChatWorkspace()')
    assert await page.locator('.workspace-conversation-group').filter(has_text='Writing').evaluate('(n)=>n.open')
    await page.locator('#workspace-conversation-filter').fill('Work fixture')
    await page.wait_for_function("document.querySelector('#workspace-conversations').textContent.includes('Work fixture')")
    assert await page.locator('.workspace-conversation-group').count() == 1

    await page.evaluate("document.getElementById('describe-context-bar').classList.remove('hidden')")
    assert not await page.locator('#describe-context').is_visible()
    await page.locator('#describe-context-bar summary').click()
    await page.locator('#describe-context').fill('Focus on composition')
    await page.locator('#describe-context-bar summary').click()
    assert await page.locator('#describe-context').input_value() == 'Focus on composition'

    await page.evaluate("showToast('Turn landed fixture', 'warning')")
    assert await page.locator('.toast').count() == 0
    await page.locator('#notif-bell').click()
    assert await page.locator('#notif-list').get_by_text('Turn landed fixture', exact=False).is_visible()
    await page.locator('#notif-bell').click()
    await page.evaluate("showCopyLinkDialog('https://example.test/canvas')")
    assert await page.get_by_role('dialog', name='Copy Canvas link').is_visible()
    await page.keyboard.press('Escape')
    assert await page.get_by_role('dialog', name='Copy Canvas link').count() == 0

    await page.locator('#btn-home').click()
    await page.wait_for_function("State.currentView==='chat'")
    assert await page.locator('#btn-home').evaluate("e => e.tagName === 'SPAN' && getComputedStyle(e).cursor === 'default'")
    await page.locator('#workspace-library').click()
    await page.wait_for_function("State.currentView==='home'")
    await page.locator('#btn-folders').click()
    await page.wait_for_function("State.currentView==='chat' && State.currentConv?.title==='ExoHome'")
    await page.evaluate("switchView('tree')")
    await page.locator('#btn-tree-forest').click()
    await page.wait_for_function("State.currentView==='home'")
    await page.locator('#btn-folders').click()
    await page.wait_for_function("State.currentView==='chat' && State.currentConv?.title==='ExoHome'")
    assert not dialogs
    output = Path('artifacts/visualization-changes')
    output.mkdir(parents=True, exist_ok=True)
    await page.screenshot(path=str(output / 'desktop.png'))
    for width in [390, 320]:
        await page.set_viewport_size({'width': width, 'height': 844})
        await page.evaluate('syncWorkspaceLayout()')
        assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        # Phones start with .header-collapsed (header-collapse.js): #btn-folders
        # stays visible while #btn-home folds away until expanded.
        assert await page.locator('#btn-folders').is_visible()
        if await page.locator('#app-header.header-collapsed').count():
            await page.locator('#btn-header-toggle').click()
        for selector in ['#btn-home', '#btn-folders']:
            assert await page.locator(selector).is_visible()
        await page.screenshot(path=str(output / f'mobile-{width}.png'))

    # Admin assets in the same isolated browser; no live admin lifecycle.
    admin = await page.context.new_page()
    await admin.set_content('<header id="topbar"></header>')
    await admin.add_script_tag(content=Path('static/admin/admin.js').read_text(encoding='utf-8'))
    await admin.evaluate("showToast('Admin notice fixture')")
    await admin.locator('#admin-header-info summary').click()
    assert await admin.get_by_text('Admin notice fixture', exact=False).is_visible()
    await admin.close()
