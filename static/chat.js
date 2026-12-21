/**
 * Loom — Chat rendering, WebSocket, image upload, streaming, branch nav (Mycelial Swarm UI: see /static/chat/mycelial.js)
 */

// ── Image Path Helper ──

function parseImagePaths(imagePath) {
    if (!imagePath) return [];
    if (typeof imagePath === 'object' && Array.isArray(imagePath)) return imagePath;
    // Try JSON array
    try {
        const parsed = JSON.parse(imagePath);
        if (Array.isArray(parsed)) return parsed;
    } catch {}
    // Single path string
    return [imagePath];
}

// ── WebSocket ──

let _wsReconnectDelay = 2000;
let _wsReconnectTimer = null;
let _disconnectedRecoveryTimer = null;
let _disconnectedHistoryCheck = {key: null, at: 0, settled: false};
let _disconnectedRunObservation = null;
let _transportReportWindow = {minute: -1, count: 0, pending: 0};

function _reportPublicSocket(socket, stage, event = {}) {
    if (location.hostname !== 'portal.example.invalid' || !/^[a-f0-9]{32}$/.test(socket._transportTrace || '')
        || !['open', 'error', 'close'].includes(stage)) return;
    socket._transportReported ||= new Set();
    if (socket._transportReported.has(stage)) return;
    socket._transportReported.add(stage);
    const minute = Math.floor(Date.now() / 60000);
    if (_transportReportWindow.minute !== minute) {
        _transportReportWindow.minute = minute; _transportReportWindow.count = 0;
    }
    if (_transportReportWindow.count >= 12 || _transportReportWindow.pending >= 2) return;
    _transportReportWindow.count++; _transportReportWindow.pending++;
    const boundedTime = value => Math.min(86400000, Math.max(0, Math.floor(value)));
    const report = {trace: socket._transportTrace, stage, opened: socket._openedAt != null,
        code: Number.isInteger(event.code) && event.code >= 0 && event.code <= 4999 ? event.code : 0,
        clean: event.wasClean === true,
        elapsed_ms: boundedTime(Date.now() - socket._transportStartedAt),
        idle_ms: boundedTime(Date.now() - (socket._lastActivity || socket._transportStartedAt))};
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 3000);
    // The browser supplies existing cookies. Never read or export credentials,
    // URLs, close reasons, event bodies, message contents, or exception text.
    void fetch('/api/transport-report', {method:'POST', mode:'same-origin',
        headers:{'Content-Type':'application/json'}, body:JSON.stringify(report),
        signal:controller.signal, cache:'no-store'})
        .catch(() => {}).finally(() => {clearTimeout(timeout); _transportReportWindow.pending--;});
}

function _showConnectionStatus(text = '', {retry = false, observation = null} = {}) {
    const send = document.getElementById('btn-send');
    if (!send) return;
    // Retry mechanics must not erase fresher server information about this
    // exact view/run. This bounded cache controls presentation only.
    if (observation) _disconnectedRunObservation = {...observation, text, at: Date.now()};
    else if (!retry) _disconnectedRunObservation = null;
    const seen = _disconnectedRunObservation;
    const age = seen ? Date.now() - seen.at : Infinity;
    if (retry && seen && age >= 0 && age < 10000
        && _sendOwnerIsCurrent(seen.owner)
        && State.loomCursor?.thread_id === seen.threadId
        && State._followingGenId === seen.runId
        && State._followingDraftMsgId === seen.draftId) text = seen.text;
    const previous = send.dataset.connectionStatus;
    if (text) {
        send.dataset.connectionStatus = text;
        send.title = text;
        if (State.isStreaming) showGenStatus(text, true);
    } else {
        delete send.dataset.connectionStatus;
        send.title = 'Send message';
        // Only clear the transport notice; a newer provider status owns its
        // own lifecycle text. Idle reconnects never create another status row.
        const inline = streamingDiv?.querySelector('.turn-lifecycle-text');
        if (previous && inline?.textContent === previous) hideGenStatus();
    }
}

// Browsers report a handshake rejected for an expired session as an ordinary
// 1006 close, indistinguishable from a network drop. The socket's own 4401
// close and an authoritative HTTP 401 therefore both end in this one state.
function _markSocketAuthExpired(ws) {
    if (!ws || ws._authExpired) return;
    ws._authExpired = true;
    _showConnectionStatus('Sign-in expired. Reload to sign in; your draft is saved.');
    if (_wsReconnectTimer) { clearTimeout(_wsReconnectTimer); _wsReconnectTimer = null; }
    if (typeof saveComposerDraft === 'function') saveComposerDraft();
    State.isStreaming = false;
    document.getElementById('btn-send').disabled = false;
    removeStreamingMessage();
    showGenStatus('Sign-in expired. Reload this page to sign in; your draft is saved.', true);
    showToast('Sign-in expired. Reload this page to continue.', 'warning');
}

async function _recoverDisconnectedMessages(signal) {
    const convId = State.currentConvId;
    const threadId = State.loomCursor?.thread_id;
    const draftId = State._followingDraftMsgId;
    const runId = State._followingGenId;
    const owner = {convId, conversationSeq: _conversationLoadRequestSeq,
        branchSeq: State._branchSwitchSeq || 0,
        navigationEpoch: typeof _workspaceNavigationEpoch === 'undefined' ? 0 : _workspaceNavigationEpoch};
    const stillApplicable = () => _sendOwnerIsCurrent(owner)
        && State._followingGenId === runId && State.loomCursor?.thread_id === threadId
        && State._followingDraftMsgId === draftId
        && State.ws?.readyState !== WebSocket.OPEN && !State.ws?._authExpired;
    const read = async url => {
        const response = await fetch(url, {signal, cache: 'no-store'});
        if (!response.ok) throw await apiError(response, 'GET', url);
        return response.json();
    };
    try {
        const [cursor, active] = await Promise.all([
            read(`/api/conversations/${convId}/cursor/${encodeURIComponent(_loomClientInstanceId)}`),
            read('/api/generations'),
        ]);
        if (!stillApplicable()) return;
        // Active-run metadata has no transcript. Never download/re-render the
        // history repeatedly merely to discover that a tracked turn is still running.
        const running = active.some(run => _sameConvId(run.conv_id, convId)
            && (draftId != null ? _sameMessageId(run.draft_msg_id, draftId)
                : threadId != null && String(run.loom_thread_id) === String(threadId)));
        _showConnectionStatus(running
            ? 'Live updates disconnected. A turn is running in this thread.'
            : 'Live updates disconnected. Checking saved replies.',
            {observation: {owner, threadId, runId, draftId}});
        if (running) return;
        const key = `${convId}/${cursor.cursor_id}/${cursor.revision}/${cursor.leaf_message_id}/${runId}`;
        if (_disconnectedHistoryCheck.key === key
            && (_disconnectedHistoryCheck.settled || Date.now() - _disconnectedHistoryCheck.at < 15000)) return;
        _disconnectedHistoryCheck = {key, at: Date.now(), settled: false};
        const recovered = await _recoverIdleMessages({requireTerminal: true, transportIndependent: true, signal});
        if (recovered && _sendOwnerIsCurrent(owner) && !State.isStreaming && _disconnectedHistoryCheck.key === key) {
            const settledCursor = State.loomCursor;
            _disconnectedHistoryCheck.key = `${convId}/${settledCursor?.cursor_id}/${settledCursor?.revision}/${settledCursor?.leaf_message_id}/${State._followingGenId}`;
            _disconnectedHistoryCheck.settled = true;
        }
    } catch (error) {
        // Both metadata and history can fail after reconnect, sign-in expiry,
        // or navigation. Only the original view/run may display that failure.
        if (!stillApplicable()) return;
        if (error?.status === 401) {
            _markSocketAuthExpired(State.ws);
            return;
        }
        _showConnectionStatus('Live updates disconnected. Server status unavailable.');
        if (error.name !== 'AbortError') console.warn('[Recovery] Status check unavailable');
    }
}

function _scheduleDisconnectedRecovery() {
    if (_disconnectedRecoveryTimer != null) return;
    _disconnectedRecoveryTimer = setTimeout(async () => {
        // Keep this timer occupied across the request: retries must not start
        // overlapping HTTP reads while the socket is repeatedly replaced.
        const controller = new AbortController();
        const deadline = setTimeout(() => controller.abort(), 5000);
        try {
            if (State.currentConvId != null && State.currentView !== 'home'
                && !document.hidden && State.ws?.readyState !== WebSocket.OPEN
                && !State.ws?._authExpired) {
                await _recoverDisconnectedMessages(controller.signal);
            }
        } finally {
            // Promise.all can reject while its sibling fetch is still pending.
            // Retire that read before allowing another recovery cycle.
            controller.abort();
            clearTimeout(deadline);
            _disconnectedRecoveryTimer = null;
            if (State.currentConvId != null && State.currentView !== 'home'
                && State.ws?.readyState !== WebSocket.OPEN && !State.ws?._authExpired) {
                _scheduleDisconnectedRecovery();
            }
        }
    }, 3000);
}
let _lastResumeProbeAt = 0;
let _queuedGeneration = null;
let _generationQueueItems = [];
let _pendingLaunch = null;
// Retain the exact POST body after an ambiguous network failure. Retrying the
// same visible composer action reuses both its topology contract and
// client_request_id, so the server can return the first durable insert rather
// than attaching or launching a duplicate.
let _pendingSendRequest = null;
let _submittedSendOwner = null;
let _launchRecoveryNotice = null;

function _showLaunchRecoveryNotice() {
    if (!_launchRecoveryNotice || !_sendOwnerIsCurrent(_launchRecoveryNotice.owner)) return;
    const notice = _launchRecoveryNotice;
    showRetryBar(notice.text);
    _launchRecoveryNotice = notice;
    document.getElementById('btn-retry')?.remove();
}

function _sendOwnerIsCurrent(owner) {
    return !!owner && _sameConvId(State.currentConvId, owner.convId)
        && owner.conversationSeq === _conversationLoadRequestSeq
        && owner.branchSeq === (State._branchSwitchSeq || 0)
        && owner.navigationEpoch === (typeof _workspaceNavigationEpoch === 'undefined' ? 0 : _workspaceNavigationEpoch);
}
// A completed WS turn can beat its HTTP send acknowledgement. Keep bounded,
// exact-run terminal evidence so the late acknowledgement cannot revive it.
const _recentTerminalRuns = new Map();
function _terminalRunKey(convId, runId) { return `${convId}/${runId}`; }
// Per-page identity: unlike sessionStorage, this is never cloned into a newly
// opened/duplicated Loom window. The server echoes it on generation events so
// two windows on the same parent do not both attach to the first agent stream.
const _loomClientInstanceId = globalThis.crypto?.randomUUID
    ? globalThis.crypto.randomUUID()
    : `loom-${Date.now()}-${Math.random().toString(36).slice(2)}`;
const _subscribedRunIds = new Set();
const _receivedSocketEventIds = new Set();

function _handleSocketMessage(data) {
    // Launch and viewport sockets can briefly share an exact subscription.
    // Deduplicate at transport receipt, before reconstruction queues events:
    // queue draining must still process the already-received envelope once.
    if (data.event_id) {
        if (_receivedSocketEventIds.has(data.event_id)) return;
        _receivedSocketEventIds.add(data.event_id);
        if (_receivedSocketEventIds.size > 2048) _receivedSocketEventIds.delete(_receivedSocketEventIds.values().next().value);
    }
    handleWSMessage(data);
}

function _canonicalClientRunId(data) {
    if (!data) return null;
    if (data.run_id != null) return String(data.run_id);
    if (data.gen_id != null) return `gen:${data.gen_id}`;
    return null;
}

function _followedGenerationProbe() {
    return State._followingGenId != null && State._followingDraftMsgId != null
        ? {run_id: `gen:${State._followingGenId}`, draft_msg_id: State._followingDraftMsgId}
        : {};
}

function connectWebSocket(convId, _attempt) {
    // Cancel any pending reconnect timer
    if (_wsReconnectTimer) { clearTimeout(_wsReconnectTimer); _wsReconnectTimer = null; }

    const followedThreadId = State._liveStreamDraft?.loom_thread_id ?? _pendingLaunch?.threadId;
    const followedConvId = State._liveStreamDraft?.conversation_id ?? State.ws?._loomConvId;
    if (State._followingGenId != null && (
        (followedThreadId != null && String(followedThreadId) !== String(State.loomCursor?.thread_id))
        || (followedConvId != null && !_sameConvId(convId, followedConvId)))) {
        _resetStreamState();
        removeStreamingMessage();
        hideGenStatus();
        setBrowserTabState('idle');
    }

    // Close previous WS without triggering its onclose reconnect
    if (State.ws) {
        State.ws._replaced = true;  // flag so onclose skips reconnect
        clearTimeout(State.ws._handshakeTimer);
        if (State.ws._pingWorker) { State.ws._pingWorker.terminate(); State.ws._pingWorker = null; }
        State.ws.close();
        State.ws = null;
    }

    const protocol = location.protocol === 'https:' ? 'wss' : 'ws';
    const wsParams = new URLSearchParams({ client_instance_id: _loomClientInstanceId });
    const transportTrace = location.hostname === 'portal.example.invalid'
        ? crypto.randomUUID().replace(/-/g, '') : null;
    if (transportTrace) wsParams.set('transport_trace', transportTrace);
    wsParams.set('child_event_batches', '1');
    // Reconnect ownership is explicit. Branch visibility is deliberately not
    // sent as stream authority; the server reads this page's durable cursor.
    if (State._followingGenId != null) {
        wsParams.set('run_id', `gen:${State._followingGenId}`);
    }
    const wsUrl = `${protocol}://${location.host}/ws/chat/${convId}?${wsParams}`;
    const ws = new WebSocket(wsUrl);
    ws._transportTrace = transportTrace;
    ws._transportStartedAt = Date.now();
    ws._reconnectAttempt = _attempt || 0;
    ws._handshakeTimer = setTimeout(() => {
        if (ws._replaced || State.ws !== ws || ws.readyState !== WebSocket.CONNECTING) return;
        _reportPublicSocket(ws, 'error');
        _showConnectionStatus('Live connection did not open. Reconnecting…', {retry: true});
        // A native CONNECTING socket can take minutes to report failure.
        // Retire it explicitly; its eventual close must not start a second retry.
        ws._replaced = true;
        try { ws.close(); } catch {}
        const attempt = (ws._reconnectAttempt || 0) + 1;
        _wsReconnectTimer = setTimeout(() => {
            _wsReconnectTimer = null;
            if (State.ws === ws && _sameConvId(State.currentConvId, convId)
                && State.currentView !== 'home') connectWebSocket(convId, attempt);
        }, Math.min(500 * Math.pow(2, Math.min(attempt - 1, 4)), 8000));
    }, 10000);
    _showConnectionStatus('Connecting live updates…', {retry: true});
    _scheduleDisconnectedRecovery();

    ws.onopen = () => {
        clearTimeout(ws._handshakeTimer);
        if (ws._replaced || State.ws !== ws || !_sameConvId(convId, State.currentConvId)) return;
        console.log('WebSocket connected');
        _showConnectionStatus();
        ws._openedAt = Date.now();
        _reportPublicSocket(ws, 'open');
        _wsReconnectDelay = 2000; // reset backoff on success
        ws._lastActivity = Date.now();
        // Web Worker keepalive — runs at full speed even in background tabs
        // (setInterval gets throttled to ~60s by Chrome in background). The
        // worker fires every 15s; we use it to both ping the server AND check
        // whether we've gone silent for too long (half-open TCP on mobile
        // Safari / NAT timeouts typically present this way — readyState stays
        // OPEN forever but no traffic flows).
        const workerBlob = new Blob([`setInterval(() => postMessage('tick'), 15000)`], {type: 'text/javascript'});
        const workerUrl = URL.createObjectURL(workerBlob);
        try { ws._pingWorker = new Worker(workerUrl); }
        finally { URL.revokeObjectURL(workerUrl); }
        ws._pingWorker.onmessage = () => {
            if (ws.readyState !== WebSocket.OPEN) return;
            // Staleness check BEFORE sending — if the socket's already silent
            // for 35s, force-close so onclose can trigger a reconnect. Don't
            // send a ping into the void; it'd reset nothing.
            const since = Date.now() - (ws._lastActivity || 0);
            if (since > 35000) {
                console.warn(`[WS] No activity for ${Math.round(since/1000)}s — forcing reconnect`);
                try { ws.close(); } catch {}
                return;
            }
            ws.send(JSON.stringify({ action: 'ping', ..._followedGenerationProbe() }));
        };
        // Server immediately sends generation_active (with snapshot) or generation_idle.
        // We let those handlers trigger loadMessages — no more racy setTimeout.
        ws._needsSync = true;
        if (State._followingGenId != null) {
            ws.send(JSON.stringify({ action: 'subscribe_run', run_id: `gen:${State._followingGenId}` }));
        }
        for (const run of (State.agentRuns || [])) {
            if (run && !['completed', 'failed', 'cancelled'].includes(run.status)) {
                ws.send(JSON.stringify({ action: 'subscribe_run', run_id: `agent:${run.run_id}` }));
            }
        }
        // A hard reload starts with no in-memory child state. Rehydrate the
        // durable Agents badge and replay active run events as soon as this
        // conversation's socket is ready; opening the panel is not required.
        void refreshAgentRuns();
        // If the user hit Send while the old socket was stale, replay now.
        _flushPendingGenerate();
    };

    ws.onmessage = (event) => {
        // A replaced socket can still have deliveries queued in the browser.
        if (ws._replaced || State.ws !== ws || !_sameMessageId(convId, State.currentConvId)) return;
        ws._lastActivity = Date.now();
        // An upgrade followed immediately by a drop must retain backoff.
        if (Date.now() - ws._openedAt >= 10000) ws._reconnectAttempt = 0;
        let data;
        try {
            data = JSON.parse(event.data);
        } catch {
            console.warn('[WS] Ignored a malformed frame');
            return;
        }
        try {
            _handleSocketMessage(data);
        } catch (error) {
            // One renderer failure must not spray an exception for every
            // following stream chunk. Keep the socket alive and report the
            // first failure in each window.
            const now = Date.now();
            if (!ws._renderErrorAt || now - ws._renderErrorAt > 5000) {
                ws._renderErrorAt = now;
                console.error(`[WS] ${data?.type || 'message'} render failed`, error);
            }
        }
    };

    ws.onerror = (err) => {
        _reportPublicSocket(ws, 'error');
        console.error('WebSocket error:', err);
        void _checkPublicTransport();
    };

    ws.onclose = (event) => {
        clearTimeout(ws._handshakeTimer);
        _reportPublicSocket(ws, 'close', event);
        console.log('WebSocket closed');
        if (ws._pingWorker) { ws._pingWorker.terminate(); ws._pingWorker = null; }
        // If this WS was intentionally replaced, don't reconnect
        if (ws._replaced || State.ws !== ws) return;
        // An HTTP 401 already proved expiry while this socket was reconnecting.
        if (ws._authExpired) return;
        _showConnectionStatus('Live updates disconnected. Reconnecting…', {retry: true});
        if (event?.code === 4401) {
            _markSocketAuthExpired(ws);
            return;
        }
        // Keep partial content mounted until the replacement socket reconciles it.
        _scheduleDisconnectedRecovery();
        if (State.isStreaming) {
            showGenStatus('Reconnecting... generation continues on server', true);
        }
        // Reconnect: instant first try, then back off (cap at 8s)
        if (State.currentConvId === convId && State.currentView !== 'home') {
            const attempt = (ws._reconnectAttempt || 0) + 1;
            const delay = attempt <= 1 ? 100 : Math.min(500 * Math.pow(2, attempt - 2), 8000);
            console.log(`[WS] Reconnecting in ${Math.round(delay)}ms (attempt ${attempt})`);
            _wsReconnectTimer = setTimeout(() => {
                _wsReconnectTimer = null;
                if (State.currentConvId === convId && State.currentView !== 'home') {
                    connectWebSocket(convId, attempt);
                }
            }, delay);
        }
    };

    State.ws = ws;
    ws._loomConvId = convId;
}

// ── Generation Status ──
let _streamTokenCount = 0;
let _streamStartTime = 0;
let _lastChunkAt = 0;
let _droppedChunkCount = 0;

// Browser-tab identity is part of the turn lifecycle: each Loom window names
// its conversation and advertises whether that exact window is looming,
// awaiting permission, or has landed a result. The favicon is generated
// locally so background tabs remain distinguishable without a network asset.
const _TAB_ACTIVITY_FRAMES = [
    '\u280b', '\u2819', '\u2839', '\u2838', '\u283c',
    '\u2834', '\u2826', '\u2827', '\u2807', '\u280f',
];
const _tabFaviconCache = new Map();
let _browserTabState = 'idle';
let _browserTabFrame = 0;
let _browserTabTicker = null;
let _browserTabDoneTimer = null;

function _browserTabBaseTitle() {
    const conversationTitle = String(State.currentConv?.title || '').trim();
    return conversationTitle ? `EXO: ${conversationTitle}` : 'EX umbra Omnia';
}

function _browserTabFavicon(glyph, color) {
    const key = `${glyph}:${color}`;
    if (_tabFaviconCache.has(key)) return _tabFaviconCache.get(key);
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 32 32">`
        + `<rect width="32" height="32" rx="8" fill="#080816"/>`
        + `<text x="16" y="22" text-anchor="middle" font-family="Segoe UI Symbol,monospace" font-size="21" font-weight="700" fill="${color}">${glyph}</text>`
        + `</svg>`;
    const value = `data:image/svg+xml,${encodeURIComponent(svg)}`;
    _tabFaviconCache.set(key, value);
    return value;
}

function _renderBrowserTabState() {
    const favicon = document.getElementById('loom-favicon')
        || document.querySelector('link[rel~="icon"]');
    if (favicon && !favicon.dataset.defaultHref) {
        favicon.dataset.defaultHref = favicon.getAttribute('href') || '/static/exoloom/icon.png';
    }
    const base = _browserTabBaseTitle();
    const workspaceIcon = State.config?.workspace_favicon || favicon?.dataset.defaultHref;
    document.title = State.config?.instance ? `${State.config.instance.label} · ${base}` : base;
    let glyph = '';
    let color = '#00ffff';
    if (_browserTabState === 'looming') {
        glyph = _TAB_ACTIVITY_FRAMES[_browserTabFrame % _TAB_ACTIVITY_FRAMES.length];
        if (document.documentElement.dataset.loomTheme === 'studio') {
            color = window.EXOAppearance?.snapshot?.().faviconSpinnerColor || '#94a3b8';
        }
    } else if (_browserTabState === 'permission') {
        // Parent and subagent approvals share the theme's warning color, so the theme alone sets it.
        glyph = '!';
        color = window.EXOAppearance?.snapshot?.().warningColor || '#ffaa00';
    } else if (_browserTabState === 'subagent_permission') {
        glyph = '\u2691';
        color = window.EXOAppearance?.snapshot?.().warningColor || '#ffaa00';
    } else if (_browserTabState === 'done') {
        glyph = '\u2713';
        color = '#4ade80';
    } else if (_browserTabState === 'error') {
        glyph = '\u00d7';
        color = '#fb7185';
    }
    if (favicon) {
        favicon.type = glyph ? 'image/svg+xml'
            : (/^data:([^;,]+)/i.exec(workspaceIcon || '')?.[1]
                || (/\.svg(?:[?#]|$)/i.test(workspaceIcon || '') ? 'image/svg+xml' : 'image/png'));
        favicon.href = glyph
            ? _browserTabFavicon(glyph, color)
            : workspaceIcon;
    }
}

document.addEventListener('loom-appearance-change', _renderBrowserTabState);

function _isSubagentPermissionNotice(n) {
    return !!(n && (n.agentRunId || n.agent_run_id || String(n.runId || '').startsWith('agent:')));
}

function _hasPendingSubagentPermission() {
    const hasSubagentPerm = typeof _hasPendingAttentionRequests === 'function' ? _hasPendingAttentionRequests() : false;
    const subagentsNeedYou = (State.agentRuns || []).some(run => Object.keys(run._permissions || {}).length > 0 || run._permissionPending);
    const hasSubagentNotif = (typeof _notifications !== 'undefined' ? _notifications : []).some(
        n => n.type === 'permission' && !n.resolved && _isSubagentPermissionNotice(n)
    );
    return hasSubagentPerm || subagentsNeedYou || hasSubagentNotif;
}

function _hasParentPendingPermission() {
    const hasParentPerm = !!document.querySelector('.permission-prompt:not(.resolved-allow):not(.resolved-deny)');
    const hasParentNotif = (typeof _notifications !== 'undefined' ? _notifications : []).some(
        n => n.type === 'permission' && !n.resolved && !_isSubagentPermissionNotice(n)
    );
    return hasParentPerm || hasParentNotif;
}

function _hasAnyPendingPermission() {
    return _hasParentPendingPermission() || _hasPendingSubagentPermission();
}

function syncBrowserTabState() {
    if (_hasParentPendingPermission()) {
        setBrowserTabState('permission');
        return;
    }
    if (_hasPendingSubagentPermission()) {
        setBrowserTabState('subagent_permission');
        return;
    }
    if (_browserTabState === 'permission' || _browserTabState === 'subagent_permission') {
        const anyActive = (State.agentRuns || []).some(run => ['running', 'queued'].includes(run.status));
        if (State.isStreaming || anyActive) {
            setBrowserTabState('looming');
        } else {
            setBrowserTabState('idle');
        }
    }
}
window.syncBrowserTabState = syncBrowserTabState;

function setBrowserTabState(state = 'idle') {
    if (state === 'looming') {
        if (_hasParentPendingPermission()) {
            state = 'permission';
        } else if (_hasPendingSubagentPermission()) {
            state = 'subagent_permission';
        }
    }
    _browserTabState = state;
    if (_browserTabDoneTimer) {
        clearTimeout(_browserTabDoneTimer);
        _browserTabDoneTimer = null;
    }
    if (_browserTabTicker) {
        clearInterval(_browserTabTicker);
        _browserTabTicker = null;
    }
    if (state === 'looming') {
        _browserTabFrame = 0;
        _browserTabTicker = setInterval(() => {
            _browserTabFrame = (_browserTabFrame + 1) % _TAB_ACTIVITY_FRAMES.length;
            _renderBrowserTabState();
        }, 160);
    } else if (state === 'done' && !document.hidden) {
        _browserTabDoneTimer = setTimeout(() => setBrowserTabState('idle'), 6000);
    }
    _renderBrowserTabState();
}

function syncBrowserTabIdentity() {
    syncBrowserTabState();
    _renderBrowserTabState();
}

document.addEventListener('visibilitychange', () => {
    if (!document.hidden && ['done', 'error'].includes(_browserTabState)) {
        _browserTabDoneTimer = setTimeout(() => setBrowserTabState('idle'), 1800);
    }
});
syncBrowserTabIdentity();

// ── Stream Debug Overlay ──
// A tiny overlay that surfaces streaming diagnostics. It has two modes:
//   • verbose (Settings → Display → "Show stream debug overlay", or ?debug=1):
//     lights up during any active stream — the full live view for debugging.
//   • default (off): only lights up when something is BROKEN — stuck
//     _reconstructing, dropped chunks, or a non-OPEN websocket. The failure
//     warning is never silenced; the toggle only controls healthy-stream noise.
(function _initStreamDebugOverlay() {
    function streamDebugEnabled() {
        return new URLSearchParams(location.search).has('debug')
            || localStorage.getItem('loom-stream-debug') === '1';
    }
    function mount() {
        if (document.getElementById('stream-debug-overlay')) return;
        const el = document.createElement('div');
        el.id = 'stream-debug-overlay';
        el.style.cssText = 'position:fixed;bottom:6px;right:6px;z-index:99999;font:11px/1.3 ui-monospace,Consolas,monospace;background:rgba(0,0,0,0.72);color:#9ff;padding:4px 7px;border:1px solid rgba(0,255,255,0.25);border-radius:4px;pointer-events:none;display:none;white-space:pre;';
        document.body.appendChild(el);
        setInterval(() => {
            const s = (typeof State !== 'undefined') ? State : null;
            if (!s) { el.style.display = 'none'; return; }
            const verbose = streamDebugEnabled();
            // Debug off = overlay never shows, even on a real failure.
            if (!verbose) { el.style.display = 'none'; return; }
            const chunkAge = _lastChunkAt ? ((Date.now() - _lastChunkAt) / 1000).toFixed(1) + 's' : '—';
            const wsState = ['CONNECTING','OPEN','CLOSING','CLOSED'][s.ws ? s.ws.readyState : 3] || '?';
            const stuckRecon = s._reconstructing && _lastChunkAt && (Date.now() - _lastChunkAt) > 5000;
            const socketDown = !!(s.ws && s.ws.readyState !== 1);
            // Default-off: only surface when something is actually broken.
            const broken = stuckRecon || _droppedChunkCount > 0 || socketDown;
            const active = verbose ? (!!s.isStreaming || !!s._reconstructing || broken) : broken;
            if (!active) { el.style.display = 'none'; return; }
            el.style.color = broken ? '#ff9' : '#9ff';
            el.style.borderColor = broken ? 'rgba(255,180,0,0.7)' : 'rgba(0,255,255,0.25)';
            const lines = [
                `streaming=${!!s.isStreaming} recon=${!!s._reconstructing} ourBranch=${s._streamIsOurBranch}`,
                `chunks=${_streamTokenCount} dropped=${_droppedChunkCount} lastChunk=${chunkAge}`,
                `ws=${wsState} conv=${s.currentConvId}`,
            ];
            if (stuckRecon) lines.push('⚠ recon STUCK — chunks being dropped');
            el.textContent = lines.join('\n');
            el.style.display = 'block';
        }, 500);
    }
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', mount);
    } else {
        mount();
    }
})();

// DOM-authoritative streaming check. State.isStreaming is a flag we set and
// try to clear cleanly, but it leaks any time stream_end fires on a dropped
// WS, or when a permission prompt auto-creates a streamingDiv between turns
// and we lose track of whose turn it belonged to. Symptom: user sends a new
// message, it "disappears" (queued behind a stream that already ended), or
// stream chunks land in a detached div. The only ground truth is whether
// streamingDiv is (a) set and (b) still attached to #messages.
function _isActuallyStreaming() {
    if (!State.isStreaming) return false;
    if (!streamingDiv) return false;
    return !!streamingDiv.isConnected;
}

// Force-clear streaming state. Called before starting a new turn, to recover
// from any leaked flags / stale streamingDiv references.
function _resetStreamState() {
    _stopGenTimer();
    _streamStartTime = 0;
    if (typeof _streamFlushTimer !== 'undefined' && _streamFlushTimer) {
        clearTimeout(_streamFlushTimer);
        _streamFlushTimer = null;
    }
    if (typeof _streamBuffer !== 'undefined') _streamBuffer = '';
    State.isStreaming = false;
    State._streamIsOurBranch = undefined;
    if (State._followingGenId != null) _subscribedRunIds.delete(`gen:${State._followingGenId}`);
    State._followingGenId = null;
    State._followingDraftMsgId = null;
    State._parallelCount = 0;
    State._liveStreamDraft = null;
    _pendingLaunch = null;
    _queuedStreamEventsDuringReconstruct = [];
    if (streamingDiv && !streamingDiv.isConnected) {
        streamingDiv = null;  // detached; drop the stale ref
    }
}

function _clearTerminalStreamState({ clearParallel = false } = {}) {
    _stopGenTimer();
    _streamStartTime = 0;
    if (typeof _streamFlushTimer !== 'undefined' && _streamFlushTimer) {
        clearTimeout(_streamFlushTimer);
        _streamFlushTimer = null;
    }
    if (State._reconstructWatchdog) {
        clearTimeout(State._reconstructWatchdog);
        State._reconstructWatchdog = null;
    }
    _streamBuffer = '';
    State.isStreaming = false;
    State._reconstructing = false;
    State._streamIsOurBranch = undefined;
    if (State._followingGenId != null) _subscribedRunIds.delete(`gen:${State._followingGenId}`);
    State._followingGenId = null;
    State._followingDraftMsgId = null;
    State._compactedThisGen = false;
    State._compactData = null;
    State._liveStreamDraft = null;
    _pendingLaunch = null;
    if (clearParallel) State._parallelCount = 0;
    _queuedStreamEventsDuringReconstruct = [];
    hideThinkingIndicator();
    // One window follows at most one run. Duplicate preparing/start delivery
    // can leave an older shell detached from `streamingDiv`; after the owning
    // terminal settles it is never a legitimate active generation surface.
    document.querySelectorAll('.message.assistant.streaming').forEach(element => {
        if (element !== streamingDiv) element.remove();
    });
    const sendBtn = document.getElementById('btn-send');
    if (sendBtn) sendBtn.disabled = false;
}

function _syncTerminalLoomCursor(data) {
    const messageId = data?.message?.id ?? data?.draft_msg_id ?? null;
    const convId = data?.conv_id ?? State.currentConvId;
    if (messageId == null || !_sameConvId(convId, State.currentConvId)) {
        return Promise.resolve(null);
    }
    const messageParent = data?.message?.parent_id ?? data?.parent_id ?? null;
    const terminalThreadId = data?.message?.loom_thread_id ?? data?.loom_thread_id ?? null;
    const terminalStillOwnsCursor = () => {
        const currentThreadId = State.loomCursor?.thread_id ?? null;
        const currentLeaf = State.loomCursor?.leaf_message_id ?? null;
        return (!terminalThreadId || !currentThreadId
            || String(terminalThreadId) === String(currentThreadId))
            && (currentLeaf == null || _sameMessageId(currentLeaf, messageId)
                || _sameMessageId(currentLeaf, messageParent));
    };
    const prior = State._cursorSyncPromise;
    // A terminal event belongs to the thread that launched it. In particular,
    // finishing an old branch must not move an empty standalone-thread cursor
    // that the user created while the terminal event was settling. Wait for
    // any in-flight cursor sync (such as stream_start advancing to this draft
    // before POST /messages returns) before deciding ownership.
    if (!prior && !terminalStillOwnsCursor()) return Promise.resolve(State.loomCursor);
    // A queued continuation is a descendant already selected by this page.
    // Completion/cancellation of its ancestor must never move that cursor
    // backwards. Only settle a terminal that directly extends the selected
    // leaf or is already the selected leaf.
    const sync = (async () => {
        try { if (prior) await prior; } catch {}
        if (!_sameConvId(convId, State.currentConvId)) return null;
        // Re-check after serialized cursor work: the user may have switched or
        // created a thread while this terminal settlement was waiting.
        if (!terminalStillOwnsCursor()) return State.loomCursor;
        rememberConversationLeaf(convId, messageId);
        try {
            return await selectServerLoomCursor(convId, messageId);
        } catch (error) {
            // The server may already have advanced the exact page cursor. Read
            // that authority once; never infer a revision in the browser.
            const current = await API.get(
                `/api/conversations/${convId}/cursor/${encodeURIComponent(_loomClientInstanceId)}`
            );
            return _storeLoomCursor(current);
        }
    })();
    State._cursorSyncPromise = sync;
    return sync;
}

function _settleTerminalStream(data, { clearParallel = false, reload = false } = {}) {
    const followedGen = State._followingGenId;
    const settlement = _syncTerminalLoomCursor(data)
        .catch(error => {
            console.warn('[Loom] Terminal cursor synchronization failed:', error);
            showToast('The reply landed, but this page could not confirm its branch cursor. Reconnect before sending.', 'error');
            return null;
        })
        .finally(() => {
            // A queued/new stream may have started while the cursor request was
            // in flight. Never let the old terminal clear the newer owner.
            if (State._followingGenId === followedGen) {
                _clearTerminalStreamState({ clearParallel });
                // A reconnect snapshot rebuild can recreate a live streaming
                // placeholder for the settled run after its terminal already
                // processed. Once this terminal still owns the following
                // pointer, that shell is never a legitimate active surface.
                removeStreamingMessage();
                const landedId = data?.message?.id ?? data?.draft_msg_id ?? null;
                const landedParentId = data?.message?.parent_id ?? data?.parent_id ?? null;
                const missingParent = landedId != null
                    && landedParentId != null
                    && State.currentView === 'chat'
                    && (State.messages || []).some(m => _sameMessageId(m.id, landedId))
                    && !(State.messages || []).some(m => _sameMessageId(m.id, landedParentId));
                if (reload) loadMessages(State.currentConvId);
                else if (missingParent) loadMessages(State.currentConvId, { preserveView: true });
                else _restoreMissingMessageRows();
            }
            if (State._terminalSettlementPromise === settlement) {
                State._terminalSettlementPromise = null;
            }
        });
    State._terminalSettlementPromise = settlement;
    return settlement;
}

let _publicTransportCheckAt = 0;
async function _checkPublicTransport() {
    if (location.hostname !== 'portal.example.invalid' || document.hidden
        || Date.now() - _publicTransportCheckAt < 60000) return;
    _publicTransportCheckAt = Date.now();
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 10000);
    try {
        const response = await fetch('/api/transport-health', {cache:'no-store',signal:controller.signal});
        if (!response.ok) {
            console.warn('[Transport check]', {http_status:response.status});
            return;
        }
        const result = await response.json();
        // Explicit projection: never log response text or credential values.
        console.info('[Transport check]', {authenticated:result.authenticated===true,
            origin_status:Number.isInteger(result.origin_status)?result.origin_status:null,
            socket_open:result.socket_open===true,pong:result.pong===true});
    } catch { console.warn('[Transport check] HTTP check unavailable'); }
    finally {clearTimeout(timer);}
}

// Probe the WS when the tab returns to foreground. readyState alone is not
// enough on mobile — the socket often reports OPEN while actually being
// TCP-dead. If we've had no inbound message recently, force-close so the
// normal reconnect path can replace it.
function _probeWSOnResume(source) {
    if (!State.currentConvId) return;
    if (State.ws?._authExpired) return;
    const now = Date.now();
    if (source !== 'online' && now - _lastResumeProbeAt < 300) return;
    _lastResumeProbeAt = now;
    const ws = State.ws;
    // No inbound activity exists during the handshake. Focus must not cancel
    // that handshake or mistake its unset timestamp for a dead open socket.
    if (ws?.readyState === WebSocket.CONNECTING) return;
    if (!ws || ws.readyState === WebSocket.CLOSED || ws.readyState === WebSocket.CLOSING) {
        console.log(`[WS] ${source} — no live socket, reconnecting`);
        connectWebSocket(State.currentConvId);
        return;
    }
    const since = Date.now() - (ws._lastActivity || 0);
    if (since > 15000) {
        console.log(`[WS] ${source} — ${Math.round(since/1000)}s since last activity, forcing reconnect`);
        try { ws.close(); } catch {}
        // onclose will trigger reconnect. Don't loadMessages here — the new
        // socket's generation_active / generation_idle will handle sync.
        return;
    }
    // Socket looks fresh, but mobile browsers can suspend JS delivery while
    // leaving readyState OPEN. Ask for authoritative state so a hidden-tab
    // stream catches up without requiring a manual refresh.
    if (State.isStreaming || State._reconstructing || (streamingDiv && !streamingDiv.isConnected)) {
        console.log(`[WS] ${source} — requesting stream snapshot`);
        ws._needsSync = true;
        _requestSnapshotIfStreaming(true);
        return;
    }
    // Socket looks fresh. A light resync covers anything we missed while blurred.
    if (!State.isStreaming && !document.querySelector('.edit-message-input')) {
        // A resumed tab keeps the reader where they were instead of destroying
        // paged rows and landing at the top of the fetched window.
        loadMessages(State.currentConvId, {preserveView: true});
    }
}

document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') _probeWSOnResume('visibilitychange');
});
window.addEventListener('focus', () => _probeWSOnResume('focus'));
window.addEventListener('online', () => _probeWSOnResume('online'));
// iOS Safari can restore or foreground pages without firing visibilitychange.
window.addEventListener('pageshow', (e) => {
    _probeWSOnResume(e.persisted ? 'pageshow(bfcache)' : 'pageshow');
});

