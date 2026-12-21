/**
 * Loom — Notification bell and parallel-branch activity
 *
 * Extracted verbatim from static/chat.js (formerly lines 5134-5920); classic script, globals preserved.
 * Responsibilities: Notification list, dismissals, branch-activity polling, permission notices and dropdown rendering.
 * Depends on: State, API, switchToBranch (chat.js), showPermissionPrompt (chat/permissions.js)
 */

// ── Notifications (background generation landings + permission requests) ──

const _notifications = [];
const _BRANCH_ACTIVITY_SESSION_KEY = 'loom-branch-activity:v1';
const _NOTIFICATION_DISMISSALS_KEY = 'loom-notification-dismissals:v1';
function _notificationDismissalId(item) {
    return JSON.stringify([item.type, item.convId ?? null, item.requestId ?? item.id ?? null,
        item.id == null && item.requestId == null ? String(item.time || '') : null]);
}
function _readNotificationDismissals() {
    try { const value = JSON.parse(localStorage.getItem(_NOTIFICATION_DISMISSALS_KEY) || '[]'); return new Set(Array.isArray(value) ? value.filter(id => typeof id === 'string') : []); }
    catch { return new Set(); }
}
function _applyNotificationDismissals() {
    const dismissed = _readNotificationDismissals();
    for (let index = _notifications.length - 1; index >= 0; index--) {
        const item = _notifications[index];
        if (!(item.type === 'permission' && !item.resolved) && dismissed.has(_notificationDismissalId(item))) _notifications.splice(index, 1);
    }
}
function _shareNotificationDismissals() {
    const dismissed = _readNotificationDismissals();
    for (const item of _notifications) if (!(item.type === 'permission' && !item.resolved)) dismissed.add(_notificationDismissalId(item));
    try { localStorage.setItem(_NOTIFICATION_DISMISSALS_KEY, JSON.stringify([...dismissed].slice(-2048))); } catch {}
}
window.addEventListener('storage', event => {
    if (event.key !== _NOTIFICATION_DISMISSALS_KEY) return;
    _applyNotificationDismissals(); _persistBranchActivityNotifications(); _renderNotifBell(); _renderNotifDropdown();
});
let _parallelBranchActivity = [];
let _parallelActivityPollTimer = null;
let _parallelActivityRequestSeq = 0;

function _sameConvId(a, b) {
    if (a === undefined || a === null || b === undefined || b === null) return false;
    return String(a) === String(b);
}

function _parallelActivityEnabled() {
    const value = State.currentConv?.parallel_agents_enabled;
    return value === true || value === 1 || value === '1' || value === 'true';
}

function _restoreBranchActivityNotifications() {
    try {
        const saved = JSON.parse(sessionStorage.getItem(_BRANCH_ACTIVITY_SESSION_KEY) || '[]');
        if (!Array.isArray(saved)) return;
        for (const item of saved.slice(0, 50)) {
            if (!item || item.id == null || item.convId == null) continue;
            _notifications.push({
                ...item,
                type: 'branch',
                branchActivity: true,
                time: item.time ? new Date(item.time) : new Date(),
            });
        }
    } catch {
        // sessionStorage can be unavailable in privacy-restricted contexts.
    }
}

function _persistBranchActivityNotifications() {
    try {
        const saved = _notifications
            .filter(item => item.type === 'branch' && item.branchActivity)
            .slice(0, 50)
            .map(item => ({
                type: 'branch',
                branchActivity: true,
                id: item.id,
                convId: item.convId,
                convTitle: item.convTitle,
                parentId: item.parentId ?? null,
                preview: item.preview || '',
                time: item.time instanceof Date ? item.time.toISOString() : item.time,
            }));
        sessionStorage.setItem(_BRANCH_ACTIVITY_SESSION_KEY, JSON.stringify(saved));
    } catch {
        // The in-memory notification remains usable even if persistence fails.
    }
}

function _addBranchActivityNotification(notification) {
    const existing = _notifications.find(item =>
        item.type === 'branch'
        && item.branchActivity
        && _sameConvId(item.convId, notification.convId)
        && _sameMessageId(item.id, notification.id)
    );
    if (existing) Object.assign(existing, notification, { branchActivity: true });
    else _notifications.unshift({ ...notification, branchActivity: true });
    _persistBranchActivityNotifications();
    _renderNotifBell();
}

function markBranchActivitySeen(convId, messageIds) {
    const ids = new Set((Array.isArray(messageIds) ? messageIds : [messageIds])
        .filter(id => id != null)
        .map(String));
    if (!ids.size) return;
    const before = _notifications.length;
    for (let index = _notifications.length - 1; index >= 0; index--) {
        const item = _notifications[index];
        if (item.type === 'branch'
            && item.branchActivity
            && _sameConvId(item.convId, convId)
            && ids.has(String(item.id))) {
            _notifications.splice(index, 1);
        }
    }
    if (_notifications.length !== before) {
        _persistBranchActivityNotifications();
        _renderNotifBell();
    }
}

function _recomputeActivityBranchNames(treeData) {
    if (!Array.isArray(treeData) || typeof computeBranchNames !== 'function') return;
    const nodeMap = {};
    const childrenMap = {};
    const roots = [];
    for (const node of treeData) {
        nodeMap[node.id] = node;
        childrenMap[node.id] = [];
    }
    for (const node of treeData) {
        if (node.parent_id && nodeMap[node.parent_id]) childrenMap[node.parent_id].push(node.id);
        else roots.push(node.id);
    }
    State.branchNames = computeBranchNames(roots, nodeMap, childrenMap);
}

