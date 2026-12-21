/**
 * Loom — Tool result and chat-item rendering
 *
 * Extracted verbatim from static/chat.js (formerly lines 6863-7098); classic script, globals preserved.
 * Responsibilities: Unified diff, file-change summary, tool body and chat-presentation item renderers.
 * Depends on: escapeHtml (app.js), DOMPurify/marked via formatContent
 */

function _parseMaybeJson(value) {
    if (!value) return null;
    if (typeof value !== 'string') return value;
    try { return JSON.parse(value); } catch { return null; }
}

function renderUnifiedDiff(diffText, fallbackTitle) {
    if (!diffText) return null;
    const lines = String(diffText).split('\n');
    let diffHtml = '<div class="diff-header">' + escapeHtml(fallbackTitle || 'Codex diff') + '</div>';
    diffHtml += '<div class="diff-body">';
    for (const line of lines) {
        const cls = line.startsWith('+') && !line.startsWith('+++') ? 'diff-add'
            : line.startsWith('-') && !line.startsWith('---') ? 'diff-remove'
            : line.startsWith('@@') ? 'diff-hunk'
            : 'diff-context';
        diffHtml += '<div class="' + cls + '">' + escapeHtml(line || ' ') + '</div>';
    }
    diffHtml += '</div>';
    return diffHtml;
}

function renderFileChangeSummary(changes) {
    if (!Array.isArray(changes) || !changes.length) return null;
    let diffHtml = '<div class="diff-header">Codex file changes</div>';
    diffHtml += '<div class="diff-body">';
    for (const change of changes) {
        const path = change.path || change.file || change.filePath || 'unknown file';
        const kind = change.kind || change.type || change.status || 'change';
        diffHtml += '<div class="diff-context">' + escapeHtml(kind + ': ' + path) + '</div>';
    }
    diffHtml += '</div>';
    return diffHtml;
}

function renderEditDiff(inputJson, resultJson) {
    try {
        const inputData = _parseMaybeJson(inputJson) || {};
        const resultData = _parseMaybeJson(resultJson) || {};
        const data = resultData.kind === 'codex_diff' ? resultData : inputData;
        if (data.kind === 'codex_diff') {
            return renderUnifiedDiff(data.diff, data.turnId || data.threadId || 'Codex diff')
                || renderFileChangeSummary(data.files)
                || '<div class="tool-block-input">' + escapeHtml(JSON.stringify(data, null, 2)) + '</div>';
        }
        if (Array.isArray(data.changes) || Array.isArray(data.fileChanges)) {
            return renderFileChangeSummary(data.changes || data.fileChanges);
        }
        const filePath = data.file_path || 'unknown file';
        const oldStr = data.old_string || '';
        const newStr = data.new_string || '';
        if (!oldStr && !newStr) return null;
        const oldLines = oldStr.split('\n');
        const newLines = newStr.split('\n');
        let diffHtml = '<div class="diff-header">' + escapeHtml(filePath) + '</div>';
        diffHtml += '<div class="diff-body">';
        for (const line of oldLines) {
            diffHtml += '<div class="diff-remove">- ' + escapeHtml(line) + '</div>';
        }
        for (const line of newLines) {
            diffHtml += '<div class="diff-add">+ ' + escapeHtml(line) + '</div>';
        }
        diffHtml += '</div>';
        return diffHtml;
    } catch {
        return null;
    }
}

function detectLangFromPath(filePath) {
    if (!filePath) return '';
    const ext = filePath.split('.').pop().toLowerCase();
    const map = {
        js:'javascript', ts:'typescript', jsx:'jsx', tsx:'tsx',
        py:'python', rb:'ruby', rs:'rust', go:'go', java:'java',
        c:'c', cpp:'cpp', h:'c', hpp:'cpp', cs:'csharp', php:'php',
        html:'html', htm:'html', css:'css', scss:'scss',
        json:'json', yaml:'yaml', yml:'yaml', toml:'toml', xml:'xml', svg:'svg',
        md:'markdown', sh:'bash', bash:'bash', sql:'sql',
    };
    return map[ext] || ext;
}

