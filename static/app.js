/**
 * Loom — RP Harness
 * State management, API client, view switching, initialization
 */

async function apiError(res, method, url) {
    let detail = '';
    try {
        const data = await res.clone().json();
        if (typeof data.detail === 'string') {
            detail = data.detail;
        } else if (data.detail) {
            detail = JSON.stringify(data.detail);
        } else if (typeof data.error === 'string') {
            detail = data.error;
        }
    } catch {
        try {
            detail = (await res.text()).trim();
        } catch {}
    }
    const err = new Error(`${method} ${url}: ${res.status}${detail ? ` - ${detail}` : ''}`);
    err.status = res.status;
    err.detail = detail;
    return err;
}

function isMobileDevice() {
    const hasMouse = window.matchMedia('(any-pointer: fine)').matches;
    return window.matchMedia('(pointer: coarse)').matches
        && window.matchMedia('(max-width: 768px), (max-width: 1100px) and (max-height: 500px)').matches
        && !hasMouse;
}

let _loomMobileViewportBaseline = 0;
let _loomMobileViewportInitialized = false;

function syncTrueMobileViewport() {
    const root = document.documentElement;
    const trueMobile = isMobileDevice();
    root.classList.toggle('true-mobile', trueMobile);

    if (!trueMobile) {
        _loomMobileViewportBaseline = 0;
        root.classList.remove('mobile-keyboard-open');
        root.style.removeProperty('--loom-visual-viewport-height');
        root.style.removeProperty('--loom-mobile-composer-max-height');
        return;
    }

    const viewport = window.visualViewport;
    if (!viewport) return;

    const viewportHeight = Math.round(viewport.height);
    root.style.setProperty('--loom-visual-viewport-height', `${viewportHeight}px`);
    root.style.setProperty(
        '--loom-mobile-composer-max-height',
        `${Math.max(72, Math.min(120, Math.round(viewportHeight * 0.32)))}px`,
    );

    const composerFocused = document.activeElement === document.getElementById('user-input');
    if (!composerFocused || viewportHeight > _loomMobileViewportBaseline) {
        _loomMobileViewportBaseline = viewportHeight;
    }
    const keyboardOpen = composerFocused
        && _loomMobileViewportBaseline - viewportHeight > 100;
    root.classList.toggle('mobile-keyboard-open', keyboardOpen);
}

function initTrueMobileViewport() {
    if (_loomMobileViewportInitialized) return;
    _loomMobileViewportInitialized = true;
    syncTrueMobileViewport();

    window.addEventListener('resize', syncTrueMobileViewport);
    document.addEventListener('focusin', syncTrueMobileViewport);
    document.addEventListener('focusout', () => requestAnimationFrame(syncTrueMobileViewport));
    if (window.visualViewport) {
        window.visualViewport.addEventListener('resize', syncTrueMobileViewport);
        window.visualViewport.addEventListener('scroll', syncTrueMobileViewport);
    }
}

function truthySetting(value) {
    if (typeof value === 'string') {
        return ['1', 'true', 'yes', 'on'].includes(value.trim().toLowerCase());
    }
    return !!value;
}

function showLoomConfirm({
    title = 'Confirm action',
    message = '',
    confirmLabel = 'Confirm',
    cancelLabel = 'Cancel',
    danger = true,
} = {}) {
    return new Promise(resolve => {
        const overlay = document.createElement('div');
        overlay.className = 'loom-confirm-overlay';
        const dialog = document.createElement('div');
        dialog.className = 'loom-confirm-dialog';
        const heading = document.createElement('h3');
        heading.textContent = title;
        const body = document.createElement('p');
        body.textContent = message;
        const actions = document.createElement('div');
        actions.className = 'loom-confirm-actions';
        const cancel = document.createElement('button');
        cancel.className = 'btn-secondary';
        cancel.textContent = cancelLabel;
        const confirmButton = document.createElement('button');
        confirmButton.className = danger ? 'btn-danger' : 'btn-primary';
        confirmButton.textContent = confirmLabel;
        actions.append(cancel, confirmButton);
        dialog.append(heading, body, actions);
        overlay.appendChild(dialog);
        document.body.appendChild(overlay);

        const finish = value => {
            document.removeEventListener('keydown', onKey);
            overlay.remove();
            resolve(value);
        };
        const onKey = event => {
            if (event.key === 'Escape') finish(false);
            if (event.key === 'Enter') finish(true);
        };
        cancel.addEventListener('click', () => finish(false));
        confirmButton.addEventListener('click', () => finish(true));
        overlay.addEventListener('click', event => {
            if (event.target === overlay) finish(false);
        });
        document.addEventListener('keydown', onKey);
        confirmButton.focus();
    });
}

function resetNewConversationMinimalFields({ resetModel = false } = {}) {
    const minimalToggle = document.getElementById('weave-system-only');
    if (minimalToggle) minimalToggle.checked = false;
    const minimalOodaToggle = document.getElementById('weave-minimal-ooda-enabled');
    if (minimalOodaToggle) minimalOodaToggle.checked = true;
    const systemPromptInput = document.getElementById('weave-system-prompt');
    if (systemPromptInput) systemPromptInput.value = '';
    if (resetModel) {
        const localModel = document.getElementById('local-model');
        if (localModel) localModel.value = '';
    }
}

const API = {
    async get(url) {
        const res = await fetch(url);
        if (!res.ok) throw await apiError(res, 'GET', url);
        return res.json();
    },
    async post(url, data = {}) {
        const res = await fetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data),
        });
        if (!res.ok) throw await apiError(res, 'POST', url);
        return res.json();
    },
    async del(url) {
        const res = await fetch(url, { method: 'DELETE' });
        if (!res.ok) throw await apiError(res, 'DELETE', url);
        return res.json();
    },
    async put(url, data) {
        const res = await fetch(url, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data),
        });
        if (!res.ok) throw await apiError(res, 'PUT', url);
        return res.json();
    },
    async upload(file) {
        const form = new FormData();
        form.append('file', file);
        const res = await fetch('/api/upload', { method: 'POST', body: form });
        if (!res.ok) throw new Error('Upload failed');
        return res.json();
    },
};

// ── Application State ──
const State = {
    currentView: 'home',  // 'home', 'tree', 'chat'
    currentConvId: null,
    currentConv: null,
    conversations: [],
    characters: [],
    personas: [],
    lore: [],
    selectedCharacterId: null,
    messages: [],
    treeData: [],
    loomCursor: null,  // server-owned exact thread/leaf for this page
    loomCursors: {},   // conversation_id -> last server cursor revision
    branchNames: {},  // msg_id → branch label (computed from tree data)
    ws: null,
    isStreaming: false,
    pendingImages: [],  // [{path, url}, ...] — max 5
    pendingReply: null,  // {msgId, label, text} — highlight-to-reply excerpt
    bookmarks: [],
    branchPins: [],  // conversation-scoped exact-path navigation shortcuts
    stateCards: [],
    config: {},
    convFilter: 'all',
    homeSectionCollapsed: JSON.parse(localStorage.getItem('loom-home-section-collapsed') || '{}'),
    convFolderCollapsed: (() => {
        const raw = JSON.parse(localStorage.getItem('loom-folder-collapsed') || '{}');
        // Migration: one-time drop of stale __starred__ entry so new default (open) takes effect
        if (localStorage.getItem('loom-folder-collapsed-v') !== '2') {
            delete raw.__starred__;
            localStorage.setItem('loom-folder-collapsed', JSON.stringify(raw));
            localStorage.setItem('loom-folder-collapsed-v', '2');
        }
        return raw;
    })(),
    branchCount: 1,  // number of response branches to generate (Weave/OODA only)
    activeGenerations: {},  // gen_id -> { parent_id } of all active generations in this tree
    agentRuns: [],  // supervisor-owned child runs; never inserted into messages/tree
};

function findBranchLeaf(nodes) {
    if (!nodes || !nodes.length) return null;
    const ids = new Set(nodes.map(n => n.id));
    const parentIds = new Set();
    for (const n of nodes) {
        if (n.parent_id != null && ids.has(n.parent_id)) parentIds.add(n.parent_id);
    }
    let leaf = null;
    for (const n of nodes) {
        if (parentIds.has(n.id)) continue;
        if (!leaf || (n.created_at || 0) > (leaf.created_at || 0)) leaf = n;
    }
    return leaf || nodes[nodes.length - 1];
}

function findActiveConversationLeaf(treeData) {
    return findBranchLeaf((treeData || []).filter(n => n.is_active));
}

// ── Per-tab model memory, composer drafts and Loom cursors: see /static/ui/conversation-cursors.js ──

function saveFolderCollapsed() {
    localStorage.setItem('loom-folder-collapsed', JSON.stringify(State.convFolderCollapsed));
}

// Defaults: starred section open, regular folders collapsed.
// localStorage only stores explicit user toggles; unset entries use the default.
function isFolderCollapsedDefault(key) {
    return key !== '__starred__';
}
function isFolderCollapsed(key) {
    const v = State.convFolderCollapsed[key];
    return v === undefined ? isFolderCollapsedDefault(key) : !!v;
}
function toggleFolderCollapsed(key) {
    State.convFolderCollapsed[key] = !isFolderCollapsed(key);
    saveFolderCollapsed();
}

// Home sections (Characters / Personas / Lore) — collapse default depends on
// the active conversation filter: open on Weave, collapsed otherwise.
function saveHomeSectionCollapsed() {
    localStorage.setItem('loom-home-section-collapsed', JSON.stringify(State.homeSectionCollapsed));
}
function isHomeSectionCollapsed(key) {
    const v = State.homeSectionCollapsed[key];
    if (v === undefined) return State.convFilter !== 'weave';
    return !!v;
}
function toggleHomeSection(key) {
    State.homeSectionCollapsed[key] = !isHomeSectionCollapsed(key);
    saveHomeSectionCollapsed();
    applyHomeSectionCollapsed();
}
function applyHomeSectionCollapsed() {
    document.querySelectorAll('.home-section[data-section-key]').forEach(sec => {
        const key = sec.dataset.sectionKey;
        const collapsed = isHomeSectionCollapsed(key);
        sec.classList.toggle('is-collapsed', collapsed);
        const arrow = sec.querySelector('.home-section-arrow');
        if (arrow) arrow.textContent = collapsed ? '▸' : '▾';
    });
}
function initHomeSectionCollapse() {
    const sections = document.querySelectorAll('.home-section.weave-only-section');
    const keys = ['characters', 'personas', 'lore'];
    sections.forEach((sec, i) => {
        if (sec.querySelector('.home-section-arrow')) return;  // already wired
        if (!sec.dataset.sectionKey) sec.dataset.sectionKey = keys[i] || `section-${i}`;
        const header = sec.querySelector('.home-section-header');
        if (!header) return;
        const arrow = document.createElement('span');
        arrow.className = 'home-section-arrow';
        arrow.textContent = '▾';
        header.insertBefore(arrow, header.firstChild);
        header.style.cursor = 'pointer';
        header.addEventListener('click', (e) => {
            if (e.target.closest('.home-section-actions')) return;
            toggleHomeSection(sec.dataset.sectionKey);
        });
    });
    applyHomeSectionCollapsed();
}

