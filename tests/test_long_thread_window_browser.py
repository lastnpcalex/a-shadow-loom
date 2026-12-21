"""A long thread loads a small window, pages older history, and merges reloads."""
import asyncio

from exo.core import database as db
from tests.test_agent_activity_browser import activity_browser  # noqa: F401 (fixture)

RELOAD_TAIL = 25


async def _seed_long_thread(conv, count=220, parent=None):
    messages = []
    for index in range(count):
        message = await db.add_message(
            conv["id"], "user" if index % 2 == 0 else "assistant",
            f"seeded message {index}", parent_id=parent,
        )
        messages.append(message)
        parent = message["id"]
    await db.set_active_branch(conv["id"], messages[-1]["id"])
    return messages


async def _open(page, conv):
    await page.evaluate("id => loadConversation(id)", conv["id"])
    # A short test viewport shows the sentinel at once, so the observer may
    # already render a batch and prefetch one older page.
    await page.wait_for_function(
        f"State.branchTail === {RELOAD_TAIL} && State.messages.length >= {RELOAD_TAIL}"
        " && !VIRTUAL_SCROLL.isLoadingOlder && !VIRTUAL_SCROLL.isFetchingOlder", timeout=20000)


async def _scroll_up(page, rounds=80, to_top=True):
    # Drive the real scroll path (the sentinel observer calls loadOlderMessages).
    for _ in range(rounds):
        if not await page.evaluate("!!State.branchHasOlder || VIRTUAL_SCROLL.renderedStart > 0"):
            return
        await page.evaluate("""() => loadOlderMessages(
            State.messages,
            document.getElementById('messages'),
            document.getElementById('messages-container'))""")
        await page.wait_for_function(
            "!VIRTUAL_SCROLL.isLoadingOlder && !VIRTUAL_SCROLL.isFetchingOlder", timeout=15000)
    if to_top:
        raise AssertionError("scrolling up never reached the root")


async def test_long_thread_fetches_a_window_and_pages_older_history(activity_browser):
    page, conv, _user, _assistant, _runs = activity_browser
    seeded = await _seed_long_thread(conv)

    requests = []
    page.on("request", lambda request: requests.append(request.url))
    await _open(page, conv)

    branch_requests = [url for url in requests if "/branch/" in url and "before=" not in url]
    assert branch_requests, branch_requests
    assert all(f"tail={RELOAD_TAIL}" in url and "meta=1" in url for url in branch_requests), branch_requests
    assert await page.evaluate("State.messages.length") <= RELOAD_TAIL + 40

    total = await page.evaluate("State.branchTotal")
    assert total >= 220, total
    rendered = await page.evaluate("document.querySelectorAll('#messages .message').length")
    # The observer may render a batch or two while the viewport is short; the
    # point is that the DOM never holds the whole thread.
    assert rendered < total / 4, (rendered, total)
    assert await page.evaluate("!!State.branchHasOlder") is True
    # The breadcrumb root is the thread's root, not the top of the window.
    assert await page.evaluate("branchPathFromRoot()[0].id") == seeded[0]["id"]

    requests.clear()
    await _scroll_up(page)
    ids = await page.evaluate("State.messages.map(m => m.id)")
    assert ids == [m["id"] for m in seeded], "scrolling up must reach the whole thread in order"
    assert await page.evaluate("!!State.branchHasOlder") is False

    # Older history arrives as pages before the oldest held message; nothing
    # held is downloaded again.
    pages = [url for url in requests if "/branch/" in url]
    assert pages and all("before=" in url for url in pages), pages
    assert len(pages) <= (len(seeded) - RELOAD_TAIL) // 40 + 2, pages


async def test_cold_open_lands_on_the_latest_message(activity_browser):
    page, conv, _user, _assistant, _runs = activity_browser
    await page.set_viewport_size({"width": 420, "height": 700})
    await _seed_long_thread(conv)
    await page.locator("#messages-container").evaluate("el => { el.scrollTop = 0; }")
    await _open(page, conv)
    # This fixture's conversation already has branches, so the cold load lands
    # in tree view; the chat view is then opened exactly as a page reload does.
    await page.evaluate("() => switchView('chat')")
    await page.wait_for_function("State.currentView === 'chat' && !VIRTUAL_SCROLL.isLoadingOlder")
    await page.wait_for_function(
        """() => { const e = document.getElementById('messages-container');
            return e.scrollHeight - e.scrollTop - e.clientHeight < 20; }""", timeout=5000)


