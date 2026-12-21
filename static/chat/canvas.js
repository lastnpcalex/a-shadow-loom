/**
 * Loom — Canvas panel, slug pill, postMessage bridge and code preview
 *
 * Extracted verbatim from static/chat.js (formerly lines 9162-9565); classic script, globals preserved.
 * Responsibilities: Canvas revision polling, fullview, share link, iframe postMessage bridge and code-block preview modal.
 * Depends on: State, API, canvas-sdk.js contract
 */

// ── Canvas ──

let _canvasRevisionTimer = null;
let _canvasRevisionBusy = false;
let _canvasRevisionOwner = null;
let _canvasLastRevision = null;

function _visibleCanvasConvId() {
    if (document.hidden || !State.currentConv?.canvas_enabled) return null;
    const frames = document.querySelectorAll('#canvas-fullview-iframe');
    return [...frames].some(frame => frame.getClientRects().length
        && frame.src.startsWith(`${location.origin}/api/canvas/${State.currentConvId}/`))
        ? State.currentConvId : null;
}

async function _pollCanvasRevision() {
    clearTimeout(_canvasRevisionTimer);
    _canvasRevisionTimer = null;
    const convId = _visibleCanvasConvId();
    if (convId == null || _canvasRevisionBusy) return;
    _canvasRevisionBusy = true;
    try {
        const resp = await fetch(`/api/conversations/${convId}/canvas/revision`, { cache: 'no-store' });
        if (!resp.ok) return;
        const state = await resp.json();
        if (!_sameConvId(_visibleCanvasConvId(), convId)) return;
        if (!state.complete || !state.revision) return;
        if (_sameConvId(_canvasRevisionOwner, convId) && _canvasLastRevision
            && _canvasLastRevision !== state.revision) refreshCanvasIframe();
        _canvasRevisionOwner = convId;
        _canvasLastRevision = state.revision;
    } catch { /* An unavailable host is not a Canvas edit. */ }
    finally {
        _canvasRevisionBusy = false;
        if (_visibleCanvasConvId() != null) _canvasRevisionTimer = setTimeout(_pollCanvasRevision, 3000);
    }
}

function _scheduleCanvasRevision() {
    clearTimeout(_canvasRevisionTimer);
    _canvasRevisionTimer = setTimeout(_pollCanvasRevision, 0);
}
document.addEventListener('visibilitychange', _scheduleCanvasRevision);

function refreshCanvasIframe() {
    if (!State.currentConvId) return;
    const src = `/api/canvas/${State.currentConvId}/index.html?t=${Date.now()}`;
    const fullview = document.getElementById('canvas-fullview-iframe');
    if (fullview && !document.getElementById('canvas-fullview')?.classList.contains('hidden')) {
        fullview.src = src;
    }
}

function openCanvasFullview() {
    const fullview = document.getElementById('canvas-fullview');
    if (!fullview || !State.currentConvId) return;
    fullview.classList.remove('hidden');
    const iframe = document.getElementById('canvas-fullview-iframe');
    iframe.src = `/api/canvas/${State.currentConvId}/index.html?t=${Date.now()}`;
    // Show tree button so user can navigate back
    const treeBtn = document.getElementById('btn-to-tree');
    if (treeBtn) treeBtn.classList.remove('hidden');
    // Hide canvas toggle — no purpose inside the canvas
    const canvasBtn = document.getElementById('btn-canvas-toggle');
    if (canvasBtn) canvasBtn.classList.add('hidden');
    _scheduleCanvasRevision();
}

function closeCanvasFullview() {
    const fullview = document.getElementById('canvas-fullview');
    if (fullview) fullview.classList.add('hidden');
    // Hide tree button again if we're in tree view
    if (State.currentView === 'tree') {
        const treeBtn = document.getElementById('btn-to-tree');
        if (treeBtn) treeBtn.classList.add('hidden');
    }
    // Restore canvas toggle button
    const canvasBtn = document.getElementById('btn-canvas-toggle');
    if (canvasBtn) canvasBtn.classList.toggle('hidden', !State.currentConv || !['tree', 'chat'].includes(State.currentView));
    _scheduleCanvasRevision();
}