function formatTimeAgo(ts) {
    if (!ts) return '';
    const s = Math.max(0, Math.floor(Date.now() / 1000 - ts));
    if (s < 60) return `${s}s ago`;
    if (s < 3600) return `${Math.floor(s / 60)}m ago`;
    if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
    if (s < 86400 * 30) return `${Math.floor(s / 86400)}d ago`;
    return new Date(ts * 1000).toLocaleDateString();
}

const FOLDER_ICON_CLOSED_SVG = '<svg class="conv-folder-icon" width="14" height="12" viewBox="0 0 14 12" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M1 3V10.5C1 11 1.4 11 1.5 11H12.5C12.6 11 13 11 13 10.5V3H1Z"/><path d="M1 3V1.5C1 1 1.4 1 1.5 1H5L6.5 3H1Z"/></svg>';
const FOLDER_ICON_OPEN_SVG = '<svg class="conv-folder-icon" width="14" height="12" viewBox="0 0 14 12" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><path d="M1 3V1.5C1 1 1.4 1 1.5 1H5L6.5 3H1Z"/><path d="M1 3H13V4.5H1Z"/><path d="M1.4 4.5L2.5 10.7C2.55 10.9 2.7 11 2.85 11H11.5C11.65 11 11.8 10.9 11.85 10.7L13 4.5"/></svg>';

// ── View Switching ──
function switchView(view) {
    if (view !== State.currentView && typeof saveCasualDraft === 'function') saveCasualDraft();
    if (typeof _workspaceNavigationEpoch !== 'undefined') _workspaceNavigationEpoch++;
    if (State.currentView === 'search' && view !== 'search' && typeof clearSearchSpaceChat === 'function') clearSearchSpaceChat();
    State.currentView = view;
    if (typeof scheduleWorkspaceRender === 'function') scheduleWorkspaceRender();
    if (!State._restoringView) {
        sessionStorage.setItem('loom-tab-view', view);
        const rememberedLeaf = State.currentConvId == null
            ? null
            : sessionStorage.getItem(_tabBranchKey(State.currentConvId));
        updateLoomRoute(State.currentConvId, rememberedLeaf, view);
    }
    document.querySelectorAll('.view').forEach(v => v.classList.remove('active'));
    document.getElementById(`view-${view}`).classList.add('active');

    // Update header
    const sep = document.getElementById('header-separator');
    const title = document.getElementById('conv-title');
    const breadcrumb = document.getElementById('breadcrumb-trail');
    const treeBtn = document.getElementById('btn-to-tree');
    const branchNav = document.getElementById('branch-nav-bar');
    const branchPinsPanel = document.getElementById('branch-pins-panel');
    const globalBmBtn = document.getElementById('btn-bookmarks-global');
    const globalBmPanel = document.getElementById('bookmarks-panel-global');
    const statePanelTree = document.getElementById('btn-state-panel-tree');
    const statePanel = document.getElementById('state-panel');

    // Hide panels on view switch
    globalBmPanel?.classList.add('hidden');
    branchPinsPanel?.classList.add('hidden');
    statePanel?.classList.add('hidden');
    const inputArea = document.getElementById('input-area');

    if (view === 'home' || view === 'search') {
        inputArea?.classList.add('hidden');
        sep?.classList.add('hidden');
        title.classList.add('hidden');
        breadcrumb.classList.add('hidden');
        branchNav?.classList.add('hidden');
        treeBtn.classList.add('hidden');

        globalBmBtn?.classList.remove('hidden');
        statePanelTree?.classList.add('hidden');
        // Keep WebSocket alive so background generation notifications still arrive.
        // WS is only closed when loading a different conversation (in connectWebSocket).
    } else if (view === 'tree') {
        sep?.classList.remove('hidden');
        title.classList.remove('hidden');
        title.textContent = State.currentConv?.title || '—';
        breadcrumb.classList.add('hidden');
        branchNav?.classList.remove('hidden');
        treeBtn.classList.add('hidden');
        updateBranchNavigation();
        // Close canvas fullview when returning to tree
        if (typeof closeCanvasFullview === 'function') closeCanvasFullview();
        if (typeof updateCanvasVisibility === 'function') updateCanvasVisibility();

        globalBmBtn?.classList.remove('hidden');
        // Keep the long-standing shared composer in tree view. Sending from
        // here creates a standalone root; selecting a branch is navigation,
        // never an implicit destination for this composer.
        inputArea?.classList.remove('hidden');
        const userInput = document.getElementById('user-input');
        if (userInput) userInput.placeholder = 'Start a new thread...';
        requestAnimationFrame(() => autoResizeTextarea());
        // Show state panel button in tree only for OODA-enabled Weave
        const isOodaWeave = State.currentConv?.mode === 'weave' && State.currentConv?.ooda_enabled;
        if (isOodaWeave) statePanelTree?.classList.remove('hidden');
        else statePanelTree?.classList.add('hidden');
    } else if (view === 'chat') {
        sep?.classList.remove('hidden');
        title.classList.remove('hidden');
        title.textContent = State.currentConv?.title || '—';
        breadcrumb.classList.remove('hidden');
        branchNav?.classList.remove('hidden');
        treeBtn.classList.remove('hidden');
        updateBreadcrumbs();
        if (typeof updateCanvasVisibility === 'function') updateCanvasVisibility();

        globalBmBtn?.classList.remove('hidden');
        inputArea?.classList.remove('hidden');
        const userInput = document.getElementById('user-input');
        if (userInput) userInput.placeholder = 'Write your message...';
        requestAnimationFrame(() => autoResizeTextarea());
        // Refresh messages when switching back to chat (picks up responses
        // that completed while on tree/home view)
        // Skip if we just did switchToBranch (data is already fresh)
        if (State._skipLoadOnChat) {
            State._skipLoadOnChat = false;
        } else if (State.currentConvId && !State.isStreaming) {
            loadMessages(State.currentConvId);
        }
    } else if (view === 'char-state') {
        sep?.classList.add('hidden');
        title.classList.add('hidden');
        breadcrumb.classList.add('hidden');
        branchNav?.classList.add('hidden');
        treeBtn.classList.add('hidden');

        globalBmBtn?.classList.add('hidden');
        statePanelTree?.classList.add('hidden');
        inputArea?.classList.add('hidden');
    }
    if (typeof renderCodexGoalRow === 'function') renderCodexGoalRow();
    if (typeof syncBrowserTabIdentity === 'function') syncBrowserTabIdentity();
}

// ── Breadcrumb Navigation ──

function updateBreadcrumbs() {
    const trail = document.getElementById('breadcrumb-trail');
    if (!trail || !State.messages || !State.messages.length) {
        if (trail) trail.innerHTML = '';
        return;
    }

    // Compute branch names from tree data if not already done
    if (State.treeData && State.treeData.length > 0 && typeof computeBranchNames === 'function') {
        // Build nodeMap/childrenMap/roots like tree.js does
        const nodeMap = {};
        const childrenMap = {};
        const roots = [];
        for (const n of State.treeData) {
            nodeMap[n.id] = n;
            childrenMap[n.id] = [];
        }
        for (const n of State.treeData) {
            if (n.parent_id && nodeMap[n.parent_id]) {
                childrenMap[n.parent_id].push(n.id);
            } else {
                roots.push(n.id);
            }
        }
        State.branchNames = computeBranchNames(roots, nodeMap, childrenMap);
    }

    const lastMsg = State.messages[State.messages.length - 1];
    const currentLabel = State.branchNames[lastMsg?.id] || '';

    // Build breadcrumb: root → ... → current position
    // Find branch points (forks) in the current path
    const crumbs = [];

    // Root
    if (State.messages.length > 0) {
        const rootMsg = State.messages[0];
        const rootLabel = State.branchNames[rootMsg.id] || '1';
        crumbs.push({ label: rootLabel, displayLabel: 'root', msgId: rootMsg.id, title: `Navigate to root (${rootLabel})` });
    }

    // Find fork points in the path (messages with siblings)
    if (State.treeData) {
        const parentChildCount = {};
        for (const n of State.treeData) {
            const pid = n.parent_id;
            if (pid) parentChildCount[pid] = (parentChildCount[pid] || 0) + 1;
        }
        for (const msg of State.messages) {
            if (msg.parent_id && parentChildCount[msg.parent_id] > 1) {
                const label = State.branchNames[msg.id] || String(msg.id);
                crumbs.push({ label: label, msgId: msg.id, title: 'Navigate to this branch point' });
            }
        }
    }

    // Current leaf
    if (currentLabel && (!crumbs.length || crumbs[crumbs.length - 1].msgId !== lastMsg.id)) {
        crumbs.push({ label: currentLabel, msgId: lastMsg.id, title: 'Current position' });
    }

    // Middle-truncate a long branch label so it doesn't overrun the crumb node.
    // Keeps the first segment and the last two — the discriminating parts.
    function _truncateLabel(s, max = 14) {
        if (!s || s.length <= max) return s;
        const head = s.slice(0, Math.ceil(max / 2) - 1);
        const tail = s.slice(-Math.floor(max / 2));
        return head + '…' + tail;
    }
    function _crumbBtn(c) {
        const safeTitle = escapeHtml(c.title || 'Navigate to this point');
        const displayLabel = c.displayLabel || c.label || '';
        return `<button class="breadcrumb-btn" data-msg-id="${c.msgId}" data-full-label="${escapeHtml(c.label || '')}" title="${safeTitle}">${escapeHtml(_truncateLabel(displayLabel))}</button>`;
    }

    // Render — collapse middle crumbs if more than 3
    const MAX_VISIBLE = 3;
    let html = '';

    if (crumbs.length <= MAX_VISIBLE) {
        html = crumbs.map(_crumbBtn).join('<span class="breadcrumb-sep">›</span>');
    } else {
        // Show: root ... second-to-last > current
        const first = crumbs[0];
        const secondLast = crumbs[crumbs.length - 2];
        const last = crumbs[crumbs.length - 1];
        const hidden = crumbs.slice(1, crumbs.length - 2);

        html = _crumbBtn(first);
        // Ellipsis replaces the separator — clicking it reveals hidden crumbs
        html += '<span class="breadcrumb-ellipsis-wrap">';
        html += '<span class="breadcrumb-sep">›</span>';
        html += `<button class="breadcrumb-ellipsis" title="Show ${hidden.length} more">…</button>`;
        html += '</span>';
        html += '<span class="breadcrumb-hidden" style="display:none;">';
        for (const c of hidden) {
            html += '<span class="breadcrumb-sep">›</span>' + _crumbBtn(c);
        }
        html += '</span>';
        html += '<span class="breadcrumb-sep">›</span>' + _crumbBtn(secondLast);
        html += '<span class="breadcrumb-sep">›</span>' + _crumbBtn(last);
    }

    // Full branch path (copied when the button at the end is clicked)
    const fullPath = messageBranchPath(lastMsg.id);

    // Dedicated copy button at the end of the trail. Double-click on crumbs
    // doesn't work because single-click navigates — by the time the dblclick
    // fires the trail has been replaced by the new branch's crumbs.
    html += `<button class="breadcrumb-copy" title="Copy full branch path to clipboard">⧉</button>`;

    trail.innerHTML = html;
    trail.dataset.fullPath = fullPath;

    // Click handlers for breadcrumb buttons (single-click only — navigate)
    trail.querySelectorAll('.breadcrumb-btn').forEach(btn => {
        btn.addEventListener('click', async () => {
            const msgId = parseInt(btn.dataset.msgId);
            await switchToBranch(msgId);
        });
    });

    // Copy-path button
    const copyBtn = trail.querySelector('.breadcrumb-copy');
    if (copyBtn) {
        copyBtn.addEventListener('click', async (e) => {
            e.stopPropagation();
            const full = trail.dataset.fullPath || '';
            if (!full) { showToast('No path to copy'); return; }
            try {
                await copyMessageBranchPath(lastMsg.id);
            } catch {
                showToast('Copy failed', 'error');
            }
        });
    }

    // Ellipsis expands hidden crumbs
    const ellipsis = trail.querySelector('.breadcrumb-ellipsis');
    if (ellipsis) {
        ellipsis.addEventListener('click', () => {
            const hidden = trail.querySelector('.breadcrumb-hidden');
            const wrap = trail.querySelector('.breadcrumb-ellipsis-wrap');
            if (hidden && wrap) {
                hidden.style.display = 'contents';
                wrap.style.display = 'none';
            }
        });
    }
    updateBranchNavigation();
}

