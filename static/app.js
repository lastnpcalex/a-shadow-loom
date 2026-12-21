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
            // Entering chat is an open, not a background refresh: show the leaf
            // even when the fetched window is taller than the viewport.
            loadMessages(State.currentConvId, {forceBottom: true});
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

// State.messages may hold only the newest window of a branch. The tree knows
// every ancestor, so the root and older fork points come from it.
function branchPathFromRoot() {
    const messages = State.messages || [];
    if (!messages.length || !State.treeData) return messages;
    const nodeMap = {};
    for (const node of State.treeData) nodeMap[node.id] = node;
    const ancestors = [];
    let walker = nodeMap[messages[0].parent_id];
    while (walker && ancestors.length < 100000) {
        ancestors.push(walker);
        walker = walker.parent_id ? nodeMap[walker.parent_id] : null;
    }
    return ancestors.reverse().concat(messages);
}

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

    const path = branchPathFromRoot();

    // Root
    if (path.length > 0) {
        const rootMsg = path[0];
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
        for (const msg of path) {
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

let _loadingBlackholeStop = window._bootBrailleStop || null;
let _loadingHideTimeout = null;

function showLoading(text) {
    if (_loadingHideTimeout) {
        clearTimeout(_loadingHideTimeout);
        _loadingHideTimeout = null;
    }
    let overlay = document.getElementById('loading-overlay');
    if (!overlay) {
        overlay = document.createElement('div');
        overlay.id = 'loading-overlay';
        document.body.appendChild(overlay);
    }
    // index.html ships the splash so it shows before any script runs. Later calls only
    // change the message, so the art keeps running and the box keeps its size.
    if (!overlay.querySelector('.loading-splash')) {
        overlay.innerHTML = `<div class="loading-splash" role="status" aria-live="polite">
        <canvas class="loading-blackhole" aria-hidden="true"></canvas>
        <div class="loading-splash-text"></div>
    </div>`;
    }
    overlay.querySelector('.loading-splash-text').textContent = text || 'Loading Loom...';
    overlay.classList.remove('hidden');
    if (!document.body.classList.contains('app-booting')) {
        window.LoomBlackhole?.pause?.();
        window.EXOScene?.pause?.();
    }
    // One shared braille renderer paints the same art Studio previews, tinted
    // with the current braille palette instead of the GIF's baked colours.
    if (!_loadingBlackholeStop) {
        const art = overlay.querySelector('.loading-blackhole');
        _loadingBlackholeStop = art instanceof HTMLCanvasElement && window.BrailleLoader
            ? window.BrailleLoader.attach(art,
                () => window.EXOAppearance?.snapshot?.() || {})
            : null;
    }
}
// Resolves after the browser has painted the frame that is current now.
function nextPaint() {
    return new Promise(resolve => requestAnimationFrame(() => setTimeout(resolve, 0)));
}
function hideLoading() {
    const overlay = document.getElementById('loading-overlay');
    if (overlay) overlay.classList.add('hidden');
    if (_loadingHideTimeout) clearTimeout(_loadingHideTimeout);
    _loadingHideTimeout = setTimeout(() => {
        _loadingHideTimeout = null;
        if (overlay && overlay.classList.contains('hidden')) {
            _loadingBlackholeStop?.();
            _loadingBlackholeStop = null;
            window.LoomBlackhole?.resume?.();
            window.EXOScene?.resume?.();
        }
    }, 250);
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
function closeModal(id) {
    if (id === 'modal-settings') window.EXOAppearance?.revert();
    document.getElementById(id).classList.add('hidden');
}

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
        if (!document.getElementById('studio-editor')?.open && !localStorage.getItem('exo-appearance-v1') && window.EXOAppearance) {
            // Do not persist this bootstrap default: the per-Loom server copy
            // (or the migrating browser copy) wins as soon as it is fetched.
            window.EXOAppearance.apply({...window.EXOAppearance.snapshot(), theme: instance.theme,
                color: instance.theme === 'studio' ? 'slate' : instance.theme === 'exoloom' ? 'reference' : 'original',
                ambience: instance.theme === 'studio' ? 'braille' : 'flat', floor: instance.theme === 'exoloom'}, false);
        }
    } catch (_) {}
}

async function init() {
    initTrueMobileViewport();
    // Order: the splash paints first, then the Exoloom scene starts, then the data
    // loads. Each step names what it is loading in the splash text.
    showLoading('Loading Loom...');
    await nextPaint();
    // The data requests run while the scene loads, so only the scene step waits for it.
    const dataRequests = Promise.all([
        API.get('/api/characters'),
        API.get('/api/conversations'),
        API.get('/api/config'),
        API.get('/api/personas'),
        API.get('/api/lore'),
    ]);
    dataRequests.catch(() => {}); // Failures surface where the data is awaited below.
    if (document.documentElement.dataset.loomTheme === 'exoloom' && window.EXOScene) {
        // The scene's textures and the stall they cause happen under this named step.
        // The step ends when the scene reports ready, or after 8 seconds.
        showLoading('Loading the 3D background...');
        await nextPaint();
        window.EXOScene.release?.();
        await window.EXOScene.whenReady?.(8000);
    } else {
        window.EXOScene?.release?.();
    }
    showLoading('Loading characters, conversations and settings...');
    try {
        const [chars, convs, cfg, personas, lore] = await dataRequests;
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
    showLoading('Loading the model picker...');
    await nextPaint();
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
    showLoading(options.newThread ? 'Starting a new thread...' : 'Loading conversation...');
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
        API.get(`/api/conversations/${convId}/agent-runs?paged=1&limit=30&offset=0`).catch(() => []),
    ]);
    if (!loadIsCurrent()) return;

    State.currentConv = conv;
    if (typeof syncBrowserTabIdentity === 'function') syncBrowserTabIdentity();
    State.treeData = treeData;
    if (typeof markTreeDataFresh === 'function') markTreeDataFresh(convId);
    State.bookmarks = bookmarks || [];
    State.branchPins = branchPins || [];
    if (typeof hydrateAgentRunsSnapshot === 'function') {
        hydrateAgentRunsSnapshot(agentRuns, { convId });
    } else {
        State.agentRuns = Array.isArray(agentRuns) ? agentRuns : (agentRuns?.runs || []);
    }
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
    // A thread is fetched as a window: about one screen plus a buffer. Older
    // history is paged in as the reader scrolls (see fetchOlderBranchPage).
    State.branchHasOlder = false;
    State.branchTail = VIRTUAL_SCROLL.reloadTail;
    if (leaf) {
        const pathById = {};
        for (const node of treeData) pathById[node.id] = node;
        let depth = 0;
        let walker = pathById[leaf.id];
        while (walker && depth < 10000) {
            depth += 1;
            walker = walker.parent_id ? pathById[walker.parent_id] : null;
        }
        State.branchTotal = depth;
    } else {
        State.branchTotal = 0;
    }
    if (leaf) {
        const initialWindow = Math.min(State.branchTotal, VIRTUAL_SCROLL.reloadTail);
        showLoading(State.branchTotal > initialWindow
            ? `Loading conversation... newest ${initialWindow} of ${State.branchTotal} messages (older on scroll)`
            : `Loading conversation... ${State.branchTotal} message${State.branchTotal === 1 ? '' : 's'}`);
        await nextPaint();
        await selectServerLoomCursor(convId, leaf.id, treeData);
        if (!loadIsCurrent()) return;
        const branchPayload = await API.get(
            `/api/conversations/${convId}/branch/${leaf.id}?tail=${State.branchTail}&meta=1`);
        if (!loadIsCurrent()) return;
        State.messages = branchPayload.messages || [];
        State.branchHasOlder = !!branchPayload.truncated;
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

    // If only a linear conversation (no forks), go straight to chat (O(N) check for large workspaces)
    const seenParents = new Set();
    let hasForks = false;
    for (const n of treeData) {
        const key = n.parent_id == null ? '__root__' : n.parent_id;
        if (seenParents.has(key)) { hasForks = true; break; }
        seenParents.add(key);
    }

    if (options.newThread || options.view === 'chat') {
        State._skipLoadOnChat = true;
        switchView('chat');
    } else if (hasForks) {
        switchView('tree');
        if (typeof renderTree === 'function') renderTree();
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

// ── Cascading harness/model picker: see /static/ui/model-cascade.js ──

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
// Canonical catalog (every launchable selector) and the user's curated view of
// it. Pickers render the view; route resolution and saved selections use the
// catalog, so curation can never reroute or invalidate a choice.
let _ccModelsCache = null;
let _ccPickerGroups = null;
let _ccDropdownPopulateSeq = 0;
let _ccLocalModelState = {models: [], loaded: null};
async function populateCCModelDropdowns(selectedValue) {
    const populateSeq = ++_ccDropdownPopulateSeq;
    // Revalidate the registry whenever a picker is populated. Tabs commonly stay
    // open across a Loom host reload; a lifetime-only cache otherwise hides newly
    // added provider models until the whole browser tab is hard-refreshed.
    try {
        let picker;
        try {
            picker = await API.get('/api/model-picker');
            // The first browser carrying old local choices can adopt them once.
            // A revision conflict means another editor won; never overwrite it.
            if (picker.legacy_order) {
                const order = localStorage.getItem('exo-picker-order');
                const providers = localStorage.getItem('exo-picker-benchmark-providers');
                if (['custom', 'benchmark'].includes(order) || ['true', 'false'].includes(providers)) {
                    const preferences = {...picker.preferences};
                    if (['custom', 'benchmark'].includes(order)) preferences.order = order;
                    if (['true', 'false'].includes(providers)) preferences.benchmark_providers = providers === 'true';
                    const migrated = await fetch('/api/model-picker', {
                        method: 'PUT', headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({revision: picker.revision, preferences}),
                    });
                    if (migrated.ok) picker = await migrated.json();
                    else if (migrated.status === 409) picker = await API.get('/api/model-picker');
                }
            }
        } catch (error) {
            // A host from before curation, or a failing preference read, must
            // not stop the catalog itself from loading.
            if (error.status !== 404) console.warn('[Models] Picker preferences unavailable:', error.message);
            picker = {catalog: await API.get('/api/cc-models'), groups: null};
        }
        if (populateSeq !== _ccDropdownPopulateSeq) return;
        _ccModelsCache = picker.catalog;
        _ccPickerGroups = picker.groups
            ? {catalog: picker.catalog, groups: picker.groups, preferences: picker.preferences}
            : null;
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

/** Picker groups after user curation; the full catalog before it has loaded.
 * A curated view is valid only for the exact catalog it was projected from:
 * if anything replaces the catalog, show it uncurated rather than stale. */
function pickerModelGroups() {
    if (_ccPickerGroups && _ccPickerGroups.catalog === _ccModelsCache) return _ccPickerGroups.groups;
    return _ccModelsCache || [];
}

function _pickerPreferences() {
    return _ccPickerGroups && _ccPickerGroups.catalog === _ccModelsCache
        ? _ccPickerGroups.preferences : null;
}

/** Option text for one projected row: the user's custom label and note win. */
function _modelOptionText(model) {
    return model.note ? `${model.label} — ${model.note}` : model.label;
}

// ── Artificial Analysis order and the Pareto frontier ──
// The Pareto extension owns the numbers (AA index, traffic-weighted $/M and
// frontier status per model+effort). Main proxies it at /api/model-benchmarks,
// so this works over Tailscale and silently keeps the custom order when the
// extension is stopped. Ordering is opt-in: pruning and grouping stay in
// Settings → Customize….
const _BENCHMARK_TTL_MS = 60000;
const _BENCHMARK_MAX_AGE_MS = 30 * 60000;
const _BENCHMARK_EFFORT_SUFFIX = /-(minimal|low|medium|high|xhigh|max)$/;
let _benchmarkCache = null;
let _benchmarkFetchedAt = 0;
let _benchmarkPending = null;
let _ccRenderArgs = null;

function _benchmarkOrderActive() {
    return _pickerPreferences()?.order === 'benchmark';
}

/** One key for catalog values and frontier ids: gemini:gemini-4-argon-high and
 * codex-gpt-6.1-sol must meet gpt-6.1-sol-max and gemini-4-argon-high. */
function _benchKey(value) {
    return String(value || '')
        .toLowerCase()
        .replace(/\[1m\]/g, '')
        .split(':').pop()
        .split('/').pop()
        .replace(/^codex-/, '')
        .replace(/[._]/g, '-')
        .replace(/-+/g, '-')
        .replace(/^-|-$/g, '');
}

function _benchmarkIndex() {
    if (!_benchmarkCache || !_benchmarkCache.available) return null;
    if (_benchmarkCache.index) return _benchmarkCache.index;
    const index = {byId: new Map(), byBase: new Map(), byEffort: new Map()};
    for (const row of _benchmarkCache.rows || []) {
        const key = _benchKey(row.id);
        index.byId.set(key, row);
        const base = _benchKey(row.base || row.id);
        const effort = row.effort || '';
        if (effort) index.byEffort.set(`${base}@${effort}`, row);
        const prior = index.byBase.get(base);
        // A real row beats a fallback twin; otherwise the stronger score wins.
        if (!prior
            || (prior.variant === 'fallback' && row.variant !== 'fallback')
            || (prior.variant === row.variant && Number(row.aa) > Number(prior.aa))) {
            index.byBase.set(base, row);
        }
    }
    _benchmarkCache.index = index;
    return index;
}

/** The frontier row that measures this catalog entry at the active effort. */
function _benchmarkFor(model, index, effort) {
    if (!index || !model) return null;
    const key = _benchKey(model.value);
    const direct = index.byId.get(key);
    const selectedEffort = model.effort || effort;
    if (selectedEffort && index.byEffort.has(`${key}@${selectedEffort}`)) {
        return index.byEffort.get(`${key}@${selectedEffort}`);
    }
    if (direct) return direct;
    const base = index.byBase.get(key);
    return base && (!selectedEffort || !base.effort || base.effort === selectedEffort) ? base : null;
}

function _pickerEffort(selectId = 'cc-model-inline') {
    const effortId = {'cc-model-inline': 'cc-effort-inline', 'cc-model': 'cc-effort',
        'cfg-cc-model': 'cfg-cc-effort'}[selectId];
    const sel = document.getElementById(effortId || 'cc-effort-inline');
    return sel ? String(sel.value || '') : '';
}

function _showBenchmarkProviders() {
    return _pickerPreferences()?.benchmark_providers !== false;
}

/** A separate score-ranked list of routable model+effort presets. The regular
 * list remains in its original order; curation still controls visible routes. */
function _benchmarkPickerGroups(groups, index) {
    if (!index) return groups;
    // Prefer provider labels over the old Pareto showcase's effort-specific labels.
    const models = new Map();
    for (const group of [...groups].sort((a, b) => Number(a.group === 'Pareto') - Number(b.group === 'Pareto'))) {
        for (const model of group.models) if (!models.has(model.value)) models.set(model.value, model);
    }
    const entries = new Map();
    for (const model of models.values()) {
        const key = _benchKey(model.value);
        const fixedEffort = key.match(_BENCHMARK_EFFORT_SUFFIX)?.[1];
        for (const row of index.byId.values()) {
            const base = _benchKey(row.base || row.id);
            if (key !== _benchKey(row.id) && key !== base
                && !(fixedEffort === row.effort && key.replace(_BENCHMARK_EFFORT_SUFFIX, '') === base)) continue;
            if (row.effort && !fixedEffort) {
                if (!_supportsEffortValue(model.value)) continue;
                if (row.effort === 'max' && !_allowsMaxEffortValue(model.value)) continue;
                if (row.effort === 'xhigh' && !_allowsXhighEffortValue(model.value)) continue;
            }
            const entryKey = `${model.value}@${row.effort || ''}`;
            const prior = entries.get(entryKey);
            if (prior && (prior.benchmark.variant !== 'fallback' || row.variant === 'fallback')) continue;
            entries.set(entryKey, {...model, effort: row.effort || model.effort, benchmark: row});
        }
    }
    const ranked = [...entries.values()].sort((a, b) => Number(b.benchmark.aa) - Number(a.benchmark.aa));
    // Never leave a benchmark-only picker empty when the extension/catalog is unavailable.
    if (!ranked.length) return groups;
    const regular = _showBenchmarkProviders() ? groups.filter(group => group.group !== 'Pareto') : [];
    return [{group: 'Benchmark', models: ranked}, ...regular];
}

/** "★ Claude Opus 5.5 — xhigh · 58 · $5.68/M" (★ marks the Pareto frontier). */
function _benchmarkOptionText(model, row) {
    const base = `${row.status === 'frontier' ? '★ ' : ''}${_modelOptionText(model)}`;
    const score = Number(row.aa);
    const cost = Number(row.cost);
    const marks = [];
    if (row.effort) marks.push(row.effort);
    if (Number.isFinite(score)) marks.push(score.toFixed(0));
    if (Number.isFinite(cost)) marks.push(`$${cost.toFixed(2)}/M`);
    return marks.length ? `${base} — ${marks.join(' · ')}` : base;
}

async function _refreshModelBenchmarks() {
    const now = Date.now();
    if (_benchmarkCache && now - _benchmarkFetchedAt < _BENCHMARK_TTL_MS) return _benchmarkCache;
    if (_benchmarkPending) return _benchmarkPending;
    _benchmarkPending = (async () => {
        try {
            const data = await API.get('/api/model-benchmarks');
            if (data && data.available !== false) {
                _benchmarkCache = data;
                _benchmarkFetchedAt = Date.now();
            } else if (!_benchmarkCache
                || Date.now() - _benchmarkFetchedAt > _BENCHMARK_MAX_AGE_MS
                || data?.disabled) {
                _benchmarkCache = {available: false, disabled: Boolean(data?.disabled), rows: []};
            }
            return _benchmarkCache;
        } catch (error) {
            if (!_benchmarkCache) _benchmarkCache = {available: false, rows: []};
            return _benchmarkCache;
        } finally {
            _benchmarkPending = null;
        }
    })();
    return _benchmarkPending;
}

function _syncPickerOrderButton() {
    const button = document.getElementById('btn-picker-order');
    if (!button) return;
    const active = _benchmarkOrderActive();
    const available = Boolean(_benchmarkCache?.available && _benchmarkCache.rows?.length);
    const disabled = Boolean(_benchmarkCache?.disabled);
    button.textContent = !active ? 'Order: custom'
        : available ? (_benchmarkCache.stale ? 'Order: benchmark (cached)' : 'Order: benchmark')
        : disabled ? 'Order: Pareto off'
        : _benchmarkCache ? 'Order: benchmark unavailable' : 'Order: loading benchmarks…';
    button.classList.toggle('active', active);
    button.setAttribute('aria-pressed', active ? 'true' : 'false');
    button.title = active
        ? available ? 'Benchmarked model and effort presets first, highest score first; ★ marks the Pareto frontier'
            : disabled ? 'Pareto Frontier example extension is disabled in Admin → Extensions.'
            : 'Benchmark data is unavailable. Your custom order is currently shown; click to use custom order.'
        : 'Your custom order from Customize… (click for Artificial Analysis order)';
    const state = document.getElementById('model-picker-order-state');
    if (state) state.textContent = !active ? 'Keep your section and model order'
        : available ? (_benchmarkCache.stale ? 'Cached benchmark list first · each entry sets its effort' : 'Benchmark list first · each entry sets its effort')
        : disabled ? 'Pareto Frontier extension is disabled in Admin → Extensions'
        : _benchmarkCache ? 'Benchmark data unavailable · using your model order' : 'Loading benchmark scores…';
}

async function _savePickerOrder(order) {
    try {
        const view = await API.get('/api/model-picker');
        const response = await fetch('/api/model-picker', {
            method: 'PUT', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({revision: view.revision, preferences: {...view.preferences, order}}),
        });
        if (!response.ok) throw new Error(response.status === 409 ? 'Settings changed in another editor; try again.' : `HTTP ${response.status}`);
        if (order === 'benchmark') {
            for (const id of Object.keys(MODEL_PICKER_SLOTS || {})) {
                const el = document.getElementById(id);
                if (el) {
                    el.dataset.activeHarness = '';
                    delete el.dataset.userHarness;
                    delete el.dataset.activeHarnessConvId;
                    delete el.dataset.userPicked;
                }
            }
        }
        await populateCCModelDropdowns();
        _syncPickerOrderButton();
    } catch (error) {
        showToast('Could not save model order: ' + error.message, 'error');
    }
}

document.addEventListener('click', event => {
    const button = event.target && event.target.closest && event.target.closest('#btn-picker-order');
    if (!button) return;
    void _savePickerOrder(_benchmarkOrderActive() ? 'custom' : 'benchmark');
});

document.addEventListener('visibilitychange', () => {
    if (!document.hidden) void populateCCModelDropdowns();
});

document.addEventListener('change', event => {
    // Re-rank when the effort changes: the frontier is scored per effort.
    if (!_benchmarkOrderActive()) return;
    if (!/cc-effort/.test((event.target && event.target.id) || '')) return;
    void populateCCModelDropdowns();
});

// ── Provider quota on the model pickers ──
// The 5-hour and weekly caps are temporary: they reset, so a model that is out
// of quota right now still belongs in the list. These markers decorate the
// rendered rows only — permanent hiding stays in Settings → Customize….
const _PROVIDER_USAGE_TTL_MS = 60000;
// A provider refuses a turn well before a window reads a literal 100%:
// the reported remaining fraction is rounded, and a fraction of a percent
// cannot serve a request. Treat that as spent instead of inviting a
// round trip that comes back 'limit reached'.
const _PROVIDER_USAGE_FULL_PERCENT = 99.5;
let _providerUsageCache = null;
let _providerUsageFetchedAt = 0;
let _providerUsagePending = null;

function _usageWindowShort(window) {
    if (window.window_minutes === 300) return '5h';
    if (window.window_minutes === 10080) return 'week';
    const label = String(window.label || 'quota').replace(/^[^:]*:\s*/, '').trim();
    return label.toLowerCase() || 'quota';
}

function _usageResetText(window) {
    if (!window.resets_at) return '';
    const when = new Date(window.resets_at * 1000);
    if (Number.isNaN(when.getTime())) return '';
    return window.window_minutes === 10080
        ? when.toLocaleDateString([], {month: 'short', day: 'numeric'})
        : when.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
}

// Only subscription-metered harnesses map to quota windows; local, umans, and OpenRouter do not.
const _QUOTA_PROVIDER_BY_HARNESS = {
    claude: 'claude',
    codex: 'codex',
    gemini: 'antigravity',
};

/** Quota windows that gate one catalog entry. Local and pay-per-use backends
 * (llama, umans, OpenRouter credits) have no subscription window, so they get none. */
function _usageWindowsForModel(model, snapshot) {
    const harness = model?.harness || '';
    const value = String(model?.value || '');
    const provider = _QUOTA_PROVIDER_BY_HARNESS[harness];
    if (!provider) return [];
    const entry = (snapshot?.providers || []).find(item => item.provider === provider);
    if (!entry || entry.status === 'unavailable') return [];
    const windows = entry.windows || [];
    if (harness !== 'gemini') return windows;
    // Antigravity meters the Gemini pools apart from the Claude/GPT pool it proxies.
    const label = String(model.label || model.catalog_label || value).toLowerCase();
    const thirdParty = /^gemini:(claude|gpt)/i.test(value);
    return windows.filter(window => {
        if (window.pool_label) {
            const pool = String(window.pool_label).toLowerCase().replace(/\s+models?$/, '');
            return Boolean(pool) && label.includes(pool);
        }
        if (window.pool === 'third_party') return thirdParty;
        if (window.pool === 'google') return !thirdParty;
        // Older observations carry no pool identity: treat them as the general
        // pool so a legacy row cannot gate a different provider's models.
        return !thirdParty;
    });
}

function _applyUsageToOption(option, model, snapshot) {
    if (option.dataset.usageBase === undefined) option.dataset.usageBase = option.textContent;
    const base = option.dataset.usageBase;
    const clear = () => {
        option.textContent = base;
        option.disabled = false;
        option.style.removeProperty('color');
        delete option.dataset.usage;
        option.removeAttribute('title');
    };
    const windows = _usageWindowsForModel(model, snapshot);
    if (!windows.length) { clear(); return; }
    const now = Date.now() / 1000;
    // An expired window has already reset; a stale observation must not gate it.
    const live = windows.filter(window => !window.resets_at || window.resets_at > now);
    const worst = live.reduce((worst, window) =>
        (window.used_percent > (worst?.used_percent ?? -1) ? window : worst), null);
    // Only a spent window is marked. The grey row is the whole signal: no percentage
    // or warning text is written into the list.
    if (!worst || worst.used_percent < _PROVIDER_USAGE_FULL_PERCENT) { clear(); return; }
    const short = _usageWindowShort(worst);
    const reset = _usageResetText(worst);
    // Keep a saved route reachable: disabling the live selection would wedge
    // the control while the window runs down.
    option.disabled = !option.selected;
    // A stylesheet colour on <option> (e.g. #cc-inline-controls select option) beats
    // the browser's disabled grey, and the Studio theme forces !important colours,
    // so the grey is set inline and marked important.
    option.style.setProperty('color', 'var(--text-muted)', 'important');
    option.dataset.usage = 'full';
    option.title = `${short} quota is used up${reset ? `; resets ${reset}` : ''}. Temporary — the model returns when the window resets.`;
}

/** Re-apply quota markers to the rendered pickers from the cached snapshot. */
function _decorateModelUsage() {
    const snapshot = _providerUsageCache;
    if (!snapshot) return;
    const index = new Map();
    for (const group of (_ccModelsCache || [])) {
        for (const model of (group.models || [])) index.set(model.value, model);
    }
    for (const id of ['cc-model-inline', 'cc-model', 'cfg-cc-model', 'workspace-new-model']) {
        const select = document.getElementById(id);
        if (!select) continue;
        for (const option of Array.from(select.options)) {
            const model = index.get(option.value);
            if (model) _applyUsageToOption(option, model, snapshot);
        }
        if (typeof _decorateHarnessUsage === 'function') _decorateHarnessUsage(id, snapshot);
    }
}

async function _refreshProviderUsage() {
    if (_providerUsagePending) return _providerUsagePending;
    if (_providerUsageCache && Date.now() - _providerUsageFetchedAt < _PROVIDER_USAGE_TTL_MS) return;
    _providerUsagePending = API.get('/api/provider-usage')
        .then(snapshot => {
            if (!snapshot || !Array.isArray(snapshot.providers)) return;
            _providerUsageCache = snapshot;
            _providerUsageFetchedAt = Date.now();
            _decorateModelUsage();
        })
        .catch(() => {})
        .finally(() => { _providerUsagePending = null; });
    return _providerUsagePending;
}

function _populateSelectGroups(sel, groups) {
    sel.innerHTML = '';
    for (const group of groups) {
        const og = document.createElement('optgroup');
        og.label = group.group || group.label || 'Models';
        for (const m of group.models || []) {
            const opt = document.createElement('option');
            opt.value = m.value;
            const benchRow = m.benchmark;
            if (benchRow) opt.dataset.benchmark = benchRow.status;
            opt.textContent = benchRow
                ? _benchmarkOptionText(m, benchRow)
                : _modelOptionText(m);
            if (m.effort) opt.dataset.effort = m.effort;
            if (m.catalog_label) opt.title = `Catalog name: ${m.catalog_label}`;
            og.appendChild(opt);
        }
        sel.appendChild(og);
    }
}

function _renderCCModelDropdowns(selectedValue, llamaModels = [], loadedModel = null) {
    // Remembered so an async re-rank (benchmark numbers arriving late)
    // can repaint with the same local-model context.
    _ccRenderArgs = {selectedValue, llamaModels, loadedModel};
    const selects = ['cc-model-inline', 'cc-model', 'cfg-cc-model'];
    const benchIndex = _benchmarkOrderActive() ? _benchmarkIndex() : null;
    const regularGroups = pickerModelGroups();
    const groups = _benchmarkPickerGroups(regularGroups, benchIndex);
    const benchmarkOnly = groups !== regularGroups && !_showBenchmarkProviders();
    const curated = !!_pickerPreferences()?.curated;
    const buckets = _buildCascadeBuckets(groups, llamaModels, {benchmarkOnly, curated});
    const allOptions = buckets.flatMap(b => b.rawEntries.map(e => e.model));
    const hasSelector = (val) => !!val && buckets.some(b =>
        b.models.some(entry => _cascadeEntryMatchesSelector(entry, val)));

    for (const id of selects) {
        const sel = document.getElementById(id);
        if (!sel) continue;
        let prev = selectedValue || sel.value;
        let fallbackBucket = null;

        const isApi = _ccModelsCache.some(group => group.models.some(m => m.value === prev));
        if (prev && _isUmansValue(prev) && !isApi && !hasSelector(prev)) {
            fallbackBucket = {
                id: 'fallback:umans',
                label: 'Deprecated Umans AI',
                isShowcase: false,
                order: 99,
                rawEntries: [],
                models: [{
                    kind: 'single',
                    value: prev,
                    logicalKey: _logicalModelKey(prev),
                    subgroup: '',
                    model: {value: prev, label: `${prev} (legacy)`},
                }],
            };
        }
        if (prev && !fallbackBucket) {
            let isListed = hasSelector(prev);
            const effortMissing = benchmarkOnly && _supportsEffortValue(prev)
                && !buckets.some(b => b.id === 'benchmark' && b.models.some(m =>
                    m.value === prev && (!m.model?.effort || m.model.effort === _pickerEffort(id))));
            const hiddenCurrent = (!isListed || effortMissing) && _ccModelsCache.flatMap(group => group.models)
                .find(m => m.value === prev);
            if (hiddenCurrent) {
                // Hiding is presentation, not revocation: keep the exact saved
                // route selected rather than mapping it to a visible sibling.
                const preferences = _pickerPreferences();
                const label = preferences?.labels?.[prev];
                const note = preferences?.notes?.[prev];
                fallbackBucket = {
                    id: 'fallback:hidden',
                    label: effortMissing ? 'Current selection (unbenchmarked effort)' : 'Current selection (hidden)',
                    isShowcase: false,
                    order: 99,
                    rawEntries: [{model: hiddenCurrent, subgroup: ''}],
                    models: [{
                        kind: 'single',
                        value: prev,
                        logicalKey: _logicalModelKey(prev),
                        subgroup: '',
                        model: {
                            ...hiddenCurrent,
                            label: label || hiddenCurrent.label,
                            ...(label ? {catalog_label: hiddenCurrent.label} : {}),
                            ...(note ? {note} : {}),
                        },
                    }],
                };
                isListed = true;
            }
            const previousMode = EXOModelRegistry.resolve(prev).mode;
            if (!isListed && previousMode === 'local' && loadedModel
                && prev.replace(/@llama-server$/i, '').toLowerCase() === loadedModel.toLowerCase()) {
                prev = loadedModel;
                isListed = true;
            }
            if (!isListed && previousMode) {
                const previousRoute = EXOModelRegistry.resolve(prev);
                const match = allOptions.find(opt => {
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
                fallbackBucket = {
                    id: 'fallback:saved',
                    label: 'Saved selection',
                    isShowcase: false,
                    order: 99,
                    rawEntries: [],
                    models: [{
                        kind: 'single',
                        value: prev,
                        logicalKey: _logicalModelKey(prev),
                        subgroup: '',
                        model: {value: prev, label: `${prev} (not in discovered list)`},
                    }],
                };
            }
        }
        const convHarnessMismatch = id === 'cc-model-inline'
            && State.currentConv?.id != null
            && Boolean(sel.dataset.activeHarnessConvId)
            && String(State.currentConv.id) !== String(sel.dataset.activeHarnessConvId);
        const preferredHarness = convHarnessMismatch ? '' : (sel.dataset.userHarness || '');
        const convHasModel = id === 'cc-model-inline' ? Boolean(State.currentConv?.cc_model) : false;
        const explicitSelection = Boolean(selectedValue || convHasModel || sel.dataset.userPicked === '1');
        _syncCascadeSlot(id, {
            buckets,
            selectedValue: prev,
            preferredEffort: _pickerEffort(id) || 'high',
            preferredHarness,
            fallbackBucket,
            preferBenchmark: _benchmarkOrderActive() && groups !== regularGroups,
            explicitSelection,
        });
        // Temporary caps annotate the rows; curation stays in the editor.
        _decorateModelUsage();
        void _refreshProviderUsage();
        if (_benchmarkOrderActive()) {
            _syncPickerOrderButton();
            if (!_benchmarkIndex()) {
                void _refreshModelBenchmarks().then(cache => {
                    _syncPickerOrderButton();
                    if (!cache || !cache.available) return;
                    const args = _ccRenderArgs || {};
                    const anyUserPicked = ['cc-model-inline', 'cc-model', 'cfg-cc-model']
                        .some(pid => document.getElementById(pid)?.dataset?.userPicked === '1');
                    _renderCCModelDropdowns(anyUserPicked ? undefined : args.selectedValue,
                                            args.llamaModels || [],
                                            args.loadedModel || null);
                });
            }
        }
    }
    if (typeof _syncWorkspaceNewModelOptions === 'function') {
        _syncWorkspaceNewModelOptions();
    }
}

// ── Setup Event Listeners ──
function openFoldersView() {
    renderConversationList();
    renderHomeCharacters();
    renderHomePersonas();
    renderHomeLore();
    switchView('home');
}

function setupEventListeners() {
    if (typeof _initModelCascadeControls === 'function') _initModelCascadeControls();
    // Brand text is non-clickable; diamond opens ExoHome chat while Forest controls open folders.
    document.getElementById('btn-folders').addEventListener('click', () => openExoHomeChat());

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
            if (typeof renderTree === 'function') renderTree();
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
    document.getElementById('btn-create-conv').addEventListener('click', () => {
        createConversation().catch(error => showToast(error.detail || error.message || 'Could not create the conversation', 'error'));
    });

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
        if (sel) sel.dataset.userPicked = '1';
        const effortSel = document.getElementById('cc-effort');
        const presetEffort = _presetEffortForModel(sel);
        if (presetEffort && effortSel) {
            effortSel.value = presetEffort;
        }
        const model = sel ? sel.value : '';
        if (typeof _syncCascadeModPills === 'function') _syncCascadeModPills('cc-model');
        if (typeof _rememberHarnessModel === 'function') _rememberHarnessModel(sel?.dataset?.activeHarness, model);
        const effortGroup = document.getElementById('cc-effort-group');
        if (!_modelHasEffortControl(model, sel)) {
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
            const prevModel = sel.value;
            _syncMatchingModelOption(sel, effortSel.value);
            if (typeof _syncCascadeModPills === 'function') _syncCascadeModPills('cc-model');
            if (sel.value !== prevModel) {
                const effortGroup = document.getElementById('cc-effort-group');
                if (!_modelHasEffortControl(sel.value, sel)) {
                    effortGroup?.classList.add('hidden');
                } else {
                    effortGroup?.classList.remove('hidden');
                    _syncEffortOptionsForModel('cc-effort', sel.value);
                }
            }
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
    const pushGrantsGroupEl = document.getElementById('cfg-push-grants-group');
    if (pushGrantsGroupEl) permissionsSection.appendChild(pushGrantsGroupEl);
    permissionsSection.appendChild(document.getElementById('cfg-parallel-agents-group'));
    const profileDescriptions = {
        strict: 'Allow workspace reads. Ask before edits and commands.',
        balanced: 'Allow workspace reads and edits. Ask before commands.',
        trusted: 'Allow workspace reads, edits, and commands. Ask for external paths, sensitive access, network actions, and unknown requests.',
        trust_review: 'Full Trust * allows bridged requests, plan mode, and Edit/Write operations automatically while saving pre-write recovery copies silently, and reviews recognized destructive operations and unbacked deletes. Unrecognized destructive scripts can pass.',
    };
    function updateProfileDescription() {
        const select = document.getElementById('cfg-permission-profile');
        const suffix = select.value === 'trust_review'
            ? ' Native safeguards and role restrictions still apply.'
            : ' Native safeguards and role restrictions still apply. File preservation reviews always require a one-time decision.';
        document.getElementById('cfg-permission-profile-hint').textContent =
            (profileDescriptions[select.value] || profileDescriptions.balanced) + suffix;
    }
    document.getElementById('cfg-permission-profile').addEventListener('change', updateProfileDescription);
    const adminSettingsUrl = new URL(location.origin);
    adminSettingsUrl.port = '3002'; adminSettingsUrl.hash = 'settings';
    document.getElementById('settings-admin-link').href = adminSettingsUrl.href;
    document.getElementById('settings-admin-link').hidden = _loomRouteBase === '/app/';

    function _renderPushGrantRow(grantsHost, convId, grant) {
        const row = document.createElement('div');
        row.className = 'permission-rule-row push-grant-row';
        const text = document.createElement('span');
        text.className = 'permission-rule-description';
        const labelPart = grant.label ? `${grant.label} · ` : '';
        text.textContent = `${labelPart}${grant.destination_dir} (incl. subfolders)`;
        const revoke = document.createElement('button');
        revoke.type = 'button';
        revoke.className = 'btn-mini';
        revoke.textContent = 'Revoke';
        revoke.addEventListener('click', async () => {
            revoke.disabled = true;
            try {
                await API.del(`/api/conversations/${convId}/push-grants/${encodeURIComponent(grant.id)}`);
                row.remove();
                if (!grantsHost.querySelector('.push-grant-row')) {
                    grantsHost.textContent = 'No persistent push destinations for this workspace.';
                }
            } catch (e) {
                revoke.disabled = false;
                showToast('Could not revoke push destination: ' + (e.detail || e.message || e), 'error');
            }
        });
        row.append(text, revoke);
        grantsHost.appendChild(row);
    }

    function _loadWorkspacePushGrants(conv, settingsSeq) {
        const grantsHost = document.getElementById('cfg-push-grants');
        const elevatedBadge = document.getElementById('cfg-push-elevated-badge');
        if (!grantsHost) return;
        if (elevatedBadge) elevatedBadge.classList.add('hidden');
        if (!conv || conv.mode === 'weave') {
            grantsHost.textContent = '';
            return;
        }
        const convId = conv.id;
        grantsHost.textContent = 'Loading push destinations…';
        API.get(`/api/conversations/${convId}/push-grants`).then(result => {
            if (settingsSeq !== _settingsLoadSeq || String(State.currentConvId) !== String(convId)) return;
            if (elevatedBadge) elevatedBadge.classList.toggle('hidden', !result.elevated);
            const grants = Array.isArray(result.grants) ? result.grants : [];
            grantsHost.textContent = grants.length ? '' : 'No persistent push destinations for this workspace.';
            for (const grant of grants) {
                _renderPushGrantRow(grantsHost, convId, grant);
            }
        }).catch(() => {
            if (settingsSeq === _settingsLoadSeq) {
                grantsHost.textContent = 'Could not load push destinations; existing grants have not changed.';
            }
        });
    }

    const addPushGrantBtn = document.getElementById('btn-add-push-grant');
    if (addPushGrantBtn) {
        addPushGrantBtn.addEventListener('click', async () => {
            const conv = State.currentConv;
            if (!conv || conv.mode === 'weave') return;
            const pathInput = document.getElementById('cfg-push-grant-path');
            const labelInput = document.getElementById('cfg-push-grant-label');
            const grantsHost = document.getElementById('cfg-push-grants');
            const destinationDir = (pathInput?.value || '').trim();
            const label = (labelInput?.value || '').trim();
            if (!destinationDir) {
                showToast('Enter an absolute destination folder path.', 'error');
                return;
            }
            addPushGrantBtn.disabled = true;
            try {
                const grant = await API.post(`/api/conversations/${conv.id}/push-grants`, {
                    destination_dir: destinationDir,
                    label,
                });
                if (pathInput) pathInput.value = '';
                if (labelInput) labelInput.value = '';
                if (grantsHost) {
                    if (!grantsHost.querySelector('.push-grant-row')) {
                        grantsHost.textContent = '';
                        _renderPushGrantRow(grantsHost, conv.id, grant);
                    } else {
                        _loadWorkspacePushGrants(conv, _settingsLoadSeq);
                    }
                }
                showToast('Saved workspace push destination.');
            } catch (e) {
                showToast('Could not save push destination: ' + (e.detail || e.message || e), 'error');
            } finally {
                addPushGrantBtn.disabled = false;
            }
        });
    }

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
        const pushGrantsGroup = document.getElementById('cfg-push-grants-group');
        if (pushGrantsGroup) pushGrantsGroup.classList.toggle('hidden', !conv || conv.mode === 'weave');
        _loadWorkspacePushGrants(conv, settingsSeq);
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
        const cfgInitSel = document.getElementById('cfg-cc-model');
        if (cfgInitSel) {
            cfgInitSel.dataset.activeHarness = '';
            delete cfgInitSel.dataset.userHarness;
            delete cfgInitSel.dataset.userPicked;
        }
        const settingsJobs = await Promise.allSettled([
            conv?.mode === 'weave' && window.WeaveSettings ? window.WeaveSettings.load(conv) : Promise.resolve(),
            _populateWeaveModelDropdown(document.getElementById('cfg-braid-model'), localModel, false, false, true),
            _populateWeaveModelDropdown(document.getElementById('cfg-weave-model'), localModel),
            populateCCModelDropdowns(_selectedCCModelForBranch(conv) || 'sonnet'),
        ]);
        if (settingsSeq !== _settingsLoadSeq) return;
        if (_retiredHarnessMode(conv)) {
            // Opening settings is not authorization to migrate a historical session.
            const hRepl = document.getElementById('cfg-cc-harness');
            hRepl?.insertAdjacentHTML('afterbegin', '<option value="" disabled>Choose a replacement…</option>');
            if (hRepl) hRepl.value = '';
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
        const cfgVariantEffort = _geminiEffortVariants(cfgModelValue, cfgModelSelect)
            .find(item => item.value === cfgModelValue)?.effort;
        if (cfgVariantEffort) document.getElementById('cfg-cc-effort').value = cfgVariantEffort;
        document.getElementById('cfg-cc-effort-group')?.classList.toggle('hidden', !_modelHasEffortControl(cfgModelValue, cfgModelSelect));
        _syncEffortOptionsForModel('cfg-cc-effort', cfgModelValue);
        document.querySelectorAll('#modal-settings input, #modal-settings select, #modal-settings textarea').forEach(el => {
            // WeaveSettings.load has already resolved per-control capability.
            if (!el.closest('#weave-controls')) el.disabled = false;
        });
        document.querySelectorAll('#modal-settings .btn-mini').forEach(el => {
            el.disabled = false;
        });
        if (typeof _syncCascadeModPills === 'function') _syncCascadeModPills('cfg-cc-model');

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
            group.querySelectorAll('select, input, textarea, button.model-mod-pill').forEach(c => {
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

    // Curated picker editor: see /static/ui/model-picker-editor.js
    document.getElementById('btn-customize-cc-models')?.addEventListener('click', openModelPickerEditor);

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
            // Repopulating reads the refreshed catalog and the curated view together.
            await populateCCModelDropdowns(selected);

            showToast(_modelDiscoveryRefreshMessage(data));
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
        if (window.EXOAppearance?.snapshot) {
            window.EXOAppearance.preview({...window.EXOAppearance.snapshot(), blackhole: e.target.checked});
        }
    });

    // The per-Loom appearance copy can arrive after this settings page is
    // built; keep the checkbox honest without another save loop.
    document.addEventListener('loom-appearance-change', event => {
        const box = document.getElementById('cfg-blackhole');
        if (box && event.detail?.settings) box.checked = event.detail.settings.blackhole !== false;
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
        if (sel) sel.dataset.userPicked = '1';
        const effortSel = document.getElementById('cfg-cc-effort');
        const presetEffort = _presetEffortForModel(sel);
        if (presetEffort && effortSel) {
            effortSel.value = presetEffort;
        }
        const v = sel ? sel.value : '';
        if (typeof _syncCascadeModPills === 'function') _syncCascadeModPills('cfg-cc-model');
        if (typeof _rememberHarnessModel === 'function') _rememberHarnessModel(sel?.dataset?.activeHarness, v);
        document.getElementById('cfg-cc-effort-group').classList.toggle('hidden', !_modelHasEffortControl(v, sel));
        _syncEffortOptionsForModel('cfg-cc-effort', v);
    });
    document.getElementById('cfg-cc-effort')?.addEventListener('change', () => {
        const sel = document.getElementById('cfg-cc-model');
        const effortSel = document.getElementById('cfg-cc-effort');
        if (sel && effortSel) {
            const prevModel = sel.value;
            _syncMatchingModelOption(sel, effortSel.value);
            if (typeof _syncCascadeModPills === 'function') _syncCascadeModPills('cfg-cc-model');
            if (sel.value !== prevModel) {
                document.getElementById('cfg-cc-effort-group')?.classList.toggle('hidden', !_modelHasEffortControl(sel.value, sel));
                _syncEffortOptionsForModel('cfg-cc-effort', sel.value);
            }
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
                    if (typeof selectCascadeModel === 'function') {
                        const cfgSel = document.getElementById('cfg-cc-model');
                        selectCascadeModel('cc-model-inline', updates.cc_model, {
                            preferredHarness: cfgSel?.dataset?.userHarness || '',
                        });
                    } else {
                        const s = document.getElementById('cc-model-inline');
                        if (s) s.value = updates.cc_model;
                    }
                }
                if (updates.cc_effort) { const s = document.getElementById('cc-effort-inline'); if (s) s.value = updates.cc_effort; }
                if (updates.local_model) { const s = document.getElementById('weave-model-inline'); if (s) s.value = updates.local_model; }
                if (typeof renderConversationList === 'function') renderConversationList();
                if (typeof renderMessages === 'function') renderMessages();
                await updateInlineCCControls(conv);
            }
        }
        if (window.EXOAppearance?.isDirty()) {
            const appearance = window.EXOAppearance;
            const draft = appearance.snapshot();
            await appearance.saveNow(draft);
            appearance.commit(draft);
        }
        return true;
    }

    document.getElementById('btn-save-settings').addEventListener('click', async () => {
        const button = document.getElementById('btn-save-settings');
        button.disabled = true;
        try {
            const saved = await _saveSettingsFromPanel();
            if (!saved) return;
            closeModal('modal-settings');
            _stopServerLightPolling();
            showToast('Settings saved');
        } catch (error) {
            const message = 'Could not save settings: ' + (error.detail || error.message || error);
            const status = document.getElementById('settings-loading-status');
            status.textContent = message;
            status.classList.remove('hidden');
            showToast(message, 'error');
        } finally {
            button.disabled = document.getElementById('modal-settings').dataset.loading === '1';
        }
    });
    // Close modals
    document.querySelectorAll('[data-close-modal]').forEach(btn => {
        btn.addEventListener('click', () => {
            const m = btn.closest('.modal');
            closeModal(m.id);
            if (m.id === 'modal-settings') _stopServerLightPolling();
        });
    });
    document.querySelectorAll('.modal-backdrop').forEach(bd => {
        bd.addEventListener('click', () => {
            const m = bd.closest('.modal');
            if (m && m.id === 'modal-new-conv') {
                resetNewConversationMinimalFields({ resetModel: true });
            }
            closeModal(m.id);
            if (m.id === 'modal-settings') _stopServerLightPolling();
        });
    });

    // Send message
    document.getElementById('btn-send').addEventListener('click', sendMessage);
    if (typeof initCodexGoalControls === 'function') initCodexGoalControls();

    document.getElementById('user-input').addEventListener('keydown', (e) => {
        // Shift+Enter sends on every device, including ones classed as mobile: a touch
        // laptop can still have a keyboard. Plain Enter keeps the default newline.
        if (e.key === 'Enter' && e.shiftKey && !e.isComposing) {
            e.preventDefault();
            sendMessage();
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

    const treeForest = document.getElementById('btn-tree-forest');
    if (treeForest) {
        treeForest.addEventListener('click', () => openFoldersView());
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
    clone.style.maxHeight = 'none';
    clone.style.width = ta.offsetWidth + 'px';
    clone.value = ta.value;
    ta.parentNode.appendChild(clone);
    // The composer starts at one line and grows to four; longer text scrolls inside it.
    const cs = getComputedStyle(ta);
    const lineH = parseFloat(cs.lineHeight) || 21;
    const padY = (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0);
    const minH = Math.ceil(lineH + padY);
    const maxH = Math.ceil(4 * lineH + padY);
    const contentH = clone.scrollHeight;
    const newH = Math.max(minH, Math.min(contentH, maxH));
    const needsScroll = contentH > maxH;
    const mc = document.getElementById('messages-container');
    const wasNearBottom = mc && (mc.scrollHeight - mc.scrollTop - mc.clientHeight < 120);
    clone.remove();
    ta.style.height = newH + 'px';
    ta.style.overflowY = needsScroll ? 'auto' : 'hidden';
    delete ta.dataset.resizeWhenVisible;
    if (wasNearBottom && mc) {
        mc.scrollTop = mc.scrollHeight;
    }
}
window.autoResizeTextarea = autoResizeTextarea;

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
        requestAnimationFrame(() => {
            if (!force) {
                container.scrollTop = container.scrollHeight;
                return;
            }
            // A forced jump (open, "jump to latest") must land immediately:
            // #messages-container uses smooth scrolling, and animating through
            // a whole long thread both feels wrong and races layout checks.
            const previous = container.style.scrollBehavior;
            container.style.scrollBehavior = 'auto';
            container.scrollTop = container.scrollHeight;
            void container.offsetHeight;
            container.style.scrollBehavior = previous;
        });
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
    finally { document.body.classList.remove('app-booting'); hideLoading(); }
});