function _activityHarnessLabel(mode) {
    const labels = {
        claude: 'Claude Code', codex: 'Codex', gemini: 'Antigravity',
        goose: 'Goose', hermes: 'Hermes', dream: 'Dream',
        umans: 'Umans', openrouter: 'OpenRouter', local: 'Local',
    };
    return labels[String(mode || '').toLowerCase()] || String(mode || 'Agent');
}

function _activityBranchPath(messageId) {
    return State.branchNames?.[messageId] || `Message #${messageId}`;
}

function _activityElapsed(startedAt) {
    const seconds = Math.max(0, Math.floor((Date.now() - Number(startedAt || 0) * 1000) / 1000));
    if (seconds < 60) return `${seconds}s`;
    if (seconds < 3600) return `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
    return `${Math.floor(seconds / 3600)}h ${Math.floor((seconds % 3600) / 60)}m`;
}

async function refreshParallelBranchActivity() {
    const requestSeq = ++_parallelActivityRequestSeq;
    const convId = State.currentConvId;
    if (!convId || !_parallelActivityEnabled()) {
        _parallelBranchActivity = [];
        _renderNotifBell();
        if (!document.getElementById('notif-dropdown')?.classList.contains('hidden')) {
            _renderNotifDropdown();
        }
        return;
    }
    try {
        const [generationRows, queuedRows] = await Promise.all([
            API.get('/api/generations'),
            API.get(`/api/conversations/${convId}/generation-queue`),
        ]);
        if (requestSeq !== _parallelActivityRequestSeq || !_sameConvId(convId, State.currentConvId)) return;

        const active = (Array.isArray(generationRows) ? generationRows : [])
            .filter(row => _sameConvId(row.conv_id, convId));
        const waiting = (Array.isArray(queuedRows) ? queuedRows : [])
            .filter(row => row.status === 'queued' || row.status === 'paused');
        const messageIds = [
            ...active.map(row => row.draft_msg_id),
            ...waiting.map(row => row.user_msg_id),
        ].filter(id => id != null);
        if (messageIds.some(id => !State.branchNames?.[id])) {
            const treeData = await API.get(`/api/conversations/${convId}/tree`);
            if (requestSeq !== _parallelActivityRequestSeq || !_sameConvId(convId, State.currentConvId)) return;
            State.treeData = treeData;
            if (typeof markTreeDataFresh === 'function') markTreeDataFresh(convId);
            _recomputeActivityBranchNames(treeData);
        }

        _parallelBranchActivity = [
            ...active.map(row => {
                const awaitingPermission = _notifications.some(item =>
                    item.type === 'permission'
                    && !item.resolved
                    && _sameMessageId(item.draftMsgId, row.draft_msg_id)
                );
                return {
                    key: `active:${row.draft_msg_id}`,
                    convId,
                    messageId: row.draft_msg_id,
                    state: awaitingPermission ? 'permission' : 'looming',
                    stateLabel: awaitingPermission ? 'Permission' : 'Looming',
                    harness: _activityHarnessLabel(row.mode),
                    startedAt: Number(row.started_at || 0),
                };
            }),
            ...waiting.map(row => ({
                key: `${row.status}:${row.user_msg_id}`,
                convId,
                messageId: row.user_msg_id,
                state: row.status,
                stateLabel: row.status === 'paused' ? 'Paused' : 'Queued',
                harness: _activityHarnessLabel(State.currentConv?.mode),
                startedAt: Number(row.created_at || row.message_created_at || 0),
            })),
        ].sort((left, right) => right.startedAt - left.startedAt);
        _renderNotifBell();
        if (!document.getElementById('notif-dropdown')?.classList.contains('hidden')) {
            _renderNotifDropdown();
        }
    } catch (error) {
        console.warn('[ACTIVITY] Failed to refresh parallel branch activity:', error);
    }
}

function _stopParallelActivityPolling() {
    if (_parallelActivityPollTimer) clearInterval(_parallelActivityPollTimer);
    _parallelActivityPollTimer = null;
}

function _startParallelActivityPolling() {
    _stopParallelActivityPolling();
    refreshParallelBranchActivity();
    _parallelActivityPollTimer = setInterval(() => {
        const dropdown = document.getElementById('notif-dropdown');
        if (!dropdown || dropdown.classList.contains('hidden')) {
            _stopParallelActivityPolling();
            return;
        }
        refreshParallelBranchActivity();
    }, 3000);
}

function addInfoNotification(message, severity = 'info') {
    _notifications.unshift({ type: 'info', preview: String(message), severity, time: new Date() });
    const infos = _notifications.filter(n => n.type === 'info');
    for (const notice of infos.slice(50)) _notifications.splice(_notifications.indexOf(notice), 1);
    _renderNotifBell();
    if (!document.getElementById('notif-dropdown').classList.contains('hidden')) _renderNotifDropdown();
}

function showCopyLinkDialog(text) {
    const modal = document.createElement('div');
    modal.className = 'modal';
    modal.innerHTML = '<div class="modal-content" role="dialog" aria-modal="true" aria-label="Copy Canvas link"><h2>Copy Canvas link</h2><input type="text" readonly aria-label="Canvas link"><button type="button">Close</button></div>';
    const previous = document.activeElement;
    const close = () => { modal.remove(); previous?.focus(); };
    modal.querySelector('button').addEventListener('click', close);
    modal.addEventListener('keydown', event => {
        if (event.key === 'Escape') close();
        if (event.key === 'Tab') {
            event.preventDefault();
            (document.activeElement === modal.querySelector('input') ? modal.querySelector('button') : modal.querySelector('input')).focus();
        }
    });
    document.body.appendChild(modal);
    const input = modal.querySelector('input'); input.value = text; input.focus(); input.select();
}

function addNotification(message) {
    const preview = (message.content || '').replace(/[#*_`>\[\]]/g, '').trim();
    _addBranchActivityNotification({
        type: 'branch',
        branchActivity: true,
        id: message.id,
        convId: State.currentConvId,
        convTitle: State.currentConv?.title || 'Conversation',
        parentId: message.parent_id,
        preview: preview.slice(0, 120) + (preview.length > 120 ? '…' : ''),
        time: new Date(),
    });
}

