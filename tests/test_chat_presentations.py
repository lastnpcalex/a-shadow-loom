"""Explicit presentation authority, immutable snapshots, and live download semantics."""
import asyncio
import json
from pathlib import Path
import shutil
import subprocess
import uuid

import pytest
from PIL import Image

from exo.core import database as db
from exo.workspace import chat_presentations as presentations


def request(mode='attach', **kwargs):
    return {'mode': mode, 'request_id': str(uuid.uuid4()), **kwargs}


@pytest.fixture
async def owner(monkeypatch, tmp_path):
    import server
    monkeypatch.setenv('EXO_STATE_DIR', str(tmp_path / 'state'))
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    conv = await db.create_conversation('Presentations')
    await db.update_conversation_fields(conv['id'], project_dir=str(workspace))
    user = await db.add_message(conv['id'], 'user', 'Attach selected files')
    draft = await db.add_message(conv['id'], 'assistant', 'report.png', parent_id=user['id'])
    key = (conv['id'], user['id'], 41)
    class Live:
        stopped = False
        def done(self):
            return self.stopped
    task = Live()
    monkeypatch.setattr(server, '_generation_snapshots', {key: {'draft_msg_id': draft['id'], 'project_dir': str(workspace)}})
    monkeypatch.setattr(server, '_active_generations', {key: task})
    events = []
    async def send(cid, data):
        events.append((cid, data))
    monkeypatch.setattr(server, '_ws_send', send)
    return conv, draft, workspace, task, events


async def publish(client, owner, data, run_id='gen:41'):
    from search_space.scopes import issue_scope
    token = data.get('scope_token') or issue_scope(owner[0]['id'], str(owner[2]), run_id=run_id)
    return await client.post(f"/api/conversations/{owner[0]['id']}/chat-items", json={**data, 'run_id': run_id, 'scope_token': token})


async def test_image_snapshot_and_live_link_have_distinct_downloads(client, owner):
    conv, draft, workspace, task, events = owner
    image = workspace / 'chart with spaces.png'
    Image.new('RGB', (12, 8), 'red').save(image)
    original = image.read_bytes()
    selection = request(path=image.name)
    result = await publish(client, owner, selection)
    assert result.status_code == 200, result.text
    attached = result.json()
    assert attached['kind'] == 'image'
    assert 'workspace' not in attached and 'blob' not in attached
    linked = (await publish(client, owner, request('link', path=image.name))).json()
    Image.new('RGB', (12, 8), 'blue').save(image)
    assert (await client.get(attached['url'])).content == original
    live = await client.get(linked['url'])
    assert live.content == image.read_bytes()
    assert live.headers['content-disposition'].startswith('attachment;')
    assert live.headers['content-type'] == 'application/octet-stream'
    assert (await client.get(attached['url'] + '?download=true')).headers['content-disposition'].startswith('attachment;')
    image.unlink()
    assert (await client.get(linked['url'])).status_code == 404
    assert (await client.get(attached['url'])).content == original
    # A retry neither appends nor copies again, even after source disappearance.
    assert (await publish(client, owner, selection)).json()['id'] == attached['id']
    saved = await db.get_message(draft['id'])
    assert len(json.loads(saved['chat_items'])) == 2
    assert events[0][1]['run_id'] == 'gen:41'
    assert events[0][1]['draft_msg_id'] == draft['id']
    assert events[0][1]['type'] == 'chat_item'


async def test_inline_content_placement_parallel_and_terminal_guards(client, owner):
    conv, draft, workspace, task, events = owner
    other = await db.add_message(conv['id'], 'assistant', 'Sibling', parent_id=draft['parent_id'])
    responses = await asyncio.gather(*[
        publish(client, owner, request(content=f'<script>unsafe</script> {i}', kind='markdown' if i else 'code', language='python'))
        for i in range(3)
    ])
    assert all(r.status_code == 200 for r in responses)
    assert len(json.loads((await db.get_message(draft['id']))['chat_items'])) == 3
    assert json.loads((await db.get_message(other['id']))['chat_items']) == []
    assert (await publish(client, owner, request(content='wrong'), 'gen:999')).status_code == 409
    task.stopped = True
    assert (await publish(client, owner, request(content='late'))).status_code == 409