async function toggleCanvas() {
    if (!State.currentConvId || !State.currentConv) return;
    const isEnabled = State.currentConv.canvas_enabled;
    const newState = !isEnabled;
    const convId = State.currentConvId;
    try {
        const resp = await API.post(`/api/conversations/${convId}/canvas`, { enabled: newState });
        if (!_sameConvId(State.currentConvId, convId)) return;
        State.currentConv.canvas_enabled = newState ? 1 : 0;
        if (resp?.project_dir) State.currentConv.project_dir = resp.project_dir;
        if (resp && resp.canvas_slug) State.currentConv.canvas_slug = resp.canvas_slug;
        const btn = document.getElementById('btn-canvas-toggle');
        if (btn) btn.classList.toggle('active', newState);
        updateCanvasSlugPill();
        // Re-render tree without resetting camera position
        if (typeof TREE !== 'undefined') TREE._skipCenter = true;
        if (typeof renderTree === 'function') renderTree();
        _scheduleCanvasRevision();
        if (typeof scheduleWorkspaceRender === 'function') scheduleWorkspaceRender();
    } catch (e) {
        console.error('Canvas toggle failed:', e);
        showToast(e.detail || e.message || 'Could not change Canvas settings', 'error');
    }
}

function updateCanvasVisibility() {
    const btn = document.getElementById('btn-canvas-toggle');
    if (!btn) return;
    const hasConv = !!State.currentConv;
    const showBtn = hasConv && ['tree', 'chat'].includes(State.currentView);
    btn.classList.toggle('hidden', !showBtn);
    if (btn) btn.classList.toggle('active', !!(hasConv && State.currentConv?.canvas_enabled));
    btn.textContent = State.currentConv?.canvas_enabled ? 'Disable Canvas' : 'Enable Canvas';
    // Close fullview if canvas was disabled
    if (!State.currentConv?.canvas_enabled) closeCanvasFullview();
    _scheduleCanvasRevision();
}

document.getElementById('btn-canvas-toggle')?.addEventListener('click', toggleCanvas);

// ── Canvas Slug Pill ──
// Copy-to-clipboard pill showing the direct-access canvas URL (e.g. dark-penguin-x7k2)

function updateCanvasSlugPill() {
    const pill = document.getElementById('canvas-slug-pill');
    if (!pill) return;
    const slug = State.currentConv?.canvas_slug;
    const enabled = !!State.currentConv?.canvas_enabled;
    const toggle = document.getElementById('btn-canvas-toggle');
    if (toggle) toggle.textContent = enabled ? 'Disable Canvas' : 'Enable Canvas';
    if (slug && enabled) {
        _canvasShareLink(State.currentConv).catch(() => {});
        pill.textContent = '🔗 ' + slug;
        pill.classList.remove('hidden');
        pill.onclick = () => {
            copyCanvasLink().then(copied => {
                if (!copied || State.currentConv?.canvas_slug !== slug) return;
                pill.textContent = 'Copied!';
                setTimeout(() => {
                    if (State.currentConv?.canvas_slug === slug) pill.textContent = '🔗 ' + slug;
                }, 1500);
            });
        };
    } else {
        pill.classList.add('hidden');
    }
}

const _canvasShareLinks = new Map();

function _canvasShareLink(conv) {
    const key = `${conv.id}:${conv.canvas_slug}`;
    if (!_canvasShareLinks.has(key)) {
        const request = API.get(`/api/canvas/${conv.id}/share-link`).then(data => {
            if (!data.url) throw new Error('Canvas sharing endpoint unavailable; reload Main through Admin');
            return data.url;
        }).catch(error => {
            _canvasShareLinks.delete(key);
            throw error;
        });
        _canvasShareLinks.set(key, request);
    }
    return _canvasShareLinks.get(key);
}

async function copyCanvasLink() {
    const conv = State.currentConv;
    if (!conv?.canvas_enabled || !conv.canvas_slug) return false;
    try {
        const url = _canvasShareLink(conv);
        // Pass the promise during the click gesture; Safari expires activation
        // when a network lookup is awaited before invoking the clipboard API.
        if (navigator.clipboard?.write && typeof ClipboardItem !== 'undefined') {
            try {
                await navigator.clipboard.write([new ClipboardItem({'text/plain':
                    url.then(text => new Blob([text], {type: 'text/plain'}))})]);
            } catch (_) {
                const text = await url;
                const field = document.createElement('textarea');
                field.value = text;
                field.style.cssText = 'position:fixed;opacity:0';
                document.body.appendChild(field);
                field.select();
                const copied = document.execCommand('copy');
                field.remove();
                if (!copied) { showCopyLinkDialog(text); return false; }
            }
        } else {
            const text = await url;
            try { await navigator.clipboard.writeText(text); }
            catch (_) {
                const field = document.createElement('textarea');
                field.value = text;
                field.style.cssText = 'position:fixed;opacity:0';
                document.body.appendChild(field);
                field.select();
                const copied = document.execCommand('copy');
                field.remove();
                if (!copied) { showCopyLinkDialog(text); return false; }
            }
        }
        showToast('Canvas tailnet link copied');
        return true;
    } catch (error) {
        showToast(error.status === 404
            ? 'Canvas sharing endpoint is not loaded. Reload Main through Admin, then refresh this page.'
            : error.detail || error.message || 'Could not copy Canvas tailnet link', 'error');
        return false;
    }
}

