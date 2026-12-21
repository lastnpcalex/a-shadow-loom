"""Actual chat rendering and downloads through a disposable local server."""
import json
from pathlib import Path
import uuid
from urllib.parse import urlsplit

from PIL import Image
from playwright.async_api import expect

from exo.core import database as db
from tests.test_agent_activity_browser import activity_browser, open_conversation


async def test_explicit_presentations_stream_reload_and_live_download(activity_browser, monkeypatch, tmp_path):
    import server
    page, conv, user, assistant, runs = activity_browser
    monkeypatch.setenv('EXO_STATE_DIR', str(tmp_path / 'presentation-state'))
    workspace = Path(conv['project_dir'])
    Image.new('RGB', (20, 10), 'red').save(workspace / 'mentioned.png')
    dataset = workspace / 'dataset.txt'
    dataset.write_text('original', encoding='utf-8')
    await db.update_message_content(assistant['id'], content='Only mentioning `mentioned.png`', content_blocks='[]')
    await open_conversation(page, conv, assistant)
    reply = page.locator(f".message[data-msg-id='{assistant['id']}']")
    await expect(reply).to_contain_text('Only mentioning')
    await expect(reply.locator('.generated-image')).to_have_count(0)
    class Live:
        stopped = False
        def done(self):
            return self.stopped
    live = Live()
    key = (conv['id'], user['id'], 41)
    monkeypatch.setattr(server, '_active_generations', {key: live})
    monkeypatch.setattr(server, '_generation_snapshots', {key: {'draft_msg_id': assistant['id'], 'project_dir': str(workspace)}})
    for ws in server._active_websockets[conv['id']]:
        server._event_router.subscribe(ws, 'gen:41')
    await page.evaluate("State._followingGenId = 41; _subscribedRunIds.add('gen:41')")
    origin = urlsplit(page.url)
    from search_space.scopes import issue_scope
    scope_token = issue_scope(conv['id'], str(workspace), run_id='gen:41')
    async def select(**payload):
        response = await page.request.post(f"{origin.scheme}://{origin.netloc}/api/conversations/{conv['id']}/chat-items", data={
            'request_id': str(uuid.uuid4()), 'run_id': 'gen:41', 'scope_token': scope_token, **payload,
        })
        assert response.status == 200, await response.text()
        return await response.json()
    image = await select(mode='attach', path='mentioned.png', caption='Selected image')
    await expect(reply.locator('.chat-item img')).to_have_count(1)
    await page.wait_for_function("document.querySelector('.chat-item img')?.naturalWidth === 20")
    md_item = await select(
        mode='attach',
        content='# Selected Markdown\n<script>window.presentationScriptRan=true</script>\n\n## Subheading\n\n- Bullet one\n- Bullet two',
        kind='markdown',
        label='Report',
    )
    md_card = reply.locator(f"[data-chat-item-id='{md_item['id']}']")
    await expect(md_card.locator('.chat-item-markdown')).to_have_count(0)
    await expect(md_card.locator('.chat-item-preview')).to_have_text('Preview')
    await md_card.locator('.chat-item-preview').click()
    modal = page.locator('#modal-preview')
    await expect(modal).to_be_visible()
    await expect(modal.locator('.preview-modal-header h2')).to_have_text('Report')
    await expect(modal.locator('.markdown-body h1')).to_have_text('Selected Markdown')
    await modal.locator('[data-close-modal-preview]').last.click()
    await expect(modal).to_be_hidden()
    code = await select(mode='attach', content='</code><script>window.presentationScriptRan=true</script>', language='html', label='Snippet')
    await expect(reply.locator(f"[data-chat-item-id='{code['id']}'] code")).to_contain_text('<script>')
    assert not await page.evaluate('!!window.presentationScriptRan')
    linked = await select(mode='link', path='dataset.txt')
    await expect(reply.locator('.chat-item')).to_have_count(4)
    # An event for a sibling run cannot append content to this message.
    await page.evaluate("data => handleWSMessage(data)", {
        'type': 'chat_item', 'run_id': 'gen:99', 'gen_id': 99,
        'draft_msg_id': assistant['id'], 'item': {**image, 'id': str(uuid.uuid4())},
    })
    await expect(reply.locator('.chat-item')).to_have_count(4)
    dataset.write_text('updated when clicked', encoding='utf-8')
    async with page.expect_download() as download_info:
        await reply.locator(f"[data-chat-item-id='{linked['id']}'] a").click()
    download = await download_info.value
    assert Path(await download.path()).read_text(encoding='utf-8') == 'updated when clicked'
    await page.reload(wait_until='domcontentloaded')
    await page.wait_for_function("typeof loadConversation === 'function' && !document.body.classList.contains('app-booting')")
    await open_conversation(page, conv, assistant)
    await expect(reply.locator('.chat-item')).to_have_count(4)
    await expect(reply.locator('.generated-image')).to_have_count(1)
    await page.wait_for_function("document.querySelector('.chat-item img')?.naturalWidth === 20")
    # Removal is refused while the reply's run is live; the refusal is a 409 and nothing is removed.
    async def accept_confirm(dialog):
        await dialog.accept()
    page.on('dialog', accept_confirm)
    snippet_remove = reply.locator(f"[data-chat-item-id='{code['id']}'] .chat-item-remove")
    is_snippet_delete = lambda r: r.request.method == 'DELETE' and r.url.endswith(f"/chat-items/{code['id']}")
    async with page.expect_response(is_snippet_delete) as refused_info:
        await snippet_remove.click()
    assert (await refused_info.value).status == 409
    await expect(reply.locator('.chat-item')).to_have_count(4)
    live.stopped = True
    async with page.expect_response(is_snippet_delete) as removed_info:
        await snippet_remove.click()
    assert (await removed_info.value).status == 200
    await expect(reply.locator('.chat-item')).to_have_count(3)
    await page.reload(wait_until='domcontentloaded')
    await page.wait_for_function("typeof loadConversation === 'function' && !document.body.classList.contains('app-booting')")
    await open_conversation(page, conv, assistant)
    await expect(reply.locator('.chat-item')).to_have_count(3)
    await expect(reply.locator(f"[data-chat-item-id='{code['id']}']")).to_have_count(0)
    page.remove_listener('dialog', accept_confirm)
    # Old replies retain their existing inferred preview on reload.
    connection = await db.get_db()
    await connection.execute('UPDATE messages SET chat_items=NULL WHERE id=?', (assistant['id'],))
    await connection.commit()
    await page.evaluate('id => loadMessages(id)', conv['id'])
    await expect(reply.locator('.detected-images img')).to_have_count(1)