// `fresh` is the newest window of the cursor's branch. Messages held before
// its first row are that row's ancestors, because the held list is one
// contiguous root-to-leaf path, so they are kept and only the tail is
// replaced. Without that overlap (a large gap or an unrelated branch) the
// held history is dropped and the reader starts again from the fresh window.
// Set when the last merge dropped held history; rows rendered from it cannot
// be reconciled in place, so the caller re-renders the window.
let _branchWindowWasReset = false;

function _mergeBranchWindow(fresh, truncated, held) {
    const firstRenderedId = held[VIRTUAL_SCROLL.renderedStart]?.id;
    const overlap = fresh.length && truncated
        ? held.findIndex(message => !message.queued && _sameMessageId(message.id, fresh[0].id))
        : -1;
    if (overlap >= 0) {
        State.messages = held.slice(0, overlap).concat(fresh);
        _branchWindowWasReset = false;
    } else {
        _branchWindowWasReset = truncated
            && held.some(message => !message.queued && !fresh.some(row => _sameMessageId(row.id, message.id)));
        State.messages = fresh;
        State.branchHasOlder = truncated;
    }
    State.branchTail = VIRTUAL_SCROLL.reloadTail;
    const kept = firstRenderedId == null ? -1
        : State.messages.findIndex(message => _sameMessageId(message.id, firstRenderedId));
    VIRTUAL_SCROLL.renderedStart = kept >= 0 ? kept
        : Math.max(0, State.messages.length - VIRTUAL_SCROLL.initialCount);
}

// A reload refreshes only the newest window, so a change to an older held
// message is fetched on its own: the branch ending at it, one row long.
async function _refreshHeldMessage(messageId) {
    const convId = State.currentConvId;
    const index = State.messages.findIndex(message => _sameMessageId(message.id, messageId));
    if (index < 0) return;
    if (index >= State.messages.length - VIRTUAL_SCROLL.reloadTail) {
        loadMessages(convId);
        return;
    }
    try {
        const payload = await API.get(`/api/conversations/${convId}/branch/${messageId}?tail=1&meta=1`);
        const fresh = (payload.messages || [])[0];
        if (!fresh || !_sameConvId(State.currentConvId, convId)) return;
        const current = State.messages.findIndex(message => _sameMessageId(message.id, messageId));
        if (current < 0) return;
        State.messages[current] = fresh;
        const row = document.querySelector(`.message[data-msg-id="${fresh.id}"]`);
        if (row && row !== streamingDiv && !row.querySelector('.edit-message-input')) {
            row.replaceWith(createMessageElement(fresh));
        }
    } catch (err) {
        console.error('Failed to refresh a changed message', err);
    }
}

async function _fetchCursorBranchMessages(convId, {signal, includeTree = true} = {}) {
    const read = signal ? async url => {
        const response = await fetch(url, {signal, cache: 'no-store'});
        if (!response.ok) throw await apiError(response, 'GET', url);
        return response.json();
    } : url => API.get(url);
    const owner = {
        convId, conversationSeq: _conversationLoadRequestSeq,
        branchSeq: State._branchSwitchSeq || 0,
        navigationEpoch: typeof _workspaceNavigationEpoch === 'undefined' ? 0 : _workspaceNavigationEpoch,
    };
    const previousCursor = JSON.stringify(State.loomCursor);
    const terminalSeqAtStart = State._terminalEventSeq || 0;
    const [treeData, cursor] = await Promise.all([
        includeTree ? read(`/api/conversations/${convId}/tree`) : Promise.resolve(State.treeData),
        read(`/api/conversations/${convId}/cursor/${encodeURIComponent(_loomClientInstanceId)}`),
    ]);
    if (!_sendOwnerIsCurrent(owner) || JSON.stringify(State.loomCursor) !== previousCursor
        || (State._terminalEventSeq || 0) !== terminalSeqAtStart) {
        return false;
    }
    _storeLoomCursor(cursor);
    const cursorAtStart = `${cursor.cursor_id}:${cursor.revision}:${cursor.leaf_message_id ?? ''}`;
    State.treeData = treeData;  // keep branch indicators in sync
    if (typeof markTreeDataFresh === 'function') markTreeDataFresh(convId);
    hideRetryBar();
    if (cursor.leaf_message_id == null) {
        State.messages = [];
        return true;
    }
    const leaf = includeTree ? treeData.find(item => _sameMessageId(item.id, cursor.leaf_message_id))
        : {id: cursor.leaf_message_id};
    if (leaf) {
        // Reloads and reconnects fetch only the newest window and merge it
        // into the history this page already holds.
        const payload = await read(
            `/api/conversations/${convId}/branch/${leaf.id}?tail=${VIRTUAL_SCROLL.reloadTail}&meta=1`);
        if (!_sendOwnerIsCurrent(owner)
            || (State._terminalEventSeq || 0) !== terminalSeqAtStart
            || `${State.loomCursor?.cursor_id}:${State.loomCursor?.revision}:${State.loomCursor?.leaf_message_id ?? ''}` !== cursorAtStart) {
            return false;
        }
        _mergeBranchWindow(payload.messages || [], !!payload.truncated,
            _sameConvId(convId, State.currentConvId) ? State.messages : []);
        rememberConversationLeaf(convId, leaf.id);
    } else {
        throw new Error('The server cursor points to a message missing from this conversation tree');
    }
    await _refreshQueuedGeneration(convId, cursorAtStart, read);
    if (!_sendOwnerIsCurrent(owner)
        || (State._terminalEventSeq || 0) !== terminalSeqAtStart
        || `${State.loomCursor?.cursor_id}:${State.loomCursor?.revision}:${State.loomCursor?.leaf_message_id ?? ''}` !== cursorAtStart) return false;
    _mergeLiveStreamDraftIntoState();
    return true;
}

function _queuedMessageFromItem(item) {
    return {
        id: item.user_msg_id,
        conversation_id: item.conv_id,
        parent_id: item.parent_id,
        role: item.role || 'user',
        content: item.content || '',
        image_path: item.image_path || null,
        describe_context: item.describe_context || null,
        created_at: item.message_created_at || item.created_at,
        origin_client_id: item.origin_client_id || item.client_instance_id || null,
        target_anchor_id: item.target_anchor_id ?? null,
        send_intent: item.send_intent || 'continue',
        queued: true,
        queue_status: item.status || 'queued',
        queue_after_draft_id: item.wait_for_draft_id,
    };
}

function _applyGenerationQueueState(items) {
    _generationQueueItems = Array.isArray(items) ? items : [];
    const queuedIds = new Set(
        _generationQueueItems.map(item => String(item.user_msg_id))
    );
    let presentationChanged = false;
    for (const message of State.messages || []) {
        if (!message?.queued || queuedIds.has(String(message.id))) continue;
        message.queued = false;
        delete message.queue_status;
        delete message.queue_after_draft_id;
        presentationChanged = true;
        const queuedEl = document.querySelector(`.message[data-msg-id="${message.id}"]`);
        if (queuedEl) {
            _syncQueuedMessagePresentation(queuedEl, message);
        }
    }
    const visibleIds = new Set((State.messages || []).map(msg => String(msg.id)));
    const visibleLeafId = _currentVisibleLeafId();
    const selected = _generationQueueItems.find(item =>
        visibleIds.has(String(item.user_msg_id))
        || (_sameMessageId(visibleLeafId, item.wait_for_draft_id)
            && visibleIds.has(String(item.wait_for_draft_id)))
    );
    const previousId = _queuedGeneration?.id;
    const previousStatus = _queuedGeneration?.queue_status;
    _queuedGeneration = selected ? _queuedMessageFromItem(selected) : null;
    if (_queuedGeneration) {
        _placeQueuedMessageAfterDraft(_queuedGeneration);
        _placeQueuedMessageAfterDraftInDom(_queuedGeneration);
    }
    return presentationChanged
        || String(previousId ?? '') !== String(_queuedGeneration?.id ?? '')
        || String(previousStatus ?? '') !== String(_queuedGeneration?.queue_status ?? '');
}

function _placeQueuedMessageAfterDraft(message) {
    if (!message?.id) return;
    const messages = State.messages || (State.messages = []);
    const existingIndex = messages.findIndex(item => _sameMessageId(item.id, message.id));
    const queued = existingIndex >= 0
        ? Object.assign(messages[existingIndex], message)
        : message;
    if (existingIndex >= 0) messages.splice(existingIndex, 1);

    const waitForDraftId = queued.queue_after_draft_id;
    if (waitForDraftId != null
        && State._liveStreamDraft
        && _sameMessageId(State._liveStreamDraft.id, waitForDraftId)
        && !messages.some(item => _sameMessageId(item.id, waitForDraftId))) {
        const firstDependentQueue = messages.findIndex(item =>
            item?.queued && _sameMessageId(item.queue_after_draft_id, waitForDraftId)
        );
        if (firstDependentQueue >= 0) {
            messages.splice(firstDependentQueue, 0, State._liveStreamDraft);
        } else {
            messages.push(State._liveStreamDraft);
        }
    }

    const draftIndex = waitForDraftId == null
        ? -1
        : messages.findIndex(item => _sameMessageId(item.id, waitForDraftId));
    if (draftIndex >= 0) messages.splice(draftIndex + 1, 0, queued);
    else messages.push(queued);
}

function _placeQueuedMessageAfterDraftInDom(message) {
    if (!message?.id) return;
    const container = document.getElementById('messages');
    if (!container) return;
    let queuedEl = container.querySelector(`.message[data-msg-id="${message.id}"]`);
    // A status change needs to update an existing row even when its parent is
    // outside the rendered window. Never replace the row's content or editor.
    if (queuedEl) _syncQueuedMessagePresentation(queuedEl, message);
    if (message.queue_after_draft_id == null) return;
    const draftEl = container.querySelector(
        `.message[data-msg-id="${message.queue_after_draft_id}"]`
    );
    if (!draftEl) return;
    if (!queuedEl) queuedEl = createMessageElement(message);
    if (draftEl.nextElementSibling !== queuedEl) draftEl.after(queuedEl);
}

function _syncQueuedMessagePresentation(row, message) {
    const queued = !!message.queued;
    row.classList.toggle('queued-message', queued);
    row.classList.toggle('paused-queued-message', queued && message.queue_status === 'paused');
    const bar = row.querySelector('.queue-actions');
    if (!queued) {
        bar?.remove();
        return;
    }
    // Save/Cancel edit own the action slot until the edit is finished.
    if (row.querySelector('.edit-message-input')) return;
    if (bar) _updateQueueActions(bar, message);
    else row.appendChild(createQueueActions(message));
}

async function _refreshQueuedGeneration(convId = State.currentConvId, expectedCursor = undefined, read = url => API.get(url)) {
    if (!convId) {
        _applyGenerationQueueState([]);
        return false;
    }
    try {
        const threadParam = State.loomCursor?.thread_id
            ? `?loom_thread_id=${encodeURIComponent(State.loomCursor.thread_id)}`
            : '';
        const items = await read(`/api/conversations/${convId}/generation-queue${threadParam}`);
        if (!_sameMessageId(convId, State.currentConvId)) return false;
        if (expectedCursor !== undefined
            && `${State.loomCursor?.cursor_id}:${State.loomCursor?.revision}:${State.loomCursor?.leaf_message_id ?? ''}` !== expectedCursor) return false;
        return _applyGenerationQueueState(items);
    } catch (err) {
        console.warn('[QUEUE] Failed to restore durable queue state:', err);
        return false;
    }
}

async function _syncMessagesForStreaming(convId) {
    if (await _fetchCursorBranchMessages(convId) === false || State.currentView !== 'tree') return;
    if (typeof renderTree === 'function') {
        if (typeof TREE !== 'undefined') TREE._skipCenter = true;
        renderTree();
    } else if (typeof refreshTree === 'function') {
        refreshTree();
    }
}

// Reconnects preserve editors, expanded tool output, the composer, and scroll.
function _reconcileMessageRows(previous) {
    const container = document.getElementById('messages');
    const scroller = document.getElementById('messages-container');
    const top = scroller.scrollTop;
    const atBottom = scroller.scrollHeight - top - scroller.clientHeight < 60;
    const _rowSig = message => JSON.stringify({ ...message, queue_status: undefined });
    const old = new Map(previous.map(message => [String(message.id), _rowSig(message)]));
    const visible = State.messages.slice(Math.min(VIRTUAL_SCROLL.renderedStart || 0, State.messages.length));
    if (State.isStreaming && streamingDiv?.isConnected && _pendingLaunch
        && State._followingDraftMsgId == null && !streamingDiv.dataset.msgId) {
        // The pending launch names the parent. Prefer the child on its thread; when a
        // fork left several children, the newest is the turn this shell is streaming.
        // Bind the existing shell before row reconciliation can insert it twice.
        const siblings = visible.filter(message => message.role === 'assistant'
            && _sameMessageId(message.parent_id, _pendingLaunch.parentId));
        const sameThread = siblings.filter(message => message.loom_thread_id === _pendingLaunch.threadId);
        const candidates = sameThread.length ? sameThread : siblings;
        const pick = candidates.length === 1 ? candidates[0]
            : candidates.length > 1 ? candidates.reduce((a, b) => (Number(b.id) > Number(a.id) ? b : a))
            : null;
        if (pick && _pendingLaunch.parentId != null) {
            State._followingDraftMsgId = pick.id;
            streamingDiv.dataset.msgId = pick.id;
        }
    }
    const ids = new Set(visible.map(message => String(message.id)));
    for (const row of container.querySelectorAll('.message[data-msg-id]')) {
        if (!ids.has(row.dataset.msgId) && row !== streamingDiv
            && !row.querySelector('.edit-message-input')) row.remove();
    }
    // Walk newest-first so a missing row is inserted before its successor's
    // row, not appended after it. Landed rows lost mid-thread keep their order.
    let anchor = streamingDiv?.isConnected ? streamingDiv : null;
    for (let index = visible.length - 1; index >= 0; index--) {
        const message = visible[index];
        let row = container.querySelector(`.message[data-msg-id="${message.id}"]`);
        if ((row && row === streamingDiv) || row?.querySelector('.edit-message-input')) {
            anchor = row;
            continue;
        }
        if (!row || old.get(String(message.id)) !== _rowSig(message)) {
            const replacement = createMessageElement(message);
            if (row) row.replaceWith(replacement);
            else container.insertBefore(replacement, anchor?.parentNode === container ? anchor : null);
            row = replacement;
        } else if (message.queued) {
            _syncQueuedMessagePresentation(row, message);
        }
        anchor = row;
    }
    if (State.messages.length) container.querySelector('.empty-loom-hint')?.remove();
    scroller.scrollTop = atBottom ? scroller.scrollHeight : top;
}

// State.messages is the render authority; rows are derived from it. A landed
// row removed by a stream/reconnect path (snapshot rebuild retiring the draft
// row, a settled shell removal) must come back on the next resync. Comparing
// State.messages with itself alone would leave it missing until a hard reload.
function _restoreMissingMessageRows() {
    if (State.isStreaming || State.currentView !== 'chat') return false;
    const container = document.getElementById('messages');
    if (!container) return false;
    const start = Math.min(VIRTUAL_SCROLL.renderedStart || 0, State.messages.length);
    // An empty draft shell is retired on purpose by removeStreamingMessage.
    const landed = message => message.role !== 'assistant' || message.content?.trim()
        || (Array.isArray(message.content_blocks) ? message.content_blocks.length : message.content_blocks)
        || message.turn_lifecycle_state;
    const missing = State.messages.slice(start).some(message => landed(message)
        && !container.querySelector(`.message[data-msg-id="${message.id}"]`));
    if (!missing) return false;
    _reconcileMessageRows(State.messages.map(message => ({ ...message })));
    return true;
}

async function loadMessages(convId, { preserveView = false, signal, refreshTreeAfter = true,
                                throwOnError = false, forceBottom = false } = {}) {
    try {
        // NOTE: compactify banner is NOT cleared here — it's cleared in
        // loadConversation() when switching conversations, not on message reload

        const prevCount = State.messages.length;
        const previous = State.messages.map(m => ({ ...m }));
        const prevQueuedId = _queuedGeneration?.id;
        // Signature includes empty/non-empty content state so an empty draft
        // filling in (same id, "" → real text) forces a re-render instead of
        // being skipped by the cheap-diff bail below. Queue status on the same
        // queued item is reconciled in place by _refreshQueuedGeneration.
        const _msgSig = m => JSON.stringify({ ...m, queue_status: undefined });
        const prevIdSig = State.messages.map(_msgSig).join(',');
        _branchWindowWasReset = false;
        if (await _fetchCursorBranchMessages(convId, {signal, includeTree: refreshTreeAfter}) === false) return false;
        // Cheap change detection: if the message id list is identical to what
        // we already rendered, skip the container.innerHTML='' + full rebuild.
        // Heartbeat-driven WS reconnects used to call loadMessages on every
        // generation_idle and wipe the DOM even when nothing actually changed
        // — that's what the user was seeing as flicker.
        const newIdSig = State.messages.map(_msgSig).join(',');
        if (newIdSig === prevIdSig && prevIdSig !== ''
            && String(prevQueuedId ?? '') === String(_queuedGeneration?.id ?? '')) {
            // Same chain: queue controls were reconciled in place above. A
            // streaming flag alone is not permission to detach focused rows.
            // Recover a missing stream independently of the surrounding DOM.
            if (State.isStreaming && !_isActuallyStreaming()
                && State._streamIsOurBranch !== false) _requestSnapshotIfStreaming();
            _restoreMissingMessageRows();
            if (refreshTreeAfter && typeof refreshTree === 'function') refreshTree();
            return true;
        }
        if (preserveView && !_branchWindowWasReset) {
            _reconcileMessageRows(previous);
            if (refreshTreeAfter && typeof refreshTree === 'function') refreshTree();
            return true;
        }
        renderMessages();
        // If still streaming, renderMessages just destroyed the streaming div.
        // Drop the stale ref and ask the server for a snapshot — the reply
        // will rebuild the div with prior text intact, instead of an empty
        // box that loses everything streamed before this reload.
        if (streamingDiv && !streamingDiv.isConnected) streamingDiv = null;
        if (State.isStreaming && !streamingDiv) {
            if (State._streamIsOurBranch !== false) {
                _requestSnapshotIfStreaming();
            }
        }
        scrollToBottom(forceBottom);
        if (State.messages.length > prevCount && prevCount > 0 && !State.isStreaming) {
            showToast('Response loaded');
        }
        return true;
    } catch (err) {
        // HTTP recovery owns a scoped connection notice. Let it distinguish a
        // failed history read from a successful read without a terminal reply.
        if (throwOnError) throw err;
        console.error('loadMessages failed:', err);
        return false;
    }
}

let _pendingTurnStatus = null;

async function _recoverIdleMessages({ requireTerminal = false, transportIndependent = false, signal } = {}) {
    const convId = State.currentConvId;
    const socket = State.ws;
    const runId = State._followingGenId;
    const liveStreamSeqAtStart = State._liveStreamEventSeq || 0;
    const terminalSeqAtStart = State._terminalEventSeq || 0;
    const owner = {
        convId, conversationSeq: _conversationLoadRequestSeq,
        branchSeq: State._branchSwitchSeq || 0,
        navigationEpoch: typeof _workspaceNavigationEpoch === 'undefined' ? 0 : _workspaceNavigationEpoch,
    };
    if (!await loadMessages(convId, { preserveView: true, signal, refreshTreeAfter: !transportIndependent,
            throwOnError: transportIndependent })
        || !_sendOwnerIsCurrent(owner) || (!transportIndependent && State.ws !== socket)
        || State._followingGenId !== runId
        || State._terminalSettlementPromise
        || (State._liveStreamEventSeq || 0) !== liveStreamSeqAtStart
        || (State._terminalEventSeq || 0) !== terminalSeqAtStart) return;
    const draftId = State._followingDraftMsgId;
    const saved = State.messages.find(message => draftId != null
        ? _sameMessageId(message.id, draftId)
        : message.role === 'assistant' && (_pendingLaunch
            ? _sameMessageId(message.parent_id, _pendingLaunch.parentId)
                && (!message.loom_thread_id || message.loom_thread_id === _pendingLaunch.threadId)
            : transportIndependent && runId == null
                && _sameMessageId(message.id, State.loomCursor?.leaf_message_id)));
    if (requireTerminal && (!saved || (!['completed', 'cancelled', 'interrupted', 'failed', 'partial_failed'].includes(saved.turn_lifecycle_state)
        && saved.generation_ms == null))) return;
    if (saved && streamingDiv?.isConnected) {
        const savedRow = document.querySelector(`.message[data-msg-id="${saved.id}"]`);
        // Before stream_start the shell has no draft ID. HTTP reconciliation
        // already inserted the saved row; replacing the shell would duplicate it.
        if (savedRow && savedRow !== streamingDiv) removeStreamingMessage();
        else streamingDiv.replaceWith(createMessageElement(saved));
    }
    else removeStreamingMessage();
    _clearTerminalStreamState({ clearParallel: true });
    _restoreMissingMessageRows();
    hideGenStatus();
    _showLaunchRecoveryNotice();
    return true;
}

function _setLoomingPhaseStatus(text = '') {
    const phase = streamingDiv?.isConnected ? streamingDiv.querySelector('.looming-phase') : null;
    if (!phase) return false;
    const label = phase.querySelector('.looming-text');
    const ellipsis = phase.querySelector('.looming-ellipsis');
    if (!label) return false;
    const raw = String(text || '').trim();
    const isDefault = !raw || raw === 'Looming...' || raw === 'Looming…' || raw === 'Looming';
    if (isDefault) {
        label.textContent = 'Looming';
        ellipsis?.classList.remove('hidden');
        phase.classList.remove('has-status');
        phase.setAttribute('aria-label', 'Looming');
        phase.removeAttribute('title');
        return true;
    }
    const hasEllipsis = /(?:\.\.\.|…)$/.test(raw);
    const body = raw.replace(/(?:\.\.\.|…)+$/, '').trim();
    label.textContent = body || 'Looming';
    ellipsis?.classList.toggle('hidden', !hasEllipsis);
    phase.classList.add('has-status');
    phase.setAttribute('aria-label', raw);
    phase.title = raw;
    return true;
}