// Update pill visibility when conversation or view changes
const _origUpdateCanvasVis = updateCanvasVisibility;
updateCanvasVisibility = function () {
    _origUpdateCanvasVis();
    updateCanvasSlugPill();
};

// ── Canvas postMessage Bridge ──
// Allows canvas iframes to trigger Loom actions via window.parent.postMessage
const _canvasRequests = new WeakMap();

function _canvasMessageFrame(e, convId) {
    if (e.origin !== location.origin || !State.currentConv?.canvas_enabled) return null;
    return [...document.querySelectorAll('#canvas-fullview-iframe')]
        .find(frame => frame.contentWindow === e.source && frame.isConnected
            && frame.src.startsWith(`${location.origin}/api/canvas/${convId}/`));
}

window.addEventListener('message', async (e) => {
    // Only accept messages from our own canvas iframes
    if (!e.data || e.data.source !== 'loom-canvas') return;
    const convId = State.currentConvId;
    if (!convId || !_canvasMessageFrame(e, convId)) return;
    const reply = data => e.source.postMessage({
        source: 'loom-host', request_id: e.data.request_id, ...data,
    }, location.origin);

    if (e.data.type === 'send-message') {
        let requests = _canvasRequests.get(e.source);
        if (!requests) { requests = new Map(); _canvasRequests.set(e.source, requests); }
        const requestId = String(e.data.request_id || (globalThis.crypto?.randomUUID
            ? crypto.randomUUID() : `canvas-${Date.now()}-${Math.random().toString(36).slice(2)}`));
        // Repeated delivery reuses the same operation and response, not a new cursor write.
        if (requests.has(requestId)) { reply(await requests.get(requestId).promise); return; }
        for (const [id, request] of requests) {
            if (requests.size < 64) break;
            if (request.done) requests.delete(id);
        }
        if (requests.size >= 64) {
            reply({ type: 'error', error: 'Too many pending Canvas requests; wait for them to finish.' });
            return;
        }
        const operation = (async () => {
          try {
            const queueParentId = e.data.parent_id === undefined && !e.data.parallel
                ? _activeQueueParentId() : null;
            const parentId = e.data.parent_id !== undefined
                ? e.data.parent_id
                : (queueParentId ?? _currentVisibleLeafId() ?? null);
            const topologyIntent = e.data.parallel ? 'branch' : 'continue';
            const payload = {
                role: 'user',
                content: e.data.content || '',
                send_intent: e.data.parallel ? 'parallel' : 'continue',
                generation_count: 1,
                launch_generation: true,
                client_request_id: `canvas-${requestId}`,
            };
            if (queueParentId != null) payload.queue_after_draft_id = queueParentId;
            _attachCCSettings(payload);
            Object.assign(
                payload,
                await _messageTopologyContract(parentId, topologyIntent, convId),
            );
            if (!_sameConvId(State.currentConvId, convId) || !_canvasMessageFrame(e, convId)) {
                throw new Error('Conversation changed before Canvas could send. No message was sent.');
            }
            if (e.data.image_paths) payload.image_path = e.data.image_paths;
            const resp = await fetch(`/api/conversations/${convId}/messages`, {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            if (!resp.ok) throw await apiError(resp, 'POST', `/api/conversations/${convId}/messages`);
            const msg = await resp.json();
            if (msg.id) {
                const sameConv = _sameConvId(State.currentConvId, convId);
                if (sameConv) _acceptMessageCursor(msg, convId);
                if (msg.queued && sameConv) {
                    _queuedGeneration = msg;
                    rememberConversationLeaf(convId, msg.id);
                    if (_sameConvId(State.currentConvId, convId)) await loadMessages(convId);
                } else if (!Array.isArray(msg.generation_ids)
                    && _sameConvId(State.currentConvId, convId)) {
                    _triggerParallelGenerate(1, msg.id, {
                        convId,
                        threadId: msg.loom_thread_id,
                    });
                }
                return { type: 'message-sent', id: msg.id, queued: !!msg.queued };
            }
            throw new Error('Canvas send returned no message ID.');
          } catch (err) {
            return { type: 'error', error: err.message };
          }
        })();
        const request = { promise: operation, done: false };
        requests.set(requestId, request);
        const result = await operation;
        request.done = true;
        reply(result);
    } else if (e.data.type === 'get-conv-id') {
        reply({ type: 'conv-id', convId });
    }
});

// ── Code Block Preview ──

function toggleCodePreview(wrapper, btn) {
    const existing = wrapper.querySelector('.code-preview-panel');
    if (existing) { existing.remove(); btn.textContent = 'Preview'; return; }
    btn.textContent = 'Close';
    const codeEl = wrapper.querySelector('pre code');
    if (!codeEl) return;
    const rawCode = codeEl.textContent;
    const isSvg = (codeEl.className || '').includes('language-svg');

    const panel = document.createElement('div');
    panel.className = 'code-preview-panel';
    const toolbar = document.createElement('div');
    toolbar.className = 'code-preview-toolbar';
    toolbar.innerHTML = '<span class="code-preview-label">Preview</span>' +
        '<button class="code-action-btn" data-code-action="popout" title="Open larger">Popout</button>';
    panel.appendChild(toolbar);

    const iframe = document.createElement('iframe');
    iframe.className = 'code-preview-iframe';
    iframe.sandbox = 'allow-scripts';
    panel.appendChild(iframe);
    wrapper.appendChild(panel);

    const doc = iframe.contentDocument || (iframe.contentWindow && iframe.contentWindow.document);
    if (!doc) return;
    doc.open();
    if (isSvg) {
        doc.write('<!DOCTYPE html><html><head><style>body{margin:0;background:#1a1a2e;display:flex;align-items:center;justify-content:center;min-height:100vh;}</style></head><body>' + rawCode + '</body></html>');
    } else {
        doc.write(rawCode);
    }
    doc.close();
    scrollToBottom();
}

function closePreviewModal() {
    const modal = document.getElementById('modal-preview');
    const body = document.getElementById('preview-modal-body');
    const title = modal?.querySelector('h2');
    if (modal) modal.classList.add('hidden');
    if (body) body.innerHTML = '';
    if (title) {
        title.textContent = 'Preview';
        title.removeAttribute('title');
    }
}

function openImagePreviewModal(src, label = 'Preview') {
    const modal = document.getElementById('modal-preview');
    const title = modal?.querySelector('h2');
    if (title) {
        title.textContent = label || 'Preview';
        if (label) title.title = label;
        else title.removeAttribute('title');
    }
    const body = document.getElementById('preview-modal-body');
    const img = document.createElement('img');
    img.src = src;
    img.alt = label || 'Image preview';
    body.replaceChildren(img);
    body.scrollTop = 0;
    modal.classList.remove('hidden');
}

function openPreviewModal(wrapper) {
    const codeEl = wrapper.querySelector('pre code');
    if (!codeEl) return;
    const rawCode = codeEl.textContent;
    const isSvg = (codeEl.className || '').includes('language-svg');

    const modal = document.getElementById('modal-preview');
    const title = modal?.querySelector('h2');
    if (title) {
        title.textContent = 'Preview';
        title.removeAttribute('title');
    }
    const body = document.getElementById('preview-modal-body');
    modal.classList.remove('hidden');
    body.innerHTML = '';

    const iframe = document.createElement('iframe');
    iframe.className = 'preview-modal-iframe';
    iframe.sandbox = 'allow-scripts';
    body.appendChild(iframe);

    const doc = iframe.contentDocument || (iframe.contentWindow && iframe.contentWindow.document);
    if (!doc) { closePreviewModal(); return; }
    doc.open();
    if (isSvg) {
        doc.write('<!DOCTYPE html><html><head><style>body{margin:0;background:#1a1a2e;display:flex;align-items:center;justify-content:center;min-height:100vh;}</style></head><body>' + rawCode + '</body></html>');
    } else {
        doc.write(rawCode);
    }
    doc.close();
}
function previewArtifact(filename, content) {
    const modal = document.getElementById('modal-preview');
    const title = modal?.querySelector('h2');
    if (title) {
        title.textContent = filename || 'Preview';
        if (filename) title.title = filename;
        else title.removeAttribute('title');
    }
    const body = document.getElementById('preview-modal-body');
    body.innerHTML = `<div class="markdown-body">${formatContent(content)}</div>`;
    body.scrollTop = 0;
    modal.classList.remove('hidden');
}
