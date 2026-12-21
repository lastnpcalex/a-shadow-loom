/**
 * Loom — Branch paths and pins
 *
 * Extracted verbatim from static/app.js (formerly lines 885-1321); classic script, globals preserved.
 * Responsibilities: Branch path copy/resolve/navigate, pin editor/list and new-thread start.
 * Depends on: State, API, switchToBranch (chat.js, call-time only)
 */

function currentBranchMessage() {
    if (!State.messages || !State.messages.length) return null;
    return State.messages[State.messages.length - 1];
}

function currentBranchPath() {
    const current = currentBranchMessage();
    return current ? (State.branchNames?.[current.id] || '') : '';
}

function messageBranchPath(messageId, conversationId = State.currentConvId) {
    const sameTree = String(conversationId) === String(State.currentConvId);
    const nodes = new Map((sameTree ? State.treeData || [] : []).map(node => [Number(node.id), node]));
    const labels = [];
    const seen = new Set();
    let node = nodes.get(Number(messageId));
    while (node && !seen.has(node.id)) {
        seen.add(node.id);
        const label = State.branchNames?.[node.id];
        if (label) labels.unshift(label);
        node = nodes.get(Number(node.parent_id));
    }
    const workspace = sameTree ? String(State.currentConv?.project_dir || State.currentConv?.folder || State.currentConv?.title || '')
        .split(/[\\/]/).filter(Boolean).pop() : '';
    return `${workspace ? encodeURIComponent(workspace) + '/' : ''}tree:${conversationId}/${labels.join('/') || 'root'}/msg:${messageId}`;
}

function parseMessageBranchPath(value) {
    const match = String(value || '').trim().replace(/^`|`$/g, '').match(/(?:^|\/)tree:(\d+)\/.*\/msg:(\d+)$/);
    return match ? {conversationId: Number(match[1]), messageId: Number(match[2])} : null;
}

async function copyMessageBranchPath(messageId, conversationId = State.currentConvId, source = null) {
    const path = messageBranchPath(messageId, conversationId);
    const input = document.getElementById('branch-path-input');
    let copied = false;
    try { await navigator.clipboard.writeText(path); copied = true; } catch (_) {}
    if (source) {
        document.querySelector('.message-path-feedback')?.remove();
        const feedback = document.createElement('span');
        feedback.className = 'message-path-feedback';
        feedback.setAttribute('role', 'status');
        feedback.textContent = copied ? 'Path copied' : 'Clipboard unavailable; path ready in Paste + Go';
        document.body.appendChild(feedback);
        const bounds = source.getBoundingClientRect();
        feedback.style.left = `${Math.max(8, Math.min(bounds.left, innerWidth - feedback.offsetWidth - 8))}px`;
        feedback.style.top = `${bounds.bottom + feedback.offsetHeight + 8 < innerHeight ? bounds.bottom + 6 : Math.max(8, bounds.top - feedback.offsetHeight - 6)}px`;
        setTimeout(() => feedback.remove(), 2000);
        if (!copied && input) { input.value = path; input.dataset.pendingPath = path; }
        return path;
    }
    const status = document.getElementById('branch-path-status');
    if (status) status.textContent = copied ? 'Path copied' : 'Path ready';
    if (!copied && input) { input.value = path; input.dataset.pendingPath = path; }
    showToast(copied ? 'Message path copied' : 'Clipboard unavailable; path placed in Paste + Go');
    return path;
}