// ── Toast Notifications ──
// ── Loading Overlay ──
// ── Branch paths and pins: see /static/ui/branch-navigation.js ──

function showLoading(text) {
    let overlay = document.getElementById('loading-overlay');
    if (!overlay) {
        overlay = document.createElement('div');
        overlay.id = 'loading-overlay';
        document.body.appendChild(overlay);
    }
    if (text) {
        overlay.innerHTML = `<div style="display:flex; flex-direction:column; align-items:center; gap:16px;">
            <div class="loading-spinner"></div>
            <div style="color:var(--cyan); font-family:var(--font-mono, monospace); font-size:0.95rem; text-shadow:0 0 8px rgba(0,255,255,0.4); text-align:center;">${escapeHtml(text)}</div>
        </div>`;
    } else {
        overlay.innerHTML = '<div class="loading-spinner"></div>';
    }
    overlay.classList.remove('hidden');
}
function hideLoading() {
    const overlay = document.getElementById('loading-overlay');
    if (overlay) overlay.classList.add('hidden');
}

function showToast(message, type = 'info') {
    if (typeof addInfoNotification === 'function') { addInfoNotification(message, type); return; }
    const toast = document.createElement('div');
    toast.className = `toast ${type}`;
    toast.textContent = message;
    document.body.appendChild(toast);
    setTimeout(() => toast.remove(), 3000);
}

// ── Modal Helpers ──
function openModal(id) { document.getElementById(id).classList.remove('hidden'); }
function closeModal(id) { document.getElementById(id).classList.add('hidden'); }

// ── Init ──
function applyInstanceSettings(instance) {
    if (!instance) return;
    const badge = document.getElementById('loom-instance-name') || document.createElement('span');
    badge.id = 'loom-instance-name';
    badge.textContent = instance.label;
    badge.title = 'Current Loom instance';
    badge.style.cssText = 'font-family:var(--font-main);color:var(--text-secondary);font-size:14px;margin-inline:12px';
    if (!badge.parentNode) document.getElementById('btn-home')?.after(badge);
    document.title = instance.label;
    for (const mode of ['local', 'weave']) {
        const enabled = mode === 'local' ? instance.enable_braid : instance.enable_weave;
        for (const button of document.querySelectorAll(`#mode-toggle [data-value="${mode}"], .conv-filter-btn[data-filter="${mode}"]`)) {
            button.classList.toggle('hidden', !enabled);
            button.disabled = !enabled;
        }
    }
    try {
        if (!localStorage.getItem('exo-appearance-v1') && window.EXOAppearance) {
            window.EXOAppearance.apply({...window.EXOAppearance.snapshot(), theme: instance.theme,
                color: instance.theme === 'studio' ? 'slate' : instance.theme === 'exoloom' ? 'reference' : 'original',
                ambience: instance.theme === 'studio' ? 'braille' : 'flat', floor: instance.theme === 'exoloom'});
        }
    } catch (_) {}
}

async function init() {
    initTrueMobileViewport();
    try {
        const [chars, convs, cfg, personas, lore] = await Promise.all([
            API.get('/api/characters'),
            API.get('/api/conversations'),
            API.get('/api/config'),
            API.get('/api/personas'),
            API.get('/api/lore'),
        ]);
        State.characters = chars;
        State.conversations = convs;
        State.config = cfg;
        applyInstanceSettings(cfg.instance);
        _renderBrowserTabState();
        State.personas = personas;
        State.lore = lore;
    } catch (e) {
        showToast('Failed to connect to server', 'error');
        console.error(e);
    }

    renderConversationList();
    renderHomeCharacters();
    renderHomePersonas();
    renderHomeLore();
    setupEventListeners();
    initInlineCCControls();
    if (location.pathname === _loomRouteBase + 'search' || new URLSearchParams(location.search).get('view') === 'search') {
        document.getElementById('btn-search-space-open').click();
        void populateCCModelDropdowns();
        checkHealth();
        return;
    }
    await populateCCModelDropdowns();
    // Paste handler registered in setupEventListeners
    // Restore this window only. Cross-window localStorage made a newly opened
    // Loom window jump to whichever conversation another window used last.
    // Explicit URL state wins so Open-in-window and duplicated URLs are stable.
    const route = new URLSearchParams(window.location.search);
    if (State.config?.instance && !route.has('conversation') && !route.has('view') && !route.has('folders')) {
        route.set('folders', '');
    }
    const routeConv = parseInt(route.get('conversation'));
    const routeBranch = parseInt(route.get('branch'));
    const routeNewThread = route.get('thread') === 'new';
    const lastConv = routeConv;
    const lastView = routeConv
        ? (route.get('view') || 'chat')
        : sessionStorage.getItem('loom-tab-view');
    if (!routeConv && (route.has('folders') || route.get('view') === 'folders')) {
        switchView('home');
    } else if (!routeConv && !route.get('view')) {
        let recovery;
        try { recovery = JSON.parse(sessionStorage.getItem('exo-casual-draft') || 'null'); } catch (_) {}
        if (recovery?.creation) startCasualChat({fresh: false});
        else await openExoHomeChat();
    } else if (lastView === 'home' || route.get('view') === 'home') {
        switchView('home');
    } else if (lastConv && State.conversations.find(c => c.id === lastConv)) {
        State._restoringView = true;  // prevent loadConversation from overwriting lastView
        await loadConversation(lastConv, {
            initialLeafId: routeBranch || null,
            newThread: routeNewThread || (!!routeConv && !routeBranch && route.get('view') !== 'tree'
                && !sessionStorage.getItem(_tabBranchKey(routeConv))),
        });
        State._restoringView = false;
        if (lastView === 'tree' || lastView === 'chat') {
            switchView(lastView);
        }
        if (lastView === 'chat' && route.get('agent_run') && typeof openAgentRun === 'function') {
            await openAgentRun(route.get('agent_run'));
        }
    } else {
        if (typeof startCasualChat === 'function') startCasualChat({ fresh: false });
        else switchView('home');
    }
    checkHealth();
}

async function checkHealth(retries = 2) {
    try {
        const health = await API.get('/api/health');
        if (health.status === 'mock') {
            State.loadedModel = null;
            return;
        } else if (health.status === 'error') {
            State.loadedModel = null;
            showToast(`Llama Server not reachable: ${health.error}`, 'error');
        } else if (!health.model_available && health.models) {
            State.loadedModel = null;
            showToast(`Model "${health.target_model}" not found. Available: ${health.models.join(', ')}`, 'error');
        } else {
            let loadedGguf = null;
            if (health.models && health.models.length > 0) {
                const activeId = health.models[0];
                const map = health.model_name_map || {};
                for (const [gguf, srvId] of Object.entries(map)) {
                    if (srvId === activeId) {
                        loadedGguf = gguf;
                        break;
                    }
                }
                if (!loadedGguf) {
                    loadedGguf = activeId || health.target_model || null;
                }
            }
            State.loadedModel = loadedGguf;
            if (typeof renderConversationList === 'function') renderConversationList();
            if (typeof renderMessages === 'function') renderMessages();
            if (State.currentConv) {
                if (State.currentConv.mode === 'dream') {
                    const dreamSel = document.getElementById('dream-model-inline');
                    if (dreamSel) {
                        _populateWeaveModelDropdown(dreamSel, State.currentConv.local_model || '', true, false, false);
                    }
                } else if (State.currentConv.mode === 'hermes' || State.currentConv.mode === 'weave') {
                    const weaveSel = document.getElementById('weave-model-inline');
                    if (weaveSel) {
                        _populateWeaveModelDropdown(
                            weaveSel,
                            State.currentConv.local_model || '',
                            State.currentConv.mode === 'weave',
                            State.currentConv.mode === 'weave',
                            true
                        );
                    }
                } else if (State.currentConv.mode === 'claude' || State.currentConv.mode === 'local' || State.currentConv.mode === 'codex' || State.currentConv.mode === 'gemini' || State.currentConv.mode === 'goose' || State.currentConv.mode === 'umans') {
                    if (State.currentConv.mode === 'local' || loadedGguf !== _ccLocalModelState.loaded) {
                        updateInlineCCControls(State.currentConv);
                    }
                }
            }
        }
    } catch {
        if (retries > 0) {
            setTimeout(() => checkHealth(retries - 1), 2000);
        } else {
            showToast('Cannot reach server', 'error');
        }
    }
}

// ── Home conversation list and folders: see /static/ui/conversation-list.js ──

