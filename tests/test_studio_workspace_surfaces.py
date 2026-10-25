"""Goals and workspace panes share one translucent composer surface."""
from tests.test_agent_activity_browser import activity_browser, open_conversation


async def test_studio_composer_and_goals_stay_flush(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    await page.set_viewport_size({'width': 1920, 'height': 1080})
    await open_conversation(page, conv, assistant)
    await page.evaluate('''() => {
        switchView('chat');
        EXOAppearance.apply({...EXOAppearance.snapshot(), theme:'studio', surface:'ghost', ambience:'flat'});
        State.currentConv.mode = 'codex';
        State.currentConv.codex_goal_objective = 'Check composer layout';
        renderCodexGoalRow();
        workspaceSetOpen('left', false, false);
        workspaceSetOpen('right', false, false);
        setWorkspaceCanvasOpen(false);
        syncWorkspaceLayout();
    }''')
    async def geometry():
        return await page.evaluate('''() => {
            const rect = id => document.getElementById(id).getBoundingClientRect();
            const input = rect('input-area'), body = rect('chat-workspace-body');
            return {bottom: input.bottom, bodyBottom: body.bottom, height: input.height,
                toolbarBottom: rect('chat-workspace-toolbar').bottom,
                inputBackground: getComputedStyle(document.getElementById('input-area')).backgroundColor,
                sharedBackground: getComputedStyle(document.getElementById('chat-workspace-body'), '::before').backgroundColor,
                expected: getComputedStyle(document.documentElement).getPropertyValue('--bg-secondary').trim()};
        }''')
    before = await geometry()
    await page.locator('#workspace-goals').click()
    await page.wait_for_function("!document.getElementById('workspace-agent-pane').hidden")
    after = await geometry()
    assert abs(after['bottom'] - after['bodyBottom']) <= 1, after
    assert abs(before['bottom'] - after['bottom']) <= 1, (before, after)
    assert abs(before['height'] - after['height']) <= 1, (before, after)
    assert abs(after['toolbarBottom'] - after['bottom']) <= 1, after
    assert after['inputBackground'] == 'rgba(0, 0, 0, 0)', after
    assert after['sharedBackground'] != 'rgba(5, 5, 15, 0.9)', after
    await page.locator('#workspace-goals-close').click()
    for button in ['workspace-toggle-left', 'workspace-projects', 'workspace-toggle-pins',
                   'workspace-toggle-canvas', 'workspace-toggle-right']:
        await page.locator('#' + button).click()
        assert abs((await geometry())['bottom'] - after['bottom']) <= 1, (button, await geometry())
        await page.evaluate('''() => {
            workspaceSetOpen('left', false, false); workspaceSetOpen('right', false, false);
            window.closeWorkspaceLeaves?.(); setWorkspaceCanvasOpen(false); syncWorkspaceLayout();
        }''')
    await page.locator('#btn-agent-manager').click()
    styles = await page.locator('#agent-manager-panel').evaluate('''el => ({
        background: getComputedStyle(el).backgroundImage,
        blur: getComputedStyle(el).backdropFilter
    })''')
    assert styles['background'] == 'none', styles
    assert 'blur(' in styles['blur'], styles
