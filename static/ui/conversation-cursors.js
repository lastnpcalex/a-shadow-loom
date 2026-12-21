/**
 * Loom — Per-tab model memory, composer drafts and Loom cursors
 *
 * Extracted verbatim from static/app.js (formerly lines 249-543); classic script, globals preserved.
 * Responsibilities: Tab/branch preferred model keys, new-thread cursors, composer draft storage and server cursor selection.
 * Depends on: State, API, location (loaded after app.js core)
 */

function _tabBranchKey(convId) {
    return `loom-tab-branch:${convId}`;
}

function _tabModelKey(convId, threadId = null) {
    if (convId == null) return null;
    const tid = threadId || State.loomCursor?.thread_id || 'default';
    return `loom-tab-model-explicit:${convId}:${tid}`;
}

function _getTabPreferredModel(conv) {
    if (!conv) return null;
    const convId = conv.id;
    const threadId = State.loomCursor?.thread_id || 'default';
    try {
        return sessionStorage.getItem(_tabModelKey(convId, threadId)) || null;
    } catch {
        return null;
    }
}

function _rememberTabPreferredModel(convId, model) {
    if (!convId || !model) return;
    const threadId = State.loomCursor?.thread_id || 'default';
    try {
        const key = _tabModelKey(convId, threadId);
        if (key) sessionStorage.setItem(key, model);
    } catch {}
}

let _explicitCCModel = null;

function _branchLastUsedCCModel(messages = State.messages) {
    for (let i = (messages?.length || 0) - 1; i >= 0; i--) {
        const message = messages[i];
        if (message?.role !== 'assistant') continue;
        let attestation = message.model_attestation;
        if (typeof attestation === 'string') {
            try { attestation = JSON.parse(attestation); } catch { attestation = null; }
        }
        const requested = attestation && typeof attestation === 'object'
            ? attestation.requested_model : null;
        let model = requested || message.cc_model_used;
        if (!requested && typeof model === 'string' && model.endsWith('@dream-shim')) {
            model = `dream:${model.slice(0, -'@dream-shim'.length)}`;
        }
        if (typeof model === 'string' && model.trim()) {
            const trimmed = model.trim();
            const am = trimmed.match(/^claude-(opus|sonnet|haiku)-/i);
            if (am) {
                const fam = am[1].toLowerCase();
                return trimmed.includes('[1m]') ? `${fam}[1m]` : fam;
            }
            return trimmed;
        }
    }
    return null;
}

function _selectedCCModelForBranch(conv) {
    if (!conv) return null;
    const threadId = State.loomCursor?.thread_id || null;
    if (_explicitCCModel?.convId === String(conv.id)
        && (!_explicitCCModel.threadId || !threadId || _explicitCCModel.threadId === threadId)) {
        return _explicitCCModel.model;
    }
    const branchModel = State.loomCursor?.leaf_message_id == null && State.loomCursor
        ? null : _branchLastUsedCCModel();
    return branchModel || _getTabPreferredModel(conv) || conv.cc_model || null;
}

function _rememberExplicitCCModel(convId, model) {
    if (!convId || !model) return;
    _explicitCCModel = {
        convId: String(convId),
        threadId: State.loomCursor?.thread_id || null,
        model,
    };
    _rememberTabPreferredModel(convId, model);
}

function _clearExplicitCCModel() {
    _explicitCCModel = null;
    if (typeof _inlineCCSelectionRevision === 'number') _inlineCCSelectionRevision += 1;
    if (typeof _ccDropdownPopulateSeq === 'number') _ccDropdownPopulateSeq += 1;
    if (typeof document === 'undefined') return;
    const inlineSel = document.getElementById('cc-model-inline');
    if (inlineSel) {
        inlineSel.dataset.activeHarness = '';
        delete inlineSel.dataset.userHarness;
        delete inlineSel.dataset.userPicked;
        delete inlineSel.dataset.activeHarnessConvId;
    }
    const effortSel = document.getElementById('cc-effort-inline');
    if (effortSel) {
        for (const option of effortSel.options) {
            option.hidden = false;
            option.disabled = false;
        }
    }
}

const NEW_THREAD_CURSOR = '__new_thread__';
const _loomRouteBase = location.pathname === '/app' || location.pathname.startsWith('/app/') ? '/app/' : '/';
let _conversationLoadRequestSeq = 0;
let _newThreadInFlight = false;