async def test_reloads_fetch_the_newest_window_and_keep_older_pages(activity_browser):
    # Opening a linear thread switches to chat, and reconnects, idle recovery
    # and terminal events all reload through loadMessages.
    page, conv, _user, _assistant, _runs = activity_browser
    seeded = await _seed_long_thread(conv)
    await _open(page, conv)
    await _scroll_up(page, rounds=6, to_top=False)
    held = await page.evaluate("State.messages.map(m => m.id)")
    assert len(held) > RELOAD_TAIL, held

    # The short test viewport keeps the sentinel visible after a full render,
    # so the observer may page further; reloads are the requests without before=.
    requests = []
    page.on("request", lambda request: requests.append(request.url))
    await page.evaluate("id => loadMessages(id)", conv["id"])
    await page.evaluate("id => loadMessages(id, {preserveView: true, refreshTreeAfter: false})", conv["id"])
    async with page.expect_request(lambda request: "/branch/" in request.url and "before=" not in request.url):
        await page.evaluate("switchView('tree'); switchView('chat')")
    await page.wait_for_function("!State.isStreaming")
    reloads = [url for url in requests if "/branch/" in url and "before=" not in url]
    assert len(reloads) >= 3, reloads
    assert all(f"tail={RELOAD_TAIL}&meta=1" in url for url in reloads), reloads
    after = await page.evaluate("State.messages.map(m => m.id)")
    assert set(held) <= set(after), "a reload must keep older pages"
    held = after

    # A reply that lands is merged onto the held history.
    reply = await db.add_message(conv["id"], "user", "newest reply", parent_id=seeded[-1]["id"])
    await page.evaluate(
        """async ([id, leaf]) => {
            const tree = await API.get(`/api/conversations/${id}/tree`);
            await selectServerLoomCursor(id, leaf, tree);
            await loadMessages(id);
        }""", [conv["id"], reply["id"]])
    assert await page.evaluate("State.messages.at(-1).content") == "newest reply"
    ids = await page.evaluate("State.messages.map(m => m.id)")
    assert set(held) <= set(ids) and reply["id"] in ids, "the reply is merged onto held history"
    assert len(ids) == len(set(ids)), "merging must not duplicate rows"
    assert ids == sorted(ids), "held history stays one root-to-leaf path"


async def test_a_reload_past_a_large_gap_starts_again_from_the_newest_window(activity_browser):
    page, conv, _user, _assistant, _runs = activity_browser
    seeded = await _seed_long_thread(conv)
    await _open(page, conv)
    await _scroll_up(page, rounds=6, to_top=False)
    assert await page.evaluate("State.messages.length") > RELOAD_TAIL

    # More than a window of replies arrived while this page was away.
    newer = await _seed_long_thread(conv, count=RELOAD_TAIL + 5, parent=seeded[-1]["id"])
    # Read the list in the same task as the reload, before the sentinel
    # observer can page older history back in.
    ids = await page.evaluate(
        """async ([id, leaf]) => {
            const tree = await API.get(`/api/conversations/${id}/tree`);
            await selectServerLoomCursor(id, leaf, tree);
            await loadMessages(id);
            return State.messages.map(m => m.id);
        }""", [conv["id"], newer[-1]["id"]])
    assert ids == [m["id"] for m in newer[-RELOAD_TAIL:]], ids
    assert await page.evaluate("!!State.branchHasOlder") is True
    assert await page.evaluate("branchPathFromRoot()[0].id") == seeded[0]["id"]


async def test_an_older_page_survives_a_reload_that_lands_first(activity_browser):
    # The reload replaces the list with fresh objects for the same rows; the
    # in-flight page must still be prepended, not discarded.
    page, conv, _user, _assistant, _runs = activity_browser
    seeded = await _seed_long_thread(conv)
    await _open(page, conv)

    async def slow_page(route):
        await asyncio.sleep(1.5)
        await route.continue_()

    await page.route("**/branch/**before=*", slow_page)
    ids = await page.evaluate(
        """async id => {
            State.messages = State.messages.slice(-25);
            State.branchHasOlder = true;
            VIRTUAL_SCROLL.renderedStart = 0;
            const paging = fetchOlderBranchPage(
                document.getElementById('messages'),
                document.getElementById('messages-container'));
            await loadMessages(id, {preserveView: true, refreshTreeAfter: false});
            await paging;
            return State.messages.map(m => m.id);
        }""", conv["id"])
    assert ids == [m["id"] for m in seeded[-(RELOAD_TAIL + 40):]], ids


async def test_a_preserved_view_reset_keeps_a_way_to_scroll_up(activity_browser):
    page, conv, _user, _assistant, _runs = activity_browser
    seeded = await _seed_long_thread(conv)
    await _open(page, conv)
    # Reaching the root removes the sentinel: nothing older is left.
    await _scroll_up(page)
    assert not await page.evaluate("!!document.getElementById('scroll-sentinel')")

    newer = await _seed_long_thread(conv, count=RELOAD_TAIL + 5, parent=seeded[-1]["id"])
    state = await page.evaluate(
        """async ([id, leaf]) => {
            const tree = await API.get(`/api/conversations/${id}/tree`);
            await selectServerLoomCursor(id, leaf, tree);
            await loadMessages(id, {preserveView: true});
            return {
                ids: State.messages.map(m => m.id),
                sentinel: !!document.getElementById('scroll-sentinel'),
                rows: [...document.querySelectorAll('#messages .message[data-msg-id]')]
                    .map(row => Number(row.dataset.msgId)),
            };
        }""", [conv["id"], newer[-1]["id"]])
    assert state["ids"] == [m["id"] for m in newer[-RELOAD_TAIL:]], state["ids"]
    assert state["sentinel"], "older history must stay reachable after a reset"
    assert state["rows"] and set(state["rows"]) <= set(state["ids"]), state["rows"]