function permissionSupportsAllowAll(toolName) {
    const name = String(toolName || '');
    return name !== 'ExitPlanMode' && name !== 'exit_plan_mode';
}

function _isSubagentNotification(n) {
    return !!(n && (n.agentRunId || n.agent_run_id || String(n.runId || '').startsWith('agent:')));
}

function _subagentRunForNotification(n) {
    const runId = String(n?.agentRunId || n?.agent_run_id || n?.runId || '').replace(/^agent:/, '');
    if (!runId) return null;
    return (State.agentRuns || []).find(r => String(r.run_id) === runId) || null;
}

function _convTitleForNotification(n) {
    if (!n?.convId) return '';
    const conv = (State.conversations || []).find(c => _sameConvId(c.id, n.convId));
    return conv?.title || `Conversation #${n.convId}`;
}

function addPermissionNotification(data) {
    // Replace the metadata notice when this page receives the owning prompt.
    const noticeIndex = _notifications.findIndex(n => n.type === 'permission-notice' && n.requestId === data.request_id);
    if (noticeIndex !== -1) _notifications.splice(noticeIndex, 1);
    // Don't duplicate — check if we already have this request_id
    if (_notifications.some(n => n.type === 'permission' && n.requestId === data.request_id)) return;
    _notifications.unshift({  // permissions go to the top
        type: 'permission',
        requestId: data.request_id,
        convId: data.conv_id || State.currentConvId,
        genId: data.gen_id,
        parentId: data.parent_id,
        draftMsgId: data.draft_msg_id,
        agentRunId: data.agent_run_id,
        runId: data.run_id,
        notificationReview: data.notification_review === true,
        toolName: data.tool_name || 'Unknown',
        toolInput: data.tool_input,
        approvalMethod: data.approval_method || '',
        inputSummary: data.agent_run_id ? String(data.input_summary || '') : (data.input_summary || '').substring(0, 200),
        riskLevel: data.risk_level || '',
        riskReason: data.risk_reason || '',
        rulePreview: data.rule_preview || '',
        pushRequest: data.push_request || data.tool_input?.push_request || null,
        supportsAllowAll: data.supports_allow_all !== false && permissionSupportsAllowAll(data.tool_name),
        resolved: false,
        time: new Date(),
    });
    _renderNotifBell();
    window.syncBrowserTabState?.();
    window.renderSubagentAttentionBar?.();
}

function resolvePermissionNotification(requestId, allowed, feedback = '', decisionSource = 'user') {
    window._markAgentPermissionResolved?.(requestId);
    const n = _notifications.find(n => n.type === 'permission' && n.requestId === requestId);
    if (n) {
        n.resolved = true;
        n.allowed = allowed;
        n.decisionSource = decisionSource;
        n.feedback = feedback || n.feedback || '';
        // Re-render if dropdown is visible
        const dropdown = document.getElementById('notif-dropdown');
        if (dropdown && !dropdown.classList.contains('hidden')) _renderNotifDropdown();
        window.syncBrowserTabState?.();
        window.renderSubagentAttentionBar?.();
        // Remove after a short delay
        setTimeout(() => {
            const idx = _notifications.indexOf(n);
            if (idx !== -1) _notifications.splice(idx, 1);
            _renderNotifBell();
            window.syncBrowserTabState?.();
            window.renderSubagentAttentionBar?.();
        }, 2000);
    }
}

function _renderNotifBell() {
    _applyNotificationDismissals();
    const bell = document.getElementById('notif-bell');
    const badge = document.getElementById('notif-badge');
    if (!bell) return;
    bell.classList.remove('hidden');
    const pendingPermItems = _notifications.filter(n => (n.type === 'permission' || n.type === 'permission-notice') && !n.resolved);
    const pendingPerms = pendingPermItems.length;
    const pendingSubagentPerms = pendingPermItems.filter(_isSubagentNotification).length;
    const pendingParentPerms = pendingPerms - pendingSubagentPerms;
    const total = _notifications.length;
    const activeCount = _parallelBranchActivity.length;
    bell.classList.toggle('notif-running', activeCount > 0);
    bell.classList.toggle('notif-has-subagent', pendingSubagentPerms > 0);
    bell.classList.toggle('notif-subagent-only', pendingSubagentPerms > 0 && pendingParentPerms === 0);
    if (total > 0) {
        badge.textContent = total;
        badge.classList.remove('hidden');
        bell.classList.add('notif-active');
        // Pulse the bell for pending permissions
        if (pendingPerms > 0) {
            bell.classList.add('notif-urgent');
            const parts = [];
            if (pendingParentPerms > 0) parts.push(`${pendingParentPerms} main`);
            if (pendingSubagentPerms > 0) parts.push(`${pendingSubagentPerms} subagent`);
            bell.title = `Notifications (${parts.join(', ')} pending approval)`;
        } else {
            bell.classList.remove('notif-urgent');
            bell.title = 'Notifications';
        }
    } else {
        badge.classList.add('hidden');
        bell.classList.remove('notif-active', 'notif-urgent', 'notif-has-subagent', 'notif-subagent-only');
        bell.title = 'Notifications';
    }
}