function isNewConversationThread(convId) {
    if (convId == null) return false;
    const cursor = State.loomCursors?.[String(convId)];
    if (cursor && cursor.leaf_message_id == null) return true;
    return sessionStorage.getItem(_tabBranchKey(convId)) === NEW_THREAD_CURSOR;
}

function rememberNewConversationThread(convId) {
    if (convId == null) return;
    sessionStorage.setItem(_tabBranchKey(convId), NEW_THREAD_CURSOR);
    if (String(State.currentConvId) === String(convId) && State.currentView !== 'home') {
        updateLoomRoute(convId, NEW_THREAD_CURSOR, State.currentView);
    }
}

function rememberConversationLeaf(convId, leafId) {
    if (convId == null || leafId == null) return;
    sessionStorage.setItem(_tabBranchKey(convId), String(leafId));
    if (String(State.currentConvId) === String(convId) && State.currentView !== 'home') {
        updateLoomRoute(convId, leafId, State.currentView);
    }
}

function _composerDraftStorageKey(convId, cursor = null) {
    if (convId == null) return null;
    const selected = cursor || State.loomCursors?.[String(convId)] || null;
    const threadId = selected?.thread_id || 'unselected';
    const leafId = selected?.leaf_message_id ?? 'root';
    return `loom-composer-draft:${convId}:${threadId}:${leafId}`;
}

function saveComposerDraft(convId = State.currentConvId, cursor = State.loomCursor) {
    if (convId == null && typeof saveCasualDraft === 'function') saveCasualDraft();
    const input = document.getElementById('user-input');
    const key = _composerDraftStorageKey(convId, cursor);
    if (!input || !key) return;
    const describeContext = document.getElementById('describe-context')?.value || '';
    const draft = {
        text: input.value,
        pendingImages: State.pendingImages || [],
        pendingReply: State.pendingReply || null,
        describeContext,
    };
    if (draft.text || draft.pendingImages.length || draft.pendingReply || describeContext) {
        sessionStorage.setItem(key, JSON.stringify(draft));
    } else {
        sessionStorage.removeItem(key);
    }
}

function restoreComposerDraft(convId = State.currentConvId, cursor = State.loomCursor) {
    const input = document.getElementById('user-input');
    const key = _composerDraftStorageKey(convId, cursor);
    if (!input || !key) return;
    const raw = sessionStorage.getItem(key);
    let draft = { text: raw || '', pendingImages: [], pendingReply: null, describeContext: '' };
    if (raw) {
        try {
            const parsed = JSON.parse(raw);
            if (parsed && typeof parsed === 'object') draft = parsed;
        } catch {}
    }
    input.value = draft.text || '';
    State.pendingImages = Array.isArray(draft.pendingImages) ? draft.pendingImages : [];
    State.pendingReply = draft.pendingReply || null;
    const describeInput = document.getElementById('describe-context');
    if (describeInput) describeInput.value = draft.describeContext || '';
    if (typeof renderImagePreviews === 'function') renderImagePreviews();
    if (typeof renderReplyQuoteBar === 'function') renderReplyQuoteBar();
    if (typeof autoResizeTextarea === 'function') autoResizeTextarea();
}

function _storeLoomCursor(cursor) {
    if (!cursor) return null;
    const convId = String(cursor.conversation_id);
    const existing = State.loomCursors[convId];
    if (existing && Number(existing.revision || 0) > Number(cursor.revision || 0)) {
        return existing;
    }
    State.loomCursors[convId] = cursor;
    if (String(State.currentConvId) === convId) State.loomCursor = cursor;
    return cursor;
}

function _loomThreadIdForLeaf(leafId, treeData = State.treeData) {
    if (leafId == null) return null;
    const node = (treeData || []).find(item => String(item.id) === String(leafId))
        || (State.messages || []).find(item => String(item.id) === String(leafId));
    if (node?.loom_thread_id) return node.loom_thread_id;
    if (String(State._followingDraftMsgId ?? '') === String(leafId)
        && State.loomCursor?.thread_id) return State.loomCursor.thread_id;
    return null;
}