async def test_child_selection_is_not_parent_publication_and_reuses_snapshot(client, owner):
    conv, draft, workspace, task, events = owner
    await db.create_agent_run('selected-child', conv['id'], 'Build report', project_dir=str(workspace),
                              access={'read': ['report.md'], 'write': [], 'sensitive': False})
    await db.update_agent_run('selected-child', status='running')
    report = workspace / 'report.md'
    report.write_text('# Selected report', encoding='utf-8')
    selected = await publish(client, owner, request(path=report.name), 'agent:selected-child')
    assert selected.status_code == 200, selected.text
    assert not events
    assert json.loads((await db.get_message(draft['id']))['chat_items']) == []
    run = (await client.get('/api/agent-runs/selected-child')).json()
    assert run['chat_items'][0]['id'] == selected.json()['id']
    report.write_text('Changed later', encoding='utf-8')
    copied = await publish(client, owner, request(source_id=selected.json()['id']))
    assert copied.status_code == 200, copied.text
    assert copied.json()['content'] == '# Selected report'
    assert (await client.get(copied.json()['url'])).text == '# Selected report'
    (workspace / 'outside-scope.txt').write_text('secret', encoding='utf-8')
    assert (await publish(client, owner, request('link', path='outside-scope.txt'), 'agent:selected-child')).status_code == 400
    await db.create_agent_run('private-child', conv['id'], 'Private report', project_dir=str(workspace),
                              access={'read': ['.'], 'write': [], 'sensitive': True})
    await db.update_agent_run('private-child', status='running')
    assert (await publish(client, owner, request(content='private'), 'agent:private-child')).status_code == 403


async def test_invalid_paths_files_and_cross_conversation_sources(client, owner):
    conv, draft, workspace, task, events = owner
    for value in ('../outside.txt', 'file.txt:stream', 'missing.txt'):
        assert (await publish(client, owner, request('link', path=value))).status_code == 400
    (workspace / 'fake.png').write_text('not an image', encoding='utf-8')
    assert (await publish(client, owner, request(path='fake.png'))).status_code == 400
    assert (await publish(client, owner, request(content='x' * (presentations.MAX_TEXT_BYTES + 1)))).status_code == 400
    other = await db.create_conversation('Other')
    foreign = presentations.prepare(workspace, request(content='other conversation'))
    await presentations.save(other['id'], 'gen:foreign', None, foreign)
    assert (await publish(client, owner, request(source_id=foreign['id']))).status_code == 400
    assert json.loads((await db.get_message(draft['id']))['chat_items']) == []


async def test_new_messages_explicit_and_forks_preserve_selections(client, owner):
    conv, draft, workspace, task, events = owner
    assert draft['chat_items'] == '[]'
    selected = (await publish(client, owner, request(content='print(42)', language='python'))).json()
    fork = await db.fork_conversation(conv['id'], draft['id'])
    connection = await db.get_db()
    rows = await connection.execute_fetchall("SELECT chat_items FROM messages WHERE conversation_id=? AND role='assistant'", (fork['id'],))
    copied = json.loads(rows[0]['chat_items'])[0]
    assert copied['id'] != selected['id']
    assert copied['content'] == 'print(42)'
    await db.delete_conversation(conv['id'])
    assert (await client.get(copied['url'])).text == 'print(42)'