function renderToolBody(toolName, input, resultDisplay) {
    let inputHtml = '', resultHtml = '';
    try {
        const p = input ? JSON.parse(input) : {};
        switch (toolName) {
            case 'Write': {
                const fp = p.file_path || '';
                const content = p.content || '';
                const lang = detectLangFromPath(fp);
                inputHtml = '<div class="tool-file-path">' + escapeHtml(fp) + '</div>';
                if (content) inputHtml += '<div class="tool-code-content">' + formatContent('```' + lang + '\n' + content + '\n```') + '</div>';
                break;
            }
            case 'Read': {
                const fp = p.file_path || '';
                inputHtml = '<div class="tool-file-path">' + escapeHtml(fp) + '</div>';
                if (resultDisplay) {
                    const lang = detectLangFromPath(fp);
                    resultHtml = '<div class="tool-code-content">' + formatContent('```' + lang + '\n' + resultDisplay + '\n```') + '</div>';
                }
                break;
            }
            case 'Bash': {
                const cmd = p.command || '';
                if (cmd) inputHtml = '<div class="tool-code-content">' + formatContent('```bash\n' + cmd + '\n```') + '</div>';
                if (resultDisplay) resultHtml = '<div class="tool-block-result"><pre class="tool-output">' + escapeHtml(resultDisplay) + '</pre></div>';
                break;
            }
            default: {
                if (input) inputHtml = '<div class="tool-block-input">' + escapeHtml(input) + '</div>';
                if (resultDisplay) resultHtml = '<div class="tool-block-result">' + escapeHtml(resultDisplay) + '</div>';
            }
        }
    } catch {
        if (input) inputHtml = '<div class="tool-block-input">' + escapeHtml(input) + '</div>';
        if (resultDisplay) resultHtml = '<div class="tool-block-result">' + escapeHtml(resultDisplay) + '</div>';
    }
    return inputHtml + resultHtml;
}

/** Inline figure for an image a tool returned (served from the project). */
function toolImageFigureHtml(url) {
    if (!url || !String(url).startsWith('/api/conversations/')) return '';
    let name = 'image';
    try { name = decodeURIComponent(String(url).split('path=').pop() || '').split(/[/\\]/).pop() || 'image'; } catch { /* keep default */ }
    return '<div class="tool-image-result"><figure class="detected-image-figure">' +
        '<img class="generated-image" src="' + escapeHtml(url) + '" alt="' + escapeHtml(name) + '" loading="lazy" ' +
        'onerror="this.closest(\'figure\').remove()">' +
        '<figcaption>' + escapeHtml(name) + '</figcaption></figure></div>';
}

function parseChatItems(value) {
    try {
        const items = typeof value === 'string' ? JSON.parse(value) : value;
        return Array.isArray(items) ? items : [];
    } catch { return []; }
}

function renderChatItem(item) {
    // Public metadata supplies only Loom URLs; never trust a tool-supplied href.
    if (!/^[0-9a-f-]{36}$/i.test(item?.id || '')) return '';
    const url = `/api/chat-items/${item.id}/file`;
    const label = escapeHtml(item.label || 'File');
    const caption = item.caption ? `<p class="chat-item-caption">${escapeHtml(item.caption)}</p>` : '';
    let preview = '';
    if (item.mode === 'attach' && item.kind === 'image') {
        preview = `<a href="${url}" target="_blank" rel="noopener"><img class="generated-image" src="${url}" alt="${label}" loading="lazy"></a>`;
    } else if (item.mode === 'attach' && item.kind === 'code') {
        // Escape the whole text so snippets cannot close a Markdown fence or run HTML.
        preview = `<pre><code>${escapeHtml(item.content || '')}</code></pre>`;
    }
    const previewButton = item.mode === 'attach' && item.kind === 'markdown'
        ? `<button type="button" class="btn-small chat-item-preview" title="Preview ${label}">Preview</button>`
        : '';
    const description = item.mode === 'link' ? 'Current file' : 'Attached snapshot';
    return `<section class="chat-item" data-chat-item-id="${item.id}" data-chat-item-label="${label}">${preview}${caption}` +
        `<div class="chat-item-meta">` +
            `<a class="message-file-attach" href="${url}?download=true">${label}</a>` +
            previewButton +
            `<small>${description}${item.language ? ' · ' + escapeHtml(item.language) : ''}</small>` +
            `<button type="button" class="btn-small chat-item-remove" title="Remove from this reply; the file stays on the server" aria-label="Remove ${label} from this reply">Remove</button>` +
        `</div></section>`;
}

function _findChatItem(itemId, msgId) {
    const candidates = [];
    if (typeof State !== 'undefined') {
        if (State._liveStreamDraft) candidates.push(State._liveStreamDraft);
        if (Array.isArray(State.messages)) {
            const exact = msgId ? State.messages.find(m => String(m.id) === String(msgId)) : null;
            if (exact) candidates.push(exact);
            for (const message of State.messages) candidates.push(message);
        }
    }
    for (const message of candidates) {
        const found = parseChatItems(message?.chat_items).find(entry => entry.id === itemId);
        if (found) return found;
    }
    return null;
}

