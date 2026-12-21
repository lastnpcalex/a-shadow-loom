from tests.test_agent_activity_browser import activity_browser, open_conversation


async def test_send_uses_visible_picker_over_branch_model(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    await open_conversation(page, conv, assistant)
    result = await page.evaluate('''() => {
        const picker = document.getElementById('cc-model-inline');
        picker.add(new Option('Selected fixture model', 'selected-fixture'));
        picker.value = 'selected-fixture';
        _explicitCCModel = {convId: String(State.currentConvId),
            threadId: State.loomCursor.thread_id, model: 'stale-fixture'};
        const payload = {};
        _attachCCSettings(payload);
        return {payload, selected: picker.value};
    }''')
    assert result['payload']['cc_model'] == result['selected'] == 'selected-fixture'
    sent = []
    async def intercept(route):
        sent.append(route.request.post_data_json)
        # Capture the actual Send request without launching a provider.
        await route.fulfill(status=503, json={'detail': 'isolated send capture'})
    await page.route('**/api/conversations/*/messages', intercept)
    await page.locator('#user-input').fill('Verify selected model')
    await page.locator('#btn-send').click()
    await page.wait_for_function('!_sendInFlight')
    assert sent and sent[0]['cc_model'] == 'selected-fixture'


async def test_interleaved_refresh_cannot_leave_the_picker_on_a_stale_model(activity_browser):
    """A concurrent no-arg refresh must not win over the branch's model.

    populateCCModelDropdowns applies its argument only while its request
    sequence still owns the refresh. A visibilitychange/benchmark/order
    refresh that starts during the branch load used to drop the branch value
    and leave the composer on the previous model, so the next Send ran the
    wrong route.
    """
    page, conv, user, assistant, runs = activity_browser
    await open_conversation(page, conv, assistant)
    result = await page.evaluate('''async () => {
        const reply = State.messages.find(message => message.role === 'assistant');
        reply.cc_model_used = 'claude-sonnet-5-5';
        State.currentConv.mode = 'claude';
        const picker = document.getElementById('cc-model-inline');
        picker.add(new Option('Stale fixture model', 'stale-fixture'));
        picker.value = 'stale-fixture';
        const original = populateCCModelDropdowns;
        populateCCModelDropdowns = async selected => {
            const pending = original(selected);
            void original();
            return pending;
        };
        try {
            await updateInlineCCControls(State.currentConv);
        } finally {
            populateCCModelDropdowns = original;
        }
        return {picker: picker.value,
                branch: _selectedCCModelForBranch(State.currentConv)};
    }''')
    assert result['branch'] == 'sonnet'
    assert result['picker'] == result['branch']