function showGenStatus(text, reconnecting = false) {
    const waiting = streamingDiv?.isConnected
        ? streamingDiv.querySelector('.stream-waiting')
        : null;
    const waitingText = waiting?.querySelector('.stream-waiting-text');
    const inline = streamingDiv?.isConnected
        ? streamingDiv.querySelector('.turn-lifecycle-status')
        : null;
    const inlineText = inline?.querySelector('.turn-lifecycle-text');
    if (waiting && waitingText) {
        // Before provider output, Clotho is the single turn-status surface.
        // MCP/configuration/launch updates replace the generic waiting copy
        // here instead of creating a second spinner in the footer.
        waitingText.dataset.statusText = text;
        waitingText.textContent = text;
        inline?.classList.add('hidden');
        _pendingTurnStatus = null;
    } else if (_setLoomingPhaseStatus(text)) {
        // After provider output starts, mutate the Looming label in place
        // instead of rendering a separate status row above the footer.
        if (inlineText) inlineText.textContent = text;
        inline?.classList.add('hidden');
        _pendingTurnStatus = null;
    } else if (inline && inlineText) {
        inlineText.textContent = text;
        inline.classList.remove('hidden');
        _pendingTurnStatus = null;
    } else {
        // Status can beat creation/reconstruction of the in-turn shell. Keep
        // it in memory and apply it when appendStreamingMessage mounts that
        // shell; never resurrect the obsolete below-turn status row.
        _pendingTurnStatus = { text, reconnecting };
    }
    const pending = !!_pendingLaunch || /prepar|launch|saving/i.test(String(text || ''));
    document.querySelectorAll('.cancel-draft-btn').forEach(button => {
        button.textContent = '⊘';
        button.title = pending
            ? 'Cancel launch; keep the user message'
            : 'Cancel and discard partial context';
        button.setAttribute('aria-label', button.title);
        button.disabled = false;
    });
    document.querySelectorAll('.stream-thinking-footer').forEach(footer => {
        let interrupt = footer.querySelector('.interrupt-draft-btn');
        if (pending) {
            interrupt?.remove();
        } else if (!interrupt) {
            interrupt = document.createElement('button');
            interrupt.className = 'interrupt-draft-btn';
            interrupt.textContent = '⏸';
            interrupt.title = 'Interrupt and preserve partial context';
            interrupt.setAttribute('aria-label', interrupt.title);
            interrupt.addEventListener('click', interruptGeneration);
            const cancel = footer.querySelector('.cancel-draft-btn');
            if (cancel) cancel.insertAdjacentElement('afterend', interrupt);
            else footer.prepend(interrupt);
        }
        if (interrupt) interrupt.disabled = false;
    });
    setBrowserTabState('looming');
    scrollToBottom();
}

function hideGenStatus() {
    _pendingTurnStatus = null;
    _setLoomingPhaseStatus('');
    const inline = streamingDiv?.querySelector('.turn-lifecycle-status');
    if (inline) {
        inline.classList.add('hidden');
        const inlineText = inline.querySelector('.turn-lifecycle-text');
        if (inlineText) inlineText.textContent = '';
    }
}

function showRetryBar(errorMsg) {
    hideRetryBar();
    const container = document.getElementById('messages');
    const bar = document.createElement('div');
    bar.id = 'retry-bar';
    bar.className = 'retry-bar';
    bar.innerHTML = `
        <span class="retry-error">${escapeHtml(errorMsg)}</span>
        <button class="btn-small retry-btn" id="btn-retry">Retry</button>
        <button class="retry-dismiss" title="Dismiss">✕</button>
    `;
    bar.querySelector('#btn-retry').addEventListener('click', async () => {
        hideRetryBar();
        // Retry: send generate for the current active leaf
        if (State.ws && State.ws.readyState === WebSocket.OPEN) {
            try {
                const parentId = _currentVisibleLeafId();
                await selectServerLoomCursor(State.currentConvId, parentId);
                showGenStatus('Retrying...');
                const retryMsg = {
                    action: 'generate',
                    parent_id: parentId,
                    client_instance_id: _loomClientInstanceId,
                    loom_thread_id: State.loomCursor?.thread_id || null,
                };
                _attachCCSettings(retryMsg);
                State.ws.send(JSON.stringify(retryMsg));
            } catch (err) {
                showToast(err.detail || err.message || 'Retry target changed', 'error');
            }
        }
    });
    bar.querySelector('.retry-dismiss').addEventListener('click', () => {
        hideRetryBar();
    });
    container.appendChild(bar);
    scrollToBottom();
}

function hideRetryBar() {
    _launchRecoveryNotice = null;
    const existing = document.getElementById('retry-bar');
    if (existing) existing.remove();
}

function _sameMessageId(a, b) {
    if (a === undefined || a === null || b === undefined || b === null) return false;
    return String(a) === String(b);
}

function _currentVisibleLeafId() {
    const visible = (State.messages || []).filter(m => m && m.id != null);
    return visible.length ? visible[visible.length - 1].id : null;
}

async function _messageTopologyContract(parentId, topologyIntent, convId = State.currentConvId, capturedCursor = null, treeData = State.treeData) {
    let cursor = capturedCursor || State.loomCursors?.[String(convId)] || null;
    if (topologyIntent === 'new_thread') {
        if (!cursor || cursor.leaf_message_id != null) {
            throw new Error('This tab no longer points to an empty Loom thread');
        }
        if (parentId != null) {
            throw new Error('A standalone Loom thread cannot have a parent');
        }
    } else {
        if (parentId == null) {
            throw new Error('Choose an exact message before continuing this thread');
        }
        // Ordinary Send already has the exact selected leaf. Do not re-read
        // the mutable viewport after an asynchronous slash-command lookup.
        if (!_sameMessageId(cursor?.leaf_message_id, parentId)) {
            cursor = await selectServerLoomCursor(convId, parentId, treeData);
        }
    }
    return {
        parent_id: parentId,
        loom_thread_id: cursor.thread_id,
        cursor_id: cursor.cursor_id,
        cursor_revision: cursor.revision,
        expected_leaf_id: cursor.leaf_message_id,
        topology_intent: topologyIntent,
        client_instance_id: _loomClientInstanceId,
    };
}

function _acceptMessageCursor(message, convId = State.currentConvId) {
    if (message?.loom_cursor) _storeLoomCursor(message.loom_cursor);
    if (message?.id != null) rememberConversationLeaf(convId, message.id);
}

function _activeQueueParentId() {
    if (!_isActuallyStreaming()) return null;
    const draftId = State._followingDraftMsgId
        ?? State._liveStreamDraft?.id
        ?? streamingDiv?.dataset?.msgId;
    if (draftId === undefined || draftId === null || draftId === '') return null;
    const numericId = Number(draftId);
    return Number.isFinite(numericId) ? numericId : draftId;
}

function _streamParentMatchesVisibleBranch(parentId, draftMsgId) {
    // The server may already have advanced this page's durable cursor while
    // its old answer is still painted during launch/reconnect reconciliation.
    const cursorLeaf = State.loomCursor?.leaf_message_id;
    if (cursorLeaf != null && (_sameMessageId(cursorLeaf, parentId)
        || (draftMsgId != null && _sameMessageId(cursorLeaf, draftMsgId)))) return true;
    if (draftMsgId != null && (State.messages || []).some(m => _sameMessageId(m.id, draftMsgId))) {
        return true;
    }
    if (parentId == null) return _currentVisibleLeafId() == null;
    return _sameMessageId(parentId, _currentVisibleLeafId());
}

function _submittedReplyLeaf(nodes, anchor) {
    if (!anchor || anchor.role !== 'user') return anchor;
    const replies = nodes.filter(node => node.role === 'assistant'
        && _sameMessageId(node.parent_id, anchor.id)
        && String(node.loom_thread_id) === String(anchor.loom_thread_id));
    return replies.length === 1 ? replies[0] : anchor;
}

function _generationWindowOwnership(data) {
    if (!data) return false;
    const runId = _canonicalClientRunId(data);
    // Run identity is authoritative whenever present. The first stream_start
    // is the subscription handshake for a server-launched turn: the server has
    // already routed it to the exact launch socket, while the browser could not
    // know the newly allocated run id before receiving this event. Bootstrap
    // only from immutable launch provenance, never from focus or branch
    // visibility. Every later run event requires the recorded subscription.
    if (runId) {
        const eventConvId = data.conversation_id ?? data.conv_id;
        if (eventConvId != null && !_sameConvId(eventConvId, State.currentConvId)) return false;
        if (data.loom_thread_id != null && State.loomCursor?.thread_id != null
            && String(data.loom_thread_id) !== String(State.loomCursor.thread_id)) return false;
        const alreadyOwned = _subscribedRunIds.has(runId)
            || (State._followingGenId != null
                && runId === `gen:${State._followingGenId}`);
        if (alreadyOwned) return true;
        const sameClient = data.client_instance_id
            && String(data.client_instance_id) === String(_loomClientInstanceId);
        const sameConversation = eventConvId == null
            || _sameConvId(eventConvId, State.currentConvId);
        const currentThreadId = State.loomCursor?.thread_id ?? null;
        const sameThread = (data.loom_thread_id == null && currentThreadId == null)
            || (currentThreadId != null
                && data.loom_thread_id != null
                && String(data.loom_thread_id) === String(currentThreadId));
        const sameAnchor = _sendOwnerIsCurrent(_submittedSendOwner)
            || _sameMessageId(data.parent_id, State.loomCursor?.leaf_message_id)
            || _sameMessageId(data.draft_msg_id, State.loomCursor?.leaf_message_id)
            || (_pendingLaunch && _sameMessageId(_pendingLaunch.parentId, data.parent_id));
        if ((data.type === 'stream_start' || data.type === 'generation_preparing')
            && sameClient && sameConversation && sameThread && sameAnchor) {
            _subscribedRunIds.add(runId);
            return true;
        }
        return false;
    }
    if (data.client_instance_id
        && String(data.client_instance_id) === String(_loomClientInstanceId)) return true;
    return data.client_instance_id == null ? null : false;
}

// ── Live stream draft model: see /static/chat/live-draft.js ──

const _OWNED_STREAM_EVENT_TYPES = new Set([
    'generation_preparing',
    'thinking_start', 'thinking_end', 'thinking_chunk', 'stream_chunk',
    'tool_start', 'tool_input_chunk', 'tool_result', 'usage', 'chat_item',
    'model_attestation', 'stream_end', 'cancelled', 'interrupted', 'error', 'permission_request',
]);

function _isOurBranch(data) {
    if (_generationWindowOwnership(data) === false) return false;
    // Every run-scoped event must match the exact subscribed run.  This gate
    // intentionally runs before legacy branch checks below.
    const eventRunId = _canonicalClientRunId(data);
    if (eventRunId && !_subscribedRunIds.has(eventRunId)
        && !(State._followingGenId != null
            && eventRunId === `gen:${State._followingGenId}`)) return false;
    // If we're following a specific gen_id, only match that one
    if (State._followingGenId != null && data.gen_id != null) {
        return data.gen_id === State._followingGenId;
    }
    // If we're not streaming AND we've already established branch tracking, reject stale
    // parallel sibling events. But don't reject if tracking hasn't been set up yet —
    // that means we're in the pre-stream window (generate sent, stream_start not yet received).
    // Rejecting there silently drops error/status events for a generation that just failed fast.
    if (!State.isStreaming && data.gen_id != null &&
        (State._streamIsOurBranch !== undefined || State._followingGenId != null)) {
        return false;
    }
    // If we already determined this via stream_start, use cached result
    if (State._streamIsOurBranch !== undefined) return State._streamIsOurBranch;
    // For pre-stream messages (status, context_info), check parent_id if available
    if (data.parent_id != null || data.draft_msg_id != null) {
        return _streamParentMatchesVisibleBranch(data.parent_id, data.draft_msg_id);
    }
    if (_OWNED_STREAM_EVENT_TYPES.has(data.type) && data.gen_id != null) return false;
    // Unknown — assume ours (will be corrected on stream_start)
    return true;
}

// Event types that indicate the model/runtime is actively producing output
// or doing tool work — any of these should clear the pre-first-token
// "still working" indicator so it never lingers when activity is visible.
const _ACTIVITY_EVENT_TYPES = new Set([
    'stream_chunk',
    // thinking_chunk is handled in its switch case so an empty provider
    // heartbeat cannot falsely clear the waiting indicator.
    'tool_start', 'tool_input_chunk', 'tool_result', 'tool_use',
    'ask_user_question',
    'state_update', 'compact_boundary', 'compact_summary_ready', 'compact_done',
    'plan_ready', 'plan_landed', 'canvas_updated', 'image_describe', 'chat_item',
]);

const _RECONSTRUCT_QUEUE_EVENT_TYPES = new Set([
    'generation_preparing',
    'thinking_start', 'thinking_end', 'thinking_chunk',
    'stream_chunk', 'tool_start', 'tool_input_chunk', 'tool_result', 'chat_item',
    'usage', 'first_token', 'model_attestation', 'stream_end', 'generation_terminal', 'cancelled', 'interrupted', 'error', 'permission_request', 'generation_idle',
]);
let _queuedStreamEventsDuringReconstruct = [];

function _queueStreamEventDuringReconstruct(data) {
    if (!State._reconstructing || !_RECONSTRUCT_QUEUE_EVENT_TYPES.has(data.type)) return false;
    if (data.gen_id != null && State._followingGenId != null && data.gen_id !== State._followingGenId) {
        return false;
    }
    if (State._streamIsOurBranch === false) return false;
    _queuedStreamEventsDuringReconstruct.push(data);
    return true;
}

function _drainQueuedStreamEvents() {
    if (!_queuedStreamEventsDuringReconstruct.length) return;
    const queued = _queuedStreamEventsDuringReconstruct;
    _queuedStreamEventsDuringReconstruct = [];
    for (const event of queued) {
        handleWSMessage(event);
    }
}

function _permissionBelongsToVisibleBranch(data) {
    if (data.gen_id != null && State._followingGenId != null) {
        return String(data.gen_id) === String(State._followingGenId);
    }
    return _isOurBranch(data);
}

function _agentRunForEvent(runId) {
    if (!runId) return null;
    const id = String(runId).replace(/^agent:/, '');
    let run = (State.agentRuns || []).find(item => String(item.run_id) === id);
    if (!run) {
        run = { run_id: id, conversation_id: State.currentConvId };
        State.agentRuns = [...(State.agentRuns || []), run];
    }
    return run;
}

// ── Loom-managed child agent activity: see /static/chat/agents.js ──