def test_portable_mcp_commands_send_explicit_identity(monkeypatch):
    from exo.mcp import mcp_loom_agents as mcp
    monkeypatch.setenv('LOOM_CONV_ID', '4')
    monkeypatch.setenv('LOOM_PARENT_RUN_ID', 'gen:20')
    monkeypatch.setenv('LOOM_HISTORY_TOKEN', 'fixture-capability')
    monkeypatch.delenv('LOOM_AGENT_RUN_ID', raising=False)
    calls = []
    def post(port, route, data):
        calls.append((route, data))
        return {'ok': True}
    monkeypatch.setattr(mcp, '_post', post)
    mcp.attach_to_chat(content='# Preview', kind='markdown')
    mcp.link_file('dataset.zip')
    assert [c[1]['mode'] for c in calls] == ['attach', 'link']
    assert all(c[1]['run_id'] == 'gen:20' for c in calls)
    assert calls[0][1]['request_id'] != calls[1][1]['request_id']


async def test_revoked_or_wrong_capability_cannot_publish(client, owner):
    from search_space.scopes import issue_scope, revoke_scope
    conv, draft, workspace, task, events = owner
    wrong = issue_scope(conv['id'], str(workspace), run_id='gen:99')
    refused = await publish(client, owner, request(content='wrong run', scope_token=wrong))
    assert refused.status_code == 403
    assert 'another run' in refused.json()['detail']
    foreign = issue_scope(conv['id'], str(workspace / 'elsewhere'), run_id='gen:41')
    refused = await publish(client, owner, request(content='wrong workspace', scope_token=foreign))
    assert refused.status_code == 403
    assert 'different workspace' in refused.json()['detail']
    expired = issue_scope(conv['id'], str(workspace), run_id='gen:41')
    revoke_scope(expired)
    refused = await publish(client, owner, request(content='revoked', scope_token=expired))
    assert refused.status_code == 403
    assert 'already-finished' in refused.json()['detail']
    assert json.loads((await db.get_message(draft['id']))['chat_items']) == []


def test_mcp_publication_reports_the_server_refusal(monkeypatch):
    import httpx
    from exo.mcp import mcp_loom_agents as mcp
    monkeypatch.setenv('LOOM_CONV_ID', '4')
    monkeypatch.setenv('LOOM_PARENT_RUN_ID', 'gen:20')
    monkeypatch.setenv('LOOM_HISTORY_TOKEN', 'fixture-capability')
    request = httpx.Request('POST', 'https://127.0.0.1:3000/api/conversations/4/chat-items')
    response = httpx.Response(403, json={'detail': 'Chat publication requires this live run capability: capability was issued for a different workspace'}, request=request)
    def post(port, route, data):
        raise httpx.HTTPStatusError('403 Forbidden', request=request, response=response)
    monkeypatch.setattr(mcp, '_post', post)
    result = mcp.attach_to_chat(content='# Preview')
    assert '403' in result and 'different workspace' in result


async def test_run_capability_outlives_the_task_that_minted_it(tmp_path):
    """Goose mints the capability while configuring a turn, then keeps working
    after that configuration returns. Tying the capability to the minting task
    made every later attach fail as 'already-finished' while the run was live.
    """
    import asyncio

    from search_space.scopes import issue_scope, resolve_scope

    async def configure():
        return issue_scope(1, str(tmp_path), run_id='gen:1')

    token = await asyncio.create_task(configure())
    await asyncio.sleep(0)  # let the finished task's callbacks run
    assert resolve_scope(token) is not None
    assert resolve_scope('not-a-real-token') is None


REPO = Path(__file__).resolve().parents[1]
ITEM_A = '11111111-1111-4111-8111-111111111111'
ITEM_B = '22222222-2222-4222-8222-222222222222'
REMOVE_URL = f'/api/conversations/161/messages/7/chat-items/{ITEM_A}'
LIVE_REFUSAL = 'Wait for this reply to finish before removing an attachment'


