/**
 * Loom — Fork, edit, copy and highlight-to-reply
 *
 * Extracted verbatim from static/chat.js (formerly lines 8378-8856); classic script, globals preserved.
 * Responsibilities: Per-message actions: fork, inline edit, copy, reply quote bar, reroll description.
 * Depends on: State, API, createMessageElement (chat.js)
 */

// ── Fork ──

async function forkFromMessage(msgId) {
    if (!State.currentConvId) return;
    try {
        await switchToBranch(msgId, msgId, {exact: true});
        document.getElementById('user-input').focus();
        showToast('Branch point selected. Send a message to create a branch in this conversation.');
    } catch (err) {
        showToast('Branch failed', 'error');
    }
}

// ── Edit User Message ──

function editMessage(msgId) {
    const msg = State.messages.find(m => m.id === msgId);
    if (!msg || msg.role !== 'user') return;

    const msgEl = document.querySelector(`.message[data-msg-id="${msgId}"]`);
    if (!msgEl) return;
    const existingEditor = document.querySelector('.edit-message-input');
    if (existingEditor) {
        existingEditor.focus();
        return;
    }
    _inlineEditContext = { convId: State.currentConvId, msgId };
    _messageRenderDeferredForEdit = false;
    const contentEl = msgEl.querySelector('.message-content');

    // Track files for this edit: start with originals, allow adding more
    const originalPaths = parseImagePaths(msg.image_path);
    const editFiles = originalPaths.map(p => ({ path: p, original: true }));

    const textarea = document.createElement('textarea');
    textarea.className = 'edit-message-input';
    textarea.value = msg.content;
    textarea.rows = Math.max(3, msg.content.split('\n').length);
    contentEl.replaceWith(textarea);
    textarea.focus();
    // Auto-grow as the user types/pastes — clone-measure to avoid flex flicker.
    const _resizeEditTextarea = () => {
        const clone = textarea.cloneNode(true);
        clone.style.position = 'absolute';
        clone.style.visibility = 'hidden';
        clone.style.height = 'auto';
        clone.style.width = textarea.offsetWidth + 'px';
        textarea.parentNode.appendChild(clone);
        textarea.style.height = Math.min(clone.scrollHeight, 600) + 'px';
        clone.remove();
    };
    textarea.addEventListener('input', _resizeEditTextarea);
    // Defer once so the textarea is laid out before we measure.
    requestAnimationFrame(_resizeEditTextarea);

    // File preview area (above buttons)
    const filePreview = document.createElement('div');
    filePreview.className = 'edit-file-preview';
    textarea.after(filePreview);

    function renderEditFiles() {
        if (editFiles.length === 0) {
            filePreview.classList.add('hidden');
            filePreview.innerHTML = '';
            return;
        }
        filePreview.classList.remove('hidden');
        filePreview.innerHTML = editFiles.map((f, i) => {
            const name = f.path.split('/').pop().split('\\').pop();
            return `<span class="edit-file-chip${f.original ? '' : ' new-file'}" title="${f.original ? 'From original' : 'New attachment'}">${name}<button class="edit-file-remove" data-idx="${i}">&times;</button></span>`;
        }).join('');
        filePreview.querySelectorAll('.edit-file-remove').forEach(btn => {
            btn.addEventListener('click', () => {
                editFiles.splice(parseInt(btn.dataset.idx), 1);
                renderEditFiles();
            });
        });
    }
    renderEditFiles();

    // Describe focus input for image descriptions (only shown when images attached)
    const describeRow = document.createElement('details');
    describeRow.className = 'edit-describe-context hidden';
    describeRow.innerHTML = `
        <summary>Describe focus</summary>
        <label class="hidden" title="Extra focus for vision model image description — not sent to chat model">Describe focus</label>
        <textarea class="edit-describe-input" rows="2" placeholder="e.g. focus on body language and composition" autocomplete="off" spellcheck="false">${escapeHtml(msg.describe_context || '')}</textarea>
    `;
    filePreview.after(describeRow);

    // Show/hide describe row based on whether images are attached
    function updateDescribeVisibility() {
        const hasImg = editFiles.some(f => {
            const ext = f.path.split('.').pop().toLowerCase();
            return ['jpg','jpeg','png','gif','webp','bmp','svg'].includes(ext);
        });
        describeRow.classList.toggle('hidden', !hasImg);
    }
    updateDescribeVisibility();
    // Patch renderEditFiles to also update describe visibility
    const _origRenderEditFiles = renderEditFiles;
    renderEditFiles = function() { _origRenderEditFiles(); updateDescribeVisibility(); };

    const isWeave = State.currentConv && State.currentConv.mode === 'weave';
    const btnRow = document.createElement('div');
    btnRow.className = 'edit-message-actions';
    const pillHtml = isWeave ? `<div class="branch-count-pill pill-compact" title="Branches to generate (click to cycle)"><span class="branch-count-icon">⑂</span><span class="branch-count-value">${State.branchCount}</span></div>` : '';
    btnRow.innerHTML = `
        <label class="btn-small edit-attach" title="Attach file(s) — you can also paste or drop files onto the textarea">
            <input type="file" class="edit-file-input" multiple hidden>
            📎
        </label>
        <button class="btn-small edit-save" title="Send as new branch (Shift+Enter)">Send as new branch</button>
        ${pillHtml}
        <button class="btn-small edit-cancel">Cancel</button>
    `;
    if (isWeave) _setupBranchPillClick(btnRow.querySelector('.branch-count-pill'));
    describeRow.after(btnRow);

    // Shared uploader: takes a File, uploads it, appends to editFiles, refreshes chips.
    async function _uploadEditFile(file) {
        if (!file) return;
        try {
            const result = await API.upload(file);
            editFiles.push({ path: result.path, original: false });
            renderEditFiles();
        } catch { showToast('File upload failed', 'error'); }
    }
    async function _uploadEditFiles(fileList) {
        const files = Array.from(fileList || []);
        if (!files.length) return;
        const editAttachLabel = btnRow.querySelector('.edit-attach');
        const orig = editAttachLabel.textContent;
        editAttachLabel.classList.add('uploading');
        editAttachLabel.textContent = '⏳';
        for (const f of files) await _uploadEditFile(f);
        editAttachLabel.textContent = orig || '📎';
        editAttachLabel.classList.remove('uploading');
    }

    // File picker (now accepts multiple)
    const editFileInput = btnRow.querySelector('.edit-file-input');
    editFileInput.addEventListener('change', async (e) => {
        await _uploadEditFiles(e.target.files);
        e.target.value = '';
    });

    // Paste clipboard images / files directly into the textarea
    textarea.addEventListener('paste', async (e) => {
        const items = e.clipboardData && e.clipboardData.items;
        if (!items) return;
        const files = [];
        for (const item of items) {
            // Image from clipboard or a regular File
            if (item.kind === 'file') {
                const f = item.getAsFile();
                if (f) files.push(f);
            }
        }
        if (files.length > 0) {
            e.preventDefault();
            await _uploadEditFiles(files);
        }
    });

    // Drop files onto the textarea
    textarea.addEventListener('dragover', (e) => {
        if (e.dataTransfer && e.dataTransfer.types && e.dataTransfer.types.indexOf('Files') !== -1) {
            e.preventDefault();
            textarea.classList.add('drag-over');
        }
    });
    textarea.addEventListener('dragleave', () => textarea.classList.remove('drag-over'));
    textarea.addEventListener('drop', async (e) => {
        if (!(e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length)) return;
        e.preventDefault();
        textarea.classList.remove('drag-over');
        await _uploadEditFiles(e.dataTransfer.files);
    });

    // Shift+Enter = send (matches main #user-input). Plain Enter = newline.
    textarea.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && e.shiftKey) {
            e.preventDefault();
            btnRow.querySelector('.edit-save').click();
        }
    });

    btnRow.querySelector('.edit-cancel').addEventListener('click', () => {
        const newContent = document.createElement('div');
        newContent.className = 'message-content';
        newContent.innerHTML = formatContent(msg.content, { allowHtml: msg.role !== 'user' });
        textarea.replaceWith(newContent);
        filePreview.remove();
        describeRow.remove();
        btnRow.remove();
        _releaseInlineEditRenderGuard({ flushDeferred: true });
    });

    btnRow.querySelector('.edit-save').addEventListener('click', async () => {
        const newText = textarea.value.trim();
        if (!newText) return;

        try {
            const parentId = msg.parent_id || null;
            const allPaths = editFiles.map(f => f.path);
            const convId = State.currentConvId;
            const editsRootMessage = parentId == null;
            if (editsRootMessage) {
                await createServerLoomThreadCursor(convId);
            }

            const editDescInput = describeRow.querySelector('.edit-describe-input');
            const editDescCtx = editDescInput ? editDescInput.value.trim() : '';
            const editMsgData = {
                role: 'user',
                content: newText,
                image_path: allPaths.length > 0 ? allPaths : null,
                // Branching conversation topology is not permission to run a
                // second provider concurrently. The server can queue this
                // exact branch if the single-agent lane is occupied.
                send_intent: editsRootMessage ? 'new_thread' : 'continue',
                generation_count: State.branchCount || 1,
                launch_generation: true,
            };
            Object.assign(
                editMsgData,
                await _messageTopologyContract(
                    parentId,
                    editsRootMessage ? 'new_thread' : 'branch',
                    convId,
                ),
            );
            _attachCCSettings(editMsgData);
            if (editDescCtx) editMsgData.describe_context = editDescCtx;
            const newMsg = await API.post(`/api/conversations/${convId}/messages`, editMsgData);
            const launchRunIds = (newMsg.generation_ids || []).map(id => `gen:${id}`);
            if (!launchRunIds.some(id => _recentTerminalRuns.has(_terminalRunKey(convId, id)))) {
                _acceptMessageCursor(newMsg, convId);
            }
            if (State._cursorSyncPromise) await State._cursorSyncPromise;
            if (!_sameConvId(State.currentConvId, convId)) return;

            // Switch to and scroll to the new branch, then kick off generation
            await switchToBranch(newMsg.id, newMsg.id, { launchRunIds });
            hideRetryBar();  // loadMessages inside switchToBranch re-creates generate bar; hide it
            hidePlanBar();

            if (!Array.isArray(newMsg.generation_ids)) {
                _triggerParallelGenerate(State.branchCount || 1, newMsg.id, {
                    convId,
                    threadId: newMsg.loom_thread_id,
                });
            }

        } catch (err) {
            showToast(err.detail || err.message || 'Failed to save edit', 'error');
        }
    });
}