const _resolvedPermissionNoticeIds = new Set();
const _dismissedPermissionNoticeIds = new Set((() => {
    try {const value=JSON.parse(localStorage.getItem('exo-dismissed-permission-notices') || '[]');
        return Array.isArray(value)?value.filter(id=>typeof id==='string').slice(-512):[];
    } catch {return [];}
})());
function _dismissPermissionNotice(requestId, render = true) {
    _dismissedPermissionNoticeIds.add(String(requestId));
    while (_dismissedPermissionNoticeIds.size > 512) _dismissedPermissionNoticeIds.delete(_dismissedPermissionNoticeIds.values().next().value);
    try {localStorage.setItem('exo-dismissed-permission-notices',JSON.stringify([..._dismissedPermissionNoticeIds]));} catch {}
    for (let i=_notifications.length-1;i>=0;i--) {
        if (_notifications[i].type==='permission-notice' && _notifications[i].requestId===requestId) _notifications.splice(i,1);
    }
    if(render){_renderNotifBell();_renderNotifDropdown();}
}
function handleWSMessage(data) {
    // Child runs are durable supervisor activity, not conversation messages.
    // Consume them before any legacy chat switch can append or navigate.
    if (data?.scope === 'run' && String(data.run_id || '').startsWith('agent:')) {
        _handleAgentEvent(data);
        return;
    }
    if (data?.type === 'swarm_updated' || data?.type === 'swarm_deleted') {
        if (typeof handleSwarmWSUpdate === 'function') handleSwarmWSUpdate(data);
        return;
    }
    if (['stream_end', 'generation_terminal', 'cancelled', 'interrupted', 'error'].includes(data.type)
        && data.conv_id != null && _canonicalClientRunId(data)) {
        _recentTerminalRuns.set(_terminalRunKey(data.conv_id, _canonicalClientRunId(data)),
            data.message?.id ?? data.draft_msg_id ?? null);
        if (_recentTerminalRuns.size > 128) {
            _recentTerminalRuns.delete(_recentTerminalRuns.keys().next().value);
        }
    }
    if (_queueStreamEventDuringReconstruct(data)) return;
    if (['generation_preparing', 'stream_start', 'stream_chunk', 'thinking_chunk',
        'tool_start', 'tool_result', 'stream_end', 'generation_terminal',
        'cancelled', 'interrupted', 'error'].includes(data.type)
        && _sameConvId(data.conv_id ?? State.currentConvId, State.currentConvId)
        && (data.gen_id == null || State._followingGenId == null
            || String(data.gen_id) === String(State._followingGenId))) {
        State._liveStreamEventSeq = (State._liveStreamEventSeq || 0) + 1;
        if (['stream_end', 'generation_terminal', 'cancelled', 'interrupted', 'error'].includes(data.type)
            && _canonicalClientRunId(data)) {
            State._terminalEventSeq = (State._terminalEventSeq || 0) + 1;
        }
    }
    if (_ACTIVITY_EVENT_TYPES.has(data.type) && _isOurBranch(data)) _removeStreamWaiting();
    switch (data.type) {
        case 'chat_item': {
            if (!_isOurBranch(data)) break;
            const message = State.messages.find(m => _sameMessageId(m.id, data.draft_msg_id));
            if (message) {
                let items = parseChatItems(message.chat_items);
                if (!items.some(item => item.id === data.item.id)) items.push(data.item);
                message.chat_items = JSON.stringify(items);
                if (_sameMessageId(State._liveStreamDraft?.id, message.id)) State._liveStreamDraft.chat_items = message.chat_items;
            }
            const element = document.querySelector(`.message[data-msg-id="${data.draft_msg_id}"]`);
            if (element) {
                const container = _chatPresentationContainer(element);
                if (!container.querySelector(`[data-chat-item-id="${CSS.escape(data.item.id)}"]`)) {
                    container.insertAdjacentHTML('beforeend', renderChatItem(data.item));
                }
                scrollToBottom();
            }
            break;
        }
        case 'permission_notice': {
            const index = _notifications.findIndex(n => n.requestId === data.request_id
                && (n.type === 'permission' || n.type === 'permission-notice'));
            if (data.status === 'resolved') {
                _resolvedPermissionNoticeIds.add(data.request_id);
                if (_resolvedPermissionNoticeIds.size > 512) _resolvedPermissionNoticeIds.delete(_resolvedPermissionNoticeIds.values().next().value);
                if (index !== -1 && _notifications[index].type === 'permission-notice') _notifications.splice(index, 1);
                else if (index !== -1 && _notifications[index].notificationReview && !_notifications[index].answering) {
                    resolvePermissionNotification(data.request_id, false, 'Resolved on another page.', 'external');
                }
            } else if (data.status === 'pending' && index === -1 && !_resolvedPermissionNoticeIds.has(data.request_id)
                && !_dismissedPermissionNoticeIds.has(String(data.request_id))) {
                _notifications.unshift({type: 'permission-notice', requestId: data.request_id,
                    convId: data.conv_id, messageId: data.message_id, time: new Date()});
                // A child started after load is not subscribed yet, so its approval never
                // reaches the Agents pill. A run-list refresh subscribes it and replays the request.
                if (typeof refreshAgentRuns === 'function') void refreshAgentRuns();
            }
            _renderNotifBell();
            if (!document.getElementById('notif-dropdown')?.classList.contains('hidden')) _renderNotifDropdown();
            break;
        }
        case 'permission_run': {
            // Sent only to pages that may recover this run's approval. A page that does not follow that
            // reply, such as one opened mid-stream, subscribes so the pending request replays inline.
            const askingRun = String(data.run_id || '');
            if (askingRun.startsWith('gen:') && _sameConvId(data.conv_id, State.currentConvId)
                && !_subscribedRunIds.has(askingRun) && State.ws?.readyState === WebSocket.OPEN) {
                State.ws.send(JSON.stringify({action: 'subscribe_run', run_id: askingRun}));
            }
            break;
        }
        case 'generation_terminal': {
            // Heartbeat recovery of a dropped terminal event. A stale reply
            // cannot finish a newer stream, even after gen IDs are reused.
            if (!_sameMessageId(data.conv_id, State.currentConvId)
                || _canonicalClientRunId(data) !== `gen:${State._followingGenId}`
                || !_sameMessageId(data.message?.id, State._followingDraftMsgId)) break;
            const visible = streamingDiv?.isConnected ? streamingDiv
                : document.querySelector(`.message[data-msg-id="${data.message.id}"]`);
            if (visible && !visible.querySelector('.edit-message-input')) {
                streamingDiv = visible;
                finalizeStreamingMessage(data.message, null, {preserveViewport: true});
            } else {
                _stopGenTimer();
                _stopStreamWaitingTicker();
                const index = State.messages.findIndex(m => _sameMessageId(m.id, data.message.id));
                if (index >= 0) State.messages[index] = data.message;
                streamingDiv = null;
            }
            _clearTerminalStreamState();
            hideGenStatus();
            const lifecycle = data.message.turn_lifecycle_state;
            setBrowserTabState(['failed', 'partial_failed'].includes(lifecycle) ? 'error'
                : ['cancelled', 'interrupted'].includes(lifecycle) ? 'idle' : 'done');
            // Do not navigate, dispatch queues, replace editors, or announce
            // completion again. This only repairs the exact message card.
            refreshTree();
            break;
        }
        case 'run_subscription':
            if (data.subscribed && data.run_id) _subscribedRunIds.add(String(data.run_id));
            if (data.removed && data.run_id) _subscribedRunIds.delete(String(data.run_id));
            break;

        case 'agent_event':
            _handleAgentEvent(data);
            break;

        case 'generation_preparing': {
            if (_generationWindowOwnership(data) !== true) break;
            const runId = _canonicalClientRunId(data);
            const sameTurn = runId && (runId === _pendingLaunch?.runId
                || runId === `gen:${State._followingGenId}`);
            if (!sameTurn || !_streamStartTime) _streamStartTime = Date.now();
            if (runId) _subscribedRunIds.add(runId);
            State._streamIsOurBranch = true;
            State._followingGenId = data.gen_id ?? State._followingGenId ?? null;
            State._followingDraftMsgId = data.draft_msg_id ?? null;
            State.isStreaming = true;
            _pendingLaunch = {
                genId: data.gen_id ?? null,
                runId,
                parentId: data.parent_id ?? null,
                threadId: data.loom_thread_id ?? null,
            };
            if (!_streamStartTime) _streamStartTime = Date.now();
            if (!streamingDiv || !streamingDiv.isConnected) {
                appendStreamingMessage(data.cc_model || data.local_model);
            }
            showGenStatus(data.text || 'Preparing turn…');
            break;
        }

        case 'context_info':
            if (!_isOurBranch(data)) break;
            updateContextInfo(data);
            if (data.was_compactified) {
                const summ = data.summarized_count || '?';
                const verb = data.verbatim_count || '?';
                showGenStatus(`Context: ${data.total_tokens.toLocaleString()} tokens (${summ} summarized, ${verb} verbatim) — Waiting for model...`);
            } else {
                showGenStatus(`Context: ${data.total_tokens.toLocaleString()} tokens — Waiting for model...`);
            }
            break;

        case 'compact_boundary':
            if (!_isOurBranch(data)) break;
            // Every harness inserts a boundary above the owned reply.
            // When streaming, we CAN'T call switchToBranch — it rebuilds the
            // DOM and detaches the streamingDiv, so the incoming stream chunks
            // pile into an orphan div. Instead, splice the marker into State
            // and insert it DIRECTLY BEFORE the streaming div so the visual
            // order matches the tree (parent → [compact marker] → draft).
            State._compactedThisGen = true;
            State._compactData = data;
            if (State.isStreaming) showGenStatus('Context compacted — continuing generation...');
            if (data.marker_id) {
                if (State.messages.some(m => _sameMessageId(m.id, data.marker_id))) break;
                const trigger = data.trigger || 'auto';
                const preTokens = data.pre_tokens;
                const tokenInfo = preTokens ? ` — ${preTokens.toLocaleString()} tokens before` : '';
                // Harness-invariant markers carry their own text (Goose, Codex,
                // local guard); Claude's historical shape is rebuilt when the
                // server does not supply one.
                const markerContent = data.text
                    || `[CC context compactified (${trigger})${tokenInfo}]`;
                // Find the draft (streaming) message — it should be the active leaf.
                const draftId = Object.prototype.hasOwnProperty.call(data, 'draft_msg_id')
                    ? data.draft_msg_id : State._followingDraftMsgId ?? streamingDiv?.dataset.msgId;
                const draftMsg = State.messages.find(m => _sameMessageId(m.id, draftId));
                const markerMsg = {
                    id: data.marker_id,
                    role: 'system',
                    content: markerContent,
                    parent_id: data.parent_id ?? (draftMsg ? draftMsg.parent_id : null),
                };
                // Re-parent the draft under the marker in local state so ordering is stable.
                if (draftMsg) draftMsg.parent_id = data.marker_id;

                // Insert into State.messages right before the draft (or at end)
                if (draftMsg) {
                    const draftIdx = State.messages.indexOf(draftMsg);
                    if (draftIdx >= 0) {
                        State.messages.splice(draftIdx, 0, markerMsg);
                    } else {
                        State.messages.push(markerMsg);
                    }
                } else {
                    State.messages.push(markerMsg);
                }

                // DOM insert: put the marker right before streamingDiv if it
                // exists and is attached, else just append to messages container.
                const container = document.getElementById('messages');
                const markerEl = createMessageElement(markerMsg);
                const anchorEl = draftMsg && container?.querySelector(`.message[data-msg-id="${draftMsg.id}"]`);
                if (anchorEl) {
                    container.insertBefore(markerEl, anchorEl);
                } else if (draftMsg && streamingDiv && streamingDiv.parentNode === container) {
                    container.insertBefore(markerEl, streamingDiv);
                } else if (container) {
                    container.appendChild(markerEl);
                }
                refreshTree();
            } else {
                loadMessages(State.currentConvId);
            }
            break;

        case 'compact_done':
            if (!_isOurBranch(data)) break;
            if (data.checkpoint_only) {
                hideGenStatus();
                if (data.success) showToast('Checkpoint saved. Your next turn will start from it; original history is preserved.', 6000);
                break; // No message/cursor changed; never rebuild the viewport.
            }
            // Compaction finished — clear status and reload to show the new branch
            hideGenStatus();
            loadMessages(State.currentConvId);
            break;

        case 'compact_summary_ready':
            if (!_isOurBranch(data)) break;
            // Background task patched the marker row with the narrative summary.
            // Update the marker element in place (if it's visible) so the user
            // can expand "Previously" without a reload.
            if (data.marker_id) {
                const markerEl = document.querySelector(`.compact-marker[data-msg-id="${data.marker_id}"]`);
                if (markerEl) {
                    const summaryBox = markerEl.querySelector('.compact-marker-summary');
                    if (summaryBox && data.summary) {
                        summaryBox.innerHTML = formatContent(data.summary);
                    }
                }
                // Sync State.messages so re-renders keep the summary
                const m = State.messages?.find(x => x.id === data.marker_id);
                if (m && data.summary) {
                    const header = (m.content || '').split('\n', 1)[0];
                    m.content = header + '\n\n---\nPreviously:\n' + data.summary;
                }
            }
            break;

        case 'status':
            if (!_isOurBranch(data)) break;
            showGenStatus(data.text || 'Looming...');
            break;

        case 'first_token': {
            if (!_isOurBranch(data)) break;
            _removeStreamWaiting();
            const draft = _ensureLiveStreamDraft(data);
            if (draft) draft.time_to_first_token_ms = data.elapsed_ms;
            break;
        }

        case 'model_attestation': {
            if (!_isOurBranch(data)) break;
            const attestation = _parseModelAttestation(data.attestation);
            if (!attestation) break;
            _updateStreamingModelAttestation(attestation);
            const draft = _ensureLiveStreamDraft(data)
                || State.messages?.find(m => _sameMessageId(m.id, data.draft_msg_id));
            if (draft) draft.model_attestation = JSON.stringify(attestation);
            break;
        }

        case 'conv_field_update':
            // Server resolved a field after the fact (e.g. the model Hermes
            // actually used when the conv had none pinned).
            if (State.currentConv) {
                for (const [k, v] of Object.entries(data)) {
                    if (k !== 'type') State.currentConv[k] = v;
                }
            }
            break;

        case 'image_describe': {
            const msg = State.messages.find(m => m.id === data.message_id);
            if (msg) {
                let existing = {};
                if (msg.image_alt) {
                    try { existing = JSON.parse(msg.image_alt) || {}; } catch { existing = {}; }
                }
                msg.image_alt = JSON.stringify({ ...existing, ...(data.descriptions || {}) });
            }
            const msgEl = document.querySelector(`.message[data-msg-id="${data.message_id}"]`);
            if (msgEl && data.descriptions) {
                for (const [filename, desc] of Object.entries(data.descriptions)) {
                    const figs = msgEl.querySelectorAll(`.message-image-figure[data-img-name="${CSS.escape(filename)}"]`);
                    figs.forEach(fig => {
                        let cap = fig.querySelector('.image-description');
                        if (!cap) {
                            cap = document.createElement('figcaption');
                            cap.className = 'image-description';
                            cap.title = 'From vision model';
                            fig.appendChild(cap);
                        }
                        cap.textContent = desc;
                    });
                }
            }
            break;
        }

        case 'describe_start': {
            // Create a describe message element with spinner
            const parentMsgEl = document.querySelector(`.message[data-parent-msg-id="${data.parent_msg_id}"]`)
                || document.querySelector(`.message[data-msg-id="${data.parent_msg_id}"]`);
            const container = document.getElementById('messages');
            const describeDiv = document.createElement('div');
            describeDiv.className = 'message system message-describing';
            describeDiv.dataset.parentMsgId = data.parent_msg_id;
            describeDiv.dataset.describePending = 'true';

            const modelLabel = data.model || 'vision model';
            describeDiv.innerHTML =
                '<div class="message-header">' +
                    '<div class="message-header-left">' +
                        '<span class="describe-label">Describing Image — ' + escapeHtml(modelLabel) + '</span>' +
                    '</div>' +
                    '<div class="message-actions">' +
                        '<span class="gen-timer">0:00</span>' +
                    '</div>' +
                '</div>' +
                '<div class="describe-content">' +
                    '<span class="describe-spinner">' +
                        '<span class="loom-anim"></span>' +
                        ' Describing...' +
                    '</span>' +
                '</div>';

            if (parentMsgEl && parentMsgEl.nextSibling) {
                container.insertBefore(describeDiv, parentMsgEl.nextSibling);
            } else {
                container.appendChild(describeDiv);
            }

            // Start timer
            if (!State._describeTimers) State._describeTimers = {};
            State._describeTimers[data.parent_msg_id] = {
                start: Date.now(),
                element: describeDiv,
                interval: setInterval(() => {
                    const elapsed = Math.floor((Date.now() - State._describeTimers[data.parent_msg_id].start) / 1000);
                    const timerEl = describeDiv.querySelector('.gen-timer');
                    if (timerEl) timerEl.textContent = _formatElapsed(elapsed);
                }, 1000)
            };

            showGenStatus('Describing image (' + modelLabel + ')...');
            break;
        }

        case 'describe_done': {
            // Update the describe message with results
            const describeDiv = document.querySelector(`.message-describing[data-parent-msg-id="${data.parent_msg_id}"]`);

            // Also update image_describe for backwards compat
            const msg = State.messages.find(m => m.id === data.parent_msg_id);
            if (msg) {
                let existing = {};
                if (msg.image_alt) {
                    try { existing = JSON.parse(msg.image_alt) || {}; } catch { existing = {}; }
                }
                msg.image_alt = JSON.stringify({ ...existing, ...(data.descriptions || {}) });
            }

            if (describeDiv) {
                const timerData = State._describeTimers && State._describeTimers[data.parent_msg_id];
                if (timerData && timerData.interval) {
                    clearInterval(timerData.interval);
                    const elapsed = Math.floor(data.elapsed_ms / 1000);
                    const timerEl = describeDiv.querySelector('.gen-timer');
                    if (timerEl) timerEl.textContent = _formatElapsed(elapsed);
                }

                // Build description text
                let descText = '';
                if (data.descriptions) {
                    for (const [filename, desc] of Object.entries(data.descriptions)) {
                        if (descText) descText += '\n\n';
                        descText += desc;
                    }
                }

                const contentDiv = describeDiv.querySelector('.describe-content');
                if (contentDiv) {
                    contentDiv.innerHTML = formatContent(descText);
                }

                // Add reroll button
                const actionsDiv = describeDiv.querySelector('.message-actions');
                if (actionsDiv && !describeDiv.querySelector('.describe-reroll')) {
                    const rerollBtn = document.createElement('button');
                    rerollBtn.className = 'btn-small describe-reroll';
                    rerollBtn.innerHTML = '&#x21BB;';
                    rerollBtn.title = 'Re-describe';
                    rerollBtn.onclick = () => rerollDescribe(State.currentConvId, data.parent_msg_id);
                    actionsDiv.insertBefore(rerollBtn, actionsDiv.firstChild);
                }

                describeDiv.dataset.describePending = 'false';
            }

            showGenStatus('Image described — Generating...');
            break;
        }

        case 'stream_start': {
            const parentId = data.parent_id;
            const windowOwnership = _generationWindowOwnership(data);
            const exactRunOwned = windowOwnership === true;
            const eventRunId = _canonicalClientRunId(data);
            const pendingMatch = !!(_pendingLaunch && eventRunId
                && _pendingLaunch.runId === eventRunId);
            // If the isStreaming flag leaked from a previous turn (no live
            // streamingDiv attached) clear it now so we actually create a
            // fresh div for this stream. Without this, stream chunks fall
            // into the void and the user has to refresh to see anything.
            if (State.isStreaming && !_isActuallyStreaming()) {
                console.log('[WS] stream_start: clearing leaked isStreaming flag');
                _resetStreamState();
            }
            // Only follow the FIRST stream on our branch — parallel siblings stream silently
            // The exact run subscription decides ownership. The visible leaf
            // is deliberately irrelevant: rendering may lag the atomic
            // message+launch response, and browser focus must never decide
            // which in-flight turn belongs here.
            const shouldFollow = exactRunOwned && (!State.isStreaming || pendingMatch);
            console.log('[WS] stream_start parent_id=', parentId, 'gen_id=', data.gen_id, 'follow=', shouldFollow);

            if (shouldFollow) {
                State._streamIsOurBranch = true;
                State._followingGenId = data.gen_id ?? null;
                if (data.run_id != null) _subscribedRunIds.add(String(data.run_id));
                else if (data.gen_id != null) _subscribedRunIds.add(`gen:${data.gen_id}`);
                State._followingDraftMsgId = data.draft_msg_id ?? null;
                const currentLeaf = State.loomCursor?.leaf_message_id;
                // The atomic message+launch endpoint starts the provider before
                // returning its user row. An exact subscribed stream_start can
                // therefore beat the POST response that advances this page
                // from the empty/root cursor to `parentId`. `pendingMatch` is
                // run ownership evidence for this window, so it is safe to
                // follow that draft; visible focus or conversation-global state
                // is never used as authority.
                const matchesCurrentBranch = pendingMatch
                    || parentId == null
                    || _sameMessageId(currentLeaf, parentId);
                if (data.draft_msg_id != null && matchesCurrentBranch) {
                    rememberConversationLeaf(State.currentConvId, data.draft_msg_id);
                    State._cursorSyncPromise = selectServerLoomCursor(
                        State.currentConvId, data.draft_msg_id
                    ).catch(err => {
                        console.warn('[Loom] Could not follow the durable draft cursor:', err);
                        return null;
                    });
                }
                State.isStreaming = true;
                State._parallelCount = (State._parallelCount || 0) + 1;
                _streamTokenCount = 0;
                if (!pendingMatch || !_streamStartTime) _streamStartTime = Date.now();
                _streamBuffer = '';
                _streamFlushTimer = null;
                hideRetryBar();
                hidePlanBar();
                const draft = _ensureLiveStreamDraft(data);
                if (pendingMatch && streamingDiv?.isConnected) {
                    if (data.draft_msg_id != null) streamingDiv.dataset.msgId = data.draft_msg_id;
                    _updateStreamingModelAttestation(draft?.model_attestation, data.cc_model || data.local_model);
                } else {
                    appendStreamingMessage(
                        data.cc_model || data.local_model,
                        draft?.model_attestation,
                        data.draft_msg_id,
                        draft?.session_continuity,
                    );
                }
                _pendingLaunch = null;
                showGenStatus(data.status_text || 'Waiting for first token…');
            } else if (exactRunOwned) {
                // Parallel sibling — count it but don't render
                State._parallelCount = (State._parallelCount || 0) + 1;
            } else if (!State.isStreaming) {
                State._streamIsOurBranch = false;
            }
            // Refresh tree to show ghost/draft nodes for all parallel generations
            refreshTree();
            break;
        }

        case 'thinking_start':
            if (!_isOurBranch(data)) break;
            // Only show for CC/Local modes (Weave already has "Looming..." footer)
            if (State.currentConv && State.currentConv.mode !== 'weave') {
                showThinkingIndicator();
            }
            break;

        case 'thinking_end':
            if (!_isOurBranch(data)) break;
            hideThinkingIndicator();
            _streamTokenCount = 0;
            break;

        case 'stream_chunk':
            if (!State._streamIsOurBranch) break;
            hideGenStatus();
            _streamTokenCount++;
            _lastChunkAt = Date.now();
            _appendLiveDraftText(data.content);
            appendStreamChunk(data.content);
            break;

        case 'tool_start':
            if (!State._streamIsOurBranch) break;
            hideGenStatus();
            _startLiveDraftTool(data);
            appendToolBlock(data.name, data.tool_id, data.ooda);
            break;

        case 'tool_input_chunk':
            if (!State._streamIsOurBranch) break;
            _removeStreamWaiting();
            {
                const tool = _liveDraftTool(data.tool_id);
                if (tool) tool.input = (tool.input || '') + (data.content || '');
            }
            appendToolInput(data.content, data.tool_id);
            break;

        case 'tool_result':
            if (!State._streamIsOurBranch) break;
            _removeStreamWaiting();
            {
                const tool = _liveDraftTool(data.tool_id);
                if (tool) {
                    tool.result = data.content || '';
                    if (data.image_url) tool.image_url = data.image_url;
                }
            }
            finalizeToolBlock(data.content, data.tool_id, data.image_url, data.is_error);
            break;

        case 'thinking_chunk':
            if (!State._streamIsOurBranch) break;
            if (!data.content) break;
            // Non-empty thinking is provider output: the model has connected,
            // even when ordinary response text has not started yet.
            _removeStreamWaiting();
            _appendLiveDraftThinking(data.content);
            appendThinkingChunk(data.content);
            break;

        case 'usage': {
            if (!State._streamIsOurBranch) break;
            const draft = _ensureLiveStreamDraft(data);
            if (draft) {
                draft.turn_input_tokens = data.input_tokens || draft.turn_input_tokens || 0;
                draft.turn_output_tokens = data.output_tokens || draft.turn_output_tokens || 0;
            }
            if (typeof scheduleWorkspaceRender === 'function') scheduleWorkspaceRender();
            if (!streamingDiv) break;
            const tokEl = streamingDiv.querySelector('.gen-token-info');
            if (tokEl) {
                tokEl.textContent = (data.input_tokens ? 'in ' + _fmtTok(data.input_tokens) + ' ' : '') + 'out ' + _fmtTok(data.output_tokens) + ' - ';
                tokEl.dataset.hasUsage = '1';  // stop timer from overwriting with chunk count
            }
            if (State._streamIsOurBranch && data.finish_reason === 'length') {
                showToast('Response reached its generation ceiling and may be incomplete. Increase the ceiling or turn Thinking off.', 'warning');
            }
            // If output tokens registered, work is happening — drop the
            // pre-first-token indicator even if no chunks/tools fired yet.
            if ((data.output_tokens || 0) > 0) _removeStreamWaiting();
            // Compaction banner removed — branch fork is the visual cue now
            break;
        }

        case 'rate_limit_info': {
            const rd = data.data || {};
            let delayStr = '';
            if (rd.retry_after_seconds) delayStr = ` (retry in ${rd.retry_after_seconds}s)`;
            else if (rd.retry_delay_ms) delayStr = ` (retry in ${Math.round(rd.retry_delay_ms / 1000)}s)`;
            else if (rd.resets_at) {
                const diff = Math.round((new Date(rd.resets_at) - new Date()) / 1000);
                if (diff > 0) delayStr = ` (retry in ${diff}s)`;
            }
            const note = `Rate limit hit — waiting on API${delayStr}`;
            showToast(note, 'error');
            if (State._streamIsOurBranch && streamingDiv) {
                const waitEl = streamingDiv.querySelector('.generating-placeholder');
                if (waitEl) waitEl.innerHTML = '<span class="thinking-dots"></span> ' + escapeHtml(note);
            }
            break;
        }

        case 'ask_user_question':
            renderAskUserQuestion(data.questions, data.tool_id);
            break;

        case 'plan_ready':
            // This is informational. The scoped permission_request owns plan
            // approval; sending a new chat turn cannot resolve that request.
            if (document.hidden && typeof Notification !== 'undefined' && Notification.permission === 'granted') {
                new Notification('EXO — Plan Ready', {
                    body: 'Plan awaiting review' + (data.plan_file ? ': ' + data.plan_file : ''),
                    icon: '/static/exoloom/icon.png',
                });
            }
            break;

        case 'permission_request': {
            if (_resolvedPermissionNoticeIds.has(data.request_id)) break;
            const permissionIsVisible = _permissionBelongsToVisibleBranch(data);
            // Permission request landing means tool work is happening — drop the
            // "still waiting for first token" indicator.
            if (permissionIsVisible) _removeStreamWaiting();
            // Always add to notification bell (works from any conversation)
            addPermissionNotification(data);
            // Also render inline if we're viewing the right conversation.
            // If a snapshot reconstruction is in flight, queue the prompt —
            // rendering it now would attach it to a streamingDiv that's about
            // to be destroyed by _reconstructFromSnapshot's remove+re-append.
            if (permissionIsVisible && (!data.conv_id || _sameConvId(data.conv_id, State.currentConvId))) {
                setBrowserTabState('permission');
                if (State._reconstructing) {
                    (State._pendingPermPrompts = State._pendingPermPrompts || []).push(data);
                } else {
                    showPermissionPrompt(data);
                }
            }
            // Push notification if tab is hidden
            if (document.hidden && typeof Notification !== 'undefined' && Notification.permission === 'granted') {
                const n = new Notification('EXO — Permission Request', {
                    body: `${data.tool_name}: ${(data.input_summary || '').substring(0, 100)}`,
                    icon: '/static/exoloom/icon.png',
                    tag: 'perm-' + data.request_id,
                    requireInteraction: true,
                });
                n.onclick = () => { window.focus(); n.close(); };
            }
            break;
        }

        case 'branch_content_changed':
            // Metadata-only notification. Refetch only when this page already
            // renders the changed message; never navigate to another branch.
            if ((State.messages || []).some(m => _sameMessageId(m.id, data.message_id))) {
                _refreshHeldMessage(data.message_id);
            }
            break;

        case 'permission_resolved':
            resolvePermissionPrompt(data.request_id, data.allowed, data.feedback || '', data.decision_source);
            resolvePermissionNotification(data.request_id, data.allowed, data.feedback || '', data.decision_source);
            if (State.isStreaming) setBrowserTabState('looming');
            syncBrowserTabState();
            break;

        case 'cc_debug_event':
            console.log('[CC debug]', data.event_type, data.data);
            break;

        case 'branch_landed': {
            // Global notification — a generation completed somewhere (maybe another conversation)
            const isCurrentConv = _sameConvId(data.conv_id, State.currentConvId);
            const landedMessageIsVisible = isCurrentConv
                && State.currentView === 'chat'
                && !document.hidden
                && (State.messages || []).some(message =>
                    _sameMessageId(message.id, data.message_id)
                );
            if (!landedMessageIsVisible) {
                _addBranchActivityNotification({
                    type: 'branch',
                    branchActivity: true,
                    id: data.message_id,
                    convId: data.conv_id,
                    convTitle: data.conv_title || 'Conversation',
                    parentId: null,
                    preview: (data.preview || 'Response complete').slice(0, 120),
                    time: new Date(),
                });
            } else {
                markBranchActivitySeen(data.conv_id, [data.message_id]);
            }
            // Other windows do not receive this generation's private token
            // stream. Refresh their tree from this content-free completion
            // notice without changing the branch each window is viewing.
            if (isCurrentConv) {
                refreshTree();
                // Reconcile this page's cursor, never navigate to the notice's leaf.
                if (!State.isStreaming && !State._terminalSettlementPromise) {
                    loadMessages(State.currentConvId, { preserveView: true });
                }
            }
            if (isCurrentConv && (State.messages || []).some(message =>
                _sameMessageId(message.id, data.message_id)
            )) {
                setBrowserTabState('done');
            }
            refreshParallelBranchActivity();
            // Browser push if tab hidden
            if (document.hidden && typeof Notification !== 'undefined' && Notification.permission === 'granted') {
                new Notification('EX umbra Omnia', {
                    body: `${data.conv_title || 'Conversation'} — response complete`,
                    icon: '/static/exoloom/icon.png',
                });
            }
            break;
        }

        case 'workspace_change_report': {
            const changed = Number(data.changed_count || 0);
            const removed = Number(data.removed_lines || 0);
            const deleted = Number(data.deleted_count || 0);
            const warningText = (data.warnings || []).join('; ');
            const summary = `${changed} workspace file${changed === 1 ? '' : 's'} changed`
                + (deleted ? `, ${deleted} deleted` : '')
                + (removed ? `, ${removed} lines removed` : '');
            _notifications.unshift({
                type: 'workspace',
                convId: data.conv_id ?? State.currentConvId,
                summary,
                warningText,
                manifestPath: data.manifest_path || '',
                changedFiles: data.changed_files || [],
                time: new Date(),
            });
            _renderNotifBell();
            showToast(warningText ? `Workspace warning: ${warningText}` : summary, warningText ? 'error' : 'warning');
            break;
        }

        case 'plan_landed': {
            const isCurrentConv = _sameConvId(data.conv_id, State.currentConvId);
            const isWatching = isCurrentConv && State.currentView === 'chat' && !document.hidden;
            if (!isWatching) {
                _notifications.push({
                    type: 'branch',
                    id: Date.now(),
                    convId: data.conv_id,
                    convTitle: data.conv_title || 'Conversation',
                    parentId: null,
                    preview: 'Plan ready' + (data.plan_file ? ' — ' + data.plan_file : ''),
                    time: new Date(),
                });
                _renderNotifBell();
            }
            if (document.hidden && typeof Notification !== 'undefined' && Notification.permission === 'granted') {
                new Notification('EXO — Plan Ready', {
                    body: `${data.conv_title || 'Conversation'} — plan awaiting review`,
                    icon: '/static/exoloom/icon.png',
                });
            }
            break;
        }

        case 'canvas_updated':
            refreshCanvasIframe();
            break;

        case 'state_update':
            // OODA harness updated branch state — refresh with branch-aware data
            if (State.currentConvId) {
                const leaf = State.messages?.filter(m => m.role !== 'system').slice(-1)[0];
                const stateUrl = leaf
                    ? `/api/conversations/${State.currentConvId}/branch-state/${leaf.id}`
                    : `/api/conversations/${State.currentConvId}/state`;
                API.get(stateUrl).then(cards => {
                    State.stateCards = cards;
                    if (typeof renderStateCards === 'function') renderStateCards();
                });
            }
            break;

        case 'queue_state': {
            const changed = _applyGenerationQueueState(data.items || []);
            if (changed && !State.isStreaming && !State._reconstructing) {
                renderMessages();
            }
            break;
        }

        case 'queue_changed':
            _refreshQueuedGeneration(State.currentConvId).then(changed => {
                if (changed && !State.isStreaming && !State._reconstructing) {
                    loadMessages(State.currentConvId);
                }
            });
            break;

        case 'queue_started': {
            // Queue lifecycle is durable shared state. Every tab viewing this
            // exact thread may clear the queued styling, but only the authoring
            // tab follows the run or changes its status text.
            const isOrigin = !data.client_instance_id
                || String(data.client_instance_id) === String(_loomClientInstanceId);
            _generationQueueItems = _generationQueueItems.filter(
                item => !_sameMessageId(item.user_msg_id, data.user_msg_id)
            );
            const queuedId = data.user_msg_id;
            const queuedMessage = (State.messages || []).find(
                message => _sameMessageId(message.id, queuedId)
            );
            if (queuedMessage) {
                queuedMessage.queued = false;
                delete queuedMessage.queue_status;
                delete queuedMessage.queue_after_draft_id;
            }
            if (_queuedGeneration && _sameMessageId(_queuedGeneration.id, queuedId)) {
                _queuedGeneration = null;
            }
            const queuedEl = document.querySelector(`.message[data-msg-id="${queuedId}"]`);
            if (queuedEl) {
                _syncQueuedMessagePresentation(queuedEl, { queued: false });
            }
            if (isOrigin) {
                showGenStatus('Sending queued message...');
            }
            break;
        }

        case 'stream_end': {
            // Is this the stream we're following, or a parallel sibling?
            const isFollowed = State._followingGenId != null
                ? data.gen_id === State._followingGenId
                : State._streamIsOurBranch;
            // Decrement parallel counter
            if (State._parallelCount > 0) State._parallelCount--;
            const allDone = !State._parallelCount;

            if (!isFollowed) {
                // Parallel sibling finished — refresh tree (bell handled by branch_landed)
                refreshTree();
                // If the completed message is on our current branch (e.g. user navigated
                // to a draft that just finished), reload messages to show the content
                if (data.message && data.message.id) {
                    const viewedIds = new Set(State.messages.map(m => m.id));
                    if (viewedIds.has(data.message.id)) {
                        loadMessages(State.currentConvId);
                    }
                }
                if (allDone) {
                    State._streamIsOurBranch = undefined;
                    if (State._followingGenId != null) _subscribedRunIds.delete(`gen:${State._followingGenId}`);
                    State._followingGenId = null;
                }
                break;
            }
            // Our followed stream ended
            const queuedAfterThisDraft = _queuedGeneration
                && (_sameMessageId(_queuedGeneration.parent_id, data.message?.id)
                    || _sameMessageId(_queuedGeneration.queue_after_draft_id, data.draft_msg_id));
            if (data.message && data.message.id && !queuedAfterThisDraft
                && (_sameMessageId(State.loomCursor?.leaf_message_id, data.message.id)
                    || _sameMessageId(State.loomCursor?.leaf_message_id, data.message.parent_id))
                && (!data.message.loom_thread_id || !State.loomCursor?.thread_id
                    || String(data.message.loom_thread_id) === String(State.loomCursor.thread_id))) {
                rememberConversationLeaf(State.currentConvId, data.message.id);
            }
            hideGenStatus();
            // Clear ghost node before tree refresh so it doesn't persist
            // Tree refreshes on stream_end/cancel/error to replace draft with final node
            // Bell + browser push now handled by branch_landed (global broadcast)
            if (streamingDiv) {
                finalizeStreamingMessage(data.message, data.cost);
            } else {
                loadMessages(State.currentConvId);
            }
            setBrowserTabState('done');
            refreshTree();
            // This branch's leaf just moved: re-read the pre-send continuity
            // notice for the next turn instead of leaving the previous one up.
            if (typeof invalidateContinuityHint === 'function') invalidateContinuityHint();
            if (typeof refreshContinuityHint === 'function' && State.currentConv) {
                const continuityModel = document.getElementById('cc-model-inline');
                void refreshContinuityHint(State.currentConv, continuityModel ? continuityModel.value : '');
            }
            if (queuedAfterThisDraft) {
                _clearTerminalStreamState({ clearParallel: allDone });
            } else {
                _settleTerminalStream(data, { clearParallel: allDone });
            }
            break;
        }

        case 'cancelled':
            if (!_isOurBranch(data)) break;
            removeStreamingMessage();
            hideGenStatus();
            setBrowserTabState('idle');
            showRetryBar('Generation cancelled');
            refreshTree();
            // Cursor authority must settle before isStreaming becomes false;
            // otherwise a follow-up can attach to the prior user row.
            _settleTerminalStream(data, { clearParallel: true, reload: true });
            break;

        case 'interrupted':
            if (!_isOurBranch(data)) break;
            if (streamingDiv && data.message) {
                finalizeStreamingMessage(data.message);
            } else {
                removeStreamingMessage();
                loadMessages(State.currentConvId);
            }
            hideGenStatus();
            setBrowserTabState('idle');
            showToast('Turn interrupted; partial context was preserved');
            refreshTree();
            _settleTerminalStream(data, { clearParallel: true });
            break;

        case 'warning':
            // Server-side non-fatal warning (e.g. CC silently downgraded model).
            // Show as a sticky toast so the user actually reads it.
            if (data.text) showToast(data.text, 8000);
            break;

        case 'error':
            if (!_isOurBranch(data)) {
                hideGenStatus();
                refreshTree();
                if (data.message_id) {
                    const viewedIds = new Set(State.messages.map(m => m.id));
                    if (viewedIds.has(data.message_id)) loadMessages(State.currentConvId);
                }
                break;
            }
            // Provider adapters may persist a structured failed turn with its
            // partial text/tool transcript. Render that authoritative row
            // instead of appending another transient interruption string.
            if (data.message) {
                if (streamingDiv) finalizeStreamingMessage(data.message);
                else loadMessages(State.currentConvId);
            } else {
                const preservedPartial = markStreamingMessageInterrupted(data.error || 'Generation error');
                if (!preservedPartial) removeStreamingMessage();
            }
            _clearTerminalStreamState({ clearParallel: true });
            hideGenStatus();
            setBrowserTabState('error');
            if (data.error && data.error.includes('another branch')) {
                showToast(data.error, 'error');
            } else {
                const retryPrefix = data.retryable ? 'Retryable provider failure: ' : '';
                showRetryBar(retryPrefix + (data.error || 'Generation error'));
            }
            break;

        case 'generation_active': {
            // Reconnected while a generation is still running — use snapshot to rebuild UI
            hideRetryBar();
            hidePlanBar();
            const snapshots = (data.snapshots || []).filter(s => {
                const runId = s.run_id || (s.gen_id != null ? `gen:${s.gen_id}` : null);
                const key = _terminalRunKey(State.currentConvId, runId);
                const landed = _recentTerminalRuns.has(key)
                    && _sameMessageId(_recentTerminalRuns.get(key), s.draft_msg_id);
                return LoomCoordination.viewStep(landed, true, false)[1];
            });
            if (data.snapshots?.length && !snapshots.length) {
                if (State.ws) State.ws._needsSync = false;
                break; // All supplied snapshots were superseded by terminal evidence.
            }
            const followedRun = State._followingGenId != null
                ? `gen:${State._followingGenId}` : null;
            // Reconnect ownership comes from the server's exact run
            // subscription; branch visibility is not an ownership signal.
            const rememberedSnap = snapshots.find(s => {
                const runId = s.run_id || (s.gen_id != null ? `gen:${s.gen_id}` : null);
                return followedRun && runId === followedRun;
            });
            // Progressive content appears only on snapshots the server routed
            // to this page's exact durable thread cursor. It is therefore a
            // safe reconnect authority even after a full JS reload lost the
            // in-memory followed run id.
            const snap = followedRun ? rememberedSnap : snapshots.find(s => (
                Object.prototype.hasOwnProperty.call(s, 'full_text')
                || Object.prototype.hasOwnProperty.call(s, 'content_blocks')
            ));
            const snapVisible = snap && _streamParentMatchesVisibleBranch(snap.parent_id, snap.draft_msg_id);
            if (snap && snapVisible && snap.draft_msg_id == null && snap.status_text) {
                const runId = snap.run_id || (snap.gen_id != null ? `gen:${snap.gen_id}` : null);
                if (runId) {
                    _subscribedRunIds.add(String(runId));
                    if (State.ws?.readyState === WebSocket.OPEN) {
                        State.ws.send(JSON.stringify({ action: 'subscribe_run', run_id: runId }));
                    }
                }
                State.isStreaming = true;
                State._streamIsOurBranch = true;
                State._followingGenId = snap.gen_id ?? null;
                State._followingDraftMsgId = null;
                _pendingLaunch = {
                    genId: snap.gen_id ?? null,
                    runId,
                    parentId: snap.parent_id ?? null,
                    threadId: snap.loom_thread_id ?? null,
                };
                _streamStartTime = (snap.started_at || 0) * 1000 || Date.now();
                if (!streamingDiv?.isConnected) appendStreamingMessage(snap.cc_model);
                showGenStatus(snap.status_text);
                if (State.ws) State.ws._needsSync = false;
                break;
            }
            if (snap && snapVisible) {
                if (snap.run_id) {
                    _subscribedRunIds.add(String(snap.run_id));
                    if (State.ws?.readyState === WebSocket.OPEN) {
                        State.ws.send(JSON.stringify({ action: 'subscribe_run', run_id: snap.run_id }));
                    }
                }
                State.isStreaming = true;
                const visibleDraft = State.messages.some(m => _sameMessageId(m.id, snap.draft_msg_id));
                State._streamIsOurBranch = visibleDraft || _streamParentMatchesVisibleBranch(snap.parent_id, snap.draft_msg_id);
                State._followingGenId = snap.gen_id ?? null;
                State._followingDraftMsgId = snap.draft_msg_id ?? null;
                _syncLiveDraftFromSnapshot(snap);
                _streamStartTime = (snap.started_at || 0) * 1000 || _streamStartTime || Date.now();
                _streamTokenCount = 0;
                if (!State._reconstructing) {
                    State._reconstructing = true;
                    // Watchdog: if neither .then nor .catch fires within 15s
                    // (hung loadMessages, server unresponsive, synchronous
                    // throw before promise creation), force-clear so the
                    // appendStreamChunk/_flushStreamBuffer gates don't drop
                    // every chunk silently forever. 15s is comfortably past
                    // any reasonable localhost loadMessages roundtrip.
                    if (State._reconstructWatchdog) clearTimeout(State._reconstructWatchdog);
                    State._reconstructWatchdog = setTimeout(() => {
                        if (State._reconstructing) {
                            console.warn('[Loom] _reconstructing watchdog fired — force-clearing after 15s of inactivity');
                            State._reconstructing = false;
                        }
                        State._reconstructWatchdog = null;
                    }, 15000);
                    const activeWs = State.ws;
                    const hadAttachedStream = !!(streamingDiv && streamingDiv.isConnected);
                    const syncPromise = hadAttachedStream
                        ? _syncMessagesForStreaming(State.currentConvId)
                        : loadMessages(State.currentConvId);
                    let discardQueuedEvents = false;
                    // Keep _reconstructing true through message sync and any
                    // snapshot rebuild. Events received in this window are
                    // queued until the DOM is stable, then replayed.
                    syncPromise.then(() => {
                        if (State.ws !== activeWs) {
                            discardQueuedEvents = true;
                            return;
                        }
                        // Reconstruct from snapshot. Do not treat a non-empty
                        // draft row as terminal here: several providers persist
                        // partial text to the draft while the turn is still
                        // active, specifically so reconnect/refresh can recover
                        // streamed content.
                        //
                        // Terminal state is handled only by explicit stream_end
                        // or generation_idle events.
                        //
                        // This covers the race
                        // where stream_end fired during loadMessages but the
                        // assistant row wasn't yet committed to the DB. Don't
                        // gate on State.isStreaming: a fast/rate-limited turn
                        // can finish before we get here, and we still need to
                        // render the partial output until the final lands.
                        const visibleDraft = State.messages.some(m => _sameMessageId(m.id, snap.draft_msg_id));
                        const stillOurs = visibleDraft || _streamParentMatchesVisibleBranch(snap.parent_id, snap.draft_msg_id);
                        State._streamIsOurBranch = stillOurs;
                        if (stillOurs && _recentTerminalRuns.has(_terminalRunKey(
                                State.currentConvId,
                                snap.run_id || (snap.gen_id != null ? `gen:${snap.gen_id}` : null)))) {
                            const snapshotRunId = snap.run_id || (snap.gen_id != null ? `gen:${snap.gen_id}` : null);
                            const terminalQueued = _queuedStreamEventsDuringReconstruct.some(event =>
                                _canonicalClientRunId(event) === snapshotRunId
                                && ['stream_end', 'generation_terminal', 'cancelled', 'interrupted', 'error'].includes(event.type)
                            );
                            // Receipt records terminal evidence before it is
                            // painted. Retain the owner and queued terminal so
                            // finally can finalize its message/tab state once;
                            // clearing here would silently discard completion.
                            if (terminalQueued) return;
                            // This page already processed the run's terminal
                            // evidence while the message sync was in flight.
                            // Its snapshot must not resurrect a live streaming
                            // placeholder for a finished turn.
                            _clearTerminalStreamState({ clearParallel: true });
                            removeStreamingMessage();
                            return;
                        }
                        if (stillOurs && _snapshotShouldReplaceLiveStream(snap)) {
                            _reconstructFromSnapshot(snap);
                        }
                    }).catch((err) => {
                        console.warn('[WS] generation_active sync failed:', err);
                    }).finally(() => {
                        if (State._reconstructWatchdog) {
                            clearTimeout(State._reconstructWatchdog);
                            State._reconstructWatchdog = null;
                        }
                        State._reconstructing = false;
                        if (discardQueuedEvents || State.ws !== activeWs) {
                            _queuedStreamEventsDuringReconstruct = [];
                        } else {
                            _drainQueuedStreamEvents();
                        }
                        _drainPendingPermPrompts();
                    });
                }
            } else if (followedRun && State._followingDraftMsgId != null) {
                // An absent snapshot is not authority to attach a sibling or
                // clear the current card. Ask for its persisted terminal row.
                if (State.ws?.readyState === WebSocket.OPEN) {
                    State.ws.send(JSON.stringify({action: 'ping', ..._followedGenerationProbe()}));
                }
            } else if (snapshots.length > 0) {
                // Other branches are active, but this tab is not following
                // them. Keep the tree live without stealing the chat stream.
                // The server's complete active-run list supersedes a stale
                // followed run even when it failed before creating a draft.
                // Requiring a saved terminal assistant strands that launch
                // shell forever while an unrelated branch remains active.
                if (followedRun) _recoverIdleMessages();
                else _clearTerminalStreamState();
                refreshTree();
            } else {
                // No usable snapshot. Some providers may not maintain live
                // snapshots, so keep the UI receptive and reconstruct from
                // the persisted draft row if one is visible.
                State.isStreaming = true;
                State._streamIsOurBranch = true;
                State._followingGenId = null;
                if (!State._reconstructing) {
                    State._reconstructing = true;
                    const activeWs = State.ws;
                    loadMessages(State.currentConvId).then(() => {
                        if (State.ws !== activeWs) {
                            return;
                        }
                        if (!streamingDiv || !streamingDiv.isConnected) {
                            appendStreamingMessage();
                        }
                    }).catch((err) => {
                        console.warn('[WS] generation_active no-snapshot sync failed:', err);
                    }).finally(() => {
                        State._reconstructing = false;
                        if (State.ws !== activeWs) {
                            _queuedStreamEventsDuringReconstruct = [];
                        } else {
                            _drainQueuedStreamEvents();
                        }
                        _drainPendingPermPrompts();
                    });
                }
            }
            if (State.ws) State.ws._needsSync = false;
            break;
        }

        case 'generation_idle':
            // Server confirms no generation running — reset any stuck streaming state.
            // If we were mid-reconstruction, force a reload: a fast turn can finish
            // (and commit its final assistant message) in the gap between
            // generation_active and generation_idle, leaving the new row unrendered.
            const wasReconstructing = State._reconstructing;
            State._reconstructing = false;
            // If a generate is stashed and about to fire, skip the reload —
            // an in-flight renderMessages() races with the upcoming stream_start
            // and wipes the streamingDiv mid-stream. The new stream will paint
            // the response itself; no reload needed.
            if (_pendingGenerate && [..._pendingGenerates.values()].some(_launchOperationIsVisible)) {
                if (State.ws) State.ws._needsSync = false;
                break;
            }
            // A terminal event has rendered, but its exact page cursor is
            // still settling. It owns isStreaming until that authority lands.
            if (State._terminalSettlementPromise) {
                if (State.ws) State.ws._needsSync = false;
                break;
            }
            if (State.isStreaming || (State.ws && State.ws._needsSync) || wasReconstructing) {
                // A fresh HTTP launch sets _pendingLaunch before WS events arrive; an
                // earlier request_snapshot (e.g. from switchToBranch) can return a stale
                // generation_idle on the open socket and must only retire it once a
                // terminal reply is actually persisted.
                const requireTerminal = !!_pendingLaunch && !(State.ws && State.ws._needsSync);
                _recoverIdleMessages({ requireTerminal });
            }
            if (State.ws) State.ws._needsSync = false;
            if (_browserTabState === 'looming' || _browserTabState === 'permission') {
                setBrowserTabState('idle');
                syncBrowserTabState();
            }
            break;

        case 'pong':
            // Heartbeat ack — no UI action needed; onmessage already updated _lastActivity.
            break;
    }
}