function resolveBranchPath(value) {
    let raw = String(value || '').trim();
    if (!raw) return null;
    if (raw.startsWith('`') && raw.endsWith('`') && raw.length > 1) {
        raw = raw.slice(1, -1).trim();
    }
    const address = parseMessageBranchPath(raw);
    if (address) {
        return address.conversationId === Number(State.currentConvId)
            && (State.treeData || []).some(node => Number(node.id) === address.messageId) ? address.messageId : null;
    }

    const namedPin = (State.branchPins || []).find(
        pin => String(pin.label || '').trim().toLowerCase() === raw.toLowerCase()
    );
    if (namedPin && (State.treeData || []).some(node => node.id === namedPin.message_id)) {
        return namedPin.message_id;
    }

    const messageRef = raw.match(/^(?:msg(?:age)?\s*[:#]?|#)\s*(\d+)$/i);
    if (messageRef) {
        const messageId = parseInt(messageRef[1]);
        return (State.treeData || []).some(node => node.id === messageId) ? messageId : null;
    }

    // Breadcrumb copies contain "root > fork > leaf". The final computed
    // label uniquely identifies the exact message in this conversation.
    const parts = raw.split(/\s*(?:>|›|\/)\s*/).filter(Boolean);
    const targetLabel = (parts[parts.length - 1] || '').trim();
    if (targetLabel.toLowerCase() === 'root') {
        const path = typeof branchPathFromRoot === 'function' ? branchPathFromRoot() : State.messages;
        return path?.[0]?.id || null; // compatibility with older copies
    }
    for (const [messageId, label] of Object.entries(State.branchNames || {})) {
        if (String(label).trim() === targetLabel) return parseInt(messageId);
    }
    return null;
}

async function navigateToBranchPath(value) {
    const address = parseMessageBranchPath(value);
    if (address && address.conversationId !== Number(State.currentConvId)) {
        await loadConversation(address.conversationId, { view: 'chat', initialLeafId: address.messageId });
        if (Number(State.currentConvId) !== address.conversationId) return false;
    }
    const messageId = resolveBranchPath(value);
    if (!messageId) {
        showToast('Branch path not found in this Loom', 'error');
        return false;
    }
    await switchToBranch(messageId, messageId, { exact: true });
    const input = document.getElementById('branch-path-input');
    if (input) { delete input.dataset.pendingPath; input.value = ''; input.title = ''; }
    const status = document.getElementById('branch-path-status');
    if (status) status.textContent = '';
    State._skipLoadOnChat = true;
    switchView('chat');
    document.getElementById('branch-pins-panel')?.classList.add('hidden');
    return true;
}

function branchPinPath(pin) {
    return State.branchNames?.[pin.message_id] || '';
}

async function refreshBranchPinPath(messageId) {
    if (!State.currentConvId || !messageId || typeof computeBranchNames !== 'function') {
        return '';
    }
    const convId = State.currentConvId;
    const treeData = await API.get(`/api/conversations/${convId}/tree`);
    if (String(State.currentConvId) !== String(convId)) return '';

    // A live assistant draft can be persisted before the browser's cached
    // tree snapshot contains it. Rebuild the path map from an authoritative
    // post-pin snapshot so a valid live pin never renders as unavailable.
    State.treeData = treeData;
    if (typeof markTreeDataFresh === 'function') markTreeDataFresh(convId);
    const nodeMap = {};
    const childrenMap = {};
    const roots = [];
    for (const node of treeData) {
        nodeMap[node.id] = node;
        childrenMap[node.id] = [];
    }
    for (const node of treeData) {
        if (node.parent_id && nodeMap[node.parent_id]) {
            childrenMap[node.parent_id].push(node.id);
        } else {
            roots.push(node.id);
        }
    }
    State.branchNames = computeBranchNames(roots, nodeMap, childrenMap);
    return State.branchNames?.[messageId] || '';
}

function setBranchPinEditor(pin = null) {
    const labelInput = document.getElementById('branch-pin-label');
    const saveButton = document.getElementById('btn-save-branch-pin');
    const pathText = document.getElementById('branch-pin-current-path');
    if (!labelInput || !saveButton || !pathText) return;
    if (pin) {
        labelInput.dataset.editPinId = String(pin.id);
        labelInput.value = pin.label || '';
        labelInput.placeholder = 'Edit pin label';
        saveButton.textContent = 'Save label';
        pathText.textContent = `Editing: ${branchPinPath(pin) || 'unavailable path'}`;
    } else {
        delete labelInput.dataset.editPinId;
        const current = currentBranchMessage();
        const existing = current
            ? (State.branchPins || []).find(item => item.message_id === current.id)
            : null;
        labelInput.value = existing?.label || '';
        labelInput.placeholder = 'Label current branch';
        saveButton.textContent = existing ? 'Update pin' : 'Pin current';
        pathText.textContent = `Current: ${currentBranchPath() || 'no branch selected'}`;
    }
}

function renderBranchPins() {
    const list = document.getElementById('branch-pins-list');
    const suggestions = document.getElementById('branch-path-suggestions');
    if (!list || !suggestions) return;

    suggestions.innerHTML = '';
    for (const pin of State.branchPins || []) {
        const path = branchPinPath(pin);
        if (!path) continue;
        const option = document.createElement('option');
        option.value = path;
        option.label = pin.label || path;
        suggestions.appendChild(option);
    }

    if (!State.branchPins || State.branchPins.length === 0) {
        list.innerHTML = '<div class="branch-pins-empty">No branch pins in this Loom yet.</div>';
        return;
    }

    const currentId = currentBranchMessage()?.id;
    list.innerHTML = State.branchPins.map(pin => {
        const path = branchPinPath(pin);
        const currentClass = pin.message_id === currentId ? ' current' : '';
        const disabled = path ? '' : ' disabled';
        return `<div class="branch-pin-item${currentClass}" data-pin-id="${pin.id}">
            <button class="branch-pin-open" type="button" data-message-id="${pin.message_id}"${disabled}>
                <span class="branch-pin-label-text">${escapeHtml(pin.label || 'Pinned branch')}</span>
                <span class="branch-pin-path-text">${escapeHtml(path || 'Unavailable path')}</span>
            </button>
            <button class="branch-pin-edit" type="button" title="Edit label">&#9998;</button>
            <button class="branch-pin-delete" type="button" title="Remove pin">&times;</button>
        </div>`;
    }).join('');

    list.querySelectorAll('.branch-pin-open').forEach(button => {
        button.addEventListener('click', async () => {
            if (button.disabled) return;
            await navigateToBranchPath(`msg:${button.dataset.messageId}`);
        });
    });
    list.querySelectorAll('.branch-pin-edit').forEach(button => {
        button.addEventListener('click', () => {
            const pinId = parseInt(button.closest('.branch-pin-item').dataset.pinId);
            const pin = State.branchPins.find(item => item.id === pinId);
            if (!pin) return;
            setBranchPinEditor(pin);
            document.getElementById('branch-pin-label')?.focus();
            document.getElementById('branch-pin-label')?.select();
        });
    });
    list.querySelectorAll('.branch-pin-delete').forEach(button => {
        button.addEventListener('click', async () => {
            const pinId = parseInt(button.closest('.branch-pin-item').dataset.pinId);
            try {
                if (!await showLoomConfirm({title: 'Remove pin?', message: 'Remove this pin? The conversation and messages remain.', confirmLabel: 'Remove'})) return;
                await API.del(`/api/branch-pins/${pinId}`);
                State.branchPins = State.branchPins.filter(item => item.id !== pinId);
                setBranchPinEditor();
                renderBranchPins();
                updateBranchNavigation();
                showToast('Branch pin removed');
            } catch (error) {
                showToast(error.detail || 'Failed to remove branch pin', 'error');
            }
        });
    });
}

function updateBranchNavigation() {
    const input = document.getElementById('branch-path-input');
    const pinButton = document.getElementById('btn-pin-current-branch');
    const count = document.getElementById('branch-pin-count');
    const current = currentBranchMessage();
    const path = currentBranchPath();
    if (input) input.disabled = !State.currentConvId;
    if (count) count.textContent = String((State.branchPins || []).length);
    if (pinButton) {
        const pinned = !!current && (State.branchPins || []).some(pin => pin.message_id === current.id);
        pinButton.classList.toggle('active', pinned);
        pinButton.innerHTML = pinned ? '&#9733;' : '&#9734;';
        pinButton.disabled = !current;
        pinButton.title = pinned ? 'Edit the current branch pin' : 'Pin and label the current branch';
    }
    const editor = document.getElementById('branch-pin-label');
    if (!editor?.dataset.editPinId) {
        const pathText = document.getElementById('branch-pin-current-path');
        if (pathText) pathText.textContent = `Current: ${path || 'no branch selected'}`;
    }
    renderBranchPins();
}

function openBranchPins({ focusLabel = false } = {}) {
    if (State.currentView === 'chat' && typeof workspaceOpenPins === 'function') {
        workspaceOpenPins();
        if (focusLabel) document.getElementById('workspace-pin-current').click();
        return;
    }
    const panel = document.getElementById('branch-pins-panel');
    if (!panel) return;
    document.getElementById('bookmarks-panel-global')?.classList.add('hidden');
    panel.classList.remove('hidden');
    setBranchPinEditor();
    renderBranchPins();
    if (focusLabel) {
        const input = document.getElementById('branch-pin-label');
        input?.focus();
        input?.select();
    }
}

async function startNewConversationThread() {
    if (!State.currentConvId || _newThreadInFlight) return;
    saveComposerDraft();
    _newThreadInFlight = true;
    // A conversation/branch load may still be resolving after this window was
    // opened or foregrounded. Invalidate it before installing the root cursor
    // so its late response cannot restore an older branch and switch us back to
    // tree view.
    const convId = State.currentConvId;
    const requestSeq = ++_conversationLoadRequestSeq;
    const generationContinues = !!State.isStreaming;
    showLoading('Starting a new thread...');
    try {
        await createServerLoomThreadCursor(convId);
    } catch (err) {
        _newThreadInFlight = false;
        if (requestSeq === _conversationLoadRequestSeq) hideLoading();
        showToast(err.detail || err.message || 'Failed to create a standalone thread', 'error');
        return;
    }
    if (requestSeq !== _conversationLoadRequestSeq
        || String(State.currentConvId) !== String(convId)) {
        _newThreadInFlight = false;
        return;
    }
    if (typeof removeStreamingMessage === 'function') removeStreamingMessage();
    if (typeof _clearTerminalStreamState === 'function') {
        _clearTerminalStreamState({ clearParallel: true });
    }
    if (typeof hideGenStatus === 'function') hideGenStatus();
    if (typeof hideRetryBar === 'function') hideRetryBar();
    if (typeof clearPendingReply === 'function') clearPendingReply({ persist: false });
    rememberNewConversationThread(convId);
    State.messages = [];
    State._skipLoadOnChat = true;
    switchView('chat');
    hideLoading();
    if (typeof renderMessages === 'function') renderMessages();
    updateBranchNavigation();
    if (typeof updateInlineCCControls === 'function' && State.currentConv) {
        void updateInlineCCControls(State.currentConv).catch(() => {});
    }
    const input = document.getElementById('user-input');
    if (input) {
        restoreComposerDraft(convId, State.loomCursor);
        input.placeholder = 'Start a new thread...';
        input.focus();
    }
    showToast(generationContinues
        ? 'New thread ready; the previous agent continues in the background'
        : 'New thread ready');
    _newThreadInFlight = false;
}

async function saveBranchPin() {
    const labelInput = document.getElementById('branch-pin-label');
    if (!labelInput) return;
    const label = labelInput.value.trim();
    if (!label) {
        showToast('Give this branch pin a label', 'error');
        labelInput.focus();
        return;
    }

    try {
        const editPinId = parseInt(labelInput.dataset.editPinId || '');
        let saved;
        if (editPinId) {
            saved = await API.put(`/api/branch-pins/${editPinId}`, { label });
        } else {
            const current = currentBranchMessage();
            if (!current) return;
            saved = await API.post(`/api/conversations/${State.currentConvId}/branch-pins`, {
                message_id: current.id,
                label,
            });
        }
        State.branchPins = [saved, ...State.branchPins.filter(
            pin => pin.id !== saved.id && pin.message_id !== saved.message_id
        )];
        if (!branchPinPath(saved)) {
            await refreshBranchPinPath(saved.message_id);
        }
        setBranchPinEditor();
        updateBranchNavigation();
        showToast(editPinId ? 'Branch pin label updated' : 'Branch pinned');
    } catch (error) {
        showToast(error.detail || 'Failed to save branch pin', 'error');
    }
}

function initBranchNavigation() {
    const bar = document.getElementById('branch-nav-bar');
    const panel = document.getElementById('branch-pins-panel');
    const pathInput = document.getElementById('branch-path-input');

    document.getElementById('btn-branch-go')?.addEventListener('click', () => {
        navigateToBranchPath(pathInput?.value || '');
    });
    document.getElementById('btn-branch-paste')?.addEventListener('click', async () => {
        try {
            pathInput.value = await navigator.clipboard.readText();
            pathInput.dataset.pendingPath = pathInput.value;
            pathInput.focus();
        } catch (_) {
            pathInput.focus();
            showToast('Paste the copied path into this field');
        }
    });
    document.getElementById('btn-new-thread')?.addEventListener('click', startNewConversationThread);
    pathInput?.addEventListener('keydown', event => {
        if (event.key === 'Enter') {
            event.preventDefault();
            navigateToBranchPath(pathInput.value);
        } else if (event.key === 'Escape') {
            delete pathInput.dataset.pendingPath;
            const current = currentBranchMessage();
            pathInput.value = '';
            document.getElementById('branch-path-status').textContent = '';
            pathInput.blur();
        }
    });
    pathInput?.addEventListener('focus', () => pathInput.select());
    pathInput?.addEventListener('input', () => {
        pathInput.dataset.pendingPath = pathInput.value;
        const status = document.getElementById('branch-path-status');
        if (status) status.textContent = '';
    });
    document.getElementById('btn-pin-current-branch')?.addEventListener('click', () => {
        openBranchPins({ focusLabel: true });
    });
    document.getElementById('btn-branch-pins')?.addEventListener('click', () => {
        if (panel?.classList.contains('hidden')) openBranchPins();
        else panel.classList.add('hidden');
    });
    document.getElementById('btn-close-branch-pins')?.addEventListener('click', () => {
        panel?.classList.add('hidden');
    });
    document.getElementById('btn-save-branch-pin')?.addEventListener('click', saveBranchPin);
    document.getElementById('branch-pin-label')?.addEventListener('keydown', event => {
        if (event.key === 'Enter') {
            event.preventDefault();
            saveBranchPin();
        } else if (event.key === 'Escape') {
            setBranchPinEditor();
        }
    });
    document.addEventListener('click', event => {
        if (bar && !bar.contains(event.target)) panel?.classList.add('hidden');
    });
}