// ── Copy ──

function copyMessage(msgId) {
    const msg = State.messages.find(m => m.id === msgId);
    if (msg) {
        navigator.clipboard.writeText(msg.content).then(
            () => showToast('Copied'),
            () => showToast('Copy failed', 'error')
        );
    }
}

// ── Highlight to Reply ──
// Select text inside any message bubble and a floating "Reply ↩" button
// appears; clicking it pins the excerpt above the input, and the next send
// carries it as a quoted block. Mode-agnostic by design: the excerpt rides
// inside the message text itself, so every backend (Loom, Braid, Hermes,
// Weave, operator extensions) sees it without attachment plumbing.

let _replyFloatBtn = null;

function _selectionInSingleMessage() {
    // Selecting inside an edit box focuses it — that's editing, not quoting
    const ae = document.activeElement;
    if (ae && (ae.tagName === 'TEXTAREA' || ae.tagName === 'INPUT')) return null;
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || sel.rangeCount === 0) return null;
    const text = sel.toString().trim();
    if (!text) return null;
    const range = sel.getRangeAt(0);
    const contentOf = (node) => {
        const el = node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement;
        return el ? el.closest('#messages .message .message-content') : null;
    };
    const start = contentOf(range.startContainer);
    const end = contentOf(range.endContainer);
    // Only offer Reply when the whole selection sits inside one message body
    if (!start || start !== end) return null;
    return { msgEl: start.closest('.message'), text, rect: range.getBoundingClientRect() };
}

