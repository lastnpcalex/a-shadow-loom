"""Elapsed reply time across turns, thinking, and missing reconnect clocks."""
from exo.core import database as db

from tests.test_queue_presentation_browser import queue_browser


async def test_timer_lifecycle(queue_browser):
    page, conv, assistant, queued = queue_browser
    result = await page.evaluate("""() => {
        _streamStartTime = Date.now() - 456000;
        _resetStreamState();
        const cleared = _streamStartTime === 0 && _genTimerInterval === null;
        appendStreamingMessage();
        const fresh = streamingDiv.querySelector('.gen-timer').textContent;
        _streamStartTime = Date.now() - 30000;
        _startGenTimer();
        const restored = streamingDiv.querySelector('.gen-timer').textContent;
        State._streamIsOurBranch = true;
        const beforeThinking = _streamStartTime;
        handleWSMessage({type: 'thinking_end'});
        const preserved = _streamStartTime === beforeThinking;
        _clearTerminalStreamState();
        const stopped = _streamStartTime === 0 && _genTimerInterval === null;
        removeStreamingMessage();
        return {cleared, fresh, restored, preserved, stopped};
    }""")
    assert result == dict(cleared=True, fresh="0:00", restored="0:30", preserved=True, stopped=True)


async def test_timer_shifts_into_hours_and_days(queue_browser):
    page, conv, assistant, queued = queue_browser
    result = await page.evaluate("""() => {
        _resetStreamState();
        appendStreamingMessage();
        _streamStartTime = Date.now() - 4247000;
        _startGenTimer();
        const hours = streamingDiv.querySelector('.gen-timer').textContent;
        _streamStartTime = Date.now() - 90061000;
        _startGenTimer();
        const days = streamingDiv.querySelector('.gen-timer').textContent;
        _clearTerminalStreamState();
        removeStreamingMessage();
        return {hours, days};
    }""")
    assert result == dict(hours="1:10:47", days="1d 01:01:01")


async def test_preparing_new_run_does_not_inherit_previous_clock(queue_browser):
    page, conv, assistant, queued = queue_browser
    result = await page.evaluate("""() => {
        _streamStartTime = Date.now() - 456000;
        State._followingGenId = 'old-timer-run';
        _subscribedRunIds.add('gen:new-timer-run');
        const event = {type: 'generation_preparing', gen_id: 'new-timer-run',
            conv_id: State.currentConvId};
        handleWSMessage(event);
        const start = _streamStartTime;
        const fresh = Date.now() - start < 1000;
        _streamStartTime = start - 30000;
        const repeatedStart = _streamStartTime;
        handleWSMessage(event);
        const preserved = _streamStartTime === repeatedStart;
        removeStreamingMessage();
        _clearTerminalStreamState();
        return {fresh, preserved};
    }""")
    assert result == dict(fresh=True, preserved=True)


async def test_expanded_turn_duration_uses_full_turn_and_survives_reload(queue_browser):
    page, conv, assistant, queued = queue_browser
    await db.update_message_content(assistant["id"], generation_ms=75000, time_to_first_token_ms=250,
                                    turn_lifecycle_state="completed")
    saved = await db.get_message(assistant["id"])
    await page.evaluate("""msg => {
        appendStreamingMessage();
        _streamStartTime = Date.now() - 1000;
        // The provider reports a shorter duration than the turn (e.g. retries
        // and tool waits). A reconnected browser also has a shorter live clock.
        finalizeStreamingMessage(msg, {duration_ms: 2000});
    }""", saved)
    footer = page.locator(f'.message[data-msg-id="{assistant["id"]}"] .message-telemetry')
    await footer.locator('summary').click()
    assert await footer.locator('.generation-time').inner_text() == 'Total turn time 01:15'
    assert await footer.locator('.first-token-time').inner_text() == 'First response 0.3s'
    await page.reload(wait_until="domcontentloaded")
    await footer.locator('summary').click()
    assert await footer.locator('.generation-time').inner_text() == 'Total turn time 01:15'