function _appendNotifSection(list, title, items, renderItem, className = '') {
    if (!items.length) return;
    const section = document.createElement('section');
    section.className = `notif-section ${className}`.trim();
    const heading = document.createElement('div');
    heading.className = 'notif-section-title';
    heading.innerHTML = `<span>${escapeHtml(title)}</span><span>${items.length}</span>`;
    section.appendChild(heading);
    for (const item of items) section.appendChild(renderItem(item));
    list.appendChild(section);
}

function _activityBranchUrl(convId, messageId) {
    const url = new URL(window.location.href);
    url.searchParams.set('conversation', String(convId));
    url.searchParams.set('branch', String(messageId));
    url.searchParams.delete('thread');
    url.searchParams.set('view', 'chat');
    return url.href;
}

async function _navigateToActivityBranch(convId, messageId) {
    const dropdown = document.getElementById('notif-dropdown');
    dropdown?.classList.add('hidden');
    _stopParallelActivityPolling();
    if (!_sameConvId(State.currentConvId, convId)) {
        State._skipLoadOnChat = true;
        await loadConversation(convId);
    }
    if (messageId != null) {
        await switchToBranch(messageId, messageId, { exact: true });
        markBranchActivitySeen(convId, [messageId]);
    }
    State._skipLoadOnChat = true;
    switchView('chat');
}

function _renderParallelActivityItem(activity) {
    const item = document.createElement('div');
    item.className = `notif-item parallel-activity-item activity-${activity.state}`;
    const path = _activityBranchPath(activity.messageId);
    const icon = activity.state === 'permission'
        ? '!'
        : (activity.state === 'paused' ? 'Ⅱ' : (activity.state === 'queued' ? '·' : '◌'));
    const elapsed = activity.startedAt ? _activityElapsed(activity.startedAt) : '';
    item.innerHTML =
        `<span class="parallel-activity-icon" aria-hidden="true">${icon}</span>` +
        `<span class="parallel-activity-main">` +
        `<span class="parallel-activity-path" title="${escapeHtml(path)}">${escapeHtml(path)}</span>` +
        `<span class="parallel-activity-meta">${escapeHtml(activity.harness)} · ${escapeHtml(activity.stateLabel)}` +
        (elapsed ? ` · ${escapeHtml(elapsed)}` : '') +
        `</span></span>` +
        `<button class="parallel-activity-popout" type="button" title="Open this branch in another Loom window">↗</button>`;
    item.addEventListener('click', () => _navigateToActivityBranch(activity.convId, activity.messageId));
    item.querySelector('.parallel-activity-popout')?.addEventListener('click', event => {
        event.stopPropagation();
        window.open(_activityBranchUrl(activity.convId, activity.messageId), '_blank', 'noopener');
    });
    return item;
}

async function _loadPermissionNoticeForReview(n, { showErrorToast = false } = {}) {
    if (!n || n.loadingReview || _resolvedPermissionNoticeIds.has(n.requestId)) return;
    n.loadingReview = true;
    try {
        const data = await API.get(`/api/notification-permissions/${encodeURIComponent(n.requestId)}`);
        if (!_notifications.includes(n) || _resolvedPermissionNoticeIds.has(n.requestId)) return;
        addPermissionNotification({...data, notification_review: true,
            agent_run_id: String(data.run_id || '').startsWith('agent:') ? data.run_id.slice(6) : undefined});
        if (!document.getElementById('notif-dropdown')?.classList.contains('hidden')) _renderNotifDropdown();
    } catch (error) {
        n.reviewLoadFailed = true;
        if (showErrorToast) showToast(error.detail || 'Could not load this permission request.', 'error');
        if (!document.getElementById('notif-dropdown')?.classList.contains('hidden')) _renderNotifDropdown();
    } finally {
        n.loadingReview = false;
    }
}