async def test_human_removes_one_attachment_from_a_finished_reply(client, owner):
    conv, draft, workspace, task, events = owner
    kept = (await publish(client, owner, request(content='keep me', label='Keep'))).json()
    dropped = (await publish(client, owner, request(content='print(42)', language='python', label='Mistake'))).json()
    fork = await db.fork_conversation(conv['id'], draft['id'])
    url = f"/api/conversations/{conv['id']}/messages/{draft['id']}/chat-items/{dropped['id']}"
    blob = presentations.state_path('chat-attachments', (await presentations.get_item(dropped['id']))['item']['blob'])
    # A reply whose run is still live keeps its attachments until the run ends.
    assert (await client.delete(url)).status_code == 409
    task.stopped = True
    removed = await client.delete(url)
    assert removed.status_code == 200, removed.text
    saved = json.loads((await db.get_message(draft['id']))['chat_items'])
    assert [item['id'] for item in saved] == [kept['id']]
    assert (await client.get(dropped['url'])).status_code == 404
    assert (await client.get(kept['url'])).text == 'keep me'
    assert blob.is_file()  # the preserved snapshot is retained, not purged
    assert (await client.delete(url)).status_code == 404
    # Forks hold their own references, so the copy they made still downloads.
    connection = await db.get_db()
    rows = await connection.execute_fetchall("SELECT chat_items FROM messages WHERE conversation_id=? AND role='assistant'", (fork['id'],))
    copied = [item for item in json.loads(rows[0]['chat_items']) if item['label'] == 'Mistake']
    assert copied and (await client.get(copied[0]['url'])).text == 'print(42)'


CHAT_ITEM_PROBE = r"""
const fs = require('fs');
const [file, scenario] = process.argv.slice(2);
const ITEM_A = '11111111-1111-4111-8111-111111111111';
const ITEM_B = '22222222-2222-4222-8222-222222222222';
const out = {calls: [], toasts: [], removed: false, disabled: null, items: null};
let clickHandler = null;
globalThis.document = {addEventListener(type, handler) { if (type === 'click') clickHandler = handler; }};
globalThis.escapeHtml = value => String(value);
globalThis.formatContent = value => String(value);
globalThis.showToast = (...args) => out.toasts.push(args);
globalThis.confirm = () => scenario !== 'declined';
globalThis.API = {
    del: async url => {
        out.calls.push(url);
        if (scenario === 'refused') {
            throw Object.assign(new Error('DELETE failed'), {detail: 'Wait for this reply to finish before removing an attachment'});
        }
    },
};
globalThis.State = {currentConvId: 161, messages: [{id: 7, chat_items: JSON.stringify([{id: ITEM_A}, {id: ITEM_B}])}]};
(0, eval)(fs.readFileSync(file, 'utf8'));
const section = {dataset: {chatItemId: ITEM_A}, remove() { out.removed = true; }};
const button = {
    disabled: false,
    closest(selector) {
        if (selector === '.chat-item') return section;
        if (selector === '.message') return scenario === 'live' ? null : {dataset: {msgId: '7'}};
        return null;
    },
};
(async () => {
    await clickHandler({target: {closest: selector => (selector === '.chat-item-remove' ? button : null)}});
    out.disabled = button.disabled;
    out.items = JSON.parse(State.messages[0].chat_items).map(entry => entry.id);
    process.stdout.write(JSON.stringify(out));
})();
"""