// Markdown attachments stay collapsed as cards in chat and open in #modal-preview on demand.
// Human-only removal from a finished reply keeps the preserved file on the server
// and refuses while the reply's run is still live; the toast explains either refusal.
document.addEventListener('click', async event => {
    const previewButton = event.target.closest?.('.chat-item-preview');
    if (previewButton) {
        const section = previewButton.closest('.chat-item');
        const itemId = section?.dataset.chatItemId;
        if (!itemId) return;
        const msgId = previewButton.closest('.message')?.dataset.msgId;
        const item = _findChatItem(itemId, msgId);
        const label = item?.label || section.dataset.chatItemLabel || 'Markdown preview';
        if (item && typeof item.content === 'string') {
            previewArtifact(label, item.content);
            return;
        }
        previewButton.disabled = true;
        try {
            const response = await fetch(`/api/chat-items/${encodeURIComponent(itemId)}/file`, { cache: 'no-store' });
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            previewArtifact(label, await response.text());
        } catch (err) {
            showToast(err.message ? `Could not load preview (${err.message})` : 'Could not load preview', 'error');
        } finally {
            previewButton.disabled = false;
        }
        return;
    }
    const button = event.target.closest?.('.chat-item-remove');
    if (!button) return;
    const section = button.closest('.chat-item');
    const itemId = section?.dataset.chatItemId;
    const msgId = button.closest('.message')?.dataset.msgId;
    if (!itemId) return;
    if (!msgId || !State.currentConvId) {
        showToast('Wait for this reply to finish before removing an attachment', 'warning');
        return;
    }
    if (!confirm('Remove this attachment from the reply? The file stays on the server but will no longer be shown here.')) return;
    button.disabled = true;
    try {
        await API.del(`/api/conversations/${State.currentConvId}/messages/${msgId}/chat-items/${itemId}`);
    } catch (err) {
        button.disabled = false;
        showToast(err.detail || 'Could not remove this attachment', 'error');
        return;
    }
    section.remove();
    const message = (State.messages || []).find(m => String(m.id) === String(msgId));
    if (message) message.chat_items = JSON.stringify(parseChatItems(message.chat_items).filter(entry => entry.id !== itemId));
    showToast('Attachment removed');
});

function renderChatItems(value) {
    const items = parseChatItems(value);
    return items.length ? `<div class="chat-presentations">${items.map(renderChatItem).join('')}</div>` : '';
}

// Presentations follow the content, while activity/telemetry stays at the bottom.
// Also repair recovered containers created by older clients after the footer.
function _chatPresentationContainer(element) {
    let container = element.querySelector(':scope > .chat-presentations');
    if (!container) {
        container = document.createElement('div');
        container.className = 'chat-presentations';
    }
    element.insertBefore(
        container,
        element.querySelector(':scope > .permission-prompt-dock, :scope > .stream-thinking-footer, :scope > .message-footer')
    );
    return container;
}

function renderContentBlocks(blocks) {
    // Render chronologically: text / tool / text / tool. A sentence split by
    // a tool call shows as text-before, tool, text-after on consecutive lines
    // — the tool sits visually within the paragraph rather than being banished
    // to the bottom of the message.
    let html = '';
    let textBuf = '';
    const flushText = () => {
        if (textBuf.trim()) html += formatContent(textBuf);
        textBuf = '';
    };
    const renderToolBlockHtml = (block) => {
        const name = block.name || 'Tool';
        const rawInput = (block.input || '').trim();
        const input = rawInput.length > 3000 ? rawInput.substring(0, 3000) + '\n... (truncated)' : rawInput;
        const result = (block.result || '').trim();
        const resultDisplay = result.length > 2000 ? result.substring(0, 2000) + '\n... (truncated)' : result;
        const isEdit = (name === 'Edit');
        const diffHtml = isEdit ? renderEditDiff(input, result) : null;
        const bodyHtml = diffHtml || renderToolBody(name, input, resultDisplay);
        // A tool-made image (screenshot) stays visible; a Read of an existing
        // image stays inside the collapsed step.
        const imageHtml = toolImageFigureHtml(block.image_url);
        const open = imageHtml && name !== 'Read';
        return '<div class="tool-block' + (open ? ' expanded' : '') + '">' +
            '<div class="tool-block-header" data-tool-toggle>' +
                '<span class="tool-name">' + escapeHtml(name) + '</span>' +
                '<span class="tool-toggle">' + (open ? '&#9662;' : '&#9656;') + '</span>' +
            '</div>' +
            '<div class="tool-block-body">' + bodyHtml + imageHtml + '</div>' +
        '</div>';
    };
    for (const block of blocks) {
        if (block.type === 'text') {
            if (block.text) textBuf += block.text;
            continue;
        }
        if (block.type === 'tool_use') {
            flushText();
            html += renderToolBlockHtml(block);
            continue;
        }
        if (block.type === 'thinking') {
            flushText();
            const text = (block.text || '').trim();
            if (text) {
                html += '<div class="cc-thinking">' +
                    '<div class="cc-thinking-toggle">Thinking...</div>' +
                    '<div class="cc-thinking-content" style="display:none;">' + escapeHtml(text) + '</div>' +
                '</div>';
            }
            continue;
        }
    }
    flushText();
    return html;
}