let _notificationRenderSignature = null;
function _renderNotifDropdown() {
    _applyNotificationDismissals();
    const dropdown = document.getElementById('notif-dropdown');
    const mobile = document.documentElement.classList.contains('true-mobile');
    const host = mobile ? document.body : document.getElementById('notif-bell-wrap');
    if (host && dropdown.parentElement !== host) host.appendChild(dropdown);
    const list = document.getElementById('notif-list');
    // Polling unchanged activity must not replace buttons during a touch gesture.
    // Background review loading and the live scope selection update without rebuilding cards.
    const signature = JSON.stringify([_notifications, _parallelBranchActivity],
        (key, value) => ['loadingReview', 'reviewLoadFailed', 'selectedGrantDir'].includes(key) ? undefined : value);
    if (signature === _notificationRenderSignature && list.childNodes.length) return;
    _notificationRenderSignature = signature;
    list.innerHTML = '';
    const permissionNotifications = _notifications.filter(item => item.type === 'permission' || item.type === 'permission-notice');
    const branchActivity = _notifications.filter(item => item.type === 'branch' && item.branchActivity);
    const otherNotifications = _notifications.filter(item =>
        item.type !== 'permission' && item.type !== 'permission-notice' && !(item.type === 'branch' && item.branchActivity));
    if (permissionNotifications.length === 0 && _parallelBranchActivity.length === 0 && branchActivity.length === 0 && otherNotifications.length === 0) {
        list.innerHTML = '<div class="notif-empty">No notifications</div>';
        return;
    }
    if (permissionNotifications.length) {
        const permSection = document.createElement('section');
        permSection.className = 'notif-section perm-activity-section';
        permSection.innerHTML = `<div class="notif-section-title"><span>Permission requests</span><span>${permissionNotifications.length}</span></div>`;
        for (const n of permissionNotifications) {
            if (n.type === 'permission') {
                permSection.appendChild(_renderPermissionNotifItem(n));
                continue;
            }
            const item = document.createElement('div');
            item.className = 'notif-item notif-permission';
            item.innerHTML = `<div class="notif-perm-header">Approval needed · Conversation #${escapeHtml(n.convId)}</div>
                <div class="notif-perm-summary">Review this request here, or open its originating page.</div>
                <button type="button" class="notif-perm-btn">Review in Admin</button>`;
            const review = document.createElement('button');
            review.type = 'button';
            review.className = 'notif-perm-btn';
            review.textContent = 'Review request';
            review.disabled = !!n.loadingReview;
            review.addEventListener('click', async event => {
                event.stopPropagation();
                review.disabled = true;
                n.reviewLoadFailed = false;
                await _loadPermissionNoticeForReview(n, { showErrorToast: true });
                review.disabled = false;
            });
            item.appendChild(review);
            item.querySelector('button').addEventListener('click', () => {
                const url = new URL(location.origin); url.port = '3002'; url.hash = 'activity';
                window.open(url.href, '_blank', 'noopener');
            });
            item.addEventListener('click', event => {
                if (event.target.closest('button')) return;
                _navigateToActivityBranch(n.convId, n.messageId);
            });
            const openConversation = document.createElement('button');
            openConversation.type = 'button';
            openConversation.className = 'notif-perm-btn';
            openConversation.textContent = 'Open conversation';
            openConversation.addEventListener('click', event => {
                event.stopPropagation();
                _navigateToActivityBranch(n.convId, n.messageId);
            });
            // Private Admin is not reachable through the portal; bell review is.
            if (typeof _loomRouteBase !== 'undefined' && _loomRouteBase === '/app/') item.querySelector('button').remove();
            if (!n.loadingReview && !n.reviewLoadFailed) void _loadPermissionNoticeForReview(n);
            const dismiss=document.createElement('button');
            item.appendChild(openConversation);
            dismiss.type='button';dismiss.className='notif-perm-btn';dismiss.textContent='Dismiss notification';
            dismiss.title='Hide this notice on this browser. The approval decision remains pending.';
            dismiss.addEventListener('click',event=>{event.stopPropagation();_dismissPermissionNotice(n.requestId);});
            item.appendChild(dismiss);
            permSection.appendChild(item);
        }
        list.appendChild(permSection);
    }
    _appendNotifSection(
        list,
        'Active branches',
        _parallelBranchActivity,
        _renderParallelActivityItem,
        'parallel-activity-section',
    );
    _appendNotifSection(list, 'New activity', branchActivity, _renderBranchNotifItem, 'new-activity-section');
    const regularContainer = document.createDocumentFragment();
    for (const n of otherNotifications) {
        if (n.type === 'info') {
            const item = document.createElement('div');
            item.className = 'notif-item notif-info';
            item.textContent = `${n.time.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'})} · ${n.preview}`;
            regularContainer.appendChild(item);
        } else if (n.type === 'workspace') {
            regularContainer.appendChild(_renderWorkspaceNotifItem(n));
        } else {
            regularContainer.appendChild(_renderBranchNotifItem(n));
        }
    }
    if (otherNotifications.length) {
        const regularSection = document.createElement('section');
        regularSection.className = 'notif-section';
        regularSection.innerHTML = '<div class="notif-section-title"><span>Notifications</span></div>';
        regularSection.appendChild(regularContainer);
        list.appendChild(regularSection);
    }
    // Clear all button at bottom
    if (_notifications.length) {
        const clearBtn = document.createElement('div');
        clearBtn.className = 'notif-clear-all';
        clearBtn.textContent = 'Clear notifications';
        clearBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            _shareNotificationDismissals();
            for (const notice of [..._notifications]) if (notice.type==='permission-notice') _dismissPermissionNotice(notice.requestId,false);
            const pending = _notifications.filter(n =>
                n.type === 'permission' && !n.resolved);
            _notifications.splice(0, _notifications.length, ...pending);
            _persistBranchActivityNotifications();
            _renderNotifBell();
            _renderNotifDropdown();
        });
        list.appendChild(clearBtn);
    }
}