function updateContextInfo(data) {
    State._lastContextInfo = data;
    let banner = document.getElementById('compactify-banner');
    if (data.was_compactified) {
        if (!banner) {
            banner = document.createElement('div');
            banner.id = 'compactify-banner';
            // Place above input area so it's visible without scrolling
            const inputArea = document.getElementById('input-area');
            inputArea.parentNode.insertBefore(banner, inputArea);
        }
        // Build summary line and expanded details per source
        let summaryLine, details = [];
        if (data.pre_tokens != null) {
            // Claude Code compaction
            const trigger = data.trigger === 'manual' ? 'manual' : 'auto';
            summaryLine = `Context compactified (${trigger})`;
            details.push(`Before: ${data.pre_tokens.toLocaleString()} tokens`);
            if (data.post_tokens) {
                details.push(`After: ${data.post_tokens.toLocaleString()} tokens`);
            }
        } else if (data.summarized_count != null) {
            // Local (llama) compaction
            summaryLine = `Context compactified — ${data.summarized_count} of ${data.total_messages || '?'} messages summarized`;
            details.push(`${data.verbatim_count || '?'} messages sent verbatim`);
            if (data.total_tokens) details.push(`Post-compaction context: ${data.total_tokens.toLocaleString()} tokens`);
            if (data.summary_text) {
                details.push(`--- Rolling summary ---\n${data.summary_text}`);
            }
        } else {
            summaryLine = 'Context compactified';
        }

        const detailsHtml = details.length
            ? `<div class="compactify-details">${details.map(d => `<pre>${escapeHtml(d)}</pre>`).join('')}</div>`
            : '';
        // Preserve open/closed state of existing <details> element
        const existingDetails = banner.querySelector('details.compactify-collapse');
        const wasOpen = existingDetails ? existingDetails.open : false;
        banner.innerHTML = `<details class="compactify-collapse"${wasOpen ? ' open' : ''}><summary><span class="compactify-icon">⧈</span> ${escapeHtml(summaryLine)}</summary>${detailsHtml}</details>`;
        banner.classList.remove('hidden');
    } else if (banner) {
        banner.classList.add('hidden');
    }
}

function _snapshotTextLength(snap) {
    let len = 0;
    const blocks = snap?.content_blocks || [];
    for (const block of blocks) {
        if (block.type === 'text') len += (block.text || '').length;
        else if (block.type === 'thinking') len += (block.text || '').length;
    }
    return Math.max(len, (snap?.full_text || '').length);
}

function _snapshotNonTextBlockCount(snap) {
    const blocks = snap?.content_blocks || [];
    return blocks.filter(block => block.type && block.type !== 'text').length;
}

function _currentStreamingContentStats() {
    if (!streamingDiv || !streamingDiv.isConnected) {
        return { textLength: 0, blockCount: 0 };
    }
    _flushStreamBufferNow();
    const contentEl = streamingDiv.querySelector('.message-content');
    if (!contentEl) return { textLength: 0, blockCount: 0 };
    const clone = contentEl.cloneNode(true);
    clone.querySelectorAll('.stream-waiting, .stream-waiting-anim, .typing-cursor')
        .forEach(el => el.remove());
    return {
        textLength: clone.textContent.length,
        blockCount: clone.querySelectorAll('.tool-block, .cc-thinking, .ask-question-block').length,
    };
}

function _snapshotShouldReplaceLiveStream(snap) {
    if (!streamingDiv || !streamingDiv.isConnected) return true;
    const current = _currentStreamingContentStats();
    return _snapshotTextLength(snap) > current.textLength
        || _snapshotNonTextBlockCount(snap) > current.blockCount;
}

/**
 * Reconstruct streaming UI from a server-side generation snapshot.
 * Called on WS reconnect when a generation is mid-flight.
 */
function _reconstructFromSnapshot(snap) {
    _syncLiveDraftFromSnapshot(snap);
    // A reload can render the persisted draft (empty OR already holding partial
    // text/blocks) before its live snapshot arrives. That row and the stream
    // are the same message, so retire every matching DOM row before rebuilding
    // the streaming card — otherwise completion leaves a duplicate row.
    if (snap.draft_msg_id != null) {
        document.querySelectorAll(`.message[data-msg-id="${snap.draft_msg_id}"]`).forEach(el => el.remove());
    }
    removeStreamingMessage();
    appendStreamingMessage(snap.cc_model, snap.model_attestation, snap.draft_msg_id);
    if (!streamingDiv) return;

    const contentEl = streamingDiv.querySelector('.message-content');
    const blocks = snap.content_blocks || [];

    if (blocks.length > 0) {
        // Walk blocks in chronological order: text spans, tool blocks, and
        // thinking blocks land in the same sequence the model produced them.
        // The trailing text span carries the streaming cursor.
        let pendingText = '';
        const flushText = (withCursor) => {
            if (!pendingText) return;
            const textSpan = document.createElement('span');
            textSpan.className = 'streaming-text';
            textSpan.dataset.rawContent = pendingText;
            textSpan.innerHTML = formatContent(pendingText) + (withCursor ? '<span class="typing-cursor"></span>' : '');
            contentEl.appendChild(textSpan);
            pendingText = '';
        };
        for (let i = 0; i < blocks.length; i++) {
            const block = blocks[i];
            if (block.type === 'text') {
                pendingText += block.text || '';
                continue;
            }
            // Flush any accumulated text before a non-text block.
            flushText(false);
            if (block.type === 'tool_use') {
                if (block.result) {
                    const toolDiv = document.createElement('div');
                    const imageHtml = toolImageFigureHtml(block.image_url);
                    const open = imageHtml && block.name !== 'Read';
                    toolDiv.className = 'tool-block' + (open ? ' expanded' : '');
                    const inputPreview = (block.input || '').substring(0, 3000);
                    const resultPreview = (block.result || '').substring(0, 2000);
                    toolDiv.innerHTML =
                        '<div class="tool-block-header" data-tool-toggle>' +
                        '<span class="tool-toggle">' + (open ? '&#9662;' : '&#9656;') + '</span> ' +
                        '<span class="tool-name">' + escapeHtml(block.name || 'Tool') + '</span>' +
                        '</div>' +
                        '<div class="tool-block-body">' +
                        (inputPreview ? '<pre class="tool-block-input">' + escapeHtml(inputPreview) + '</pre>' : '') +
                        '<div class="tool-block-result"><pre>' + escapeHtml(resultPreview) + '</pre></div>' +
                        imageHtml +
                        '</div>';
                    contentEl.appendChild(toolDiv);
                } else {
                    appendToolBlock(block.name, block.tool_id, false);
                    if (block.input) {
                        appendToolInput(block.input, block.tool_id);
                    }
                }
            } else if (block.type === 'thinking') {
                const thinkDiv = document.createElement('div');
                thinkDiv.className = 'cc-thinking';
                thinkDiv.innerHTML =
                    '<div class="cc-thinking-toggle">Thinking...</div>' +
                    '<div class="cc-thinking-content" style="display:none;">' + escapeHtml(block.text || '') + '</div>';
                contentEl.appendChild(thinkDiv);
            }
        }
        // Trailing text gets the live cursor since the stream may continue.
        flushText(true);
    } else if (snap.full_text) {
        // No structured blocks — just raw text (Weave mode)
        const textSpan = document.createElement('span');
        textSpan.className = 'streaming-text';
        textSpan.dataset.rawContent = snap.full_text;
        textSpan.innerHTML = formatContent(snap.full_text) + '<span class="typing-cursor"></span>';
        contentEl.appendChild(textSpan);
    }

    // Reset stream buffer so new chunks append cleanly
    _streamBuffer = '';
    _streamFlushTimer = null;

    // Re-render pending permission prompts that were lost when we rebuilt the
    // streaming div — but ONLY for the current conversation. Without this
    // filter, a page reload that replays every globally-pending perm inlines
    // prompts from other loom conversations into this branch's stream.
    for (let _ni = _notifications.length - 1; _ni >= 0; _ni--) {
        const n = _notifications[_ni];
        if (n.type !== 'permission' || n.resolved) continue;
        if (n.convId && !_sameConvId(n.convId, State.currentConvId)) continue;
        showPermissionPrompt({
            request_id: n.requestId,
            conv_id: n.convId,
            gen_id: n.genId,
            parent_id: n.parentId,
            draft_msg_id: n.draftMsgId,
            tool_name: n.toolName,
            approval_method: n.approvalMethod,
            input_summary: n.inputSummary,
            risk_level: n.riskLevel,
            risk_reason: n.riskReason,
            supports_allow_all: n.supportsAllowAll,
            rule_preview: n.rulePreview,
        });
    }

    const hasOutput = snap.time_to_first_token_ms != null || blocks.length > 0 || !!snap.full_text;
    if (hasOutput) _removeStreamWaiting();
    showGenStatus(!hasOutput && snap.status_text
        ? snap.status_text : 'Reconnected — streaming in progress', true);
    scrollToBottom();
    console.log('[WS] Reconstructed streaming UI from snapshot:', blocks.length, 'blocks,', (snap.full_text || '').length, 'chars');
}

// ── Slash commands, skills and Codex goals: see /static/chat/slash-goal.js ──

// ── Send Message ──

let _sendInFlight = false;

function _integrateSentMessageDuringLiveStart(message) {
    const liveDraft = State._liveStreamDraft;
    const pendingParentMatches = !!(
        _pendingLaunch
        && State.isStreaming
        && streamingDiv?.isConnected
        && _sameMessageId(_pendingLaunch.parentId, message?.id)
    );
    const liveStartedForMessage = !!(
        State.isStreaming
        && streamingDiv
        && streamingDiv.isConnected
        && ((liveDraft && _sameMessageId(liveDraft.parent_id, message?.id))
            || pendingParentMatches)
    );
    if (!liveStartedForMessage) return false;

    // stream_start can arrive before the message POST response. Re-rendering
    // here destroys the new streaming element and makes the next send appear
    // idle. Merge the user row before its assistant draft without repainting.
    const existingIndex = (State.messages || []).findIndex(existing =>
        _sameMessageId(existing.id, message.id)
    );
    if (existingIndex >= 0) {
        Object.assign(State.messages[existingIndex], message);
    } else {
        const draftIndex = liveDraft ? (State.messages || []).findIndex(existing =>
            _sameMessageId(existing.id, liveDraft.id)
        ) : -1;
        if (draftIndex >= 0) State.messages.splice(draftIndex, 0, message);
        else State.messages.push(message);
    }

    const container = document.getElementById('messages');
    const existingEl = container?.querySelector(
        `.message[data-msg-id="${message.id}"]`
    );
    container?.querySelector('.empty-loom-hint')?.remove();
    if (!existingEl && streamingDiv?.isConnected) {
        streamingDiv.parentNode.insertBefore(
            createMessageElement(message),
            streamingDiv,
        );
    }
    return true;
}

function _integrateSentMessageWithLandedReply(message) {
    if (!message || message.id == null) return false;
    const childIndex = (State.messages || []).findIndex(existing =>
        _sameMessageId(existing.parent_id, message.id)
    );
    if (childIndex < 0) return false;
    const child = State.messages[childIndex];
    const existingIndex = State.messages.findIndex(existing =>
        _sameMessageId(existing.id, message.id)
    );
    if (existingIndex >= 0) {
        Object.assign(State.messages[existingIndex], message);
    } else {
        State.messages.splice(childIndex, 0, message);
    }
    const container = document.getElementById('messages');
    if (container && !container.querySelector(`.message[data-msg-id="${message.id}"]`)) {
        const childEl = container.querySelector(`.message[data-msg-id="${child.id}"]`);
        container.querySelector('.empty-loom-hint')?.remove();
        if (childEl?.parentNode === container) {
            container.insertBefore(createMessageElement(message), childEl);
        }
    }
    return true;
}

function _isolateTreeRootLiveStart(message) {
    const liveDraft = State._liveStreamDraft;
    const matchingDraft = liveDraft
        && _sameMessageId(liveDraft.parent_id, message?.id)
        ? liveDraft
        : null;

    // The POST and stream events may race, but a tree-composer root is already
    // authoritative. Replace the old visible branch locally without tearing
    // down the live stream shell that arrived first.
    State.messages = matchingDraft ? [message, matchingDraft] : [message];
    for (const node of [message, matchingDraft]) {
        if (!node?.id || (State.treeData || []).some(existing =>
            _sameMessageId(existing.id, node.id)
        )) continue;
        State.treeData.push(node);
    }

    const container = document.getElementById('messages');
    if (!container) return;
    let userEl = container.querySelector(`.message[data-msg-id="${message.id}"]`);
    if (!userEl) userEl = createMessageElement(message);
    for (const child of [...container.children]) {
        if (child === userEl || child === streamingDiv) continue;
        child.remove();
    }
    if (streamingDiv?.isConnected) {
        container.insertBefore(userEl, streamingDiv);
    } else if (!userEl.isConnected) {
        container.appendChild(userEl);
    }

    if (VIRTUAL_SCROLL.observer) {
        VIRTUAL_SCROLL.observer.disconnect();
        VIRTUAL_SCROLL.observer = null;
    }
    VIRTUAL_SCROLL.renderedStart = 0;
    hideRetryBar();
    if (typeof updateBranchNavigation === 'function') updateBranchNavigation();
}

async function sendMessage() {
    if (State.ws?._authExpired) {
        showToast('Sign-in expired. Reload this page to continue; your draft is saved.', 'warning');
        return;
    }
    if (typeof pendingAttachmentUploads === 'function' && pendingAttachmentUploads() > 0) {
        showToast('Wait for the attachment upload to finish before sending.', 'warning');
        return;
    }
    if (_sendInFlight) return;
    if (!State.currentConvId) {
        if (typeof sendFirstCasualMessage === 'function' && State.currentView === 'chat') {
            await sendFirstCasualMessage();
            return;
        }
        showToast('Create or select a conversation first', 'error');
        return;
    }

    const sendConvId = State.currentConvId;
    const sendCursorAtStart = State.loomCursor;
    const sendComposerKey = _composerDraftStorageKey(sendConvId, sendCursorAtStart);
    const input = document.getElementById('user-input');
    const originalInputValue = input.value;
    let content = originalInputValue.trim();
    const isClaudeMode = State.currentConv && State.currentConv.mode === 'claude';
    const hasImages = State.pendingImages.length > 0;
    if (!content && !State.pendingReply && !(hasImages && !isClaudeMode)) return;

    // Capture every part of the submitted action before the first await. The
    // shared composer and branch may belong to a different window by then.
    if (State.currentView === 'tree') {
        State._branchSwitchSeq = (State._branchSwitchSeq || 0) + 1;
    }
    const sendOwner = {
        convId: sendConvId,
        conversationSeq: _conversationLoadRequestSeq,
        branchSeq: State._branchSwitchSeq || 0,
        navigationEpoch: typeof _workspaceNavigationEpoch === 'undefined' ? 0 : _workspaceNavigationEpoch,
    };
    const imagePaths = hasImages ? State.pendingImages.map(img => img.path) : null;
    const pendingReply = State.pendingReply ? { ...State.pendingReply } : null;
    const describeContext = document.getElementById('describe-context')?.value.trim() || '';
    const isFromTree = State.currentView === 'tree';
    const generationCount = State.branchCount || 1;
    const sendMode = State.currentConv?.mode;
    const generationSettings = {};
    _attachCCSettings(generationSettings);
    const sendTreeData = [...(State.treeData || []), ...(State.messages || [])];
    const visibleLeafAtStart = _currentVisibleLeafId();
    const streamingAtStart = _isActuallyStreaming();
    const queueParentAtStart = streamingAtStart ? _activeQueueParentId() : null;
    const queueAtStart = _queuedGeneration;
    let sendCursor = sendCursorAtStart;
    let isNewRootThread = isNewConversationThread(sendConvId);
    let composerCleared = false;
    _sendInFlight = true;
    _submittedSendOwner = sendOwner;
    try {

        // Handle slash commands — meta commands work in all modes
        if (content.startsWith('/')) {
            const skills = await _loadSkills();
            const translated = _translateSlashCommand(content, skills);
            if (translated && translated.meta) {
                if (_sendOwnerIsCurrent(sendOwner)) {
                    _handleMetaCommand(translated.skillName, translated.args);
                    if (input.value === originalInputValue) input.value = '';
                }
                return;
            }
            // Headless commands: substitute the NL prompt template for the raw /slash text
            if (translated) {
                content = translated.prompt;
                showToast(`Running: /${translated.skillName}`);
            }
        }

        // Fold any highlight-to-reply excerpt into the outgoing text — after slash
        // translation so the quote never masks a /command
        content = _composeReplyContent(content, pendingReply);

        // Add user message via REST — send image paths as JSON array
        const sendFingerprint = JSON.stringify({
            convId: sendConvId,
            content,
            imagePaths,
            describeContext,
        });
        const retrySendData = _pendingSendRequest?.fingerprint === sendFingerprint
            ? { ..._pendingSendRequest.msgData }
            : null;
        if (isFromTree && !retrySendData) {
            // The shared composer means "start a standalone thread" while the
            // tree is visible. Bind that intent to a new server-owned empty thread
            // before deriving any parent; selected/latest nodes are navigation
            // context only and must never become this send's parent.
            // Cursor reconciliation may repaint the branch while this request is
            // in flight. Persist the captured text first so a stale-cursor retry
            // or a real failure cannot silently erase what the user submitted.
            saveComposerDraft(sendConvId, sendCursorAtStart);
            try {
                sendCursor = await createServerLoomThreadCursor(sendConvId);
                isNewRootThread = true;
            } catch (err) {
                if (_sameConvId(State.currentConvId, sendConvId)
                    && !input.value && originalInputValue) {
                    input.value = originalInputValue;
                    autoResizeTextarea();
                }
                showToast(err.detail || err.message || 'Failed to create a new thread', 'error');
                return;
            }
        }
        let queueParentId = null;
        if (retrySendData) {
            isNewRootThread = retrySendData.topology_intent === 'new_thread'
                || retrySendData.send_intent === 'new_thread';
            queueParentId = retrySendData.queue_after_draft_id ?? null;
        } else if (!isNewRootThread && streamingAtStart) {
            if (queueAtStart) {
                showToast('One message is already queued; edit or cancel it first', 'error');
                return;
            }
            queueParentId = queueParentAtStart;
            if (queueParentId == null) {
                showToast('The running reply is not ready to accept a queued continuation yet', 'error');
                return;
            }
        } else if (!isNewRootThread && _sendOwnerIsCurrent(sendOwner) && State.isStreaming) {
            console.log('[SEND] stale isStreaming flag - resetting before new turn');
            _resetStreamState();
        }
        const msgData = {
            role: 'user',
            content: content,
            image_path: imagePaths,
            client_request_id: retrySendData?.client_request_id || (
                globalThis.crypto?.randomUUID
                    ? globalThis.crypto.randomUUID()
                    : `send-${Date.now()}-${Math.random().toString(36).slice(2)}`
            ),
            send_intent: isNewRootThread ? 'new_thread' : 'continue',
            generation_count: generationCount,
            launch_generation: true,
        };
        Object.assign(msgData, generationSettings);
        if (describeContext) msgData.describe_context = describeContext;
        // A standalone thread is an explicit root, independent of focus, view,
        // active agents, or whichever branch most recently finished loading.
        let targetParentId;
        if (isNewRootThread) {
            targetParentId = null;
        } else if (queueParentId != null) {
            // A queued continuation belongs after the running assistant. Using the
            // pre-stream visible leaf here makes the user prompt and assistant
            // siblings, which silently turns a linear queue into a branch.
            targetParentId = queueParentId;
            msgData.queue_after_draft_id = queueParentId;
        } else {
            // Continue the leaf this tab renders; another agent may update the
            // conversation-wide active flag, but that is never this send's parent.
            targetParentId = visibleLeafAtStart || null;
        }

        if (retrySendData) {
            Object.assign(msgData, retrySendData);
        } else {
            Object.assign(
                msgData,
                await _messageTopologyContract(
                    targetParentId,
                    isNewRootThread ? 'new_thread' : sendTreeData.some(node => _sameMessageId(node.parent_id, targetParentId)) ? 'branch' : 'continue',
                    sendConvId,
                    sendCursor,
                    sendTreeData,
                ),
            );
        }
        _pendingSendRequest = {
            fingerprint: sendFingerprint,
            msgData: { ...msgData },
        };
        // Commit the composer clear to this submission before awaiting the
        // server. A slow POST must not leave the sent text in the box; text
        // typed after this point is preserved, and the catch restores it if
        // the send fails.
        if (input.value === originalInputValue) {
            input.value = '';
            composerCleared = true;
            if (sendComposerKey) sessionStorage.removeItem(sendComposerKey);
            saveComposerDraft(sendConvId, sendCursorAtStart);
            autoResizeTextarea();
        }
        const msg = await API.post(`/api/conversations/${sendConvId}/messages`, msgData);
        _pendingSendRequest = null;
        const firstRunId = msg.generation_ids?.length ? `gen:${msg.generation_ids[0]}` : null;
        const terminalKey = _terminalRunKey(sendConvId, firstRunId);
        const alreadyFinished = !msg.queued && firstRunId && _recentTerminalRuns.has(terminalKey);
        // stream_start/end already advanced this cursor past the user row.
        if (!alreadyFinished && _sendOwnerIsCurrent(sendOwner)) _acceptMessageCursor(msg, sendConvId);

        // An older running server still needs its explicit WS launch. Dispatch
        // that immutable action even if navigation changed the viewport while
        // the user row was being persisted. No current picker/leaf is consulted.
        if (!msg.queued && !Array.isArray(msg.generation_ids)) {
            _triggerParallelGenerate(generationCount, msg.id, {
                convId: sendConvId,
                threadId: msg.loom_thread_id,
                settings: generationSettings,
                submitted: true,
                owner: sendOwner,
                mode: sendMode,
            });
        }

        // The server already launched or durably queued this exact message.
        // If the page navigated while the request was in flight, never paint
        // the old conversation's message into the new viewport.
        if (!_sendOwnerIsCurrent(sendOwner)) return;

        // The composer was cleared when the request was dispatched. Persist
        // whatever is there now (empty, or text typed while it was in flight).
        saveComposerDraft(sendConvId, State.loomCursor);
        autoResizeTextarea();
        clearPendingImages();
        clearPendingReply();

        if (alreadyFinished) {
            // Reconcile canonical order without inventing a second loading
            // phase. Do not navigate a tab that moved to another thread while
            // its POST was outstanding.
            if (!isFromTree && State.currentView === 'chat'
                && State.loomCursor?.thread_id === msg.loom_thread_id) {
                _integrateSentMessageWithLandedReply(msg);
            }
            if (State._cursorSyncPromise) await State._cursorSyncPromise;
            if (_sendOwnerIsCurrent(sendOwner)
                && State.loomCursor?.thread_id === msg.loom_thread_id) {
                if (isFromTree && State.currentView === 'tree') {
                    const leaf = _recentTerminalRuns.get(terminalKey) || msg.id;
                    const branchOwner = {...sendOwner, branchSeq: (State._branchSwitchSeq || 0) + 1};
                    await switchToBranch(leaf, msg.id, { exact: true });
                    if (!_sendOwnerIsCurrent(branchOwner)) return;
                    State._skipLoadOnChat = true;
                    switchView('chat');
                } else {
                    await loadMessages(sendConvId, { preserveView: true });
                }
            }
            return;
        }

        // The server allocates the run in the same request that stores the
        // user message. Usually generation_preparing reaches the WebSocket
        // first; this response is the deterministic fallback if that event
        // raced the socket or the tab reconnected at exactly that moment.
        if (!msg.queued && Array.isArray(msg.generation_ids)
            && msg.generation_ids.length && (!State.isStreaming || !streamingDiv?.isConnected)) {
            const genId = msg.generation_ids[0];
            const runId = `gen:${genId}`;
            _subscribedRunIds.add(runId);
            State._followingGenId = genId;
            State._followingDraftMsgId = null;
            State._streamIsOurBranch = true;
            State.isStreaming = true;
            _pendingLaunch = {
                genId,
                runId,
                parentId: msg.id,
                threadId: msg.loom_thread_id || null,
            };
            _streamStartTime = Date.now();
            appendStreamingMessage(msg.cc_model || State.currentConv?.cc_model);
            showGenStatus('Preparing turn…');
            if (State.ws?.readyState === WebSocket.OPEN
                && _sameConvId(State.ws._loomConvId, sendConvId)) {
                // Local ownership alone does not authorize server delivery.
                // The launch may have raced a replaced/absent origin socket.
                State.ws.send(JSON.stringify({action: 'subscribe_run', run_id: runId}));
                State.ws.send(JSON.stringify({action: 'request_snapshot'}));
            } else {
                connectWebSocket(sendConvId);
            }
        }

        const liveStartAlreadyRendered = !msg.queued
            && _integrateSentMessageDuringLiveStart(msg);

        // A tree-composer send created a standalone root above. Open that exact
        // root in chat so the user can watch its run; no selected/latest tree
        // node participates in placement.
        if (isFromTree) {
            if (liveStartAlreadyRendered) {
                _isolateTreeRootLiveStart(msg);
            } else {
                const branchOwner = {...sendOwner, branchSeq: (State._branchSwitchSeq || 0) + 1};
                await switchToBranch(msg.id, msg.id, { exact: true });
                if (!_sendOwnerIsCurrent(branchOwner)) return;
                const loadedMessage = State.messages.find(existing =>
                    _sameMessageId(existing.id, msg.id)
                );
                if (loadedMessage) Object.assign(loadedMessage, msg);
            }
            State._skipLoadOnChat = true;
            switchView('chat');
        }

        // Queue ownership and readiness come from the durable server response.
        if (msg.queued) {
            // Queue it — will fire when current stream ends
            _queuedGeneration = msg;
            msg.queue_status = msg.queue_status || 'queued';
            msg.queue_after_draft_id = msg.queue_after_draft_id ?? queueParentId;
            _placeQueuedMessageAfterDraft(msg);
            // Re-render so a tree-originated send updates the row that
            // switchToBranch already painted instead of appending a duplicate.
            renderMessages();
            scrollToBottom(true);
            showToast('Message queued — will send after current turn');
        } else {
            if (!liveStartAlreadyRendered) {
                if (!isFromTree) State.messages.push(msg);
                renderMessages();
            }
            scrollToBottom(true);

            const count = generationCount;
            // Preserve an authoritative preparation phase that may have
            // arrived over the socket before this POST response.
            if (!_pendingLaunch) {
                showGenStatus(count > 1 ? `Generating ${count} branches...` : 'Sending...');
            }
        }
    } catch (err) {
        // A server HTTP response is definitive: nothing ambiguous remains to
        // retry under this idempotency key. Network/transport failures retain
        // the exact request because the server may already have committed it.
        if (err?.status) _pendingSendRequest = null;
        if (composerCleared && _sendOwnerIsCurrent(sendOwner) && !input.value
            && originalInputValue) {
            input.value = originalInputValue;
            autoResizeTextarea();
            saveComposerDraft(sendConvId, sendCursorAtStart);
        }
        showToast(err.detail || err.message || 'Failed to send message', 'error');
    } finally {
        _sendInFlight = false;
        if (_submittedSendOwner === sendOwner) _submittedSendOwner = null;
    }
}

async function cancelQueuedMessage(msg) {
    _queuedGeneration = null;
    // Remove from DB
    try {
        await API.del(`/api/conversations/${State.currentConvId}/messages/${msg.id}`);
        if (msg.parent_id != null) {
            await selectServerLoomCursor(State.currentConvId, msg.parent_id);
            rememberConversationLeaf(State.currentConvId, msg.parent_id);
        }
    } catch { /* already gone */ }
    // Remove from local state
    State.messages = State.messages.filter(m => m.id !== msg.id);
    const el = document.querySelector(`.message[data-msg-id="${msg.id}"]`);
    if (el) el.remove();
    showToast('Queued message cancelled');
}

async function resumeQueuedMessage(msg) {
    const convId = State.currentConvId;
    try {
        await API.post(
            `/api/conversations/${convId}/generation-queue/${msg.id}/resume`,
        );
        if (!_sameConvId(convId, State.currentConvId)) return;
        // Reconcile authoritative queue state without repainting editors or
        // overwriting a queue_started event that already arrived during POST.
        await _refreshQueuedGeneration(convId);
        showToast('Queued message resumed');
    } catch (err) {
        showToast(err.detail || err.message || 'Failed to resume queued message', 'error');
    }
}

function _currentQueueMessage(msg) {
    return (State.messages || []).find(item => _sameMessageId(item.id, msg.id)) || msg;
}

function _updateQueueActions(bar, msg) {
    bar._queueMessage = msg;
    const paused = msg.queue_status === 'paused';
    const label = bar.querySelector('.queue-status-label');
    const text = paused ? 'paused' : 'queued';
    if (label.textContent !== text) label.textContent = text;
    const resume = bar.querySelector('.queue-resume-btn');
    if (paused && !resume) {
        const button = document.createElement('button');
        button.className = 'btn-small queue-resume-btn';
        button.title = 'Resume queued message';
        button.textContent = 'Resume';
        button.addEventListener('click', () => resumeQueuedMessage(bar._queueMessage));
        label.after(button);
    } else if (!paused) {
        resume?.remove();
    }
}