function _hideReplyFloatBtn() {
    if (_replyFloatBtn) {
        _replyFloatBtn.remove();
        _replyFloatBtn = null;
    }
}

function _showReplyFloatBtn(hit) {
    _hideReplyFloatBtn();
    const btn = document.createElement('button');
    btn.id = 'reply-float-btn';
    btn.innerHTML = 'Reply <span class="reply-float-arrow">&#x21A9;</span>';
    // mousedown (not click) so we beat the browser collapsing the selection
    btn.addEventListener('mousedown', (e) => {
        e.preventDefault();
        e.stopPropagation();
        setPendingReply(hit.msgEl, hit.text);
        _hideReplyFloatBtn();
        window.getSelection()?.removeAllRanges();
    });
    document.body.appendChild(btn);
    const bw = btn.offsetWidth, bh = btn.offsetHeight;
    let left = hit.rect.left + (hit.rect.width - bw) / 2;
    left = Math.max(8, Math.min(left, window.innerWidth - bw - 8));
    let top = hit.rect.top - bh - 8;
    if (top < 8) top = hit.rect.bottom + 8;
    btn.style.left = `${left}px`;
    btn.style.top = `${top}px`;
    _replyFloatBtn = btn;
}

function setPendingReply(msgEl, text) {
    const roleLabel = msgEl.querySelector('.message-role')?.textContent?.trim()
        || (msgEl.classList.contains('user') ? 'You' : 'Assistant');
    State.pendingReply = {
        msgId: msgEl.dataset.msgId || null,
        label: roleLabel,
        text,
    };
    renderReplyQuoteBar();
    saveComposerDraft();
}

function clearPendingReply({ persist = true } = {}) {
    State.pendingReply = null;
    renderReplyQuoteBar();
    if (persist) saveComposerDraft();
}

function renderReplyQuoteBar() {
    const bar = document.getElementById('reply-quote-bar');
    if (!bar) return;
    const reply = State.pendingReply;
    if (!reply) {
        bar.classList.add('hidden');
        return;
    }
    bar.classList.remove('hidden');
    bar.querySelector('.reply-quote-label').textContent = `Replying to ${reply.label}`;
    bar.querySelector('.reply-quote-text').textContent = reply.text;
}