@pytest.mark.parametrize('scenario,expected', [
    ('removed', {'calls': [REMOVE_URL], 'removed': True, 'items': [ITEM_B], 'toasts': [['Attachment removed']]}),
    ('declined', {'calls': [], 'removed': False, 'items': [ITEM_A, ITEM_B], 'toasts': []}),
    ('refused', {'calls': [REMOVE_URL], 'removed': False, 'disabled': False, 'items': [ITEM_A, ITEM_B],
                 'toasts': [[LIVE_REFUSAL, 'error']]}),
    ('live', {'calls': [], 'removed': False, 'items': [ITEM_A, ITEM_B], 'toasts': [[LIVE_REFUSAL, 'warning']]}),
])
def test_chat_item_remove_control_calls_the_route_and_updates_the_reply(tmp_path, scenario, expected):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node is required for tool-render.js unit checks')
    probe = tmp_path / 'chat_item_probe.js'
    probe.write_text(CHAT_ITEM_PROBE, encoding='utf-8')
    result = subprocess.run([node, str(probe), str(REPO / 'static' / 'chat' / 'tool-render.js'), scenario],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    observed = json.loads(result.stdout)
    assert {key: observed[key] for key in expected} == expected


CHAT_ITEM_PREVIEW_PROBE = r"""
const fs = require('fs');
const [file, scenario] = process.argv.slice(2);
const ITEM_MD = '33333333-3333-4333-8333-333333333333';
const out = {previews: [], fetches: [], toasts: [], disabled: null, html: ''};
let clickHandler = null;
globalThis.document = {addEventListener(type, handler) { if (type === 'click') clickHandler = handler; }};
globalThis.escapeHtml = value => String(value).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
globalThis.formatContent = value => `<p>${value}</p>`;
globalThis.showToast = (...args) => out.toasts.push(args);
globalThis.previewArtifact = (label, content) => out.previews.push({label, content});
globalThis.fetch = async url => {
    out.fetches.push(url);
    return {ok: scenario !== 'fetch_fail', status: scenario === 'fetch_fail' ? 404 : 200, text: async () => '# Fetched Markdown'};
};
const stored = scenario === 'cached'
    ? [{id: ITEM_MD, mode: 'attach', kind: 'markdown', label: 'Notes.md', content: '# Cached Markdown'}]
    : [{id: ITEM_MD, mode: 'attach', kind: 'markdown', label: 'Notes.md'}];
globalThis.State = {currentConvId: 161, messages: [{id: 7, chat_items: JSON.stringify(stored)}]};
(0, eval)(fs.readFileSync(file, 'utf8'));
out.html = renderChatItem({id: ITEM_MD, mode: 'attach', kind: 'markdown', label: 'Notes.md', language: 'md', content: '# Cached Markdown'});
const section = {dataset: {chatItemId: ITEM_MD, chatItemLabel: 'Notes.md'}};
const button = {
    disabled: false,
    closest(selector) {
        if (selector === '.chat-item') return section;
        if (selector === '.message') return {dataset: {msgId: '7'}};
        return null;
    },
};
(async () => {
    await clickHandler({target: {closest: selector => (selector === '.chat-item-preview' ? button : null)}});
    out.disabled = button.disabled;
    process.stdout.write(JSON.stringify(out));
})();
"""


@pytest.mark.parametrize('scenario,expected', [
    ('cached', {'previews': [{'label': 'Notes.md', 'content': '# Cached Markdown'}], 'fetches': [], 'toasts': [], 'disabled': False}),
    ('fetched', {'previews': [{'label': 'Notes.md', 'content': '# Fetched Markdown'}], 'fetches': ['/api/chat-items/33333333-3333-4333-8333-333333333333/file'], 'toasts': [], 'disabled': False}),
    ('fetch_fail', {'previews': [], 'fetches': ['/api/chat-items/33333333-3333-4333-8333-333333333333/file'], 'toasts': [['Could not load preview (HTTP 404)', 'error']], 'disabled': False}),
])
def test_markdown_chat_item_renders_card_and_opens_preview_modal(tmp_path, scenario, expected):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node is required for tool-render.js unit checks')
    probe = tmp_path / 'chat_item_preview_probe.js'
    probe.write_text(CHAT_ITEM_PREVIEW_PROBE, encoding='utf-8')
    result = subprocess.run([node, str(probe), str(REPO / 'static' / 'chat' / 'tool-render.js'), scenario],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    observed = json.loads(result.stdout)
    assert 'chat-item-markdown' not in observed['html']
    assert 'chat-item-preview' in observed['html']
    assert '?download=true' in observed['html']
    assert {key: observed[key] for key in expected} == expected