function createQueueActions(msg) {
    const bar = document.createElement('div');
    bar.className = 'queue-actions';
    bar.innerHTML = '<span class="queue-status-label"></span>'
        + '<button class="btn-small queue-edit-btn" title="Edit queued message">Edit</button>'
        + '<button class="btn-small queue-cancel-btn" title="Cancel queued message">Cancel</button>';
    bar.querySelector('.queue-cancel-btn').addEventListener(
        'click', () => cancelQueuedMessage(bar._queueMessage)
    );
    bar.querySelector('.queue-edit-btn').addEventListener(
        'click', () => editQueuedMessage(bar._queueMessage)
    );
    _updateQueueActions(bar, msg);
    return bar;
}

async function editQueuedMessage(msg) {
    const msgEl = document.querySelector(`.message[data-msg-id="${msg.id}"]`);
    if (!msgEl) return;
    const contentEl = msgEl.querySelector('.message-content');
    const queueBar = msgEl.querySelector('.queue-actions');

    const textarea = document.createElement('textarea');
    textarea.className = 'edit-message-input';
    textarea.value = msg.content;
    textarea.rows = Math.max(3, msg.content.split('\n').length);
    contentEl.replaceWith(textarea);
    textarea.focus();
    const _resizeQueuedEdit = () => {
        const clone = textarea.cloneNode(true);
        clone.style.position = 'absolute';
        clone.style.visibility = 'hidden';
        clone.style.height = 'auto';
        clone.style.width = textarea.offsetWidth + 'px';
        textarea.parentNode.appendChild(clone);
        textarea.style.height = Math.min(clone.scrollHeight, 600) + 'px';
        clone.remove();
    };
    textarea.addEventListener('input', _resizeQueuedEdit);
    requestAnimationFrame(_resizeQueuedEdit);

    const btnRow = document.createElement('div');
    btnRow.className = 'edit-message-actions';
    btnRow.innerHTML = `<button class="btn-small edit-save">Save</button>`
        + `<button class="btn-small edit-cancel">Cancel edit</button>`;
    if (queueBar) queueBar.replaceWith(btnRow);
    else textarea.after(btnRow);

    const finishEdit = () => {
        const current = _currentQueueMessage(msg);
        const newContent = document.createElement('div');
        newContent.className = 'message-content';
        newContent.innerHTML = formatContent(current.content, { allowHtml: current.role !== 'user' });
        textarea.replaceWith(newContent);
        btnRow.remove();
        _syncQueuedMessagePresentation(msgEl, current);
    };
    btnRow.querySelector('.edit-cancel').addEventListener('click', finishEdit);

    btnRow.querySelector('.edit-save').addEventListener('click', async () => {
        const newText = textarea.value.trim();
        if (!newText) return;
        try {
            const updated = await API.put(
                `/api/conversations/${State.currentConvId}/messages/${msg.id}`,
                { content: newText }
            );
            // Update local references
            msg.content = updated.content || newText;
            if (_queuedGeneration && _queuedGeneration.id === msg.id) {
                _queuedGeneration.content = msg.content;
            }
            const stateMsg = State.messages.find(m => m.id === msg.id);
            if (stateMsg) stateMsg.content = msg.content;

            finishEdit();
            showToast('Queued message updated');
        } catch {
            showToast('Failed to update message', 'error');
        }
    });
}

// ── Regenerate ──

async function regenerateMessage(msgId) {
    if (State.isStreaming) {
        showToast('This branch is still running. Stop its current turn before regenerating.', 'warning');
        return;
    }
    const convId = State.currentConvId;
    const threadId = State.loomCursor?.thread_id;
    const branchSwitchSeq = State._branchSwitchSeq;
    // Capture the user's picker before moving to the prompt. Cursor loading
    // can repaint the picker from an older assistant on that ancestor branch.
    const settings = {};
    _attachCCSettings(settings);

    try {
        const cursorAtStart = `${State.loomCursor?.cursor_id}:${State.loomCursor?.revision}:${State.loomCursor?.leaf_message_id ?? ''}`;
        const result = await API.post(`/api/conversations/${convId}/regenerate/${msgId}`);
        if (State._branchSwitchSeq !== branchSwitchSeq) return;
        if (!_sameConvId(State.currentConvId, convId) || State.loomCursor?.thread_id !== threadId) return;
        if (`${State.loomCursor?.cursor_id}:${State.loomCursor?.revision}:${State.loomCursor?.leaf_message_id ?? ''}` !== cursorAtStart) return;
        await selectServerLoomCursor(convId, result.parent_id);
        if (State._branchSwitchSeq !== branchSwitchSeq) return;
        if (!_sameConvId(State.currentConvId, convId)) return;

        _triggerParallelGenerate(1, result.parent_id, {convId, threadId: State.loomCursor.thread_id,
            action: 'regenerate', settings, originalMessageId: msgId});
    } catch (err) {
        showToast('Regeneration failed', 'error');
    }
}

// ── Cancel Generation ──

function _stopGeneration(disposition, ev = null) {
    if (ev?.type === 'click' && (Date.now() - (window._lastPermissionUiDismissAt || 0)) < 500) {
        ev.preventDefault?.();
        return;
    }
    const action = disposition === 'interrupt' ? 'interrupt' : 'cancel';
    const msg = { action };
    const genId = State._followingGenId ?? _pendingLaunch?.genId;
    if (genId != null) msg.gen_id = genId;
    const draftMsgId = State._followingDraftMsgId;
    if (draftMsgId != null) msg.draft_msg_id = draftMsgId;
    if (genId == null && draftMsgId == null) {
        showToast('This turn is no longer active', 'error');
        return;
    }
    const socketOpen = State.ws && State.ws.readyState === WebSocket.OPEN;
    if (!socketOpen && State.ws?._authExpired) {
        showToast('Sign in again before this turn can be stopped', 'error');
        return;
    }
    showGenStatus(action === 'interrupt' ? 'Interrupting turn…' : 'Cancelling turn…');
    document.querySelectorAll('.cancel-draft-btn, .interrupt-draft-btn').forEach(button => {
        button.disabled = true;
    });
    if (!socketOpen) {
        _stopGenerationOverHttp(msg);
        return;
    }
    State.ws.send(JSON.stringify(msg));
    // If not actively streaming (e.g. viewing a draft), reload after a short
    // delay to pick up the server-side cleanup (draft deletion)
    if (!State.isStreaming && State.currentConvId) {
        setTimeout(() => loadMessages(State.currentConvId), 500);
    }
}

// Mobile sockets drop while the provider keeps running. The server accepts the
// same exact-run selector over HTTP; a run that already ended answers
// not_active, so a retry can never reach a newer turn.
async function _stopGenerationOverHttp(msg) {
    const convId = State.currentConvId;
    const enableStopButtons = () => document.querySelectorAll('.cancel-draft-btn, .interrupt-draft-btn')
        .forEach(button => { button.disabled = false; });
    try {
        const result = await API.post(`/api/conversations/${convId}/stop`, msg);
        if (!_sameConvId(State.currentConvId, convId)) return;
        if (result.status === 'stopping') {
            showGenStatus('Stop sent. Waiting for the provider to exit…');
        }
        // The terminal event went to sockets that may not exist; settle from
        // saved state exactly like any other disconnected completion.
        await _recoverDisconnectedMessages(new AbortController().signal);
        // Nothing was stopped (already ended, or a different run now owns the
        // page): never leave a dead control behind a still-visible turn.
        if (result.status === 'not_active' && State.isStreaming) enableStopButtons();
    } catch (error) {
        if (error?.status === 401) {
            _markSocketAuthExpired(State.ws);
            return;
        }
        enableStopButtons();
        showToast('Stop could not be delivered. Try again when the connection returns.', 'error');
    }
}

function cancelGeneration() {
    const ev = arguments[0] || (typeof window !== 'undefined' ? window.event : null);
    _stopGeneration('cancel', ev);
}

function interruptGeneration() {
    const ev = arguments[0] || (typeof window !== 'undefined' ? window.event : null);
    _stopGeneration('interrupt', ev);
}

// ── Notification bell and parallel-branch activity: see /static/chat/notifications.js ──

// ── Render Messages ──

const VIRTUAL_SCROLL = {
    initialCount: 15,   // messages to render initially (from the end)
    batchSize: 10,      // messages to load per scroll-up
    reloadTail: 25,     // newest messages fetched on open, reload and reconnect
    pageSize: 40,       // older messages fetched per server page
    prefetchRows: 20,   // fetch the next page once this few held rows remain unrendered
    renderedStart: 0,   // index into State.messages of the first rendered msg
    observer: null,     // IntersectionObserver for the sentinel
    isFetchingOlder: false,  // a server page of older history is in flight
};

// An inline edit is user-owned transient state. Background queue/stream
// reconciliation may update State.messages while it is open, but must not
// repaint the container and detach the textarea underneath the user.
let _inlineEditContext = null;
let _messageRenderDeferredForEdit = false;

function _releaseInlineEditRenderGuard({ flushDeferred = false } = {}) {
    _inlineEditContext = null;
    const shouldFlush = flushDeferred && _messageRenderDeferredForEdit;
    _messageRenderDeferredForEdit = false;
    if (shouldFlush) renderMessages();
}

function renderMessages() {
    const activeEditor = document.querySelector('.edit-message-input');
    if (_inlineEditContext
        && activeEditor
        && _sameConvId(_inlineEditContext.convId, State.currentConvId)) {
        _messageRenderDeferredForEdit = true;
        return;
    }
    if (_inlineEditContext && (!_sameConvId(_inlineEditContext.convId, State.currentConvId) || !activeEditor)) {
        _releaseInlineEditRenderGuard();
    }

    // Ensure branch names are computed from current tree data
    if (State.treeData && State.treeData.length > 0 && typeof computeBranchNames === 'function') {
        const nodeMap = {};
        const childrenMap = {};
        const roots = [];
        for (const n of State.treeData) { nodeMap[n.id] = n; childrenMap[n.id] = []; }
        for (const n of State.treeData) {
            if (n.parent_id && nodeMap[n.parent_id]) childrenMap[n.parent_id].push(n.id);
            else roots.push(n.id);
        }
        State.branchNames = computeBranchNames(roots, nodeMap, childrenMap);
    }

    if (typeof updateBranchNavigation === 'function') updateBranchNavigation();
    if (State.currentView === 'chat' && typeof updateBreadcrumbs === 'function') updateBreadcrumbs();

    const container = document.getElementById('messages');
    container.innerHTML = '';
    // Clear streamingDiv reference — innerHTML='' detaches it from DOM
    streamingDiv = null;

    // Clean up previous observer
    if (VIRTUAL_SCROLL.observer) {
        VIRTUAL_SCROLL.observer.disconnect();
        VIRTUAL_SCROLL.observer = null;
    }

    if (State.messages.length === 0 && State.currentConvId) {
        container.innerHTML = '<div class="empty-loom-hint">' +
            '<p>No messages on this branch.</p>' +
            '<p>Type a message below to start a new thread.</p>' +
            '</div>';
        window.renderSubagentAttentionBar?.();
        return;
    }

    const renderMsgs = State.messages;

    // Only render the last N messages initially
    const startIdx = Math.max(0, renderMsgs.length - VIRTUAL_SCROLL.initialCount);
    VIRTUAL_SCROLL.renderedStart = startIdx;

    // Add sentinel at top if there are older messages to load
    if (startIdx > 0 || State.branchHasOlder) {
        const sentinel = document.createElement('div');
        sentinel.id = 'scroll-sentinel';
        sentinel.className = 'scroll-sentinel';
        sentinel.textContent = startIdx > 0 ? `↑ ${startIdx} older messages` : '↑ older messages';
        container.appendChild(sentinel);

        // Set up IntersectionObserver to load more on scroll
        const scrollParent = document.getElementById('messages-container');
        VIRTUAL_SCROLL.observer = new IntersectionObserver((entries) => {
            if (entries[0].isIntersecting && !VIRTUAL_SCROLL.isLoadingOlder) {
                loadOlderMessages(State.messages, container, scrollParent);
            }
        }, { root: scrollParent, threshold: 0.1 });
        VIRTUAL_SCROLL.observer.observe(sentinel);
    }

    // Render the visible messages
    for (let i = startIdx; i < renderMsgs.length; i++) {
        container.appendChild(createMessageElement(renderMsgs[i]));
    }

    // Convert the exact live draft to a streaming div. A queued continuation
    // may follow it in State.messages, so the last row is not necessarily the
    // assistant that is still streaming.
    const lastMsg = State.messages[State.messages.length - 1];
    const liveDraftId = State._liveStreamDraft?.id ?? State._followingDraftMsgId;
    const streamingMsg = State.isStreaming
        ? (State.messages.find(message =>
            message.role === 'assistant'
            && liveDraftId != null
            && _sameMessageId(message.id, liveDraftId)
        ) || (lastMsg?.role === 'assistant' ? lastMsg : null))
        : null;
    if (streamingMsg) {
        const streamingEl = container.querySelector(
            `.message[data-msg-id="${streamingMsg.id}"]`
        );
        const nextElement = streamingEl?.nextElementSibling || null;
        if (streamingEl) streamingEl.remove();
        appendStreamingMessage(
            streamingMsg.cc_model_used,
            streamingMsg.model_attestation,
            streamingMsg.id,
            streamingMsg.session_continuity,
        );
        if (nextElement?.isConnected && streamingDiv?.isConnected) {
            container.insertBefore(streamingDiv, nextElement);
        }
        // Render accumulated content_blocks from the draft
        if (streamingMsg.content_blocks && streamingDiv) {
            try {
                const blocks = typeof streamingMsg.content_blocks === 'string'
                    ? JSON.parse(streamingMsg.content_blocks) : streamingMsg.content_blocks;
                if (blocks && blocks.length > 0) {
                    const contentEl = streamingDiv.querySelector('.message-content');
                    contentEl.innerHTML = renderContentBlocks(blocks);
                }
            } catch {}
        }
        // Also show any text content accumulated so far
        if (streamingMsg.content && streamingMsg.content.trim() && streamingDiv) {
            const contentEl = streamingDiv.querySelector('.message-content');
            if (!contentEl.innerHTML.trim()) {
                contentEl.innerHTML = formatContent(streamingMsg.content);
            }
        }
        if (streamingDiv && parseChatItems(streamingMsg.chat_items).length) {
            _chatPresentationContainer(streamingDiv).innerHTML = parseChatItems(streamingMsg.chat_items).map(renderChatItem).join('');
        }
    } else {
        // Empty assistant messages are rendered as "Generating..." by createMessageElement.
        // The retry bar is only shown from WS error/cancelled events, not from render path,
        // because empty drafts in the DB are still-generating (server deletes failed drafts).
        if (lastMsg && lastMsg.role === 'user' && !State.isStreaming) {
            showGenerateBar();
        }
    }

    // Check if the last message has children on other branches
    if (lastMsg && !State.isStreaming) {
        showChildBranchHint(lastMsg.id, container);
    }
    window.renderSubagentAttentionBar?.();
}

async function fetchOlderBranchPage(container, scrollParent) {
    // Page in the history just before the oldest held message. The page is
    // prepended to State.messages without touching the DOM: rendered rows
    // keep their place and only the unrendered count above them grows.
    if (VIRTUAL_SCROLL.isFetchingOlder || !State.branchHasOlder || !State.currentConvId) return;
    const oldest = State.messages[0];
    if (!oldest) return;
    const convId = State.currentConvId;
    const branchSeq = State._branchSwitchSeq || 0;
    const loadSeq = _conversationLoadRequestSeq;
    VIRTUAL_SCROLL.isFetchingOlder = true;
    try {
        // The oldest held message is both the path's leaf and the cursor.
        const payload = await API.get(`/api/conversations/${convId}/branch/${oldest.id}`
            + `?tail=${VIRTUAL_SCROLL.pageSize}&before=${oldest.id}&meta=1`);
        // A reload may have replaced the list (and its objects) meanwhile; the
        // page still fits as long as the same message is oldest.
        if (loadSeq === _conversationLoadRequestSeq
            && branchSeq === (State._branchSwitchSeq || 0)
            && _sameConvId(State.currentConvId, convId)
            && _sameMessageId(State.messages[0]?.id, oldest.id)) {
            const held = new Set(State.messages.map(message => String(message.id)));
            const older = (payload.messages || []).filter(message => !held.has(String(message.id)));
            State.messages.unshift(...older);
            VIRTUAL_SCROLL.renderedStart += older.length;
            State.branchHasOlder = !!payload.truncated && older.length > 0;
        }
    } catch (err) {
        console.error('Failed to load older messages from the server', err);
    } finally {
        VIRTUAL_SCROLL.isFetchingOlder = false;
    }
    if (!_sameConvId(State.currentConvId, convId)) return;
    const sentinel = document.getElementById('scroll-sentinel');
    if (sentinel) {
        sentinel.textContent = VIRTUAL_SCROLL.renderedStart > 0
            ? `↑ ${VIRTUAL_SCROLL.renderedStart} older messages` : '↑ older messages';
    }
    // The reader reached the top while the page was in flight.
    if (VIRTUAL_SCROLL.renderedStart > 0 && sentinel && container.contains(sentinel)
        && sentinel.getBoundingClientRect().bottom >= scrollParent.getBoundingClientRect().top) {
        loadOlderMessages(State.messages, container, scrollParent);
    }
}

function loadOlderMessages(renderMsgs, container, scrollParent) {
    const currentStart = VIRTUAL_SCROLL.renderedStart;
    if (VIRTUAL_SCROLL.isLoadingOlder) return;
    if (currentStart <= 0) {
        if (State.branchHasOlder) fetchOlderBranchPage(container, scrollParent);
        return;
    }
    VIRTUAL_SCROLL.isLoadingOlder = true;

    try {
        // Calculate new range
        const newStart = Math.max(0, currentStart - VIRTUAL_SCROLL.batchSize);
        const batch = renderMsgs.slice(newStart, currentStart);

        // Anchor to an existing DOM element rather than scrollHeight deltas.
        // scrollHeight can keep growing after layout (images, fonts, code
        // blocks) so the delta math was under-adjusting and the view would
        // jump. Remember the first-rendered old message's screen position,
        // then scroll it back to the same spot after insert.
        const sentinel = document.getElementById('scroll-sentinel');
        const anchorEl = sentinel ? sentinel.nextElementSibling : container.firstElementChild;
        const anchorTopBefore = anchorEl ? anchorEl.getBoundingClientRect().top : null;

        const fragment = document.createDocumentFragment();
        for (let i = 0; i < batch.length; i++) {
            fragment.appendChild(createMessageElement(batch[i]));
        }
        const refNode = sentinel ? sentinel.nextSibling : container.firstChild;
        container.insertBefore(fragment, refNode);

        VIRTUAL_SCROLL.renderedStart = newStart;

        // Fetch the next server page before the held rows run out, so
        // scrolling rarely waits. Removing the sentinel while older history
        // exists is what once made scrolling stop dead at the window edge.
        if (newStart <= VIRTUAL_SCROLL.prefetchRows && State.branchHasOlder) {
            fetchOlderBranchPage(container, scrollParent);
        }
        if (newStart <= 0 && State.branchHasOlder) {
            if (sentinel) sentinel.textContent = '↑ loading older messages';
        } else if (newStart <= 0) {
            if (sentinel) sentinel.remove();
            if (VIRTUAL_SCROLL.observer) {
                VIRTUAL_SCROLL.observer.disconnect();
                VIRTUAL_SCROLL.observer = null;
            }
        } else if (sentinel) {
            sentinel.textContent = `↑ ${newStart} older messages`;
        }

        // Restore scroll position: after paint, anchor element has shifted
        // down by (batch height). Offset scrollTop so its getBoundingClientRect
        // is back where it was. Double rAF covers fonts/images that resize
        // between layout and paint.
        const restoreAnchor = () => {
            // A reload can detach the anchor before this frame; a stale
            // bounding rect against a disconnected node would scroll wildly.
            if (anchorEl?.isConnected && anchorTopBefore != null) {
                const anchorTopAfter = anchorEl.getBoundingClientRect().top;
                const shift = anchorTopAfter - anchorTopBefore;
                if (shift) {
                    const prevBehavior = scrollParent.style.scrollBehavior;
                    scrollParent.style.scrollBehavior = 'auto';
                    scrollParent.scrollTop += shift;
                    // Force a reflow to apply the scroll change before restoring scrollBehavior
                    void scrollParent.offsetHeight;
                    scrollParent.style.scrollBehavior = prevBehavior;
                }
            }
            VIRTUAL_SCROLL.isLoadingOlder = false;
        };
        requestAnimationFrame(() => requestAnimationFrame(restoreAnchor));
    } catch (e) {
        VIRTUAL_SCROLL.isLoadingOlder = false;
        throw e;
    }
}

function showChildBranchHint(msgId, container) {
    // Compute children from State.treeData (no API call needed)
    if (!State.treeData) return;
    const children = State.treeData.filter(n => n.parent_id === msgId);
    if (!children || children.length === 0) return;

    const hint = document.createElement('div');
    hint.className = 'child-branch-hint';
    const count = children.length;
    hint.innerHTML = `<span>${count} response${count > 1 ? 's' : ''} on ${count > 1 ? 'branches' : 'a branch'} below</span>`;

    for (const child of children) {
        const btn = document.createElement('button');
        const preview = (child.preview || '').substring(0, 40) + ((child.preview || '').length > 40 ? '...' : '');
        btn.textContent = preview || child.role;
        btn.title = 'Switch to this branch';
        btn.addEventListener('click', async () => {
            await switchToBranch(child.id);
        });
        hint.appendChild(btn);
    }

    container.appendChild(hint);
}

// Submitted WS launches own their transport. Replacing the viewport socket
// during navigation cannot delete a captured launch or replay it on another
// conversation's socket. Modern Send uses the atomic HTTP endpoint above;
// these bounded sockets also support manual Run and older running servers.
let _pendingGenerate = null;
const _pendingGenerates = new Map();

function _launchOperationIsVisible(operation) {
    return _sendOwnerIsCurrent(operation.owner)
        && String(State.loomCursor?.thread_id) === String(operation.threadId);
}

function _forgetPendingGenerate(operation) {
    if (_pendingGenerates.get(operation.key) !== operation) return;
    _pendingGenerates.delete(operation.key);
    _pendingGenerate = _pendingGenerates.values().next().value || null;
}

async function _recoverGenerationLaunch(operation) {
    operation.view = LoomCoordination.launchStep(operation.view, 'disconnected');
    if (!_launchOperationIsVisible(operation)) return;
    if (!streamingDiv?.isConnected) appendStreamingMessage();
    showGenStatus('Checking the submitted turn…', true);
    connectWebSocket(operation.convId);
    const recoverySocket = State.ws;
    const snapshotCheck = new Promise(resolve => {
        const timer = setTimeout(() => finish(null), 5000);
        const receive = event => {
            const data = JSON.parse(event.data);
            if (data.type === 'generation_active' || data.type === 'generation_idle') finish(data);
        };
        const closed = () => finish(null);
        function finish(data) {
            clearTimeout(timer);
            recoverySocket.removeEventListener('message', receive);
            recoverySocket.removeEventListener('close', closed);
            resolve(data);
        }
        recoverySocket.addEventListener('message', receive);
        recoverySocket.addEventListener('close', closed);
    });
    const controller = new AbortController();
    const deadline = setTimeout(() => controller.abort(), 5000);
    let recovered = false;
    let confirmedInactive = false;
    try {
        const url = `/api/conversations/${operation.convId}/messages/${operation.parentId}/children`;
        const response = await fetch(url, {signal: controller.signal});
        if (!response.ok) throw await apiError(response, 'GET', url);
        const children = await response.json();
        const snapshot = await snapshotCheck;
        if (!_launchOperationIsVisible(operation)) return;
        const running = (snapshot?.snapshots || []).some(run =>
            String(run.client_instance_id) === String(_loomClientInstanceId)
            && String(run.loom_thread_id) === String(operation.threadId)
            && _sameMessageId(run.parent_id, operation.parentId));
        // No draft is expected while workspace preparation is still running.
        // Only the fresh snapshot can distinguish that from a failed launch.
        if (running) { recovered = true; return; }
        confirmedInactive = snapshot != null;
        const candidates = children.filter(message => message.role === 'assistant'
            && String(message.loom_thread_id) === String(operation.threadId)
            && Number(message.created_at) >= operation.startedAt
            && !_sameMessageId(message.id, operation.originalMessageId));
        if (candidates.length === 1) {
            recovered = true;
            await selectServerLoomCursor(operation.convId, candidates[0].id);
            if (!_launchOperationIsVisible(operation)) return;
            await loadMessages(operation.convId, {preserveView: true});
            connectWebSocket(operation.convId);
        }
    } catch (error) {
        recovered = false;
    } finally {
        clearTimeout(deadline);
        // A connected snapshot may already have recovered this exact launch.
        // Never erase that run because the independent HTTP check found no draft.
        const followedNewRun = State._followingGenId != null
            && (operation.runId ? `gen:${State._followingGenId}` === operation.runId
                : _sameMessageId(State._liveStreamDraft?.parent_id ?? _pendingLaunch?.parentId, operation.parentId));
        if (!recovered && !followedNewRun && _launchOperationIsVisible(operation)) {
            operation.view = LoomCoordination.launchStep(operation.view, 'rejected');
            removeStreamingMessage();
            _clearTerminalStreamState({clearParallel: true});
            hideGenStatus();
            _launchRecoveryNotice = {owner: operation.owner, text: operation.sent
                ? 'Connection lost. Could not confirm this turn. Your saved reply is preserved; check the branch before rerunning.'
                : 'Launch connection failed before the command was sent. Your saved reply is preserved.'};
            _showLaunchRecoveryNotice();
            if (operation.originalMessageId != null && (!operation.sent || confirmedInactive)) {
                try {
                    await selectServerLoomCursor(operation.convId, operation.originalMessageId);
                    if (!_launchOperationIsVisible(operation)) return;
                    await loadMessages(operation.convId, {preserveView: true});
                } catch (_) { /* The persistent receipt still reports uncertainty. */ }
            }
            _launchRecoveryNotice = {owner: operation.owner, text: operation.sent
                ? 'Connection lost. Could not confirm this turn. Your saved reply is preserved; check the branch before rerunning.'
                : 'Launch connection failed before the command was sent. Your saved reply is preserved.'};
            // Ambiguous admission is not permission to launch a second paid run.
            _showLaunchRecoveryNotice();
        }
    }
}

function _openGenerationLaunchSocket(operation) {
    const protocol = location.protocol === 'https:' ? 'wss' : 'ws';
    const params = new URLSearchParams({client_instance_id: _loomClientInstanceId});
    const viewport = State.ws;
    const reuseViewport = viewport?.readyState === WebSocket.OPEN
        && _sameConvId(viewport._loomConvId, operation.convId)
        && Date.now() - (viewport._lastActivity || 0) < 15000;
    const socket = reuseViewport ? viewport
        : new WebSocket(`${protocol}://${location.host}/ws/chat/${operation.convId}?${params}`);
    const priorMessage = reuseViewport ? socket.onmessage : null;
    const priorClose = reuseViewport ? socket.onclose : null;
    let launchMessage, launchClose;
    const finishTransport = () => {
        clearTimeout(launchTimeout);
        if (keepalive) clearInterval(keepalive);
        if (!reuseViewport) { socket.close(); return; }
        if (socket.onmessage === launchMessage) socket.onmessage = priorMessage;
        if (socket.onclose === launchClose) socket.onclose = priorClose;
    };
    socket._loomConvId = operation.convId;
    operation.socket = socket;
    const launchTimeout = setTimeout(() => {
        if (!operation.runId) {
            finishTransport();
            _forgetPendingGenerate(operation);
            void _recoverGenerationLaunch(operation);
        }
    }, 5000);
    let keepalive = null;
    const launchOpen = () => {
        _flushPendingGenerate(socket);
        keepalive = setInterval(() => {
            if (socket.readyState === WebSocket.OPEN) {
                socket.send(JSON.stringify({action: 'ping',
                    ...(operation.runId ? {run_id: operation.runId, draft_msg_id: operation.draftId} : {})}));
            }
        }, 15000);
    };
    const receiveLaunch = event => {
        const data = JSON.parse(event.data);
        if (data.type === 'branch_landed' || data.type === 'permission_notice') {
            _handleSocketMessage(data);
            return;
        }
        const runId = _canonicalClientRunId(data);
        if ((data.type === 'generation_preparing' || data.type === 'stream_start'
                || (data.type === 'error' && data.message && runId))
            && _sameMessageId(data.parent_id, operation.parentId)
            && String(data.client_instance_id || '') === String(_loomClientInstanceId)) {
            operation.runId = runId;
            operation.view = LoomCoordination.launchStep(operation.view, 'admitted');
            operation.draftId = data.draft_msg_id ?? operation.draftId;
            clearTimeout(launchTimeout);
            _forgetPendingGenerate(operation);
            if (_launchOperationIsVisible(operation) && runId) {
                _subscribedRunIds.add(runId);
                if (data.type === 'error') {
                    State._followingGenId = data.gen_id;
                    State._followingDraftMsgId = data.message.id;
                    State._streamIsOurBranch = true;
                    State.isStreaming = true;
                }
            }
            if (_launchOperationIsVisible(operation) && operation.originalMessageId != null) {
                const index = State.messages.findIndex(message => _sameMessageId(message.id, operation.originalMessageId));
                if (index !== -1) {
                    State.messages = State.messages.slice(0, index);
                    renderMessages();
                }
            }
            // Establish the viewport transport after launch acknowledgement.
            // Connecting before admission can capture an idle snapshot that
            // arrives after preparing/start on this independent socket.
            if (_launchOperationIsVisible(operation)
                && (!State.ws || State.ws.readyState !== WebSocket.OPEN
                    || Date.now() - (State.ws._lastActivity || 0) > 30000)) {
                connectWebSocket(operation.convId);
            }
            if (_launchOperationIsVisible(operation) && State.ws?.readyState === WebSocket.OPEN && runId) {
                State.ws.send(JSON.stringify({action: 'subscribe_run', run_id: runId}));
                State.ws.send(JSON.stringify({action: 'request_snapshot'}));
            }
        }
        if (!operation.runId || runId !== operation.runId) {
            if (data.type === 'error' && !runId) {
                showToast(data.error || 'The submitted generation could not be launched', 'error');
                _forgetPendingGenerate(operation);
                if (_launchOperationIsVisible(operation)) hideGenStatus();
                operation.terminal = true;
                operation.view = LoomCoordination.launchStep(operation.view, 'rejected');
                if (_launchOperationIsVisible(operation)) {
                    removeStreamingMessage();
                    showRetryBar(data.error || 'The submitted generation could not be launched');
                }
                finishTransport();
            }
            return;
        }
        const terminal = ['stream_end', 'generation_terminal', 'cancelled', 'interrupted', 'error'].includes(data.type);
        if (_launchOperationIsVisible(operation)) {
            // OPEN alone is not subscription evidence: a fast terminal can
            // arrive before the viewport has acknowledged its exact run.
            // Typed envelopes let both transports bridge that gap safely.
            if (data.event_id || State.ws?.readyState !== WebSocket.OPEN) _handleSocketMessage(data);
        } else if (terminal) {
            const messageId = data.message?.id ?? data.draft_msg_id ?? null;
            _recentTerminalRuns.set(_terminalRunKey(operation.convId, runId), messageId);
            if (_recentTerminalRuns.size > 128) _recentTerminalRuns.delete(_recentTerminalRuns.keys().next().value);
            if (messageId != null && ['stream_end', 'generation_terminal'].includes(data.type)) {
                handleWSMessage({type: 'branch_landed', conv_id: operation.convId, message_id: messageId});
            }
        }
        if (terminal) {
            operation.terminal = true;
            operation.view = LoomCoordination.launchStep(operation.view, 'terminal');
            _forgetPendingGenerate(operation);
            finishTransport();
        }
    };
    const closeLaunch = () => {
        clearTimeout(launchTimeout);
        if (keepalive) clearInterval(keepalive);
        if (_pendingGenerates.get(operation.key) !== operation) {
            if (operation.runId && !operation.terminal) void _recoverGenerationLaunch(operation);
            return;
        }
        _forgetPendingGenerate(operation);
        // A sent command has an ambiguous outcome. Do not replay a possible
        // launch and duplicate paid work; reconnect snapshots recover its run.
        void _recoverGenerationLaunch(operation);
    };
    launchMessage = event => {
        receiveLaunch(event);
        if (priorMessage) priorMessage.call(socket, event);
    };
    launchClose = event => {
        if (priorClose) priorClose.call(socket, event);
        closeLaunch();
    };
    socket.onmessage = launchMessage;
    socket.onclose = launchClose;
    if (reuseViewport) launchOpen();
    else {
        socket.onopen = launchOpen;
        socket.onerror = () => {};
    }
}

