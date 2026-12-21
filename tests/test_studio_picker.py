"""Studio pick mode: hover preview and coverage beyond buttons."""
from tests.test_agent_activity_browser import activity_browser


async def test_pick_mode_maps_notifications_panels_and_background(
        activity_browser, tmp_path, monkeypatch):
    from exo.web import appearance_settings
    page, *_ = activity_browser
    monkeypatch.setenv('EXO_STATE_DIR', str(tmp_path / 'picker-state'))
    appearance_settings.save({**appearance_settings.DEFAULTS,
                              'theme': 'studio', 'blackhole': False})
    await page.reload()
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    await page.click('#btn-settings')
    await page.wait_for_function(
        "document.getElementById('modal-settings').dataset.loading === '0'")
    await page.click('[data-settings-tab="display"]')
    await page.click('#studio-editor-open')
    await page.wait_for_function("typeof EXOPickPart === 'function'")
    await page.check('#studio-pick-element')

    mapping = await page.evaluate("""() => {
        const part = el => (EXOPickPart(el) || {}).part || null;
        const bell = document.getElementById('notif-bell');
        const count = document.getElementById('agent-manager-count');
        count.classList.remove('hidden');
        const completed = document.createElement('span');
        completed.className = 'agent-dock-completed';
        const out = {
            bell: part(bell),
            badge: part(document.getElementById('notif-badge')),
            count: part(count),
            completed: part(completed),
            toggle: part(document.getElementById('btn-agent-manager')),
            sidebar: part(document.getElementById('workspace-left')),
            title: part(document.getElementById('conv-title')),
            messages: part(document.getElementById('messages-container')),
        };
        bell.classList.add('notif-urgent');
        out.urgent = part(bell);
        bell.classList.remove('notif-urgent');
        document.getElementById('studio-editor').querySelector('#studio-part').value = 'base';
        return out;
    }""")
    assert mapping == {
        'bell': 'muted', 'badge': 'muted', 'count': 'subagent', 'completed': 'success',
        'toggle': 'subagent', 'sidebar': 'surface', 'title': 'text',
        'messages': 'base', 'urgent': 'warning',
    }, mapping

    # Hovering previews the part instead of silently picking the wrong one.
    await page.evaluate("""() => {
        const bell = document.getElementById('notif-bell');
        bell.dispatchEvent(new PointerEvent('pointermove',
            {bubbles: true, clientX: 100, clientY: 80}));
    }""")
    assert await page.evaluate(
        "document.getElementById('notif-bell').classList.contains('studio-pick-hover')")
    hint = await page.locator('#studio-pick-hint').inner_text()
    assert 'Notification icon' in hint and 'Secondary text' in hint

    # Clicking the bell edits its color and does not open the dropdown.
    await page.evaluate("document.getElementById('notif-bell').click()")
    assert await page.locator('#studio-part').input_value() == 'muted'
    assert await page.evaluate(
        "document.getElementById('notif-dropdown').classList.contains('hidden')")

    # The Studio's own controls stay clickable while pick mode is on.
    await page.uncheck('#studio-pick-element')
    assert not await page.evaluate(
        "document.body.classList.contains('studio-picking')")


async def test_completed_agent_badge_uses_success_not_subagent(
        activity_browser, tmp_path, monkeypatch):
    from exo.web import appearance_settings
    page, conv, *_ = activity_browser
    monkeypatch.setenv('EXO_STATE_DIR', str(tmp_path / 'agent-colors-state'))
    appearance_settings.save({**appearance_settings.DEFAULTS, 'theme': 'studio',
                              'subagentColor': '#1122ff', 'successColor': '#00ff88',
                              'blackhole': False})
    await page.reload()
    await page.wait_for_function("!document.body.classList.contains('app-booting')")
    await page.evaluate('id => loadConversation(id)', conv['id'])
    await page.wait_for_function("State.currentConvId != null")
    colors = await page.evaluate("""() => {
        State.agentRuns = [
            {run_id: 'done', conversation_id: State.currentConvId, status: 'completed'},
            {run_id: 'live', conversation_id: State.currentConvId, status: 'running'},
        ];
        renderAgentActivity();
        const done = document.querySelector('.agent-dock-completed');
        const active = document.getElementById('agent-manager-count');
        return {done: getComputedStyle(done).backgroundColor,
                active: getComputedStyle(active).backgroundColor};
    }""")
    assert colors == {'done': 'rgb(0, 255, 136)', 'active': 'rgb(17, 34, 255)'}, colors