// ── Load Conversation → Tree View ──
async function loadConversation(convId, options = {}) {
    saveComposerDraft();
    _clearExplicitCCModel();
    const requestSeq = ++_conversationLoadRequestSeq;
    const loadIsCurrent = () => (
        requestSeq === _conversationLoadRequestSeq
        && String(State.currentConvId) === String(convId)
        && (!options.isCurrent || options.isCurrent())
    );
    showLoading();
    try {
    // Clear compactify banner when switching conversations
    const compBanner = document.getElementById('compactify-banner');
    if (compBanner) compBanner.classList.add('hidden');
    // A quoted excerpt belongs to the conversation it was selected in
    if (typeof clearPendingReply === 'function') clearPendingReply();
    State.currentConvId = convId;
    if (typeof resetAgentActivity === 'function') resetAgentActivity();
    State.loomCursor = State.loomCursors?.[String(convId)] || null;
    sessionStorage.setItem('loom-tab-conv', convId);
    if (options.newThread) rememberNewConversationThread(convId);

    const [conv, treeData, bookmarks, branchPins, agentRuns] = await Promise.all([
        API.get(`/api/conversations/${convId}`),
        API.get(`/api/conversations/${convId}/tree`),
        API.get('/api/bookmarks'),
        API.get(`/api/conversations/${convId}/branch-pins`),
        API.get(`/api/conversations/${convId}/agent-runs`).catch(() => []),
    ]);
    if (!loadIsCurrent()) return;

    State.currentConv = conv;
    if (typeof syncBrowserTabIdentity === 'function') syncBrowserTabIdentity();
    State.treeData = treeData;
    if (typeof markTreeDataFresh === 'function') markTreeDataFresh(convId);
    State.bookmarks = bookmarks || [];
    State.branchPins = branchPins || [];
    State.agentRuns = Array.isArray(agentRuns) ? agentRuns : [];
    if (typeof _invalidateSkillsCache === 'function') _invalidateSkillsCache();

    // Backstage UI: banner when viewing a backstage child, hide the entry
    // button so you don't recurse into another backstage.
    const isBackstage = !!conv.backstage_parent_id;
    const banner = document.getElementById('backstage-banner');
    if (banner) banner.classList.toggle('hidden', !isBackstage);
    const backstageBtn = document.getElementById('btn-backstage');
    if (backstageBtn) backstageBtn.classList.toggle('hidden', isBackstage);
    // Backstage convs have mode="local" so updateInlineCCControls below will
    // swap to the cc-inline-controls automatically — no special casing needed.
    // Load state cards if OODA is enabled
    if (conv.ooda_enabled) {
        State.stateCards = await API.get(`/api/conversations/${convId}/state`);
        if (!loadIsCurrent()) return;
    } else {
        State.stateCards = [];
    }

    // Compute branch names for breadcrumbs and message labels
    if (treeData.length > 0 && typeof computeBranchNames === 'function') {
        const nodeMap = {};
        const childrenMap = {};
        const roots = [];
        for (const n of treeData) { nodeMap[n.id] = n; childrenMap[n.id] = []; }
        for (const n of treeData) {
            if (n.parent_id && nodeMap[n.parent_id]) childrenMap[n.parent_id].push(n.id);
            else roots.push(n.id);
        }
        State.branchNames = computeBranchNames(roots, nodeMap, childrenMap);
    }

    // Also load the active branch for chat. If active flags were lost, fall
    // back to an actual tree leaf so persisted DB messages still display.
    const requestedLeaf = options.newThread || options.initialLeafId == null
        ? null
        : treeData.find(n => String(n.id) === String(options.initialLeafId));
    const cursorLeaf = options.newThread || State.loomCursor?.leaf_message_id == null
        ? null
        : treeData.find(n => String(n.id) === String(State.loomCursor.leaf_message_id));
    const selectedLeaf = options.newThread
        ? null
        : requestedLeaf || cursorLeaf || findLoadableConversationLeaf(treeData, convId);
    const leaf = requestedLeaf && typeof _submittedReplyLeaf === 'function'
        ? _submittedReplyLeaf(treeData, selectedLeaf) : selectedLeaf;
    if (leaf) {
        await selectServerLoomCursor(convId, leaf.id, treeData);
        if (!loadIsCurrent()) return;
        const branchMessages = await API.get(`/api/conversations/${convId}/branch/${leaf.id}`);
        if (!loadIsCurrent()) return;
        State.messages = branchMessages;
        rememberConversationLeaf(convId, leaf.id);
    } else {
        const reusableEmptyCursor = !options.newThread
            && State.loomCursor
            && String(State.loomCursor.conversation_id) === String(convId)
            && State.loomCursor.leaf_message_id == null;
        if (!reusableEmptyCursor) await createServerLoomThreadCursor(convId);
        if (!loadIsCurrent()) return;
        rememberNewConversationThread(convId);
        State.messages = [];
    }

    connectWebSocket(convId);
    if (typeof renderAgentActivity === 'function') renderAgentActivity();
    renderTree();
    renderMessages();
    restoreComposerDraft(convId, State.loomCursor);
    if (options.newThread && typeof restoreExoHomeBlankDraft === 'function') restoreExoHomeBlankDraft();
    await updateInlineCCControls(conv);
    if (!loadIsCurrent()) return;
    if (typeof renderCodexGoalRow === 'function') renderCodexGoalRow();

    // If only a linear conversation (no forks), go straight to chat
    const hasForks = treeData.some(n => {
        const siblings = treeData.filter(s => s.parent_id === n.parent_id);
        return siblings.length > 1;
    });

    if (options.newThread || options.view === 'chat') {
        State._skipLoadOnChat = true;
        switchView('chat');
    } else if (hasForks) {
        switchView('tree');
        // Auto-center the loom after rendering
        if (typeof centerLoom === 'function') {
            requestAnimationFrame(() => centerLoom());
        }
    } else {
        switchView('chat');
    }
    return true;
    } finally {
        // Cursor/database failures must never strand the blocking overlay.
        // An obsolete load cannot hide the overlay owned by a newer request.
        if (requestSeq === _conversationLoadRequestSeq) hideLoading();
    }
}

// ── New conversation creation: see /static/ui/new-conversation.js ──

// ── Inline model/effort controls: see /static/ui/model-controls.js ──

// ── State cards and character state panel: see /static/ui/state-cards.js ──

function _syncMinimalWeaveFields() {
    const minimal = !!document.getElementById('weave-system-only')?.checked;
    const minimalOodaLabel = document.getElementById('weave-minimal-ooda-enabled')?.closest('label');
    const systemGroup = document.getElementById('weave-system-prompt-group');
    const fullOnly = ['character-grid', 'persona-select', 'lore-checklist',
                      'first-turn-toggle', 'custom-scene-group'];
    if (minimalOodaLabel) minimalOodaLabel.classList.toggle('hidden', !minimal);
    if (systemGroup) systemGroup.classList.toggle('hidden', !minimal);
    for (const id of fullOnly) {
        const el = document.getElementById(id);
        const fg = el ? (el.closest('.form-group') || el) : null;
        if (fg) fg.classList.toggle('hidden', minimal);
    }
}

function showWeaveFields(show) {
    const weaveFields = ['character-grid', 'persona-select', 'lore-checklist',
                         'first-turn-toggle', 'custom-scene-group',
                         'weave-minimal-group', 'weave-system-prompt-group'];
    for (const id of weaveFields) {
        const el = document.getElementById(id);
        if (el) {
            const fg = el.closest('.form-group') || el;
            if (show) fg.classList.remove('hidden');
            else fg.classList.add('hidden');
        }
    }
    if (show) _syncMinimalWeaveFields();
}

async function fetchLocalModels() {
    const select = document.getElementById('local-model');
    if (!select) return;
    const mode = document.querySelector('#mode-toggle .toggle-btn.active')?.dataset.value || '';
    select.innerHTML = `<option value="">${mode === 'dream' ? 'Dream Engine model' : 'Local Model'}</option>`;
    const includeLlama = mode !== 'dream';
    const includeDream = mode === 'weave' || mode === 'dream';
    const includeOpenRouter = mode === 'weave';
    const selectable = await _fetchSelectableLocalModels(includeDream, includeOpenRouter, includeLlama);
    _appendModelGroup(select, 'Llama Server', selectable.llama);
    _appendModelGroup(select, 'Dream Engine', selectable.dream);
    _appendModelGroup(select, 'OpenRouter', selectable.openrouter);
    const models = [...selectable.llama, ...selectable.dream, ...selectable.openrouter];
    if (models.length === 1) {
        select.value = models[0].name;
    } else if (models.length === 0) {
        select.options[0].textContent = mode === 'dream' ? 'Dream Engine offline' : 'No loaded local model';
    }
}

// ── Populate CC Model Dropdowns from Server ──
let _ccModelsCache = null;
let _ccDropdownPopulateSeq = 0;
let _ccLocalModelState = {models: [], loaded: null};
async function populateCCModelDropdowns(selectedValue) {
    const populateSeq = ++_ccDropdownPopulateSeq;
    // Revalidate the registry whenever a picker is populated. Tabs commonly stay
    // open across a Loom host reload; a lifetime-only cache otherwise hides newly
    // added provider models until the whole browser tab is hard-refreshed.
    try {
        const registry = await API.get('/api/cc-models');
        if (populateSeq !== _ccDropdownPopulateSeq) return;
        _ccModelsCache = registry;
    } catch {
        // Keep a previously loaded registry usable during a transient request
        // failure, but fail closed when this tab has never loaded one.
        if (!_ccModelsCache) return;
    }
    if (populateSeq !== _ccDropdownPopulateSeq) return;
    EXOModelRegistry.mergeGroups(_ccModelsCache);
    // Remote conversations must not wait for optional local sidecar probes.
    // Retain last-known local entries while discovery runs in the background.
    _renderCCModelDropdowns(selectedValue, _ccLocalModelState.models, _ccLocalModelState.loaded);
    // Fetch the loaded or configured Llama Server model for local CC/Braid. Dream-Claude
    // options come from /api/cc-models as explicit shim-backed entries, not
    // from the generic local-model list.
    void _fetchAllModelsOnce().then(data => {
        if (populateSeq !== _ccDropdownPopulateSeq) return;
        const found = (data.models || []).find(m => (m.backend || 'llama') === 'llama' && m.loaded)
            || (data.models || []).find(m => (m.backend || 'llama') === 'llama' && m.configured);
        _ccLocalModelState = {models: found ? [found.name] : [], loaded: found?.name || null};
        // Do not restore the selection captured before this async request:
        // the user may have switched model/conversation in the meantime.
        _renderCCModelDropdowns(undefined, _ccLocalModelState.models, _ccLocalModelState.loaded);
    }).catch(() => {});
}

function _renderCCModelDropdowns(selectedValue, llamaModels, loadedModel) {
    const selects = ['cc-model-inline', 'cc-model', 'cfg-cc-model'];
    for (const id of selects) {
        const sel = document.getElementById(id);
        if (!sel) continue;
        let prev = selectedValue || sel.value;
        sel.innerHTML = '';
        for (const group of _ccModelsCache) {
            const og = document.createElement('optgroup');
            og.label = group.group;
            for (const m of group.models) {
                const opt = document.createElement('option');
                opt.value = m.value;
                opt.textContent = m.label;
                if (m.effort) opt.dataset.effort = m.effort;
                og.appendChild(opt);
            }
            sel.appendChild(og);
        }
        const isApi = _ccModelsCache.some(group => group.models.some(m => m.value === prev));
        if (prev && _isUmansValue(prev) && !isApi) {
            const og = document.createElement('optgroup');
            og.label = 'Deprecated Umans AI';
            const opt = document.createElement('option');
            opt.value = prev;
            opt.textContent = `${prev} (legacy)`;
            og.appendChild(opt);
            sel.appendChild(og);
        }
        // Append local Llama Server models (only show the active loaded model)
        if (llamaModels.length > 0) {
            const og = document.createElement('optgroup');
            og.label = 'Llama Server';
            for (const name of llamaModels) {
                const opt = document.createElement('option');
                opt.value = name;
                opt.textContent = name;
                og.appendChild(opt);
            }
            sel.appendChild(og);
        }
        if (prev) {
            let isListed = Array.from(sel.options).some(opt => opt.value === prev);
            const previousMode = EXOModelRegistry.resolve(prev).mode;
            if (!isListed && previousMode === 'local' && loadedModel
                && prev.replace(/@llama-server$/i, '').toLowerCase() === loadedModel.toLowerCase()) {
                prev = loadedModel;
                isListed = true;
            }
            if (!isListed && previousMode) {
                const previousRoute = EXOModelRegistry.resolve(prev);
                const match = Array.from(sel.options).find(opt => {
                    const candidateRoute = EXOModelRegistry.resolve(opt.value);
                    if (candidateRoute.mode !== previousMode
                        || candidateRoute.backend !== previousRoute.backend) return false;
                    if (opt.value.toLowerCase() === prev.toLowerCase()) return true;
                    if (candidateRoute.model_id && previousRoute.model_id) {
                        return candidateRoute.model_id.toLowerCase() === previousRoute.model_id.toLowerCase();
                    }
                    // Older Codex rows stored the CLI model without its picker prefix.
                    if (previousMode === 'codex'
                        && opt.value.replace(/^codex-/i, '').toLowerCase()
                            === prev.replace(/^codex-/i, '').toLowerCase()) return true;
                    // Gemini selector prefix normalization (gemini:xxx <-> xxx)
                    if (previousMode === 'gemini'
                        && opt.value.replace(/^gemini:/i, '').toLowerCase()
                            === prev.replace(/^gemini:/i, '').toLowerCase()) return true;
                    // Anthropic unlisted/historical version IDs to family aliases
                    if (previousMode === 'claude' && previousRoute.backend === 'anthropic') {
                        const am = prev.match(/^claude-(opus|sonnet|haiku)-/i);
                        if (am) {
                            const fam = am[1].toLowerCase();
                            const target = prev.includes('[1m]') ? `${fam}[1m]` : fam;
                            return opt.value.toLowerCase() === target;
                        }
                    }
                    return false;
                });
                if (match) {
                    prev = match.value;
                    isListed = true;
                }
            }
            if (!isListed) {
                // Discovery is allowed to be temporarily incomplete. Keep the
                // persisted selector authoritative instead of changing models.
                const og = document.createElement('optgroup');
                og.label = 'Saved selection';
                const opt = document.createElement('option');
                opt.value = prev;
                opt.textContent = `${prev} (not in discovered list)`;
                og.appendChild(opt);
                sel.appendChild(og);
            }
            const matchingOpts = Array.from(sel.options).filter(opt => opt.value === prev);
            if (matchingOpts.length > 1) {
                const currentEffort = (id === 'cfg-cc-model'
                    ? document.getElementById('cfg-cc-effort')?.value
                    : (id === 'cc-model'
                        ? document.getElementById('cc-effort')?.value
                        : document.getElementById('cc-effort-inline')?.value)) || 'high';
                const exactMatch = matchingOpts.find(opt => opt.dataset.effort === currentEffort);
                if (exactMatch) {
                    sel.selectedIndex = exactMatch.index;
                } else {
                    const fallback = matchingOpts.find(opt => !opt.dataset.effort) || matchingOpts[0];
                    sel.selectedIndex = fallback.index;
                }
            } else {
                sel.value = prev;
            }
        }
    }
}