function _triggerParallelGenerate(count, parentId, route = {}) {
    if (State.ws?._authExpired) {
        showToast('Sign-in expired. Reload this page to continue.', 'warning');
        return false;
    }
    const convId = route.convId ?? State.currentConvId;
    const cursor = State.loomCursors?.[String(convId)] || null;
    const threadId = route.threadId ?? cursor?.thread_id ?? null;
    if (!threadId || (!route.submitted && (!_sameConvId(State.currentConvId, convId)
        || String(State.loomCursor?.thread_id || '') !== String(threadId)))) {
        showToast('The selected Loom thread changed; generation was not launched', 'error');
        return false;
    }
    const isWeave = (route.mode ?? State.currentConv?.mode) === 'weave';
    const n = isWeave ? Math.max(1, Math.min(5, count)) : 1;
    const targetParentId = parentId ?? _currentVisibleLeafId();
    if (targetParentId == null) {
        showToast('Choose an exact message before launching generation', 'error');
        return false;
    }
    const settings = route.settings ? { ...route.settings } : {};
    if (!route.settings) _attachCCSettings(settings);
    const packet = {
        ...settings,
        action: route.action || 'generate',
        parent_id: targetParentId,
        client_instance_id: _loomClientInstanceId,
        loom_thread_id: threadId,
        generation_count: n,
    };
    const owner = route.owner || {
        convId,
        conversationSeq: _conversationLoadRequestSeq,
        branchSeq: State._branchSwitchSeq || 0,
        navigationEpoch: typeof _workspaceNavigationEpoch === 'undefined' ? 0 : _workspaceNavigationEpoch,
    };

    // Every launch needs acknowledgement. Reuse a recently responsive viewport;
    // only a stale or disconnected viewport needs another transport handshake.
    const key = `${convId}/${threadId}/${targetParentId}/${packet.action}`;
    if (_pendingGenerates.has(key)) return false;
    _launchRecoveryNotice = null;
    const operation = {key, convId, threadId, parentId: targetParentId, packet, owner,
        sent: false, startedAt: Date.now() / 1000, originalMessageId: route.originalMessageId,
        view: LoomCoordination.launchStep('idle', 'submit')};
    _pendingGenerates.set(key, operation);
    _pendingGenerate = _pendingGenerate || operation;
    if (_launchOperationIsVisible(operation)) {
        if (!streamingDiv?.isConnected) appendStreamingMessage();
        showGenStatus('Submitting turn…');
    }
    _openGenerationLaunchSocket(operation);
    return true;
}

function _recoverForegroundConnection() {
    if (document.hidden || !State.currentConvId || State.currentView === 'home') return;
    const socket = State.ws;
    // Expiry requires a sign-in reload; foreground events must retain that state.
    if (socket?._authExpired) return;
    if (socket?.readyState === WebSocket.CONNECTING) return;
    if (!socket || socket.readyState !== WebSocket.OPEN
        || Date.now() - (socket._lastActivity || 0) > 15000) {
        connectWebSocket(State.currentConvId);
    } else {
        socket.send(JSON.stringify({action: 'request_snapshot', ..._followedGenerationProbe()}));
    }
}
document.addEventListener('visibilitychange', _recoverForegroundConnection);
window.addEventListener('pageshow', _recoverForegroundConnection);
window.addEventListener('focus', _recoverForegroundConnection);

// Fired by connectWebSocket onopen — replays a stashed generate so the user
// doesn't have to resend after a silent mobile reconnect.
function _flushPendingGenerate(socket = State.ws) {
    if (socket?.readyState !== WebSocket.OPEN) return;
    for (const operation of _pendingGenerates.values()) {
        if (operation.sent || operation.socket !== socket
            || !_sameConvId(socket._loomConvId, operation.convId)) continue;
        // Keep pending ownership until the server acknowledges this exact
        // parent/run. No timer gap, and no mutable picker or viewport lookup.
        socket.send(JSON.stringify(operation.packet));
        operation.sent = true;
    }
}

/** Attach cc_model/effort/permission to a WS message from current UI state */
function _attachCCSettings(msg) {
    const conv = State.currentConv;
    if (!conv || (conv.mode !== 'claude' && conv.mode !== 'local' && conv.mode !== 'codex' && conv.mode !== 'gemini' && conv.mode !== 'goose' && conv.mode !== 'umans' && conv.mode !== 'openrouter')) return;
    const modelSel = document.getElementById('cc-model-inline');
    const effortSel = document.getElementById('cc-effort-inline');
    const branchModel = (typeof _selectedCCModelForBranch === 'function')
        ? _selectedCCModelForBranch(conv) : null;
    // The visible picker is authoritative at send time. Branch history only
    // supplies a fallback when there is no selected model in the composer.
    const chosenModel = (modelSel && modelSel.value) || branchModel || conv.cc_model || null;
    if (chosenModel) msg.cc_model = chosenModel;
    if (effortSel && effortSel.value) msg.cc_effort = effortSel.value;
    else if (conv.cc_effort) msg.cc_effort = conv.cc_effort;
    msg.cc_permission_mode = 'default';
}

function showGenerateBar() {
    hideRetryBar();
    const container = document.getElementById('messages');
    const bar = document.createElement('div');
    bar.id = 'retry-bar';
    bar.className = 'retry-bar generate-bar';
    bar.innerHTML = `
        <span class="retry-error">No response yet</span>
        <button class="btn-small retry-btn" id="btn-generate">Generate</button>
    `;
    bar.querySelector('#btn-generate').addEventListener('click', () => {
        hideRetryBar();
        const count = State.branchCount || 1;
        _triggerParallelGenerate(count);
    });
    container.appendChild(bar);
    scrollToBottom();
}

function _agentKindForModel(model, conv) {
    // Persisted model route takes precedence over the current conversation.
    // Runtime attestation remains the stronger evidence where available.
    const route = EXOModelRegistry.resolve(model);
    if (route.mode) return route.mode;
    const mode = (conv?.mode || '').toLowerCase();
    if (['claude', 'gemini', 'codex', 'goose', 'local', 'hermes', 'umans', 'openrouter', 'dream'].includes(mode)) return mode;
    return '';
}

function _assistantRoleLabelForModel(model, conv, attestation = null) {
    if ((conv?.mode || '').toLowerCase() === 'weave') return getCharacterName();
    const att = _parseModelAttestation(attestation, model);
    const attestedModel = att?.requested_model || att?.effective_model || att?.launch_model;
    const route = EXOModelRegistry.resolve(attestedModel || model);
    const harness = String(att?.harness || '').toLowerCase();
    const harnessKind = {
        'codex': 'codex', 'codex app-server': 'codex',
        'gemini': 'gemini', 'antigravity (agy)': 'gemini',
        'goose': 'goose', 'goose acp': 'goose',
        'hermes': 'hermes', 'hermes acp': 'hermes',
        'openrouter api': 'openrouter', 'llama server': 'local',
        'dream': 'dream', 'claude code (umans)': 'umans',
        'claude': 'claude', 'claude code': 'claude',
    }[harness];
    // Claude Code also hosts these routes; keep their per-turn route label.
    const agentKind = harnessKind === 'claude' && ['umans', 'openrouter', 'local'].includes(route.mode)
        ? route.mode
        : harnessKind || route.mode || (att ? '' : _agentKindForModel(attestedModel || model, conv));
    if (agentKind === 'gemini') return 'Gemini';
    if (agentKind === 'codex') return 'Codex';
    if (agentKind === 'goose') return 'Goose';
    if (agentKind === 'openrouter') return 'OpenRouter';
    if (agentKind === 'umans') return 'Umans';
    if (agentKind === 'local') return 'Braid';
    if (agentKind === 'hermes') return 'Hermes';
    if (agentKind === 'dream') return 'Dream Space';
    if (agentKind === 'claude') return 'Claude';
    return att ? 'Assistant' : getCharacterName();
}

function createMessageElement(msg, cost, elapsed) {
    // Fall back to the persisted generation duration when the caller didn't
    // supply a live timer value — so the M:SS badge survives a page refresh.
    if ((elapsed === undefined || elapsed === null || elapsed === 0) && msg && msg.generation_ms) {
        elapsed = Math.round(msg.generation_ms / 1000);
    }
    const isErrorMsg = msg.role === 'assistant' && msg.content?.startsWith('[Error:');
    const hasBlocks = Array.isArray(msg.content_blocks) ? msg.content_blocks.length > 0 : (typeof msg.content_blocks === 'string' && msg.content_blocks.length > 2);
    const isDraft = msg.role === 'assistant' && !msg.content?.trim() && !hasBlocks && !isErrorMsg && (!msg.turn_lifecycle_state || msg.turn_lifecycle_state === 'generating');
    const isDescribeMsg = msg.role === 'system' && typeof msg.content === 'string' && msg.content.trimStart().startsWith('[Image description —');
    // A queued message is one that's been POSTed to the DB (so it has an id and
    // a role) but is waiting for the current stream to end before it generates.
    // It renders with a queue-bar (Edit/Cancel) that calls editQueuedMessage
    // (in-place save). The standard action row below would otherwise also
    // render the ✎ pencil → editMessage → "Send as new branch", which is the
    // wrong affordance for a queued message and surprises the user with a new
    // root branch when they only meant to tweak the queued text. Suppress the
    // standard actions for queued messages; the queue-bar handles editing.
    const isQueued = !!_queuedGeneration && _queuedGeneration.id === msg.id;
    const div = document.createElement('div');
    div.className = `message ${msg.role}${isErrorMsg ? ' message-error' : ''}${isDraft ? ' message-generating' : ''}${isDescribeMsg ? ' message-describing' : ''}`;
    div.dataset.msgId = msg.id;

    // Persisted replies belong to their submitted route, regardless of the
    // model currently selected for the next turn. Missing evidence stays unknown.
    const msgModel = msg.cc_model_used || '';
    const msgAttestation = _parseModelAttestation(
        msg.model_attestation || {status: 'unverified'}, msgModel, msg.cc_session_mode)
        || _parseModelAttestation({status: 'unverified'}, msgModel, msg.cc_session_mode);
    const agentKind = _agentKindForModel(msgModel, State.currentConv);
    const isClaudeMode = agentKind === 'claude';
    const isLocalMode = agentKind === 'local';
    const isHermesMode = agentKind === 'hermes';
    const isCliAgentMode = ['claude', 'gemini', 'codex', 'goose', 'local', 'hermes', 'umans', 'openrouter'].includes(agentKind);
    const roleLabel = msg.role === 'system' ? 'System'
        : msg.role === 'user' ? 'You'
        : _assistantRoleLabelForModel(msgModel, State.currentConv, msgAttestation);
    // Local model tag to show alongside the Braid/Hermes label
    const activeModelName = msgAttestation?.effective_model || msgAttestation?.launch_model || msgModel;
    const localModelTag = (isLocalMode || isHermesMode)
        ? (activeModelName
            ? `<span class="local-model-tag">(${escapeHtml(_modelAttestationDisplayName(activeModelName))})</span>`
            : `<span class="local-model-tag">(${isHermesMode ? 'Hermes' : 'local model'})</span>`)
        : '';
    const modelAttestationTag = msg.role === 'assistant'
        ? _renderModelAttestation(msgAttestation, msgModel)
        : '';
    const branchLabelFull = State.branchNames?.[msg.id] || '';
    // Middle-truncate long branch labels so they don't push action buttons off
    // the row (matches tree nodes + breadcrumb).
    const branchLabel = branchLabelFull.length > 14
        ? branchLabelFull.slice(0, Math.ceil(14 / 2) - 1) + '…' + branchLabelFull.slice(-Math.floor(14 / 2))
        : branchLabelFull;

    const isBm = State.bookmarks?.some(b => b.message_id === msg.id);
    const bmBtn = `<button onclick="toggleChatBookmark(${msg.id})" title="${isBm ? 'Remove message from Leaves' : 'Pin message to Leaves'}" aria-label="${isBm ? 'Remove message from Leaves' : 'Pin message to Leaves'}" class="chat-bookmark-btn${isBm ? ' active' : ''}">${isBm ? '⏣' : '⬡'}</button>`;
    let actionsHtml = '';
    if (msg.role === 'system') {
        if (isDescribeMsg) {
            actionsHtml = '<button class="btn-small describe-reroll" onclick="rerollDescribe(State.currentConvId, ' + msg.parent_id + ')" title="Re-describe">&#x21BB;</button>';
        }
    } else if (msg.role === 'assistant') {
        actionsHtml = '<button onclick="regenerateMessage(' + msg.id + ')" title="Regenerate">&#x21BB;</button>' +
            '<button onclick="forkFromMessage(' + msg.id + ')" title="Branch" aria-label="Branch">&#x2325;</button>' +
            '<button onclick="copyMessage(' + msg.id + ')" title="Copy">&#x29C9;</button>' + bmBtn;
    } else if (isQueued) {
        // Queued user message: editing goes through the queue-bar's Edit button
        // (editQueuedMessage → in-place save), NOT the standard ✎ pencil
        // (editMessage → "Send as new branch"). Render no standard actions;
        // the queue-bar appended by the caller is the sole affordance.
        actionsHtml = '';
    } else {
        actionsHtml = '<button onclick="editMessage(' + msg.id + ')" title="Edit">&#x270E;</button>' +
            '<button onclick="forkFromMessage(' + msg.id + ')" title="Branch" aria-label="Branch">&#x2325;</button>' +
            '<button onclick="copyMessage(' + msg.id + ')" title="Copy">&#x29C9;</button>' + bmBtn;
    }

    // Branch indicator (async - will fill in after render)
    const branchPlaceholder = `<span class="branch-slot" data-msg-id="${msg.id}"></span>`;

    // Render content: use content_blocks if available (Claude mode), otherwise plain text
    let contentHtml = '';
    let blocks = null;
    if (msg.content_blocks) {
        try {
            blocks = typeof msg.content_blocks === 'string' ? JSON.parse(msg.content_blocks) : msg.content_blocks;
        } catch { blocks = null; }
    }

    if (isDraft) {
        contentHtml = '<span class="generating-placeholder"><span class="thinking-dots"></span> Generating...</span>'
            + ' <button onclick="cancelGeneration()" title="Cancel and discard partial context" aria-label="Cancel and discard partial context" class="cancel-draft-btn">&#x2298;</button>'
            + ' <button onclick="interruptGeneration()" title="Interrupt and preserve partial context" aria-label="Interrupt and preserve partial context" class="interrupt-draft-btn">&#x23F8;</button>';
    } else if (msg.role === 'system' && typeof msg.content === 'string' && msg.content.trimStart().startsWith('[Image description —')) {
        // Render as describe message
        const modelMatch = msg.content.match(/^\[Image description — ([^\]]+)\]/);
        const modelLabel = modelMatch ? modelMatch[1] : 'vision model';
        const descText = msg.content.replace(/^\[Image description — [^\]]+\]\s*/, '').trim();
        contentHtml = '<div class="describe-label">Describing Image — ' + escapeHtml(modelLabel) + '</div>' +
            '<div class="describe-content">' + formatContent(descText) + '</div>';
        // Set data-parent-msg-id and reroll button for persisted describe messages
        if (msg.parent_id) {
            div.dataset.parentMsgId = msg.parent_id;
        }
    } else if (msg.role === 'system' && typeof msg.content === 'string'
               && (msg.content.trimStart().startsWith('[CC context compactified')
                    || msg.content.trimStart().startsWith('[context compacted')
                    || msg.content.trimStart().startsWith('[Context compactified'))) {
        contentHtml = renderCompactMarker(msg.content, msg.id);
    } else if (blocks && blocks.length > 0) {
        contentHtml = renderContentBlocks(blocks);
    } else {
        contentHtml = formatContent(msg.content, { allowHtml: msg.role !== 'user' });
    }

    // Provider failures can retain tool/think blocks but put their terminal
    // diagnostic only in plain content. Do not hide that outcome behind the
    // richer blocks and leave a tool-only turn looking unfinished.
    if (blocks?.length && ['failed', 'partial_failed', 'cancelled', 'interrupted'].includes(msg.turn_lifecycle_state)) {
        const diagnostic = String(msg.content || '').match(/(?:^|\n)\[([^\n]*(?:failed|cancelled|interrupted)[^\n]*)\]\s*$/i);
        const label = diagnostic?.[1] || ({failed:'Turn failed.',partial_failed:'Turn failed before completion. Partial output is preserved.',
            cancelled:'Turn cancelled.',interrupted:'Turn interrupted.'})[msg.turn_lifecycle_state];
        contentHtml += `<p class="turn-terminal-notice" role="status">${escapeHtml(label)}</p>`;
    }

    const timestampHtml = _formatMessageTimestamp(msg);

    // Footer metadata: message timestamp plus assistant generation stats.
    let footerHtml = '';
    {
        const c = cost || {};
        const usd = c.cost_usd || msg.turn_cost_usd || 0;
        const inTok = c.input_tokens || msg.turn_input_tokens || 0;
        const outTok = c.output_tokens || msg.turn_output_tokens || 0;
        // Loom measures the full turn, including tool waits and provider
        // retries. A provider result may describe only its final request.
        const durMs = [msg.generation_ms, elapsed > 0 ? elapsed * 1000 : null,
            c.duration_ms > 0 ? c.duration_ms : null]
            .find(value => Number.isFinite(value) && value >= 0);
        const firstTokenMs = msg.time_to_first_token_ms;
        const parts = [];
        if (timestampHtml) parts.push(timestampHtml);
        if (inTok || outTok) {
            const tokenParts = [];
            if (inTok) tokenParts.push(`${_fmtTok(inTok)} in`);
            if (outTok) tokenParts.push(`${_fmtTok(outTok)} out`);
            parts.push(tokenParts.join(' / '));
        }
        const telemetry = [];
        if (usd) telemetry.push(`Cost $${usd.toFixed(4)}`);
        if (msg.role === 'assistant' && Number.isFinite(firstTokenMs) && firstTokenMs >= 0) {
            const firstSecs = Math.round(firstTokenMs / 1000);
            const firstLabel = firstSecs >= 60
                ? _formatElapsed(firstSecs)
                : `${(firstTokenMs / 1000).toFixed(1)}s`;
            telemetry.push(`<span class="first-token-time" title="Time from launch to first observed provider output (response arrival for non-streaming models)">First response ${firstLabel}</span>`);
        }
        if (msg.role === 'assistant' && durMs != null) {
            const secs = Math.round(durMs / 1000);
            let genTime = '';
            if (secs >= 60) {
                genTime = _formatElapsed(secs);
            } else {
                genTime = `${(durMs/1000).toFixed(1)}s`;
            }
            telemetry.push(`<span class="generation-time" title="Elapsed time for this turn, including provider calls and tool waits">Total turn time ${genTime}</span>`);
        }
        if (parts.length || telemetry.length) {
            const compact = parts.join(' · ');
            footerHtml = telemetry.length
                ? `<details class="message-footer message-telemetry"><summary aria-label="Message time, tokens and generation details">${compact || 'Generation details'}</summary><div class="message-telemetry-panel">${telemetry.join(' · ')}</div></details>`
                : `<div class="message-footer">${compact}</div>`;
        }
    }

    let imgHtml = '';
    if (msg.image_path) {
        const paths = parseImagePaths(msg.image_path);
        if (paths.length > 0) {
            const imageExts = ['.png', '.jpg', '.jpeg', '.gif', '.webp'];
            let descMap = {};
            if (msg.image_alt) {
                try { descMap = JSON.parse(msg.image_alt) || {}; } catch { descMap = {}; }
            }
            imgHtml = '<div class="message-images">' +
                paths.map(p => {
                    const filename = p.split(/[\\/]/).pop();
                    const ext = '.' + filename.split('.').pop().toLowerCase();
                    if (imageExts.includes(ext)) {
                        const desc = descMap[filename];
                        const descHtml = desc
                            ? `<figcaption class="image-description" title="From vision model">${escapeHtml(desc)}</figcaption>`
                            : '';
                        return `<figure class="message-image-figure" data-img-name="${escapeHtml(filename)}"><img class="message-image" src="/uploads/${escapeHtml(filename)}" alt="Attached image">${descHtml}</figure>`;
                    }
                    return '<a class="message-file-attach" href="/uploads/' + filename + '" target="_blank" title="' + escapeHtml(filename) + '">&#128196; ' + escapeHtml(ext.toUpperCase().slice(1)) + ' file attached</a>';
                }).join('') +
                '</div>';
        }
    }

    // Show project images the reply itself names. Tool inputs/outputs (folder
    // listings, greps, file reads) are deliberately not scanned: an image that
    // merely appears in a listing was not produced by the turn.
    let projectImgHtml = '';
    if (msg.role === 'assistant' && isCliAgentMode && State.currentConv && msg.chat_items == null) {
        const imgEntries = replyImageEntries(msg.content || '', State.currentConv.project_dir, State.currentConvId);
        const figure = e =>
            `<figure class="detected-image-figure">` +
            `<img class="generated-image" src="${e.url}" alt="${escapeHtml(e.name)}" loading="lazy" onerror="this.closest('figure').remove()">` +
            `<figcaption>${escapeHtml(e.name)}</figcaption></figure>`;
        const VISIBLE = 6;
        if (imgEntries.length > 0) {
            const extra = imgEntries.slice(VISIBLE);
            projectImgHtml = '<div class="detected-images">' + imgEntries.slice(0, VISIBLE).map(figure).join('') +
                (extra.length ? `<details class="detected-images-more"><summary>${extra.length} more image${extra.length === 1 ? '' : 's'}</summary>` +
                    extra.map(figure).join('') + '</details>' : '') + '</div>';
        }
    }

    div.innerHTML = '<div class="message-header">' +
        '<div class="message-header-left">' +
            '<span class="message-role">' + escapeHtml(roleLabel) + '</span>' +
            (localModelTag ? `<span class="local-model-label">${localModelTag}</span>` : '') + modelAttestationTag + (branchLabel ? '<span class="message-branch-label" title="' + escapeHtml(branchLabelFull) + ' — click to copy branch path">' + escapeHtml(branchLabel) + '</span>' : '') +
        '</div>' +
        '<div class="message-actions">' + branchPlaceholder + actionsHtml + '</div>' +
        '</div>' +
        '<div class="message-content">' + contentHtml + '</div>' +
        imgHtml + projectImgHtml + renderChatItems(msg.chat_items) + footerHtml;

    // Click-to-preview for detected project images
    div.querySelectorAll('.detected-images .generated-image').forEach(img => {
        img.addEventListener('click', () => {
            openImagePreviewModal(img.src, img.alt || 'Preview');
        });
    });

    // Load sibling info for branch indicator
    loadBranchIndicator(msg.id, div.querySelector('.branch-slot'));

    // Click-to-copy branch label
    const branchEl = div.querySelector('.message-branch-label');
    if (branchEl) {
        branchEl.setAttribute('role', 'button');
        branchEl.setAttribute('tabindex', '0');
        branchEl.title = 'Copy full message path to the address bar';
        branchEl.setAttribute('aria-label', 'Copy full message path: ' + branchLabelFull);
        const copyPath = async () => {
            await copyMessageBranchPath(msg.id, msg.conversation_id || State.currentConvId, branchEl);
            branchEl.classList.add('path-copied');
            branchEl.setAttribute('aria-label', 'Full message path copied to the address bar');
            setTimeout(() => {
                branchEl.classList.remove('path-copied');
                branchEl.setAttribute('aria-label', 'Copy full message path: ' + branchLabelFull);
            }, 2000);
        };
        branchEl.addEventListener('click', copyPath);
        branchEl.addEventListener('keydown', event => {
            if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); copyPath(); }
        });
    }

    if (isQueued) {
        div.classList.add('queued-message');
        const queueStatus = _queuedGeneration?.queue_status || msg.queue_status || 'queued';
        msg.queue_status = queueStatus;
        if (queueStatus === 'paused') div.classList.add('paused-queued-message');
        div.appendChild(createQueueActions(msg));
    }

    return div;
}

// ── Tool result and chat-item rendering: see /static/chat/tool-render.js ──

function loadBranchIndicator(msgId, slot) {
    // Compute siblings from State.treeData (no API call needed)
    if (!State.treeData) return;
    const msg = State.treeData.find(n => n.id === msgId);
    if (!msg) return;

    // Find siblings: messages with the same parent_id
    const parentId = msg.parent_id;
    if (parentId == null) return; // Independent roots are separate threads.
    const siblings = State.treeData.filter(n => _sameMessageId(n.parent_id, parentId));
    if (siblings.length <= 1) return;

    siblings.sort((a, b) => (a.created_at || 0) - (b.created_at || 0));
    const currentIndex = siblings.findIndex(s => s.id === msgId);
    const total = siblings.length;
    const siblingIds = siblings.map(s => s.id);

    const indicator = document.createElement('span');
    indicator.className = 'branch-indicator';
    indicator.title = `Response ${currentIndex + 1} of ${total}`;
    indicator.innerHTML = `
        <button ${currentIndex === 0 ? 'disabled' : ''}>‹</button>
        <span>${currentIndex + 1}/${total}</span>
        <button ${currentIndex === total - 1 ? 'disabled' : ''}>›</button>
    `;

    const buttons = indicator.querySelectorAll('button');
    buttons[0].setAttribute('aria-label', 'Previous response');
    buttons[1].setAttribute('aria-label', 'Next response');
    buttons[0].addEventListener('click', async (e) => {
        e.stopPropagation();
        if (currentIndex > 0) await switchToBranch(siblingIds[currentIndex - 1]);
    });
    buttons[1].addEventListener('click', async (e) => {
        e.stopPropagation();
        if (currentIndex < total - 1) await switchToBranch(siblingIds[currentIndex + 1]);
    });

    slot.replaceWith(indicator);
}

function _reconcileNavigatedBranch(branch, convId, launchRunIds = []) {
    if (!_sameConvId(State.currentConvId, convId)) return branch;
    // A branch GET can precede stream_end but arrive afterward. Preserve newer
    // exact-message evidence; never pull a different/sibling run into this view.
    const local = new Map(State.messages.map(message => [String(message.id), message]));
    if (State._liveStreamDraft) local.set(String(State._liveStreamDraft.id), State._liveStreamDraft);
    const terminalIds = new Set([..._recentTerminalRuns]
        .filter(([key]) => key.startsWith(`${convId}/`)).map(([, id]) => String(id)));
    const merged = branch.map(message => {
        const newer = local.get(String(message.id));
        const landed = message.generation_ms != null
            || ['completed', 'failed', 'partial_failed', 'cancelled', 'interrupted'].includes(message.turn_lifecycle_state);
        const accepted = LoomCoordination.viewStep(
            terminalIds.has(String(message.id)), true, landed,
        )[1];
        return newer && (!accepted || (!landed
            && _sameMessageId(State._followingDraftMsgId, message.id))) ? newer : message;
    });
    // Only a send/edit acknowledgement may follow its newly allocated child.
    // Ordinary explicit navigation must retain its exact requested boundary.
    for (const runId of launchRunIds) {
        const draftId = _recentTerminalRuns.get(_terminalRunKey(convId, runId))
            ?? (runId === `gen:${State._followingGenId}` ? State._followingDraftMsgId : null);
        const child = local.get(String(draftId));
        if (child && _sameMessageId(child.parent_id, merged.at(-1)?.id)) merged.push(child);
    }
    return merged;
}

async function switchToBranch(leafId, scrollToMsgId, options = {}) {
    const convId = State.currentConvId;
    const switchSeq = (State._branchSwitchSeq || 0) + 1;
    State._branchSwitchSeq = switchSeq;
    const composerInput = document.getElementById('user-input');
    const inputAtStart = composerInput ? composerInput.value : '';
    saveComposerDraft();
    try {
        if (typeof showLoading === 'function') showLoading('Switching branch...');
        // Ordinary navigation follows the clicked branch to its newest leaf.
        // Exact navigation is used by tree Run so its generation parent cannot
        // drift to a newer descendant created by another agent.
        let [branch, treeData] = await Promise.all([
            options.exact
                ? API.get(`/api/conversations/${convId}/branch/${leafId}`)
                : API.post(`/api/conversations/${convId}/switch-branch/${leafId}`),
            API.get(`/api/conversations/${convId}/tree`),
        ]);
        if (State._cursorSyncPromise) await State._cursorSyncPromise;
        if (State._branchSwitchSeq !== switchSeq || !_sameConvId(State.currentConvId, convId)) return;
        branch = _reconcileNavigatedBranch(branch, convId, options.launchRunIds);
        let loadedLeaf = branch[branch.length - 1];
        if (!loadedLeaf) throw new Error('The selected branch has no messages');
        await selectServerLoomCursor(convId, loadedLeaf.id, [...treeData, ...branch]);
        if (State._branchSwitchSeq !== switchSeq || !_sameConvId(State.currentConvId, convId)) return;
        branch = _reconcileNavigatedBranch(branch, convId, options.launchRunIds);
        loadedLeaf = branch[branch.length - 1];
        // A run subscription owns output, not navigation. Detach the old
        // renderer when this explicit branch no longer contains its draft.
        if (State._followingGenId != null && !branch.some(message =>
            _sameMessageId(message.id, State._followingDraftMsgId)
        )) {
            _resetStreamState();
            removeStreamingMessage();
            setBrowserTabState('idle');
        }
        // Explicit branch navigation supersedes an inline edit. Background
        // message reconciliation never reaches this path and remains deferred.
        _releaseInlineEditRenderGuard();
        // Navigation fetches the whole branch so it can scroll to any row.
        State.messages = branch;
        State.branchHasOlder = false;
        if (typeof _clearExplicitCCModel === 'function') _clearExplicitCCModel();
        State.treeData = treeData;
        markBranchActivitySeen(State.currentConvId, branch.map(message => message.id));
        if (loadedLeaf) rememberConversationLeaf(State.currentConvId, loadedLeaf.id);
        if (composerInput && composerInput.value !== inputAtStart) {
            saveComposerDraft(State.currentConvId, State.loomCursor);
        } else {
            restoreComposerDraft(State.currentConvId, State.loomCursor);
        }
        if (State.ws?.readyState === WebSocket.OPEN) {
            State.ws.send(JSON.stringify({ action: 'request_snapshot' }));
        }
        hideRetryBar();
        hideGenStatus();
        renderMessages();
        renderTree();
        // Navigation must paint without waiting for optional model discovery.
        if (typeof updateInlineCCControls === 'function' && State.currentConv) {
            void updateInlineCCControls(State.currentConv).catch(() => {});
        }

        // Scroll to the clicked message, or bottom if not specified
        const targetId = scrollToMsgId || leafId;
        const renderMsgs = State.messages;
        const targetIdx = renderMsgs.findIndex(m => m.id === targetId);

        if (targetIdx >= 0 && targetIdx < VIRTUAL_SCROLL.renderedStart) {
            // Message is above the virtual scroll window — load from that point
            const container = document.getElementById('messages');
            const scrollParent = document.getElementById('messages-container');
            const sentinel = document.getElementById('scroll-sentinel');
            const refNode = sentinel ? sentinel.nextSibling : container.firstChild;
            const fragment = document.createDocumentFragment();
            for (let i = targetIdx; i < VIRTUAL_SCROLL.renderedStart; i++) {
                fragment.appendChild(createMessageElement(renderMsgs[i]));
            }
            container.insertBefore(fragment, refNode);
            VIRTUAL_SCROLL.renderedStart = targetIdx;
            if (sentinel) sentinel.textContent = `↑ ${targetIdx} older messages`;
            if (targetIdx <= 0 && sentinel) sentinel.remove();
        }

        // Double rAF: first frame triggers reflow, second frame has correct layout
        requestAnimationFrame(() => requestAnimationFrame(() => {
            const targetEl = document.querySelector(`.message[data-msg-id="${targetId}"]`);
            if (targetEl) {
                targetEl.scrollIntoView({ behavior: 'instant', block: 'center' });
                targetEl.classList.add('message-highlight');
                setTimeout(() => targetEl.classList.remove('message-highlight'), 2000);
            } else {
                scrollToBottom();
            }
        }));
    } catch (err) {
        showToast('Failed to switch branch', 'error');
    } finally {
        if (typeof hideLoading === 'function') hideLoading();
    }
}