function _renderBranchNotifItem(n) {
    const item = document.createElement('div');
    item.className = 'notif-item notif-branch' + (n.branchActivity ? ' notif-new-branch' : '');
    const timeStr = n.time.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    if (n.branchActivity) {
        const path = _sameConvId(n.convId, State.currentConvId)
            ? _activityBranchPath(n.id)
            : (n.convTitle || `Conversation ${n.convId}`);
        item.innerHTML =
            '<span class="notif-new-icon" aria-hidden="true">✦</span>' +
            '<span class="parallel-activity-main">' +
            `<span class="parallel-activity-path" title="${escapeHtml(path)}">${escapeHtml(path)}</span>` +
            `<span class="parallel-activity-meta">Completed · ${escapeHtml(timeStr)}</span>` +
            `<span class="notif-preview">${escapeHtml(n.preview || 'Response complete')}</span>` +
            '</span>' +
            '<button class="parallel-activity-popout" type="button" title="Open this branch in another Loom window">↗</button>';
        item.querySelector('.parallel-activity-popout')?.addEventListener('click', event => {
            event.stopPropagation();
            window.open(_activityBranchUrl(n.convId, n.id), '_blank', 'noopener');
        });
    } else {
        item.innerHTML = `<span class="notif-time">${timeStr}</span>`
            + `<span class="notif-preview">${escapeHtml(n.preview || '(empty)')}</span>`;
    }
    item.addEventListener('click', async () => {
        document.getElementById('notif-dropdown').classList.add('hidden');
        _stopParallelActivityPolling();
        const idx = _notifications.indexOf(n);
        if (idx !== -1) _notifications.splice(idx, 1);
        _persistBranchActivityNotifications();
        _renderNotifBell();
        if (!_sameConvId(State.currentConvId, n.convId)) {
            State._skipLoadOnChat = true;
            await loadConversation(n.convId);
        }
        if (n.branchActivity) await switchToBranch(n.id, n.id, { exact: true });
        else await switchToBranch(n.id);
        markBranchActivitySeen(n.convId, [n.id]);
        switchView('chat');
    });
    return item;
}