async function selectServerLoomCursor(convId, leafId, treeData = State.treeData) {
    const threadId = _loomThreadIdForLeaf(leafId, treeData);
    if (!threadId) throw new Error('The selected message has no Loom thread identity');
    const known = State.loomCursors?.[String(convId)] || null;
    if (known
        && String(known.thread_id) === String(threadId)
        && String(known.leaf_message_id) === String(leafId)) {
        return _storeLoomCursor(known);
    }
    const payload = {
        client_instance_id: _loomClientInstanceId,
        loom_thread_id: threadId,
        leaf_message_id: leafId,
    };
    if (known) payload.expected_revision = known.revision;
    try {
        const cursor = await API.post(`/api/conversations/${convId}/cursor`, payload);
        return _storeLoomCursor(cursor);
    } catch (err) {
        if (err.status !== 409) throw err;
        const current = await API.get(
            `/api/conversations/${convId}/cursor/${encodeURIComponent(_loomClientInstanceId)}`
        );
        if (String(current.thread_id) === String(threadId)
            && String(current.leaf_message_id) === String(leafId)) {
            return _storeLoomCursor(current);
        }
        throw err;
    }
}

async function createServerLoomThreadCursor(convId) {
    let known = State.loomCursors?.[String(convId)] || null;
    for (let attempt = 0; attempt < 2; attempt += 1) {
        const payload = {
            client_instance_id: _loomClientInstanceId,
        };
        if (known) payload.expected_revision = known.revision;
        try {
            const result = await API.post(`/api/conversations/${convId}/threads`, payload);
            _clearExplicitCCModel();
            return _storeLoomCursor(result.cursor);
        } catch (err) {
            if (err.status !== 409 || attempt !== 0) throw err;
            // A terminal event can advance this page's cursor while the user
            // is starting a standalone root. Refresh this exact page cursor
            // and retry the same explicit action once; never guess a revision
            // and never consult conversation-global branch state.
            known = await API.get(
                `/api/conversations/${convId}/cursor/${encodeURIComponent(_loomClientInstanceId)}`
            );
            _storeLoomCursor(known);
        }
    }
    throw new Error('Could not create a new Loom thread');
}

function findLoadableConversationLeaf(treeData, convId) {
    const rememberedId = convId == null ? null : sessionStorage.getItem(_tabBranchKey(convId));
    if (rememberedId === NEW_THREAD_CURSOR) return null;
    if (rememberedId != null) {
        const remembered = (treeData || []).find(n => String(n.id) === String(rememberedId));
        // A remembered branch is an exact per-window cursor. Advancing to even
        // one new child here lets a different agent move this window on focus,
        // reconnect, or reload. Only explicit navigation and a generation this
        // window follows may advance the cursor via rememberConversationLeaf().
        if (remembered) return remembered;
    }
    const activeLeaf = findActiveConversationLeaf(treeData);
    if (activeLeaf) return activeLeaf;
    return findBranchLeaf(treeData || []);
}

function updateLoomRoute(convId, leafId, view) {
    if (!window.history?.replaceState) return;
    const url = new URL(window.location.href);
    url.pathname = _loomRouteBase + (view === 'search' ? 'search' : '');
    url.searchParams.delete('folders');
    if (view === 'home' || view === 'search' || convId == null) {
        url.searchParams.delete('conversation');
        url.searchParams.delete('branch');
        url.searchParams.delete('thread');
        url.searchParams.delete('view');
        if (view === 'home') url.searchParams.set('folders', '');
    } else {
        url.searchParams.set('conversation', String(convId));
        if (leafId === NEW_THREAD_CURSOR) {
            url.searchParams.delete('branch');
            url.searchParams.set('thread', 'new');
        } else {
            url.searchParams.delete('thread');
            if (leafId != null) url.searchParams.set('branch', String(leafId));
            else url.searchParams.delete('branch');
        }
        url.searchParams.set('view', view === 'tree' ? 'tree' : 'chat');
    }
    window.history.replaceState(null, '', url.href.replace(/([?&])folders=(?=&|$)/, '$1folders'));
}

function conversationWindowUrl(convId, { newThread = false } = {}) {
    const url = new URL(window.location.href);
    url.pathname = _loomRouteBase;
    url.searchParams.delete('folders');
    url.searchParams.set('conversation', String(convId));
    url.searchParams.delete('branch');
    if (newThread) url.searchParams.set('thread', 'new');
    else url.searchParams.delete('thread');
    url.searchParams.set('view', 'chat');
    return url.href;
}