// ── Setup Event Listeners ──
function setupEventListeners() {
    // Home button
    document.getElementById('btn-home').addEventListener('click', () => openExoHomeChat());
    document.getElementById('btn-folders').addEventListener('click', () => {
        renderConversationList();
        renderHomeCharacters();
        renderHomePersonas();
        renderHomeLore();
        switchView('home');
    });

    // Rename conversation (double-click title in header)
    document.getElementById('conv-title').addEventListener('dblclick', (e) => {
        e.stopPropagation();
        if (!State.currentConvId || !State.currentConv) return;
        const titleEl = document.getElementById('conv-title');
        const currentTitle = State.currentConv.title || '';

        const input = document.createElement('input');
        input.type = 'text';
        input.value = currentTitle;
        input.className = 'conv-title-input';
        titleEl.replaceWith(input);
        input.focus();
        input.select();

        const save = async () => {
            const newTitle = input.value.trim() || currentTitle;
            const span = document.createElement('span');
            span.id = 'conv-title';
            span.textContent = newTitle;
            input.replaceWith(span);
            // Re-attach click listener
            span.addEventListener('click', () => document.getElementById('conv-title').click());

            if (newTitle !== currentTitle) {
                try {
                    const updated = await API.put(`/api/conversations/${State.currentConvId}`, { title: newTitle });
                    State.currentConv.title = updated.title;
                    if (typeof syncBrowserTabIdentity === 'function') syncBrowserTabIdentity();
                    const convInList = State.conversations.find(c => c.id === State.currentConvId);
                    if (convInList) convInList.title = updated.title;
                } catch {
                    showToast('Failed to rename', 'error');
                    span.textContent = currentTitle;
                }
            }
        };

        input.addEventListener('blur', save);
        input.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') input.blur();
            if (e.key === 'Escape') { input.value = currentTitle; input.blur(); }
        });
    });

    // Back to tree (both conv-title and tree button)
    async function goToTree() {
        try {
            if (State.currentConvId) {
                State.treeData = await API.get(`/api/conversations/${State.currentConvId}/tree`);
                if (typeof markTreeDataFresh === 'function') markTreeDataFresh(State.currentConvId);
            }
        } catch (e) {
            console.error('Failed to refresh tree:', e);
        }
        switchView('tree');
        try {
            renderTree();
        } catch (e) {
            console.error('renderTree error:', e);
            document.getElementById('tree-nodes').innerHTML =
                '<div style="color:var(--text-muted);padding:40px;">Error rendering tree. Check console.</div>';
        }
    }
    document.getElementById('conv-title').addEventListener('click', goToTree);
    document.getElementById('btn-to-tree').addEventListener('click', goToTree);

    // Conversation filter tabs
    document.querySelectorAll('.conv-filter-btn').forEach(btn => {
        btn.addEventListener('click', () => {
            document.querySelectorAll('.conv-filter-btn').forEach(b => b.classList.remove('active'));
            btn.classList.add('active');
            State.convFilter = btn.dataset.filter;
            renderConversationList();
            // Show Weave-only sections (characters, personas, lore) only for All/Weave
            const showWeave = btn.dataset.filter === 'all' || btn.dataset.filter === 'weave';
            document.querySelectorAll('.weave-only-section').forEach(el => {
                el.style.display = showWeave ? '' : 'none';
            });
            // Re-apply collapse defaults now that the filter (and thus the default) may have changed
            applyHomeSectionCollapsed();
        });
    });

    // Collapsible Characters / Personas / Lore sections
    initHomeSectionCollapse();

    // Home search
    initHomeSearch();
    initSearchSpace();
    initBranchNavigation();

    // New conversation
    document.getElementById('btn-new-conv-home')?.addEventListener('click', openNewConvModal);
    document.getElementById('btn-create-conv').addEventListener('click', createConversation);

    // Backstage: open a child conversation dedicated to editing this conv's state cards
    document.getElementById('btn-backstage')?.addEventListener('click', async () => {
        if (State.isStreaming) { showToast('Wait for generation to finish before opening backstage', 'warning'); return; }
        if (!State.currentConvId) return;
        try {
            const child = await API.post(`/api/conversations/${State.currentConvId}/backstage`, {});
            if (!State.conversations.find(c => c.id === child.id)) {
                State.conversations.unshift(child);
            }
            await loadConversation(child.id);
        } catch (e) {
            showToast(`Failed to open backstage: ${e.message || e}`, 'error');
        }
    });
    document.getElementById('btn-backstage-return')?.addEventListener('click', async () => {
        const parentId = State.currentConv?.backstage_parent_id;
        if (parentId) await loadConversation(parentId);
    });

    // Character creator + import
    document.getElementById('btn-create-char')?.addEventListener('click', () => openCharacterModal());
    document.getElementById('btn-save-char')?.addEventListener('click', saveCharacter);
    document.getElementById('btn-import-char')?.addEventListener('click', () => {
        importFile('/api/characters/import', '.md', async () => {
            State.characters = await API.get('/api/characters');
            renderHomeCharacters();
        });
    });

    // Persona creator + import
    document.getElementById('btn-create-persona')?.addEventListener('click', () => openPersonaModal());
    document.getElementById('btn-save-persona')?.addEventListener('click', savePersona);
    document.getElementById('btn-import-persona')?.addEventListener('click', () => {
        importFile('/api/personas/import', '.md', async () => {
            State.personas = await API.get('/api/personas');
            renderHomePersonas();
        });
    });

    // Lore creator + import
    document.getElementById('btn-create-lore')?.addEventListener('click', () => openLoreModal());
    document.getElementById('btn-save-lore')?.addEventListener('click', saveLore);
    document.getElementById('btn-import-lore')?.addEventListener('click', () => {
        importFile('/api/lore/import', '.md', async () => {
            State.lore = await API.get('/api/lore');
            renderHomeLore();
        });
    });

    // Conversation import
    document.getElementById('btn-import-conv')?.addEventListener('click', () => {
        importFile('/api/conversations/import', '.json', async () => {
            State.conversations = await API.get('/api/conversations');
            renderConversationList();
        });
    });

    // Mode toggle (Weave / Local / Claude)
    document.querySelectorAll('#mode-toggle .toggle-btn').forEach(btn => {
        btn.addEventListener('click', () => {
            document.querySelectorAll('#mode-toggle .toggle-btn').forEach(b => b.classList.remove('active'));
            btn.classList.add('active');
            const mode = btn.dataset.value;
            // Hide all mode-specific fields first
            document.getElementById('project-dir-group').classList.add('hidden');
            document.getElementById('cc-model-group').classList.add('hidden');
            document.getElementById('cc-effort-group').classList.add('hidden');
            document.getElementById('local-model-group').classList.add('hidden');
            document.getElementById('parallel-agents-group')?.classList.add('hidden');
            if (mode === 'claude') {
                document.getElementById('project-dir-group').classList.remove('hidden');
                document.getElementById('parallel-agents-group')?.classList.remove('hidden');
                document.getElementById('cc-model-group').classList.remove('hidden');
                document.getElementById('cc-effort-group').classList.remove('hidden');
                showWeaveFields(false);
            } else if (mode === 'operator' || mode === 'nrol') {
                // Operator mode: model/effort selectable; workspace is fixed
                // server-side to a neutral directory, so no project dir field.
                document.getElementById('cc-model-group').classList.remove('hidden');
                document.getElementById('cc-effort-group').classList.remove('hidden');
                showWeaveFields(false);
            } else if (mode === 'local' || mode === 'hermes' || mode === 'dream') {
                document.getElementById('local-model-group').classList.remove('hidden');
                document.getElementById('project-dir-group').classList.remove('hidden');
                document.getElementById('parallel-agents-group')?.classList.remove('hidden');
                showWeaveFields(false);
                fetchLocalModels();
            } else {
                document.getElementById('local-model-group').classList.remove('hidden');
                showWeaveFields(true);
                fetchLocalModels();
            }
        });
    });

    // Model selection — effort shows for Anthropic and Codex models (both
    // backends take the knob). "max" is Opus-only; "xhigh" is Opus or Codex.
    document.getElementById('cc-model').addEventListener('change', () => {
        const sel = document.getElementById('cc-model');
        const effortSel = document.getElementById('cc-effort');
        const selectedOpt = sel?.selectedOptions[0];
        const presetEffort = selectedOpt?.dataset?.effort;
        if (presetEffort && effortSel) {
            effortSel.value = presetEffort;
        }
        const model = sel ? sel.value : '';
        const effortGroup = document.getElementById('cc-effort-group');
        if (!_supportsEffortValue(model)) {
            effortGroup.classList.add('hidden');
        } else {
            effortGroup.classList.remove('hidden');
            _syncEffortOptionsForModel('cc-effort', model);
        }
    });
    document.getElementById('cc-effort')?.addEventListener('change', () => {
        const sel = document.getElementById('cc-model');
        const effortSel = document.getElementById('cc-effort');
        if (sel && effortSel) {
            _syncMatchingModelOption(sel, effortSel.value);
        }
    });

    // Llama Server models are now appended by populateCCModelDropdowns()

    // Browse directory button
    document.getElementById('btn-browse-dir').addEventListener('click', () => {
        const browser = document.getElementById('dir-browser');
        if (!browser.classList.contains('hidden')) {
            browser.classList.add('hidden');
            return;
        }
        const currentPath = document.getElementById('project-dir').value.trim();
        loadDirBrowser(currentPath || '');
    });

    // First-turn toggle
    document.querySelectorAll('#first-turn-toggle .toggle-btn').forEach(btn => {
        btn.addEventListener('click', () => {
            document.querySelectorAll('#first-turn-toggle .toggle-btn').forEach(b => b.classList.remove('active'));
            btn.classList.add('active');
        });
    });
    document.getElementById('weave-system-only')?.addEventListener('change', _syncMinimalWeaveFields);

    // Global bookmarks button (header)
    const globalBmBtn = document.getElementById('btn-bookmarks-global');
    const globalBmPanel = document.getElementById('bookmarks-panel-global');
    if (globalBmBtn && globalBmPanel) {
        globalBmBtn.addEventListener('click', () => {
            document.getElementById('branch-pins-panel')?.classList.add('hidden');
            globalBmPanel.classList.toggle('hidden');
            if (!globalBmPanel.classList.contains('hidden')) {
                renderBookmarksPanel('bookmarks-list-global');
            }
        });
    }

    // Settings — tabbed panel
    function _switchSettingsTab(tab) {
        document.querySelectorAll('#settings-tabs .toggle-btn').forEach(b => b.classList.remove('active'));
        document.querySelector(`#settings-tabs [data-settings-tab="${tab}"]`).classList.add('active');
        ['settings-model', 'settings-permissions', 'settings-display', 'settings-usage'].forEach(id => {
            document.getElementById(id).classList.toggle('hidden', id !== `settings-${tab}`);
        });
        if (tab === 'usage') { window.loadProviderUsage?.(true); window.loadSettingsOpenRouterUsage?.(); }
    }
    document.querySelectorAll('#settings-tabs .toggle-btn').forEach(btn => {
        btn.addEventListener('click', () => _switchSettingsTab(btn.dataset.settingsTab));
    });

    const permissionsSection = document.getElementById('settings-permissions');
    permissionsSection.appendChild(document.getElementById('cfg-permission-policy-group'));
    permissionsSection.appendChild(document.getElementById('cfg-parallel-agents-group'));
    const profileDescriptions = {
        strict: 'Allow workspace reads. Ask before edits and commands.',
        balanced: 'Allow workspace reads and edits. Ask before commands.',
        trusted: 'Allow workspace reads, edits, and commands. Ask for external paths, sensitive access, network actions, and unknown requests.',
        trust_review: 'Full Trust allows bridged requests automatically and reviews recognized destructive operations. Unrecognized destructive scripts can pass.',
    };
    function updateProfileDescription() {
        const select = document.getElementById('cfg-permission-profile');
        document.getElementById('cfg-permission-profile-hint').textContent =
            (profileDescriptions[select.value] || profileDescriptions.balanced)
            + ' Native safeguards and role restrictions still apply. File preservation reviews always require a one-time decision.';
    }
    document.getElementById('cfg-permission-profile').addEventListener('change', updateProfileDescription);
    const adminSettingsUrl = new URL(location.origin);
    adminSettingsUrl.port = '3002'; adminSettingsUrl.hash = 'settings';
    document.getElementById('settings-admin-link').href = adminSettingsUrl.href;
    document.getElementById('settings-admin-link').hidden = _loomRouteBase === '/app/';

    // Per-render cache so populating 3 model dropdowns from one settings open
    // hits the network once instead of three times.
    let _modelsFetch = null;
    let _visionFetch = null;
    let _settingsLoadSeq = 0;
    function _invalidateModelCaches() {
        _modelsFetch = null; _visionFetch = null; _allModelsFetch = null;
    }
    function _fetchModels() {
        if (!_modelsFetch) _modelsFetch = API.get('/api/local/models').catch(() => ({models: []}));
        return _modelsFetch;
    }
    function _fetchVisionModels() {
        if (!_visionFetch) _visionFetch = API.get('/api/local/vision-models').catch(() => ({models: []}));
        return _visionFetch;
    }
    function _setSettingsLoading(loading, text = 'Loading settings...') {
        const modal = document.getElementById('modal-settings');
        const status = document.getElementById('settings-loading-status');
        const saveBtn = document.getElementById('btn-save-settings');
        if (modal) modal.dataset.loading = loading ? '1' : '0';
        if (status) {
            status.textContent = text;
            status.classList.toggle('hidden', !loading);
        }
        if (saveBtn) saveBtn.disabled = !!loading;
    }
    function _setSelectLoading(selectId, label = 'Loading...') {
        const sel = document.getElementById(selectId);
        if (!sel) return;
        sel.disabled = true;
        sel.innerHTML = `<option value="">${label}</option>`;
    }
    function _primeSettingsLoadingState() {
        ['cfg-braid-model', 'cfg-weave-model',
         'cfg-cc-model', 'cfg-llama-model-select', 'cfg-mc-kv-quant', 'cfg-mc-mmproj'].forEach(id => {
            _setSelectLoading(id);
        });
        document.querySelectorAll('#modal-settings input, #modal-settings textarea').forEach(el => {
            el.disabled = true;
        });
        document.querySelectorAll('#modal-settings .btn-mini').forEach(el => {
            el.disabled = true;
        });
        document.querySelectorAll('#cfg-server-grid .server-light').forEach(dot => {
            dot.dataset.state = 'unknown';
        });
        const systemPromptGroup = document.getElementById('cfg-weave-system-prompt-group');
        const systemPrompt = document.getElementById('cfg-weave-system-prompt');
        if (systemPromptGroup) systemPromptGroup.classList.add('hidden');
        if (systemPrompt) systemPrompt.value = '';
        _setSettingsLoading(true);
    }

    function _renderLocalSelect(sel, models, selectedModel, backendLabel) {
        if (!sel) return;
        if (models.length > 0) {
            sel.innerHTML = models.map(m =>
                `<option value="${m}"${m === selectedModel ? ' selected' : ''}>${m}</option>`
            ).join('');
        } else {
            sel.innerHTML = `<option value="${selectedModel || ''}">${selectedModel || `(no ${backendLabel || ''} models found)`}</option>`;
        }
    }

    async function _populateLocalSelect(selectId, selectedModel) {
        const sel = document.getElementById(selectId);
        if (!sel) return;
        try {
            const data = await _fetchModels();
            const models = (data.models || []).map(m => m.name || m);
            _renderLocalSelect(sel, models, selectedModel, (data.backend || '').toUpperCase());
        } catch { sel.innerHTML = `<option value="${selectedModel || ''}">${selectedModel || '(backend unavailable)'}</option>`; }
    }

    async function _populateLocalVisionSelect(selectId, selectedModel) {
        const sel = document.getElementById(selectId);
        if (!sel) return;
        try {
            const data = await _fetchVisionModels();
            const models = (data.models || []).map(m => m.name || m);
            sel.innerHTML = '<option value="">(use default model)</option>' +
                models.map(m => `<option value="${m}"${m === (selectedModel || '') ? ' selected' : ''}>${m}</option>`).join('');
        } catch {
            sel.innerHTML = '<option value="">(use default model)</option>';
            if (selectedModel) sel.innerHTML += `<option value="${selectedModel}" selected>${selectedModel}</option>`;
        }
    }

    // Server-status lights: green = reachable, red = down, gray = unknown.
    // Use the page's own hostname so links and probes work over Tailscale (or
    // any non-localhost access) without hardcoding IPs.
    function _localUrl(scheme, port, path) {
        return `${scheme}://${location.hostname}:${port}${path || ''}`;
    }

    function _syncLlamaServerLink(host) {
        const row = document.querySelector('#cfg-server-grid .server-row[data-server="llama"]');
        if (!row) return;
        let urlText = (host || '').trim() || 'http://localhost:8000';
        if (!/^https?:\/\//i.test(urlText)) urlText = `http://${urlText}`;
        let parsed = null;
        try { parsed = new URL(urlText); } catch { parsed = null; }
        const link = row.querySelector('.server-link');
        const port = row.querySelector('.server-port');
        if (link) link.href = parsed ? parsed.href : urlText;
        if (port) {
            const portText = parsed?.port || (parsed?.protocol === 'https:' ? '443' : '80');
            port.textContent = portText ? `:${portText}` : '';
            port.title = urlText;
        }
    }

    // All co-located services (admin, llama server, comfyui) run plain HTTP,
    // so a direct browser probe from HTTPS main Loom is blocked as mixed
    // content. Probe each through main Loom's same-origin proxy instead.
    async function _probeServer(target) {
        try {
            const ctrl = new AbortController();
            const t = setTimeout(() => ctrl.abort(), 2500);
            const resp = await fetch(`/api/server-status/${target}`, { signal: ctrl.signal });
            clearTimeout(t);
            if (!resp.ok) return false;
            const data = await resp.json().catch(() => ({}));
            return !!data.up;
        } catch { return false; }
    }
    async function _refreshServerLights() {
        const rows = document.querySelectorAll('#cfg-server-grid .server-row');
        await Promise.all([...rows].map(async row => {
            const key = row.dataset.server;
            if (!key) return;
            const up = await _probeServer(key);
            const dot = row.querySelector('.server-light');
            if (dot) dot.dataset.state = up ? 'up' : 'down';
        }));
    }
    let _serverLightTimer = null;
    function _startServerLightPolling() {
        _stopServerLightPolling();
        _refreshServerLights();
        _serverLightTimer = setInterval(_refreshServerLights, 5000);
    }
    function _stopServerLightPolling() {
        if (_serverLightTimer) { clearInterval(_serverLightTimer); _serverLightTimer = null; }
    }

    document.getElementById('btn-settings').addEventListener('click', async () => {
        const settingsSeq = ++_settingsLoadSeq;
        _invalidateModelCaches();
        _switchSettingsTab('model');
        _primeSettingsLoadingState();
        openModal('modal-settings');

        const cfg = await API.get('/api/config').catch(e => {
            _setSettingsLoading(false);
            document.querySelectorAll('#modal-settings input, #modal-settings select, #modal-settings textarea').forEach(el => {
                el.disabled = false;
            });
            document.querySelectorAll('#modal-settings .btn-mini').forEach(el => {
                el.disabled = false;
            });
            showToast('Failed to load settings: ' + (e.message || e), 'error');
            return null;
        });
        if (!cfg || settingsSeq !== _settingsLoadSeq) return;
        State.config = cfg;
        _syncLlamaServerLink(cfg.llama_host);
        const conv = State.currentConv;

        // Non-async values
        const policyGroup = document.getElementById('cfg-permission-policy-group');
        policyGroup?.classList.toggle('hidden', !conv || conv.mode === 'weave');
        const policySelect = document.getElementById('cfg-permission-profile');
        if (policySelect) policySelect.value = conv?.permission_profile || 'balanced';
        updateProfileDescription();
        const rulesHost = document.getElementById('cfg-permission-rules');
        if (rulesHost) rulesHost.textContent = conv ? 'Loading branch rules…' : '';
        if (conv && rulesHost) {
            const permissionConvId = conv.id;
            API.get(`/api/conversations/${permissionConvId}/permission-rules`).then(result => {
                if (settingsSeq !== _settingsLoadSeq || String(State.currentConvId) !== String(permissionConvId)) return;
                rulesHost.textContent = result.rules.length ? '' : 'No remembered branch rules.';
                for (const rule of result.rules) {
                    const row = document.createElement('div');
                    row.className = 'permission-rule-row';
                    const text = document.createElement('span');
                    text.className = 'permission-rule-description';
                    text.textContent = `Branch #${rule.branch_id} + descendants · ${rule.workspace} · ${rule.description} `;
                    const revoke = document.createElement('button');
                    revoke.type = 'button';
                    revoke.className = 'btn-mini';
                    revoke.textContent = 'Revoke';
                    revoke.addEventListener('click', async () => {
                        revoke.disabled = true;
                        try {
                            await API.del(`/api/conversations/${permissionConvId}/permission-rules/${rule.id}`);
                            row.remove();
                            if (!rulesHost.children.length) rulesHost.textContent = 'No remembered branch rules.';
                        } catch (e) { revoke.disabled = false; showToast('Could not revoke rule: ' + e.message, 'error'); }
                    });
                    row.append(text, revoke);
                    rulesHost.appendChild(row);
                }
            }).catch(() => {
                if (settingsSeq === _settingsLoadSeq) rulesHost.textContent = 'Could not load rules; existing grants have not changed.';
            });
        }
        const weaveMaxTokens = document.getElementById('cfg-weave-max-tokens');
        if (weaveMaxTokens) weaveMaxTokens.value = cfg.weave_max_tokens ?? 2048;
        document.getElementById('cfg-cc-effort').value = (conv && conv.cc_effort) || 'high';
        const cfgParallelAgents = document.getElementById('cfg-parallel-agents-enabled');
        if (cfgParallelAgents) cfgParallelAgents.checked = !!(conv && truthySetting(conv.parallel_agents_enabled));
        const dreamMinOutput = document.getElementById('cfg-dream-min-output-tokens');
        if (dreamMinOutput) dreamMinOutput.value = cfg.dream_min_output_tokens ?? 2048;

        const localModel = (conv && conv.local_model) || '';
        const weaveSystemPromptGroup = document.getElementById('cfg-weave-system-prompt-group');
        const weaveSystemPrompt = document.getElementById('cfg-weave-system-prompt');
        const weaveMinimalOoda = document.getElementById('cfg-weave-minimal-ooda-enabled');
        if (weaveSystemPromptGroup) weaveSystemPromptGroup.classList.toggle('hidden', !(conv && conv.mode === 'weave' && truthySetting(conv.system_only)));
        if (weaveSystemPrompt) weaveSystemPrompt.value = (conv && conv.system_prompt) || '';
        if (weaveMinimalOoda) {
            weaveMinimalOoda.checked = !conv || conv.minimal_ooda_enabled === undefined || conv.minimal_ooda_enabled === null
                ? true
                : truthySetting(conv.minimal_ooda_enabled);
        }
        _setSettingsLoading(true, 'Loading model controls...');
        const settingsJobs = await Promise.allSettled([
            conv?.mode === 'weave' && window.WeaveSettings ? window.WeaveSettings.load(conv) : Promise.resolve(),
            _populateWeaveModelDropdown(document.getElementById('cfg-braid-model'), localModel, false, false, true),
            _populateWeaveModelDropdown(document.getElementById('cfg-weave-model'), localModel),
            populateCCModelDropdowns(_selectedCCModelForBranch(conv) || 'sonnet'),
        ]);
        if (settingsSeq !== _settingsLoadSeq) return;
        if (_retiredHarnessMode(conv)) {
            // Opening settings is not authorization to migrate a historical session.
            const replacement = document.getElementById('cfg-cc-model');
            replacement?.insertAdjacentHTML('afterbegin', '<option value="" disabled>Choose a replacement harness/model…</option>');
            if (replacement) replacement.value = '';
        }
        const settingsFailures = settingsJobs.filter(r => r.status === 'rejected').length;
        if (settingsFailures) {
            showToast(`${settingsFailures} settings control${settingsFailures === 1 ? '' : 's'} could not load`, 'warning');
        }
        const cfgModelValue = document.getElementById('cfg-cc-model')?.value || '';
        const cfgModelSelect = document.getElementById('cfg-cc-model');
        if (cfgModelSelect) cfgModelSelect.dataset.initialModel = cfgModelValue;
        document.getElementById('cfg-cc-effort-group')?.classList.toggle('hidden', !_supportsEffortValue(cfgModelValue));
        _syncEffortOptionsForModel('cfg-cc-effort', cfgModelValue);
        document.querySelectorAll('#modal-settings input, #modal-settings select, #modal-settings textarea').forEach(el => {
            // WeaveSettings.load has already resolved per-control capability.
            if (!el.closest('#weave-controls')) el.disabled = false;
        });
        document.querySelectorAll('#modal-settings .btn-mini').forEach(el => {
            el.disabled = false;
        });

        // Show the open conversation's controls. Shared machine settings live
        // in Admin; saving this panel only writes applicable chat options.
        const mode = conv ? conv.mode : null;
        const ccModelName = conv ? (conv.cc_model || '') : '';
        const agentKind = (conv && typeof _agentKindForModel === 'function') ? _agentKindForModel(ccModelName, conv) : '';
        const hasLoomOverrides = mode === 'claude' || mode === 'codex' || mode === 'gemini' || mode === 'goose' || mode === 'umans' || mode === 'openrouter' || _retiredHarnessMode(conv);
        const isActuallyCodex = mode === 'codex' || agentKind === 'codex';
        const isActuallyGemini = mode === 'gemini' || agentKind === 'gemini';

        const overrideGroups = {
            'cfg-overrides-loom': hasLoomOverrides,
            'cfg-overrides-braid': mode === 'local',
            'cfg-overrides-weave': mode === 'weave',
            'cfg-overrides-dream': mode === 'weave', // Shared local response setting.
        };
        for (const [id, active] of Object.entries(overrideGroups)) {
            const group = document.getElementById(id);
            if (!group) continue;
            group.classList.toggle('hidden', !active);
            group.classList.toggle('overrides-inactive', !active);
            group.querySelectorAll('select, input, textarea').forEach(c => {
                // WeaveSettings.load owns capability-specific disabled states.
                if (!active || !c.closest('#weave-controls')) c.disabled = !active;
            });
        }
        const parallelGroup = document.getElementById('cfg-parallel-agents-group');
        const supportsParallelAgents = !!(conv && ['claude', 'local', 'gemini', 'codex', 'goose', 'umans', 'openrouter'].includes(mode) && conv.project_dir && !truthySetting(conv.nrol_operator));
        if (parallelGroup) parallelGroup.classList.toggle('hidden', !supportsParallelAgents);
        if (cfgParallelAgents) cfgParallelAgents.disabled = !supportsParallelAgents;
        const ovHint = document.getElementById('cfg-overrides-divider-hint');
        if (ovHint) ovHint.textContent = mode ? '' : '(open a conversation to edit)';

        // Advanced

        // Display
        document.getElementById('cfg-blackhole').checked =
            (window.LoomBlackhole && window.LoomBlackhole.isEnabled())
            || (typeof window.LoomBlackhole === 'undefined');
        document.getElementById('cfg-stream-debug').checked =
            localStorage.getItem('loom-stream-debug') === '1';


        _setSettingsLoading(false);
    });

    // Manual refresh — queries Anthropic's /v1/models with the local Claude Code
    // subscription token (free, instant, no generation) and rebuilds the
    // Anthropic group's labels with the live version numbers (e.g. "Opus" → "Opus 4.8").

    const btnRefreshCC = document.getElementById('btn-refresh-cc-models');
    if (btnRefreshCC) btnRefreshCC.addEventListener('click', async () => {
        const orig = btnRefreshCC.textContent;
        btnRefreshCC.disabled = true;
        btnRefreshCC.textContent = '↻ Checking...';
        try {
            const selected = document.getElementById('cfg-cc-model')
                ? document.getElementById('cfg-cc-model').value
                : '';
            const data = await API.post('/api/cc-models/refresh?provider=all', {});
            _ccModelsCache = data.models || null;
            await populateCCModelDropdowns(selected);

            const providerLabels = {
                anthropic: 'Anthropic',
                gemini: 'Antigravity',
                codex: 'Codex'
            };
            const parts = [];
            if (Array.isArray(data.refreshed) && data.refreshed.length > 0) {
                const refreshedNames = data.refreshed.map(p => providerLabels[p] || p);
                parts.push(`Refreshed ${refreshedNames.join(', ')}`);
            }
            if (data.skipped && Object.keys(data.skipped).length > 0) {
                const skipItems = Object.entries(data.skipped).map(([p, reason]) => {
                    const name = providerLabels[p] || p;
                    const cleanReason = String(reason).includes('credentials.json') || String(reason).includes('not found')
                        ? 'not logged in'
                        : reason;
                    return `${name} (${cleanReason})`;
                });
                parts.push(`Skipped: ${skipItems.join(', ')}`);
            }
            showToast(parts.join('. ') || 'Models refreshed');
        } catch (e) {
            showToast('Refresh failed: ' + (e.detail || e.message || e), 'error');
        } finally {
            btnRefreshCC.disabled = false;
            btnRefreshCC.textContent = orig;
        }
    });

    // When the user changes the local backend, re-populate the model dropdowns.
    // (Deprecated: local_backend selector removed, single Llama Server backend.)

    // Blackhole toggle — controls the WebGL raytracer background. Disabling
    // cancels the requestAnimationFrame loop and hides the canvas, so it stops
    // costing GPU/CPU. The controller persists its own state in localStorage.
    document.getElementById('cfg-blackhole').addEventListener('change', e => {
        if (!window.LoomBlackhole) return;
        if (e.target.checked) window.LoomBlackhole.enable();
        else window.LoomBlackhole.disable();
    });

    // Stream debug overlay toggle — purely client-side (the overlay lives in
    // chat.js and polls localStorage on each 500ms tick). Off by default: the
    // overlay stays hidden during healthy streaming and only lights up to
    // surface a stuck stream or dropped chunks. On = full live diagnostics.
    document.getElementById('cfg-stream-debug').addEventListener('change', e => {
        localStorage.setItem('loom-stream-debug', e.target.checked ? '1' : '0');
    });

    // Settings model change — toggle effort visibility
    document.getElementById('cfg-cc-model').addEventListener('change', () => {
        const sel = document.getElementById('cfg-cc-model');
        const effortSel = document.getElementById('cfg-cc-effort');
        const selectedOpt = sel?.selectedOptions[0];
        const presetEffort = selectedOpt?.dataset?.effort;
        if (presetEffort && effortSel) {
            effortSel.value = presetEffort;
        }
        const v = sel ? sel.value : '';
        document.getElementById('cfg-cc-effort-group').classList.toggle('hidden', !_supportsEffortValue(v));
        _syncEffortOptionsForModel('cfg-cc-effort', v);
    });
    document.getElementById('cfg-cc-effort')?.addEventListener('change', () => {
        const sel = document.getElementById('cfg-cc-model');
        const effortSel = document.getElementById('cfg-cc-effort');
        if (sel && effortSel) {
            _syncMatchingModelOption(sel, effortSel.value);
        }
    });

    async function _saveSettingsFromPanel() {
        const settingsModal = document.getElementById('modal-settings');
        if (settingsModal && settingsModal.dataset.loading === '1') {
            showToast('Settings are still loading', 'warning');
            return false;
        }
        const conv = State.currentConv;
        const valueOf = (id, fallback = '') => {
            const el = document.getElementById(id);
            return el ? el.value : fallback;
        };
        // Chat settings never rewrite machine config or model tuning.

        if (conv && State.currentConvId) {
            const updates = {};
            if (conv.mode !== 'weave') updates.permission_profile = valueOf('cfg-permission-profile', conv.permission_profile || 'balanced');
            if (['claude', 'local', 'gemini', 'codex', 'goose', 'umans', 'openrouter'].includes(conv.mode) && conv.project_dir && !truthySetting(conv.nrol_operator)) {
                updates.parallel_agents_enabled = !!document.getElementById('cfg-parallel-agents-enabled')?.checked;
            }
            if (conv.mode === 'claude' || conv.mode === 'codex' || conv.mode === 'gemini' || conv.mode === 'goose' || conv.mode === 'umans' || conv.mode === 'openrouter' || (_retiredHarnessMode(conv) && valueOf('cfg-cc-model', ''))) {
                let modelName = valueOf('cfg-cc-model', conv.cc_model || (conv.mode === 'gemini' ? 'Gemini 3.7 Flash (Medium)' : (conv.mode === 'codex' ? '' : 'sonnet')));
                if (conv.mode === 'goose') {
                    modelName = _gooseRouteModelValue(modelName);
                }
                const agentKind = (typeof _agentKindForModel === 'function') ? _agentKindForModel(modelName, conv) : '';
                const isActuallyCodex = conv.mode === 'codex' || agentKind === 'codex';
                const isActuallyGemini = conv.mode === 'gemini' || agentKind === 'gemini';

                const cfgModelSelect = document.getElementById('cfg-cc-model');
                if (!cfgModelSelect || modelName !== cfgModelSelect.dataset.initialModel) {
                    updates.cc_model = modelName;
                }
                updates.cc_effort = valueOf('cfg-cc-effort', conv.cc_effort || 'high');
                updates.cc_permission_mode = 'default';
            } else if (conv.mode === 'local') {
                updates.local_model = valueOf('cfg-braid-model', conv.local_model || '');
            } else if (conv.mode === 'weave') {
                updates.local_model = valueOf('cfg-weave-model', conv.local_model || '');
                if (window.WeaveSettings) {
                    try { updates.weave_settings = window.WeaveSettings.read(); }
                    catch (error) { showToast(error.message, 'error'); return false; }
                }
                if (truthySetting(conv.system_only)) {
                    updates.system_prompt = valueOf('cfg-weave-system-prompt', conv.system_prompt || '');
                    updates.minimal_ooda_enabled = !!document.getElementById('cfg-weave-minimal-ooda-enabled')?.checked;
                }
            }
            if (Object.keys(updates).length) {
                const updated = await API.put(`/api/conversations/${State.currentConvId}`, updates);
                Object.assign(conv, updated);
                if (updates.cc_model) {
                    _rememberExplicitCCModel(conv.id, updates.cc_model);
                    const s = document.getElementById('cc-model-inline');
                    if (s) s.value = updates.cc_model;
                }
                if (updates.cc_effort) { const s = document.getElementById('cc-effort-inline'); if (s) s.value = updates.cc_effort; }
                if (updates.local_model) { const s = document.getElementById('weave-model-inline'); if (s) s.value = updates.local_model; }
                if (typeof renderConversationList === 'function') renderConversationList();
                if (typeof renderMessages === 'function') renderMessages();
                await updateInlineCCControls(conv);
            }
        }
        return true;
    }

    document.getElementById('btn-save-settings').addEventListener('click', async () => {
        const saved = await _saveSettingsFromPanel();
        if (!saved) return;
        closeModal('modal-settings');
        _stopServerLightPolling();
        showToast('Settings saved');
    });
    // Close modals
    document.querySelectorAll('[data-close-modal]').forEach(btn => {
        btn.addEventListener('click', () => {
            const m = btn.closest('.modal');
            m.classList.add('hidden');
            if (m.id === 'modal-settings') _stopServerLightPolling();
        });
    });
    document.querySelectorAll('.modal-backdrop').forEach(bd => {
        bd.addEventListener('click', () => {
            const m = bd.closest('.modal');
            if (m && m.id === 'modal-new-conv') {
                resetNewConversationMinimalFields({ resetModel: true });
            }
            m.classList.add('hidden');
            if (m.id === 'modal-settings') _stopServerLightPolling();
        });
    });

    // Send message
    document.getElementById('btn-send').addEventListener('click', sendMessage);
    if (typeof initCodexGoalControls === 'function') initCodexGoalControls();

    // A device is only considered "mobile" if it lacks a precise pointing device (mouse/trackpad)
    const isMobile = isMobileDevice();

    document.getElementById('user-input').addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
            if (isMobile) return; // mobile: Enter = newline, use send button
            if (e.shiftKey) {
                e.preventDefault();
                sendMessage();
            }
            // plain Enter = newline (default textarea behavior)
        }
    });

    // Auto-resize textarea
    document.getElementById('user-input').addEventListener('input', () => {
        autoResizeTextarea();
        saveComposerDraft();
    });

    // Image upload
    document.getElementById('file-input').addEventListener('change', handleImageSelect);

    // Paste image from clipboard
    document.getElementById('user-input').addEventListener('paste', handleImagePaste);

    // Drag and drop files onto the input area
    const inputArea = document.getElementById('input-area');
    if (inputArea) {
        inputArea.addEventListener('dragover', (e) => {
            e.preventDefault();
            inputArea.classList.add('drag-over');
        });
        inputArea.addEventListener('dragleave', () => {
            inputArea.classList.remove('drag-over');
        });
        inputArea.addEventListener('drop', async (e) => {
            e.preventDefault();
            inputArea.classList.remove('drag-over');
            if (e.dataTransfer && e.dataTransfer.files) {
                for (const file of e.dataTransfer.files) {
                    await attachImage(file);
                }
            }
        });
    }

    const treeLastBranch = document.getElementById('btn-tree-last-branch');
    if (treeLastBranch) {
        treeLastBranch.addEventListener('click', async () => {
            // Navigate to the newest message in the conversation, not just restore chat view
            if (State.treeData && State.treeData.length > 0) {
                const latest = State.treeData.reduce((a, b) => (b.id > a.id ? b : a));
                await switchToBranch(latest.id, latest.id);
                State._skipLoadOnChat = true;
            }
            switchView('chat');
        });
    }
}