function _renderPermissionNotifItem(n, options = {}) {
    const isSubagent = _isSubagentNotification(n);
    const hideSourceBadge = !!options.hideSourceBadge;
    const hideSubagentContext = !!options.hideSubagentContext;
    const item = document.createElement('div');
    item.className = 'notif-item notif-permission'
        + (isSubagent ? ' notif-subagent-permission' : ' notif-parent-permission')
        + (n.resolved ? ' notif-resolved' : '');
    const timeStr = n.time.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    const sourceBadge = hideSourceBadge ? '' : (isSubagent
        ? `<span class="notif-perm-badge notif-perm-badge-subagent">&#x2691; Subagent</span>`
        : `<span class="notif-perm-badge notif-perm-badge-parent">! Main</span>`);
    const subagentRun = isSubagent ? _subagentRunForNotification(n) : null;
    const subagentTask = subagentRun?.task ? subagentRun.task.split('\n')[0].trim().slice(0, 110) : '';
    const crossConv = n.convId != null && !_sameConvId(n.convId, State.currentConvId);
    const crossConvTitle = crossConv ? _convTitleForNotification(n) : '';
    const subagentId = String(n.agentRunId || n.agent_run_id || n.runId || '').replace(/^agent:/, '').slice(0, 8);
    const subagentContext = hideSubagentContext
        ? ''
        : (isSubagent
            ? [crossConvTitle, subagentTask || (subagentId ? `Child ${subagentId}` : '')].filter(Boolean).join(' · ')
            : (crossConvTitle || ''));

    if (n.resolved) {
        item.innerHTML =
            `<span class="notif-time">${timeStr}</span>` +
            sourceBadge +
            `<span class="notif-perm-status ${n.allowed ? 'perm-allowed' : 'perm-denied'}">${n.decisionSource && n.decisionSource !== 'user' ? 'Ended' : (n.allowed ? 'Allowed' : 'Denied')}</span> ` +
            `<span class="notif-perm-tool">${escapeHtml(n.toolName)}</span>` +
            (n.feedback ? `<span class="notif-perm-feedback-sent">${escapeHtml(n.feedback)}</span>` : '');
        return item;
    }

    const isPlanNotif = n.toolName === 'ExitPlanMode' || n.toolName === 'exit_plan_mode';
    const isPushNotif = n.approvalMethod === 'loom_file_push' || n.toolName === 'PushFiles';
    if (isPlanNotif) {
        item.classList.add('notif-plan');
        item.innerHTML =
            `<div class="notif-perm-header">` +
            `<span class="notif-time">${timeStr}</span>` +
            sourceBadge +
            `<span class="notif-perm-tool">&#x1F9F5; Plan Ready</span>` +
            `</div>` +
            (subagentContext ? `<div class="notif-perm-summary notif-perm-subagent-context">${escapeHtml(subagentContext)}</div>` : '') +
            `<div class="notif-perm-footer">` +
            `<input class="permission-feedback-input notif-permission-feedback" type="text" maxlength="4000" placeholder="Optional note to the agent">` +
            `<div class="notif-perm-actions">` +
            `<button class="notif-perm-btn plan-approve" data-action="allow">Approve</button>` +
            `<button class="notif-perm-btn plan-revise" data-action="deny">Revise</button>` +
            `</div>` +
            `</div>`;
    } else if (isPushNotif) {
        const pushReq = n.pushRequest || {};
        const files = Array.isArray(pushReq.files) ? pushReq.files : [];
        const scopeOptions = Array.isArray(pushReq.grant_scope_options) ? pushReq.grant_scope_options : [];
        const defaultGrant = pushReq.default_grant_dir || scopeOptions[0] || '';
        const canAlways = n.supportsAllowAll !== false && scopeOptions.length > 0;
        const filesSummary = files.map(f =>
            `<div class="notif-push-file">${escapeHtml(f.source_rel || '')} &rarr; ${escapeHtml(f.destination || '')}` +
            ` <span class="push-file-badge ${f.will_overwrite ? 'is-overwrite' : 'is-new'}">${f.will_overwrite ? 'OVERWRITE' : 'NEW'}</span></div>`
        ).join('');
        const scopeSelectHtml = canAlways
            ? (scopeOptions.length > 1
                ? `<div class="notif-push-scope-wrap"><label>Save folder: <select class="notif-push-scope"></select></label></div>`
                : `<div class="notif-perm-summary">Allow always saves: ${escapeHtml(defaultGrant)}</div>`)
            : (n.rulePreview ? `<div class="notif-perm-summary">${escapeHtml(n.rulePreview)}</div>` : '');
        const allowAlwaysBtn = canAlways
            ? `<button class="notif-perm-btn allow-all" data-action="allow-all">Allow always</button>`
            : '';
        item.innerHTML =
            `<div class="notif-perm-header">` +
            `<span class="notif-time">${timeStr}</span>` +
            sourceBadge +
            `<span class="notif-perm-tool">File Push</span>` +
            `</div>` +
            (subagentContext ? `<div class="notif-perm-summary notif-perm-subagent-context">${escapeHtml(subagentContext)}</div>` : '') +
            (n.riskReason ? `<div class="notif-perm-summary notif-perm-risk">Warning: ${escapeHtml(n.riskReason)}</div>` : '') +
            `<div class="notif-perm-summary notif-perm-input-summary">${filesSummary || escapeHtml(n.inputSummary)}</div>` +
            scopeSelectHtml +
            `<div class="notif-perm-footer">` +
            `<input class="permission-feedback-input notif-permission-feedback" type="text" maxlength="4000" placeholder="Optional note to the agent">` +
            `<div class="notif-perm-actions">` +
            `<button class="notif-perm-btn allow" data-action="allow">Allow once</button>` +
            allowAlwaysBtn +
            `<button class="notif-perm-btn deny" data-action="deny">Deny</button>` +
            `</div>` +
            `</div>`;
        const scopeSelect = item.querySelector('.notif-push-scope');
        if (scopeSelect) {
            for (const opt of scopeOptions) scopeSelect.add(new Option(opt, opt));
            scopeSelect.value = scopeOptions.includes(n.selectedGrantDir) ? n.selectedGrantDir : defaultGrant;
            scopeSelect.addEventListener('click', e => e.stopPropagation());
            scopeSelect.addEventListener('change', () => { n.selectedGrantDir = scopeSelect.value; });
        }
    } else {
        const allowAllButton = n.supportsAllowAll === false
            ? ''
            : `<button class="notif-perm-btn allow-all" data-action="allow-all">Allow for Branch</button>`;
        item.innerHTML =
            `<div class="notif-perm-header">` +
            `<span class="notif-time">${timeStr}</span>` +
            sourceBadge +
            `<span class="notif-perm-tool">${escapeHtml(n.toolName)}</span>` +
            `</div>` +
            (n.approvalMethod ? `<div class="notif-perm-summary">${escapeHtml(n.approvalMethod)}</div>` : '') +
            (subagentContext ? `<div class="notif-perm-summary notif-perm-subagent-context">${escapeHtml(subagentContext)}</div>` : '') +
            (n.riskReason ? `<div class="notif-perm-summary notif-perm-risk">Warning: ${escapeHtml(n.riskReason)}</div>` : '') +
            (n.rulePreview ? `<div class="notif-perm-summary">Branch rule: ${escapeHtml(n.rulePreview)}</div>` : '') +
            `<div class="notif-perm-summary notif-perm-input-summary">${escapeHtml(n.inputSummary)}</div>` +
            (n.toolInput != null ? `<details class="agent-request-arguments"><summary>Exact arguments</summary><pre>${escapeHtml(typeof n.toolInput === 'string' ? n.toolInput : JSON.stringify(n.toolInput, null, 2))}</pre></details>` : '') +
            `<div class="notif-perm-footer">` +
            `<input class="permission-feedback-input notif-permission-feedback" type="text" maxlength="4000" placeholder="Optional note to the agent">` +
            `<div class="notif-perm-actions">` +
            `<button class="notif-perm-btn allow" data-action="allow">Allow</button>` +
            allowAllButton +
            `<button class="notif-perm-btn deny" data-action="deny">Deny</button>` +
            `</div>` +
            `</div>`;
    }

    const feedbackInput = item.querySelector('.permission-feedback-input');
    if (feedbackInput) {
        feedbackInput.value = n.feedbackDraft || '';
        feedbackInput.addEventListener('input', () => { n.feedbackDraft = feedbackInput.value; });
    }
    item.querySelectorAll('.notif-perm-btn').forEach(btn => {
        btn.disabled = !!n.answering;
        btn.addEventListener('click', async (e) => {
            e.stopPropagation();
            const action = btn.dataset.action;
            const allow = action === 'allow' || action === 'allow-all';
            const always = action === 'allow-all';
            const feedback = (item.querySelector('.permission-feedback-input')?.value || '').trim();
            const selectedGrantDir = isPushNotif && allow && always
                ? (item.querySelector('.notif-push-scope')?.value || n.pushRequest?.default_grant_dir || n.pushRequest?.grant_scope_options?.[0] || '')
                : '';
            if (n.notificationReview) {
                if (n.answering || n.resolved) return;
                n.answering = true;
                item.querySelectorAll('button').forEach(button => { button.disabled = true; });
                try {
                    const postBody = { conv_id: n.convId, run_id: n.runId, allow, always, feedback };
                    if (selectedGrantDir) postBody.grant_dir = selectedGrantDir;
                    const result = await API.post(`/api/notification-permissions/${encodeURIComponent(n.requestId)}`, postBody);
                    window._lastPermissionUiDismissAt = Date.now();
                    resolvePermissionNotification(n.requestId, result.allowed, feedback);
                    resolvePermissionPrompt(n.requestId, result.allowed, feedback);
                    _renderNotifBell();
                    window._checkCloseAttentionPanel?.();
                } catch (error) {
                    if (_resolvedPermissionNoticeIds.has(n.requestId)) {
                        resolvePermissionNotification(n.requestId, false, 'Request is no longer pending.', 'external');
                    }
                    showToast(error.detail || 'Could not answer this permission request.', 'error');
                } finally {
                    n.answering = false;
                    if (!n.resolved) item.querySelectorAll('button').forEach(button => { button.disabled = false; });
                    _renderNotifDropdown();
                }
                return;
            }
            if (!_sameConvId(n.convId, State.currentConvId)) {
                showToast('Open the owning conversation to answer this permission request.', 'error');
                return;
            }
            if (!State.ws || State.ws.readyState !== WebSocket.OPEN) {
                showToast('Disconnected: reconnect before responding to this request.', 'error');
                return;
            }
            if (State.ws && State.ws.readyState === WebSocket.OPEN) {
                const wsBody = {
                    action: 'permission_response',
                    request_id: n.requestId,
                    allow, always, feedback,
                };
                if (selectedGrantDir) wsBody.grant_dir = selectedGrantDir;
                State.ws.send(JSON.stringify(wsBody));
            }
            window._lastPermissionUiDismissAt = Date.now();
            n.resolved = true;
            n.allowed = allow;
            n.feedback = feedback;
            item.querySelectorAll('button').forEach(button => { button.disabled = true; });
            window._markAgentPermissionResolved?.(n.requestId);
            _scheduleAgentRender(true);
            _renderNotifDropdown();
            _renderNotifBell();
            // Also update the inline prompt if it exists
            resolvePermissionPrompt(n.requestId, allow, feedback);
            window._checkCloseAttentionPanel?.();
            window.syncBrowserTabState?.();
            window.renderSubagentAttentionBar?.();
            // If plan was approved, flip dropdown back to Act
            if (isPlanNotif && allow) {
                const permSel = document.getElementById('cc-permission-mode-inline');
                if (permSel) permSel.value = 'default';
            }
            // Auto-remove after delay
            setTimeout(() => {
                const idx = _notifications.indexOf(n);
                if (idx !== -1) _notifications.splice(idx, 1);
                _renderNotifBell();
                window.syncBrowserTabState?.();
                window.renderSubagentAttentionBar?.();
            }, 2000);
        });
    });

    // Click on the item body (not buttons) navigates to the conversation
    item.addEventListener('click', async (e) => {
        if (e.target.closest('.notif-perm-btn, .permission-feedback-input, .notif-push-scope, .notif-push-scope-wrap, details')) return;
        if (n.notificationReview) return;
        if (n.agentRunId) return; // Child review must not move the parent chat cursor.
        if (!_sameConvId(State.currentConvId, n.convId)) {
            State._skipLoadOnChat = true;
            await loadConversation(n.convId);
        }
        const targetId = n.draftMsgId || n.parentId;
        if (targetId != null) await switchToBranch(targetId, targetId, { exact: true });
        switchView('chat');
    });

    return item;
}

// Wire up bell + clear — called once from initInlineCCControls or on DOMContentLoaded
function _initNotifications() {
    const bell = document.getElementById('notif-bell');
    const dropdown = document.getElementById('notif-dropdown');
    if (!bell) return;
    _restoreBranchActivityNotifications();
    _renderNotifBell();
    bell.addEventListener('click', (e) => {
        e.stopPropagation();
        dropdown.classList.toggle('hidden');
        if (!dropdown.classList.contains('hidden')) {
            _renderNotifDropdown();
            _startParallelActivityPolling();
        } else {
            _stopParallelActivityPolling();
        }
    });
    document.getElementById('notif-refresh').addEventListener('click', (e) => {
        e.stopPropagation();
        const before = _notifications.length;
        _notifications.splice(0, _notifications.length, ..._notifications.filter(n => !(n.type === 'permission' && n.resolved)));
        if (_notifications.length !== before) {
            _persistBranchActivityNotifications();
            _renderNotifBell();
        }
        refreshParallelBranchActivity();
    });
    // Close dropdown on outside click
    document.addEventListener('click', (e) => {
        if (!dropdown.contains(e.target) && e.target !== bell) {
            dropdown.classList.add('hidden');
            _stopParallelActivityPolling();
        }
    });
}