/** Format the pending excerpt as a quoted block prepended to the outgoing message. */
function _composeReplyContent(content, reply = State.pendingReply) {
    if (!reply) return content;
    const quoted = reply.text.split('\n').map(l => '> ' + l).join('\n');
    const header = `Replying to ${reply.label}:`;
    return content
        ? `${header}\n${quoted}\n\n${content}`
        : `${header}\n${quoted}`;
}

function _initHighlightReply() {
    // Re-evaluate the selection after mouse/touch interactions settle
    const refresh = () => {
        setTimeout(() => {
            const hit = _selectionInSingleMessage();
            if (hit) _showReplyFloatBtn(hit);
            else _hideReplyFloatBtn();
        }, 0);
    };
    document.addEventListener('mouseup', refresh);
    document.addEventListener('touchend', refresh);
    document.addEventListener('selectionchange', () => {
        const sel = window.getSelection();
        if (!sel || sel.isCollapsed) _hideReplyFloatBtn();
    });
    // The floating button is fixed-positioned; hide rather than track on scroll
    document.getElementById('messages-container')
        ?.addEventListener('scroll', _hideReplyFloatBtn, { passive: true });

    const clearBtn = document.getElementById('btn-reply-quote-clear');
    if (clearBtn) clearBtn.addEventListener('click', clearPendingReply);
    // Click the chip body to jump back to the quoted message
    document.getElementById('reply-quote-bar')?.addEventListener('click', (e) => {
        if (e.target.closest('#btn-reply-quote-clear')) return;
        const msgId = State.pendingReply?.msgId;
        if (!msgId) return;
        const target = document.querySelector(`#messages .message[data-msg-id="${msgId}"]`);
        if (target) {
            target.scrollIntoView({ behavior: 'smooth', block: 'center' });
            target.classList.add('message-highlight');
            setTimeout(() => target.classList.remove('message-highlight'), 1600);
        }
    });
}

/** Re-describe all images attached to a user message */
async function rerollDescribe(convId, msgId) {
    const describeDiv = document.querySelector(`.message-describing[data-parent-msg-id="${msgId}"]`);
    if (!describeDiv) return;

    // Show spinner state
    const contentDiv = describeDiv.querySelector('.describe-content');
    if (contentDiv) {
        contentDiv.innerHTML = '<span class="describe-spinner"><span class="loom-anim"></span> Re-describing...</span>';
    }
    const timerEl = describeDiv.querySelector('.gen-timer');
    if (timerEl) timerEl.textContent = '0:00';

    // Remove old reroll button
    const oldBtn = describeDiv.querySelector('.describe-reroll');
    if (oldBtn) oldBtn.remove();

    // Start timer
    const startTime = Date.now();
    const timer = setInterval(() => {
        const elapsed = Math.floor((Date.now() - startTime) / 1000);
        if (timerEl) timerEl.textContent = _formatElapsed(elapsed);
    }, 1000);

    try {
        const resp = await API.post(`/api/conversations/${convId}/redescribe/${msgId}`);
        clearInterval(timer);

        if (resp && resp.descriptions) {
            let descText = '';
            for (const [filename, desc] of Object.entries(resp.descriptions)) {
                if (descText) descText += '\n\n';
                descText += desc;
            }
            if (contentDiv) contentDiv.innerHTML = formatContent(descText);
            if (timerEl) timerEl.textContent = _formatElapsed(Math.floor(resp.elapsed_ms / 1000));

            // Add reroll button back
            const actionsDiv = describeDiv.querySelector('.message-actions');
            if (actionsDiv) {
                const rerollBtn = document.createElement('button');
                rerollBtn.className = 'btn-small describe-reroll';
                rerollBtn.innerHTML = '&#x21BB;';
                rerollBtn.title = 'Re-describe';
                rerollBtn.onclick = () => rerollDescribe(convId, msgId);
                actionsDiv.insertBefore(rerollBtn, actionsDiv.firstChild);
            }

            // Update state
            const msg = State.messages.find(m => m.id === msgId);
            if (msg) {
                let existing = {};
                if (msg.image_alt) {
                    try { existing = JSON.parse(msg.image_alt) || {}; } catch { existing = {}; }
                }
                msg.image_alt = JSON.stringify({ ...existing, ...resp.descriptions });
            }
            const modelLabel = resp.model || 'vision model';
            const sysMsg = State.messages.find(m => m.role === 'system' && m.parent_id === msgId && m.content?.trimStart()?.startsWith('[Image description —'));
            if (sysMsg) {
                sysMsg.content = `[Image description — ${modelLabel}]\n\n` + descText;
            }
        }
    } catch (e) {
        clearInterval(timer);
        showToast('Re-describe failed: ' + (e.message || e), 'error');
        if (contentDiv) contentDiv.innerHTML = '<span style="color:var(--danger)">Re-describe failed</span>';
    }
}