function autoResizeTextarea() {
    const ta = document.getElementById('user-input');
    if (!ta) return;
    // Draft restoration can run while the shared composer is still hidden.
    // Measuring a hidden textarea reports a zero-width, near-zero-height box
    // and used to leave that bad measurement behind as an inline height.
    if (ta.offsetWidth <= 0 || ta.getClientRects().length === 0) {
        ta.dataset.resizeWhenVisible = 'true';
        return;
    }
    // Measure in an off-screen clone to avoid flex reflow flicker in tree view
    const clone = ta.cloneNode(true);
    clone.style.position = 'absolute';
    clone.style.visibility = 'hidden';
    clone.style.height = 'auto';
    clone.style.width = ta.offsetWidth + 'px';
    ta.parentNode.appendChild(clone);
    const newH = Math.max(42, Math.min(clone.scrollHeight, 200)) + 'px';
    clone.remove();
    ta.style.height = newH;
    delete ta.dataset.resizeWhenVisible;
}

// ── Character Grid ──
function renderCharacterGrid() {
    const grid = document.getElementById('character-grid');
    grid.innerHTML = '';

    const noChar = document.createElement('div');
    noChar.className = `char-card${!State.selectedCharacterId ? ' selected' : ''}`;
    noChar.innerHTML = `
        <div class="char-avatar">○</div>
        <div class="char-name">Freeform</div>
        <div class="char-tags">No character</div>
    `;
    noChar.addEventListener('click', () => { State.selectedCharacterId = null; renderCharacterGrid(); });
    grid.appendChild(noChar);

    for (const char of State.characters) {
        const card = document.createElement('div');
        card.className = `char-card${State.selectedCharacterId === char.id ? ' selected' : ''}`;
        const initial = char.name ? char.name[0].toUpperCase() : '?';
        const tags = Array.isArray(char.tags) ? char.tags.join(', ') : '';
        const gridHasAvatar = char.avatar && char.avatar !== 'null';
        const gridAvatarHtml = gridHasAvatar
            ? `<div class="char-avatar" style="background-image: url('${char.avatar}'); background-size: cover; background-position: center;"></div>`
            : `<div class="char-avatar">${initial}</div>`;
        card.innerHTML = `
            ${gridAvatarHtml}
            <div class="char-name">${escapeHtml(char.name)}</div>
            <div class="char-tags">${escapeHtml(tags)}</div>
        `;
        card.addEventListener('click', () => { State.selectedCharacterId = char.id; renderCharacterGrid(); });
        grid.appendChild(card);
    }
}

