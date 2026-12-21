"""Tree View branch map docked beside the chat: real Chromium, disposable DB, no provider."""
from exo.core import database as db
from tests.test_agent_activity_browser import activity_browser, open_conversation


async def _forked_tree(conv, user, assistant):
    alternate = await db.add_message(conv['id'], 'assistant', 'Alternate answer about lighthouses', parent_id=user['id'])
    follow_up = await db.add_message(conv['id'], 'user', 'Follow-up on the saved answer', parent_id=assistant['id'])
    deep = await db.add_message(conv['id'], 'assistant', 'Deep answer on the current path', parent_id=follow_up['id'])
    other_root = await db.add_message(conv['id'], 'user', 'Separate thread question')
    return alternate, follow_up, deep, other_root


def _row(page, key):
    return page.locator(f'#branch-map-body [data-map-key="{key}"]')


async def test_tree_view_previews_branches_without_moving_the_chat(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    alternate, follow_up, deep, other_root = await _forked_tree(conv, user, assistant)
    await page.set_viewport_size({'width': 1600, 'height': 950})
    await open_conversation(page, conv, assistant)
    await page.evaluate("switchView('chat')")
    await page.evaluate('id => navigateToBranchPath(`msg:${id}`)', deep['id'])
    await page.wait_for_function('id => State.loomCursor?.leaf_message_id === id', arg=deep['id'])

    await page.locator('#workspace-tree').click()
    await page.locator('#workspace-tree-pane').wait_for(state='visible')
    assert await page.locator('#workspace-tree').get_attribute('aria-expanded') == 'true'
    assert await page.evaluate('State.currentView') == 'chat'
    assert await page.locator('#messages').is_visible()

    # The map opens around the current branch: its fork, the sibling, the other thread.
    await _row(page, f'node:{deep["id"]}').wait_for()
    assert 'you are here' in await _row(page, f'node:{deep["id"]}').inner_text()
    assert 'shape-fork' in await _row(page, f'node:{user["id"]}').get_attribute('class')
    assert await _row(page, f'branch:{alternate["id"]}').is_visible()
    assert await _row(page, 'tree').is_visible()
    assert await _row(page, f'branch:{other_root["id"]}').is_visible()
    assert 'Deep answer on the current path' in await page.locator('#branch-map-inspector').inner_text()

    # Selecting a sibling previews it in the inspector; the chat cursor is unchanged.
    await _row(page, f'branch:{alternate["id"]}').click()
    assert await _row(page, f'branch:{alternate["id"]}').get_attribute('aria-pressed') == 'true'
    assert 'Alternate answer about lighthouses' in await page.locator('#branch-map-inspector').inner_text()
    assert await page.evaluate('State.loomCursor.leaf_message_id') == deep['id']

    # Map this path follows the sibling; the chat's branch becomes the marked sibling.
    await page.locator('#branch-map-inspector [data-action="map"]').click()
    await page.locator('#branch-map-return').wait_for(state='visible')
    assert 'mapped tip' in await _row(page, f'node:{alternate["id"]}').inner_text()
    assert 'current chat' in await _row(page, f'branch:{assistant["id"]}').inner_text()
    assert await page.evaluate('State.loomCursor.leaf_message_id') == deep['id']
    await page.locator('#branch-map-return').click()
    await _row(page, f'branch:{alternate["id"]}').wait_for()
    assert await page.locator('#branch-map-return').is_hidden()

    # Open in chat switches the transcript to the previewed branch.
    await _row(page, f'branch:{alternate["id"]}').click()
    await page.locator('#branch-map-inspector [data-action="open"]').click()
    await page.wait_for_function('id => State.loomCursor?.leaf_message_id === id', arg=alternate['id'])
    await page.wait_for_function('id => document.querySelector(`#branch-map-body [data-map-key="node:${id}"]`)?.textContent.includes("you are here")', arg=alternate['id'])

    # A message already on the chat path is revealed in place.
    await _row(page, f'node:{user["id"]}').click()
    await page.locator('#branch-map-inspector [data-action="show"]').click()
    await page.wait_for_function('id => document.querySelector(`#messages .message[data-msg-id="${id}"]`)?.classList.contains("message-highlight")', arg=user['id'])

    # Keyboard: rows are buttons and arrow keys move between them.
    await _row(page, f'node:{user["id"]}').focus()
    await page.keyboard.press('ArrowDown')
    assert await page.evaluate("document.activeElement?.dataset.mapKey") is not None

    before = (await page.locator('#workspace-tree-pane').bounding_box())['width']
    await page.locator('#branch-map-expand').click()
    assert await page.locator('#branch-map-expand').get_attribute('aria-pressed') == 'true'
    assert (await page.locator('#workspace-tree-pane').bounding_box())['width'] > before + 100

    # Mycelium and Tree View are exclusive docked graphs.
    await page.locator('#workspace-mycelial').click()
    await page.locator('#workspace-mycelial-pane').wait_for(state='visible')
    assert await page.locator('#workspace-tree-pane').is_hidden()
    assert await page.locator('#workspace-tree').get_attribute('aria-expanded') == 'false'
    await page.locator('#workspace-tree').click()
    await page.locator('#workspace-tree-pane').wait_for(state='visible')
    assert await page.locator('#workspace-mycelial-pane').is_hidden()

    # Full tree opens the canvas with its nodes drawn.
    await page.locator('#branch-map-full').click()
    await page.wait_for_function("State.currentView === 'tree'")
    await page.wait_for_function("document.querySelectorAll('#tree-nodes .tree-node-card').length >= 5")

    await page.evaluate("switchView('chat')")
    await page.set_viewport_size({'width': 700, 'height': 900})
    position = await page.evaluate("getComputedStyle(document.getElementById('workspace-tree-pane')).position")
    assert position == 'absolute'


async def test_tree_view_recenters_when_the_chat_changes_branch(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    alternate, follow_up, deep, other_root = await _forked_tree(conv, user, assistant)
    await page.set_viewport_size({'width': 1600, 'height': 950})
    await open_conversation(page, conv, assistant)
    await page.evaluate("switchView('chat')")
    await page.evaluate('id => navigateToBranchPath(`msg:${id}`)', follow_up['id'])
    await page.wait_for_function('id => State.loomCursor?.leaf_message_id === id', arg=follow_up['id'])
    await page.locator('#workspace-tree').click()
    await _row(page, f'branch:{other_root["id"]}').click()
    assert await _row(page, f'branch:{other_root["id"]}').get_attribute('aria-pressed') == 'true'

    # The same branch growing keeps what the user selected.
    await page.evaluate('id => navigateToBranchPath(`msg:${id}`)', deep['id'])
    await _row(page, f'node:{deep["id"]}').wait_for()
    assert await _row(page, f'branch:{other_root["id"]}').get_attribute('aria-pressed') == 'true'

    # Moving the chat to another branch outside the map recenters on it.
    await page.evaluate('id => navigateToBranchPath(`msg:${id}`)', alternate['id'])
    await page.wait_for_function('id => document.querySelector(`#branch-map-body [data-map-key="node:${id}"]`)?.getAttribute("aria-pressed") === "true"', arg=alternate['id'])
    assert 'you are here' in await _row(page, f'node:{alternate["id"]}').inner_text()
    assert 'Alternate answer about lighthouses' in await page.locator('#branch-map-inspector').inner_text()


async def test_tree_view_on_a_blank_thread_lists_starting_threads(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    other_root = await db.add_message(conv['id'], 'user', 'Separate thread question')
    await page.set_viewport_size({'width': 1600, 'height': 950})
    await open_conversation(page, conv, assistant)
    await page.evaluate("switchView('chat')")
    await page.locator('#workspace-new-chat').click()
    await page.wait_for_function('State.loomCursor?.leaf_message_id == null && !_newThreadInFlight')

    await page.locator('#workspace-tree').click()
    await _row(page, 'blank').wait_for()
    assert await _row(page, f'branch:{user["id"]}').is_visible()
    assert await _row(page, f'branch:{other_root["id"]}').is_visible()
    await _row(page, f'branch:{user["id"]}').click()
    await page.locator('#branch-map-inspector [data-action="open"]').click()
    await page.wait_for_function('id => State.loomCursor?.leaf_message_id === id', arg=assistant['id'])