function getCharacterName() {
    if (!State.currentConvId) return 'Assistant';
    const conv = State.conversations.find(c => c.id === State.currentConvId);
    if (!conv) return 'Assistant';
    if ((conv.mode || 'weave').toLowerCase() === 'weave') {
        if (conv.character_id) {
            const char = State.characters.find(c => c.id === conv.character_id);
            return char ? char.name : 'Assistant';
        }
        return conv.local_model || 'Assistant';
    }
    const ccModel = conv.cc_model || '';
    const agentKind = _agentKindForModel(ccModel || conv.local_model || '', conv);
    if (agentKind === 'codex') return 'Codex';
    if (agentKind === 'gemini') return 'Gemini';
    if (agentKind === 'local') return conv.local_model || 'Local';
    if (agentKind === 'hermes') return conv.local_model || 'Hermes';
    if (agentKind === 'claude') return 'Claude';
    if (!conv.character_id) {
        // Weave/OODA without a character attached: show the model name (mirrors
        // Braid's behavior). Falls through to "Assistant" if nothing's set.
        if (conv.mode === 'weave' && conv.local_model) return conv.local_model;
        return 'Assistant';
    }
    const char = State.characters.find(c => c.id === conv.character_id);
    return char ? char.name : 'Assistant';
}

// Configure marked for chat rendering
if (typeof marked !== 'undefined') {
    const renderer = new marked.Renderer();
    // Force all links to open in new tab via DOMPurify hook (works with any marked version)
    if (typeof DOMPurify !== 'undefined') {
        DOMPurify.addHook('afterSanitizeAttributes', function(node) {
            if (node.tagName === 'A' && node.getAttribute('href')) {
                node.setAttribute('target', '_blank');
                node.setAttribute('rel', 'noopener noreferrer');
            }
        });
    }
    // Override code renderer to add toolbar with copy/preview buttons
    renderer.code = function({ text, lang, escaped }) {
        const safeLang = lang ? escapeHtml(lang.match(/^\S*/)?.[0] || '') : '';
        const langClass = safeLang ? ' class="language-' + safeLang + '"' : '';
        const isPreviewable = safeLang && ['html', 'svg', 'htm'].includes(safeLang.toLowerCase());
        const code = text.replace(/\n$/, '') + '\n';
        const codeHtml = escaped ? code : escapeHtml(code);

        let toolbar = '<div class="code-toolbar">';
        if (safeLang) toolbar += '<span class="code-lang-label">' + safeLang + '</span>';
        else toolbar += '<span class="code-lang-label"></span>';
        toolbar += '<div class="code-toolbar-actions">';
        if (isPreviewable) toolbar += '<button class="code-action-btn" data-code-action="preview" title="Preview">Preview</button>';
        toolbar += '<button class="code-action-btn" data-code-action="copy" title="Copy code">Copy</button>';
        toolbar += '</div></div>';

        return '<div class="code-block-wrapper">' + toolbar +
            '<pre><code' + langClass + '>' + codeHtml + '</code></pre></div>\n';
    };
    // Harnesses cite files as markdown links whose targets are local paths
    // (C:/…, file:///G:/…, /mnt/c/…, /G:/…, <C:\…>, relative files). As web
    // links they open a broken tab, so render them as copyable file chips.
    const defaultLink = marked.Renderer.prototype.link;
    renderer.link = function(token) {
        const ref = localFileRef(token.href);
        if (!ref) return defaultLink.call(this, token);
        // A label that is itself inline code would nest <code> in the chip.
        let label = this.parser.parseInline(token.tokens || []).replace(/^<code>([\s\S]*)<\/code>$/, '$1');
        if (ref.line && !label.includes(ref.line)) label += escapeHtml(ref.line);
        return '<code class="file-ref" role="button" tabindex="0" data-file-path="' + escapeHtml(ref.path) +
            '" title="' + escapeHtml(ref.path + ref.line) + ' (click to copy)">' + label + '</code>';
    };
    marked.setOptions({ breaks: true, gfm: true, renderer });
}

/** Project images named in reply text, as served-file entries (deduped by path). */
function replyImageEntries(text, projectDir, convId) {
    const root = String(projectDir || '').replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
    const seen = new Map();
    const isImage = s => /\.(?:png|jpe?g|gif|webp)(?::\d+)?$/i.test(s.trim());
    const body = String(text);
    // Paths may contain spaces inside `code spans` and (link targets);
    // elsewhere only space-free tokens count, so prose is never swallowed.
    const spanPattern = /`([^`\n]+)`|\]\(<?([^)>\n]+)>?\)/g;
    const candidates = [
        ...[...body.matchAll(spanPattern)].map(m => m[1] || m[2]),
        ...(body.replace(spanPattern, ' ')
            .match(/(?:[A-Za-z]:)?[\w/\\.-]*[\w-]+\.(?:png|jpe?g|gif|webp)\b/gi) || []),
    ].filter(isImage);
    for (const raw of candidates) {
        let norm = raw.trim().replace(/\\/g, '/');
        const ref = localFileRef(norm);
        if (ref) norm = ref.path.replace(/\\/g, '/');
        if (/^[A-Za-z]:\//.test(norm) || norm.startsWith('/')) {
            // Absolute paths are shown only when they sit inside the project.
            if (!root || !norm.toLowerCase().startsWith(root + '/')) continue;
            norm = norm.slice(root.length + 1);
        }
        norm = norm.replace(/^\.\//, '');
        if (!norm || norm.split('/').includes('..')) continue;
        const key = norm.toLowerCase();
        if (!seen.has(key)) {
            seen.set(key, {
                url: `/api/conversations/${convId}/file?path=${encodeURIComponent(norm)}`,
                name: norm.split('/').pop(),
            });
        }
    }
    return [...seen.values()];
}

/** Parse a markdown link target as a local file reference, or null for web links. */
function localFileRef(href) {
    let h = String(href || '').trim().replace(/^<|>$/g, '');
    if (!h || /^(https?:|mailto:|tel:|#)/i.test(h)) return null;
    try { h = decodeURI(h); } catch { /* keep raw */ }
    h = h.replace(/^file:\/\/\/?/i, '');
    let m = h.match(/^\/mnt\/([a-z])\/(.*)$/i);
    if (m) h = m[1].toUpperCase() + ':/' + m[2];
    m = h.match(/^\/([a-z]):[\\/](.*)$/i);
    if (m) h = m[1].toUpperCase() + ':/' + m[2];
    const absolute = /^[a-z]:[\\/]/i.test(h) || h.startsWith('/') || h.startsWith('\\\\');
    if (!absolute && /^[a-z][a-z0-9+.-]*:/i.test(h)) return null;  // another URL scheme
    let line = '';
    const lineMatch = h.match(/(?::(\d+)(?:-(\d+))?|#L?(\d+)(?:-L?(\d+))?)$/i);
    if (lineMatch) {
        const start = lineMatch[1] || lineMatch[3];
        const end = lineMatch[2] || lineMatch[4];
        line = ':' + start + (end ? '-' + end : '');
        h = h.slice(0, lineMatch.index);
    }
    if (!absolute && !/[\\/]/.test(h) && !/\.[\w-]{1,8}$/.test(h)) return null;
    return { path: h, line };
}

// Every harness reports a compaction with the same line. Markers written
// before that was true still carry a label such as "(goose)" or the older
// "[CC context compactified" wording, so both are normalised here: the reader
// sees one shape whether the boundary came from Claude, Codex, Goose or a
// local model.
function normalizeCompactHeader(header) {
    return String(header || '')
        .trim()
        .replace(/^\[CC context compactified/, '[context compacted')
        .replace(/^\[Context compactified[^\]]*\]/, '[context compacted]')
        .replace(/^(\[context compacted)\s*\([^)]*\)/, '$1')
        .replace(/\s+—\s*\]/, ']');
}

function renderCompactMarker(content, msgId) {
    // Marker body looks like:
    //   [CC context compactified (handoff → <target>) — N tokens before]
    //   \n\n---\nPreviously:\n<summary>
    // Header is the first line. Everything after the "Previously:" label (or
    // an empty fallback until the summary is patched in) goes in a default-
    // collapsed block.
    const text = (content || '').trim();
    const firstNl = text.indexOf('\n');
    const rawHeader = firstNl === -1 ? text : text.slice(0, firstNl);
    const header = normalizeCompactHeader(rawHeader);
    let summary = '';
    const marker = text.indexOf('Previously:');
    if (marker !== -1) {
        summary = text.slice(marker + 'Previously:'.length).trim();
    } else if (firstNl !== -1) {
        const rest = text.slice(firstNl + 1).replace(/^[-\s]+/, '').trim();
        if (rest) summary = rest;
    }
    // Only harnesses that hand over a "Previously" summary (Claude Code)
    // keep the collapsible block; the harness-invariant marker is a single
    // header line so a boundary reads the same everywhere.
    const expectsSummary = Boolean(summary) || rawHeader.startsWith('[CC context compactified');
    const previouslyHtml = expectsSummary
        ? '<div class="compact-marker-previously">' +
              '<button class="compact-marker-toggle" onclick="this.parentElement.classList.toggle(\'expanded\')">' +
                  '<span class="compact-marker-arrow">▸</span> Previously' +
              '</button>' +
              '<div class="compact-marker-summary">' +
                  (summary ? formatContent(summary) : '<em class="compact-summary-pending">Summary pending…</em>') +
              '</div>' +
          '</div>'
        : '';
    return (
        '<div class="compact-marker" data-msg-id="' + msgId + '">' +
            '<div class="compact-marker-header">' +
                '<span class="compact-marker-text">' + escapeHtml(header) + '</span>' +
            '</div>' +
            previouslyHtml +
        '</div>'
    );
}

/** Format elapsed seconds: <60s shows seconds, >=60s shows MM:SS, >=3600s shows HH:MM:SS, >=86400s shows Dd HH:MM:SS */
function _formatElapsed(seconds) {
    const total = Math.max(0, Math.floor(seconds));
    if (total < 60) return total + 's';
    const d = Math.floor(total / 86400);
    const h = Math.floor((total % 86400) / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    const hh = String(h).padStart(2, '0');
    const mm = String(m).padStart(2, '0');
    const ss = String(s).padStart(2, '0');
    if (d > 0) return d + 'd ' + hh + ':' + mm + ':' + ss;
    if (h > 0) return hh + ':' + mm + ':' + ss;
    return mm + ':' + ss;
}

/** Format live streamer timer: <1h shows M:SS, >=1h shows H:MM:SS, >=1d shows Dd HH:MM:SS */
function _formatLiveTimer(seconds) {
    const total = Math.max(0, Math.floor(seconds));
    const d = Math.floor(total / 86400);
    const h = Math.floor((total % 86400) / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    const mm = String(m).padStart(2, '0');
    const ss = String(s).padStart(2, '0');
    if (d > 0) return d + 'd ' + String(h).padStart(2, '0') + ':' + mm + ':' + ss;
    if (h > 0) return h + ':' + mm + ':' + ss;
    return m + ':' + ss;
}

function _formatMessageTimestamp(msg) {
    if (!msg || !msg.created_at) return '';
    let millis = Number(msg.created_at);
    if (!Number.isFinite(millis)) return '';
    millis = millis > 1e12 ? millis : millis * 1000;
    if (msg.role === 'assistant' && msg.generation_ms) {
        millis += Number(msg.generation_ms) || 0;
    }
    const date = new Date(millis);
    if (Number.isNaN(date.getTime())) return '';
    const label = msg.role === 'assistant' && msg.generation_ms ? 'Landed' : 'Sent';
    const text = date.toLocaleString(undefined, {
        year: 'numeric',
        month: 'short',
        day: 'numeric',
        hour: 'numeric',
        minute: '2-digit',
    });
    const full = date.toLocaleString(undefined, {
        weekday: 'short',
        year: 'numeric',
        month: 'short',
        day: 'numeric',
        hour: 'numeric',
        minute: '2-digit',
        second: '2-digit',
        timeZoneName: 'short',
    });
    return `<time class="message-timestamp" datetime="${date.toISOString()}" title="${label} ${escapeHtml(full)}">${escapeHtml(text)}</time>`;
}

// ── Markdown, LaTeX and system-tag formatting: see /static/chat/markdown.js ──

// ── Thinking Indicator ──

function showThinkingIndicator() {
    if (!streamingDiv) return;
    // Add thinking indicator without replacing content
    let indicator = streamingDiv.querySelector('.thinking-indicator');
    if (!indicator) {
        indicator = document.createElement('span');
        indicator.className = 'thinking-indicator';
        indicator.innerHTML = '<span class="thinking-dots"></span> Thinking...';
        streamingDiv.querySelector('.message-content').appendChild(indicator);
    }
    scrollToBottom();
}

function hideThinkingIndicator() {
    if (!streamingDiv) return;
    const indicator = streamingDiv.querySelector('.thinking-indicator');
    if (indicator) indicator.remove();
}

// ── Streaming Message ──

let streamingDiv = null;
let _lastSnapshotRequestAt = 0;

function _requestSnapshotIfStreaming(force = false) {
    // Throttle: at most one request every 750ms — server reply ('generation_active')
    // takes one round-trip and triggers _reconstructFromSnapshot which rebuilds the div.
    const now = Date.now();
    if (!force && now - _lastSnapshotRequestAt < 750) return;
    if (!State.ws || State.ws.readyState !== WebSocket.OPEN) return;
    _lastSnapshotRequestAt = now;
    try {
        State.ws.send(JSON.stringify({ action: 'request_snapshot', ..._followedGenerationProbe() }));
    } catch {}
}

let _genTimerInterval = null;
let _loomAnimInterval = null;
const _loomFrames = [
    "╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴",
    "╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴",
    "╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴",
    "╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴",
    "─╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌",
    "─╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌",
    "─╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌",
    "◆╼╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌",
    "╾◆╼╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌",
    "═╾◆╼╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌",
    "══╾◆╼╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌",
    "═══╾◆╼╌╌╌╌╌╌╌╌╌╌╌╌╌╌",
    "════╾◆╼╌╌╌╌╌╌╌╌╌╌╌╌╌",
    "═════╾◆╼╌╌╌╌╌╌╌╌╌╌╌╌",
    "══════╾◆╼╌╌╌╌╌╌╌╌╌╌╌",
    "═══════╾◆╼╌╌╌╌╌╌╌╌╌╌",
    "════════╾◆╼╌╌╌╌╌╌╌╌╌",
    "═════════╾◆╼╌╌╌╌╌╌╌╌",
    "══════════╾◆╼╌╌╌╌╌╌╌",
    "═══════════╾◆╼╌╌╌╌╌╌",
    "════════════╾◆╼╌╌╌╌╌",
    "═════════════╾◆╼╌╌╌╌",
    "══════════════╾◆╼╌╌╌",
    "═══════════════╾◆╼╌╌",
    "════════════════╾◆╼╌",
    "═════════════════╾◆╼",
    "══════════════════╾◆",
    "════════════════════",
    "════════════════════",
    "════════════════════",
    "══════════✂═════════",
    "══════════✂═════════",
    "══════════✂═════════",
    "≈∼≈∼≈∼≈∼≈∼≈∼≈∼≈∼≈∼≈∼",
    "∼≈∼≈∼≈∼≈∼≈∼≈∼≈∼≈∼≈∼≈",
    "≈∼≈∼≈∼≈∼≈∼≈∼≈∼≈∼≈∼≈∼",
    "∼≈∼≈∼≈∼≈∼≈∼≈∼≈∼≈∼≈∼≈",
    "≈∼≈∼≈∼≈∼≈∼≈∼≈∼≈∼≈∼≈∼",
    "∼≈∼≈∼≈∼≈∼≈∼≈∼≈∼≈∼≈∼≈",
    "────────────────────",
    "╌──────────────────╌",
    "╌╌────────────────╌╌",
    "╌╌╌──────────────╌╌╌",
    "╌╌╌╌────────────╌╌╌╌",
    "╌╌╌╌╌──────────╌╌╌╌╌",
    "╌╌╌╌╌╌────────╌╌╌╌╌╌",
    "╌╌╌╌╌╌╌──────╌╌╌╌╌╌╌",
    "╌╌╌╌╌╌╌╌────╌╌╌╌╌╌╌╌",
    "╌╌╌╌╌╌╌╌╌──╌╌╌╌╌╌╌╌╌",
    "╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌",
    "╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴",
    "╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴",
    "╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴╴",
];

function _fmtTok(n) {
    if (n >= 1000) return (n / 1000).toFixed(n >= 10000 ? 0 : 1) + 'k';
    return String(n);
}

function _startGenTimer() {
    if (!_streamStartTime) _streamStartTime = Date.now();
    if (_genTimerInterval) clearInterval(_genTimerInterval);
    const update = () => {
        if (!streamingDiv || !_streamStartTime) return;
        const secs = Math.max(0, Math.floor((Date.now() - _streamStartTime) / 1000));
        const timerEl = streamingDiv.querySelector('.gen-timer');
        if (timerEl) timerEl.textContent = _formatLiveTimer(secs);
        const tokEl = streamingDiv.querySelector('.gen-token-info');
        if (tokEl && _streamTokenCount > 0 && !tokEl.dataset.hasUsage) {
            tokEl.textContent = '↓' + _fmtTok(_streamTokenCount) + ' · ';
        }
    };
    update();
    _genTimerInterval = setInterval(update, 1000);
    // Start loom animation
    if (_loomAnimInterval) clearInterval(_loomAnimInterval);
    let frame = 0;
    _loomAnimInterval = setInterval(() => {
        if (!streamingDiv) return;
        const el = streamingDiv.querySelector('.loom-anim');
        if (el) el.textContent = _loomFrames[frame % _loomFrames.length];
        frame++;
    }, 120);
}

function _stopGenTimer() {
    if (_genTimerInterval) { clearInterval(_genTimerInterval); _genTimerInterval = null; }
    if (_loomAnimInterval) { clearInterval(_loomAnimInterval); _loomAnimInterval = null; }
}

function appendStreamingMessage(
    ccModel,
    modelAttestation = null,
    draftMsgId = null,
    sessionContinuity = null,
) {
    const container = document.getElementById('messages');
    streamingDiv = document.createElement('div');
    streamingDiv.className = 'message assistant streaming';
    if (draftMsgId != null) streamingDiv.dataset.msgId = draftMsgId;
    const isWeave = (State.currentConv?.mode || '').toLowerCase() === 'weave';
    const modelForLabel = isWeave
        ? (ccModel || State.currentConv?.local_model || State.currentConv?.cc_model)
        : (ccModel || State.currentConv?.cc_model || State.currentConv?.local_model);
    const label = _assistantRoleLabelForModel(modelForLabel, State.currentConv, modelAttestation);
    const initialHarness = isWeave ? 'Weave' : label;
    let initialAttestation = modelAttestation
        ? _parseModelAttestation(modelAttestation, modelForLabel)
        : (modelForLabel ? {
            status: 'requested',
            harness: initialHarness,
            requested_model: modelForLabel,
            source: 'loom_ui_selection',
            fallback_allowed: false,
        } : null);
    if (initialAttestation && sessionContinuity) {
        const continuity = typeof sessionContinuity === 'object'
            ? sessionContinuity
            : { status: sessionContinuity };
        initialAttestation = {
            ...initialAttestation,
            session_continuity: continuity.status,
            session_continuity_reason: continuity.reason,
            source_session_id: continuity.source_session_id,
        };
    }
    const stopControls = _pendingLaunch
        ? '<button onclick="cancelGeneration()" title="Cancel launch; keep the user message" aria-label="Cancel launch; keep the user message" class="cancel-draft-btn">&#x2298;</button>'
        : '<button onclick="cancelGeneration()" title="Cancel and discard partial context" aria-label="Cancel and discard partial context" class="cancel-draft-btn">&#x2298;</button>'
          + '<button onclick="interruptGeneration()" title="Interrupt and preserve partial context" aria-label="Interrupt and preserve partial context" class="interrupt-draft-btn">&#x23F8;</button>';
    streamingDiv.innerHTML = '<div class="message-header">' +
        '<div class="message-header-left">' +
            '<span class="message-role">' + escapeHtml(label) + '</span>' +
            '<span class="model-attestation-slot">' + _renderModelAttestation(initialAttestation) + '</span>' +
        '</div>' +
        '</div>' +
        '<div class="message-content"></div>' +
        '<div class="stream-thinking-footer">' +
        '<span class="stream-waiting" role="status" aria-live="polite">' +
            '<span class="stream-waiting-text" data-status-text="Waiting for first token…">Waiting for first token…</span>' +
        '</span>' +
        stopControls +
        '<span class="stream-waiting-anim clotho-spinner" aria-hidden="true"></span>' +
        '<span class="looming-phase hidden" aria-label="Looming">' +
            '<span class="loom-anim" aria-hidden="true"></span>' +
            '<span class="looming-text">Looming</span>' +
            '<span class="looming-ellipsis" aria-hidden="true"><span>.</span><span>.</span><span>.</span></span>' +
        '</span>' +
        '<span class="turn-lifecycle-status hidden" role="status" aria-live="polite">' +
            '<span class="turn-lifecycle-text"></span>' +
        '</span>' +
        '<span class="gen-stats"><span class="gen-token-info"></span><span class="gen-timer">0:00</span></span>' +
        '</div>';
    container.querySelector('.empty-loom-hint')?.remove();
    container.appendChild(streamingDiv);
    _startGenTimer();
    _startStreamWaitingTicker();
    if (_pendingTurnStatus) {
        const pendingStatus = _pendingTurnStatus;
        _pendingTurnStatus = null;
        showGenStatus(pendingStatus.text, pendingStatus.reconnecting);
    }
    scrollToBottom();
}

function _renderWorkspaceNotifItem(n) {
    const item = document.createElement('div');
    item.className = 'notif-item notif-workspace';
    const timeStr = n.time.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    const paths = (n.changedFiles || []).slice(0, 8).map(f => `${f.status}: ${f.path}`).join('\n');
    item.innerHTML = `<div class="notif-perm-header">`
        + `<span class="notif-time">${timeStr}</span>`
        + `<span class="notif-perm-tool">Workspace change report</span></div>`
        + `<div class="notif-perm-summary">${escapeHtml(n.summary || '')}</div>`
        + (n.warningText ? `<div class="notif-perm-summary notif-perm-risk">${escapeHtml(n.warningText)}</div>` : '')
        + (paths ? `<div class="notif-perm-summary"><pre>${escapeHtml(paths)}</pre></div>` : '')
        + (n.manifestPath ? `<div class="notif-perm-summary" title="Recovery manifest">Recovery: ${escapeHtml(n.manifestPath)}</div>` : '');
    return item;
}

// ── Model attestation rendering: see /static/chat/attestation.js ──

// ── Streaming chunk, finalize and tool-block rendering: see /static/chat/stream-render.js ──

// ── Fork, edit, copy and highlight-to-reply: see /static/chat/message-actions.js ──

// ── Chat Bookmark Toggle ──

async function toggleChatBookmark(msgId) {
    if (!State.currentConvId) return;
    const existing = State.bookmarks.find(b => b.message_id === msgId);
    if (existing) {
        await API.del(`/api/bookmarks/${existing.id}`);
        State.bookmarks = State.bookmarks.filter(b => b.id !== existing.id);
        showToast('Bookmark removed');
    } else {
        const branchName = State.branchNames?.[msgId] || '';
        const bm = await API.post(`/api/conversations/${State.currentConvId}/bookmarks`, {
            message_id: msgId,
            branch_name: branchName,
            description: '',
        });
        bm.conversation_title = State.currentConv?.title;
        bm.conversation_mode = State.currentConv?.mode;
        State.bookmarks.push(bm);
        showToast('Bookmarked');
    }
    renderMessages();
    if (typeof refreshOpenBookmarksPanels === 'function') refreshOpenBookmarksPanels();
}

// ── Refresh Tree ──

async function refreshTree() {
    if (!State.currentConvId) return;
    if (refreshTree._pending) return refreshTree._pending;
    const convId = State.currentConvId;
    try {
        refreshTree._pending = (async () => {
            const data = typeof refreshTreeData === 'function'
                ? await refreshTreeData({ force: true })
                : await API.get(`/api/conversations/${convId}/tree`);
            if (!_sameConvId(State.currentConvId, convId)) return;
            State.treeData = data;
            if (typeof markTreeDataFresh === 'function') markTreeDataFresh(convId);
            if (typeof TREE !== 'undefined') TREE._skipCenter = true;
            // Chat recovery must not lay out thousands of hidden tree nodes.
            // Opening the tree view renders the current data on demand.
            if (State.currentView === 'tree') await renderTree();
        })();
        await refreshTree._pending;
    } catch {
        // Silently fail
    } finally {
        refreshTree._pending = null;
    }
}

// ── Permission prompts and plan/question cards: see /static/chat/permissions.js ──

// ── Canvas panel, slug pill, postMessage bridge and code preview: see /static/chat/canvas.js ──
// ── Tree View branch map and inspector beside the transcript: see /static/chat/branch-map.js ──

// ── Event Delegation for Tool Blocks + Thinking + Code Actions ──
const _fileCopyFeedbackTimers = new WeakMap();
async function copyFileReference(fileRef) {
    try {
        await navigator.clipboard.writeText(fileRef.dataset.filePath);
        clearTimeout(_fileCopyFeedbackTimers.get(fileRef));
        let feedback = fileRef.querySelector('.file-copy-feedback');
        if (!feedback) {
            feedback = document.createElement('span');
            feedback.className = 'file-copy-feedback';
            feedback.setAttribute('role', 'status');
            fileRef.appendChild(feedback);
        }
        feedback.textContent = ' ✓ Path copied';
        _fileCopyFeedbackTimers.set(fileRef, setTimeout(() => {
            feedback.remove();
            _fileCopyFeedbackTimers.delete(fileRef);
        }, 2200));
        showToast('Path copied: ' + fileRef.dataset.filePath);
    } catch {
        showToast('Could not copy the path', 'error');
    }
}
document.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
        const previewModal = document.getElementById('modal-preview');
        if (previewModal && !previewModal.classList.contains('hidden')) {
            event.preventDefault();
            closePreviewModal();
            return;
        }
    }
    const fileRef = event.target.closest('.file-ref[data-file-path]');
    if (fileRef && (event.key === 'Enter' || event.key === ' ')) {
        event.preventDefault();
        fileRef.click();
    }
});
document.addEventListener('click', (e) => {
    // File reference chip: copy the full path
    const fileRef = e.target.closest('.file-ref[data-file-path]');
    if (fileRef) {
        e.preventDefault();
        e.stopPropagation();
        void copyFileReference(fileRef);
        return;
    }
    // Code block: Copy
    const copyBtn = e.target.closest('[data-code-action="copy"]');
    if (copyBtn) {
        e.stopPropagation();
        const wrapper = copyBtn.closest('.code-block-wrapper');
        const codeEl = wrapper && wrapper.querySelector('pre code');
        if (codeEl) {
            navigator.clipboard.writeText(codeEl.textContent).then(
                () => { copyBtn.textContent = 'Copied!'; setTimeout(() => { copyBtn.textContent = 'Copy'; }, 1500); },
                () => { copyBtn.textContent = 'Failed'; }
            );
        }
        return;
    }
    // Code block: Preview toggle
    const previewBtn = e.target.closest('[data-code-action="preview"]');
    if (previewBtn) {
        e.stopPropagation();
        const wrapper = previewBtn.closest('.code-block-wrapper');
        if (wrapper) toggleCodePreview(wrapper, previewBtn);
        return;
    }
    // Code block: Popout to modal
    const popoutBtn = e.target.closest('[data-code-action="popout"]');
    if (popoutBtn) {
        e.stopPropagation();
        const wrapper = popoutBtn.closest('.code-block-wrapper');
        if (wrapper) openPreviewModal(wrapper);
        return;
    }
    // Close preview modal
    if (e.target.closest('[data-close-modal-preview]')) {
        closePreviewModal();
        return;
    }
    // Click delegation for .artifact-link
    const artifactLink = e.target.closest('.artifact-link');
    if (artifactLink) {
        e.preventDefault();
        e.stopPropagation();
        const path = artifactLink.getAttribute('data-path');
        const name = artifactLink.getAttribute('data-name');
        if (State.currentConvId && path) {
            fetch(`/api/conversations/${State.currentConvId}/file?path=${encodeURIComponent(path)}`)
                .then(r => {
                    if (!r.ok) throw new Error(r.statusText);
                    return r.text();
                })
                .then(content => {
                    previewArtifact(name, content);
                })
                .catch(err => showToast('Failed to load artifact: ' + err, 'error'));
        }
        return;
    }
    // Tool block expand/collapse
    const header = e.target.closest('[data-tool-toggle]');
    if (header) {
        e.stopPropagation();
        const block = header.closest('.tool-block');
        if (block) {
            block.classList.toggle('expanded');
            const toggle = header.querySelector('.tool-toggle');
            if (toggle) toggle.textContent = block.classList.contains('expanded') ? '▾' : '▸';
        }
        return;
    }
    // Thinking block expand/collapse
    const thinkToggle = e.target.closest('.cc-thinking-toggle');
    if (thinkToggle) {
        const content = thinkToggle.nextElementSibling;
        if (content) content.style.display = content.style.display === 'none' ? 'block' : 'none';
    }
});