async def test_markdown_preview_modal_does_not_clip_or_overlap(activity_browser):
    page, conv, user, assistant, _ = activity_browser
    long_label = 'very-long-unbroken-markdown-report-filename-with-no-spaces-for-header-wrap-verification.md'
    wide_cols = ' | '.join(f'Column{i}' for i in range(1, 9))
    wide_sep = ' | '.join('---' for _ in range(8))
    wide_vals = ' | '.join(f'value_{i}_' + ('a' * 16) for i in range(1, 9))
    paragraphs = '\n\n'.join(f'Paragraph {i}: ' + ('lorem ipsum dolor sit amet ' * 5) for i in range(1, 14))
    markdown = (
        f'# Main Heading\n\n'
        f'## Subheading Check\n\n'
        f'- Bullet one\n- Bullet two\n\n'
        f'https://example.com/' + ('segment/' * 18) + '\n\n'
        f'```python\nprint("{"x" * 160}")\n```\n\n'
        f'| {wide_cols} |\n| {wide_sep} |\n| {wide_vals} |\n\n'
        f'{paragraphs}\n'
    )
    item = {
        'id': str(uuid.uuid4()),
        'mode': 'attach',
        'kind': 'markdown',
        'label': long_label,
        'language': 'md',
        'content': markdown,
    }
    await db.update_message_content(
        assistant['id'],
        content='Markdown attached below.',
        content_blocks='[]',
    )
    connection = await db.get_db()
    await connection.execute('UPDATE messages SET chat_items=? WHERE id=?', (json.dumps([item]), assistant['id']))
    await connection.commit()
    await page.wait_for_load_state('networkidle')
    await open_conversation(page, conv, assistant)

    reply = page.locator(f".message[data-msg-id='{assistant['id']}']")
    card = reply.locator(f"[data-chat-item-id='{item['id']}']")
    await expect(reply.locator('.chat-item-markdown')).to_have_count(0)
    await expect(card.get_by_role('button', name='Preview', exact=True)).to_be_visible()

    # Simulate a high-z floating button (#reply-float-btn is z-index: 1000) at viewport center.
    await page.evaluate("""() => {
        const btn = document.createElement('button');
        btn.id = 'reply-float-btn';
        btn.textContent = 'Reply';
        btn.style.left = Math.round(window.innerWidth / 2 - 30) + 'px';
        btn.style.top = Math.round(window.innerHeight / 2 - 14) + 'px';
        document.body.appendChild(btn);
    }""")

    for width, height in ((1280, 620), (375, 667)):
        await page.set_viewport_size({'width': width, 'height': height})
        await card.get_by_role('button', name='Preview', exact=True).click()
        modal = page.get_by_role('dialog')
        await expect(modal).to_be_visible()
        metrics = await page.evaluate("""() => {
            const modal = document.getElementById('modal-preview');
            const content = modal.querySelector('.modal-content');
            const header = modal.querySelector('.preview-modal-header');
            const title = header.querySelector('h2');
            const closeBtn = header.querySelector('[data-close-modal-preview]');
            const body = document.getElementById('preview-modal-body');
            const md = body.querySelector('.markdown-body');
            const sub = md.querySelector('h2');
            const li = md.querySelector('li');
            const table = md.querySelector('table');
            const pre = md.querySelector('pre');
            const rect = el => {
                const r = el.getBoundingClientRect();
                return {left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height};
            };
            const cr = rect(content);
            const hr = rect(header);
            const tr = rect(title);
            const br = rect(closeBtn);
            const bodyRect = rect(body);
            const mr = rect(md);
            const lr = rect(li);
            const cx = Math.round((bodyRect.left + bodyRect.right) / 2);
            const cy = Math.round((bodyRect.top + bodyRect.bottom) / 2);
            const hit = document.elementFromPoint(cx, cy);
            const subStyle = getComputedStyle(sub);
            return {
                vw: window.innerWidth,
                vh: window.innerHeight,
                contentRect: cr,
                headerRect: hr,
                titleRect: tr,
                closeRect: br,
                bodyRect,
                mdRect: mr,
                liRect: lr,
                bodyScrollable: body.scrollHeight > body.clientHeight,
                mdOverflowX: md.scrollWidth - content.clientWidth,
                tableOverflowContained: table.scrollWidth >= table.clientWidth && table.getBoundingClientRect().right <= cr.right + 1,
                preOverflowContained: pre.scrollWidth >= pre.clientWidth && pre.getBoundingClientRect().right <= cr.right + 1,
                hitInsideModal: Boolean(hit && modal.contains(hit) && hit.id !== 'reply-float-btn'),
                subFont: subStyle.fontFamily,
                subMarginBottom: parseFloat(subStyle.marginBottom),
            };
        }""")
        assert metrics['contentRect']['left'] >= 0
        assert metrics['contentRect']['top'] >= 0
        assert metrics['contentRect']['right'] <= metrics['vw'] + 1
        assert metrics['contentRect']['bottom'] <= metrics['vh'] + 1
        assert metrics['titleRect']['right'] <= metrics['closeRect']['left'] + 1
        assert metrics['headerRect']['bottom'] <= metrics['bodyRect']['top'] + 1
        assert metrics['bodyRect']['bottom'] <= metrics['contentRect']['bottom'] + 1
        assert metrics['mdRect']['left'] >= metrics['contentRect']['left'] - 1
        assert metrics['mdRect']['right'] <= metrics['contentRect']['right'] + 1
        assert metrics['liRect']['left'] >= metrics['mdRect']['left']
        assert metrics['mdOverflowX'] <= 1
        assert metrics['tableOverflowContained']
        assert metrics['preOverflowContained']
        assert metrics['bodyScrollable']
        assert metrics['hitInsideModal']
        assert metrics['headerRect']['height'] <= 70
        assert 'Orbitron' not in metrics['subFont']
        assert metrics['subMarginBottom'] < 12

        await page.keyboard.press('Escape')
        await expect(modal).to_be_hidden()
        await expect(page.locator('#modal-preview .preview-modal-header h2')).to_have_text('Preview')