// ── Image attachments: see /static/ui/attachments.js ──

// ── Persona, lore and character library: see /static/ui/character-library.js ──

// ── Home search and Search Space: see /static/ui/home-search.js ──

// ── Helpers ──
function escapeHtml(str) {
    if (!str) return '';
    const div = document.createElement('div');
    div.textContent = str;
    return div.innerHTML;
}

function scrollToBottom(force) {
    const container = document.getElementById('messages-container');
    if (!container) return;
    // Only auto-scroll if user is near the bottom (within 150px) or forced
    const nearBottom = container.scrollHeight - container.scrollTop - container.clientHeight < 150;
    if (nearBottom || force) {
        requestAnimationFrame(() => { container.scrollTop = container.scrollHeight; });
    }
}

// "Jump to latest" button — appears when scrolled up
(function initJumpToLatest() {
    document.addEventListener('DOMContentLoaded', () => {
        const container = document.getElementById('messages-container');
        if (!container) return;

        const btn = document.createElement('button');
        btn.id = 'jump-to-latest';
        btn.className = 'hidden';
        btn.textContent = '↓ Latest';
        btn.addEventListener('click', () => scrollToBottom(true));
        container.parentElement.appendChild(btn);

        container.addEventListener('scroll', () => {
            const distFromBottom = container.scrollHeight - container.scrollTop - container.clientHeight;
            if (distFromBottom > 200) {
                btn.classList.remove('hidden');
            } else {
                btn.classList.add('hidden');
            }
        });
    });
})();

// Rewrite static localhost/127.0.0.1 hrefs to use whatever hostname the page
// was loaded from. Lets the settings server-links work over Tailscale without
// hardcoding the host's IP.
document.addEventListener('DOMContentLoaded', () => {
    document.querySelectorAll('a[href*="localhost"], a[href*="127.0.0.1"]').forEach(a => {
        try {
            const u = new URL(a.href);
            u.hostname = location.hostname;
            a.href = u.toString();
        } catch {}
    });
});

// ── Start ──
document.addEventListener('DOMContentLoaded', async () => {
    try { await init(); }
    catch (error) { showToast(error.detail || error.message || 'Could not open chat', 'error'); }
    finally { document.body.classList.remove('app-booting'); }
});
