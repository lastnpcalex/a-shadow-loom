"""Composer warning before a turn that has to rebuild its history.

Drives the real Main page, routes and database on a disposable listener. The
model picker response is a two-entry fixture so the assertion does not depend on
provider discovery, but the continuity decision itself comes from the production
route and the production resume rule. No provider process is launched.
"""
import pytest

from tests.test_lifecycle_handoff_browser import lifecycle_browser


# Two hosts serve the same Claude family through different harnesses: the plain
# selector is Claude Code, the ``gemini:`` one is Antigravity. The composer must
# say so before the turn is sent, without a second classifier in JavaScript.
HANDOFF_CATALOG = [
    {"group": "Anthropic", "models": [
        {"value": "claude-sonnet-5-5", "label": "CC Sonnet 5.5", "harness": "claude",
         "backend": "anthropic", "mode": "claude", "effort": "high"},
    ]},
    {"group": "Antigravity (agy)", "models": [
        {"value": "gemini:fixture-3-8-high", "label": "AGY Claude Sonnet 5.5 (High)",
         "harness": "gemini", "backend": "antigravity", "mode": "gemini"},
    ]},
]

HANDOFF_PICKER = {
    "revision": 1, "catalog": HANDOFF_CATALOG, "groups": HANDOFF_CATALOG,
    "preferences": {"schema_version": 2, "curated": False, "sections": [], "hidden": [],
                    "efforts": {}, "labels": {}, "notes": {}, "order": "custom",
                    "benchmark_providers": True},
    "unassigned": [], "dormant": [],
}


@pytest.mark.parametrize("lifecycle_browser", [{}, {"mobile": True}], indirect=True)
async def test_composer_warns_before_a_harness_handoff(lifecycle_browser):
    page, conv, client, workspace = lifecycle_browser
    from exo.core import database as db

    question = await db.add_message(conv["id"], "user", "first question")
    answer = await db.add_message(conv["id"], "assistant", "first answer",
                                  parent_id=question["id"])
    await db.update_message_content(
        answer["id"], cc_session_id="claude-session", cc_session_mode="claude",
        cc_model_used="claude-sonnet-5-5", turn_lifecycle_state="completed")
    await db.update_conversation_fields(conv["id"], mode="claude", cc_model="claude-sonnet-5-5")

    await page.route("**/api/model-picker", lambda route: route.fulfill(json=HANDOFF_PICKER))
    base = page.url.split("?")[0]
    await page.goto(f"{base}?conversation={conv['id']}&view=chat&branch={answer['id']}",
                    wait_until="domcontentloaded")
    pill = page.locator("#continuity-hint")
    await page.wait_for_function("(State.messages || []).length > 1")
    # Same harness, resumable session: the composer stays quiet.
    await page.wait_for_function(
        "document.getElementById('continuity-hint')?.dataset.kind === 'resume'")
    assert await pill.is_hidden()

    await page.select_option("#cc-harness-inline", "gemini")
    await page.select_option("#cc-model-inline", "gemini:fixture-3-8-high")
    await page.wait_for_function(
        "document.getElementById('continuity-hint')?.dataset.kind === 'rebuild'")
    await pill.wait_for(state="visible")
    assert (await pill.text_content()).strip() == "ⓘ Harness switch"
    await pill.click()
    detail = page.locator("#continuity-hint-detail")
    await detail.wait_for(state="visible")
    text = (await detail.text_content()).strip()
    assert "Claude Code" in text and "Antigravity" in text and "history rebuild" in text
    await page.keyboard.press("Escape")
    await detail.wait_for(state="hidden")
    # The chip sits beside the model picker, so it costs no composer height.
    geometry = await page.evaluate("""() => {
        const chip = document.getElementById('continuity-hint').getBoundingClientRect();
        const picker = document.getElementById('cc-model-inline').getBoundingClientRect();
        return {chipLeft: chip.left, chipRight: chip.right, chipTop: chip.top,
                pickerRight: picker.right, pickerTop: picker.top, width: window.innerWidth};
    }""")
    assert geometry["chipLeft"] >= geometry["pickerRight"] - 1
    assert abs(geometry["chipTop"] - geometry["pickerTop"]) < 24
    assert geometry["chipRight"] <= geometry["width"] + 1

    # Back to the resumable harness: the notice goes away.
    await page.select_option("#cc-harness-inline", "claude")
    await page.select_option("#cc-model-inline", "claude-sonnet-5-5")
    await page.wait_for_function(
        "document.getElementById('continuity-hint')?.dataset.kind === 'resume'")
    assert await pill.is_hidden()


async def test_fresh_branch_chip_says_new_session_while_rebuilds_still_say_rebuild(
        lifecycle_browser):
    """The chip must not call a first-ever turn a history rebuild."""
    page, conv, client, workspace = lifecycle_browser

    async def chip(reason, continuity="rebuilt"):
        return await page.evaluate(
            """({reason, continuity}) => _renderModelAttestation(JSON.stringify({
                status: 'requested', harness: 'Claude Code', requested_model: 'sonnet',
                launch_model: 'sonnet', session_continuity: continuity,
                session_continuity_reason: reason}), 'sonnet')""",
            {"reason": reason, "continuity": continuity})

    fresh = await chip("no_prior_session")
    assert "new session" in fresh and "history rebuild" not in fresh
    # A cancelled-then-retried turn owns no session either, so it is also new.
    retried = await chip("no_assistant_session")
    assert "new session" in retried and "history rebuild" not in retried

    # Reasons that describe a real rebuild keep saying rebuild.
    assert "history rebuild" in await chip("assistant_failed")
    assert "history rebuild" in await chip("assistant_without_session")
    assert "harness handoff" in await chip("provider_boundary")
