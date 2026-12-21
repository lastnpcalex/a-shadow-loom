/**
 * Loom — Loom-managed child agent workspace & activity
 *
 * Responsibilities: Resizable docked Subagents workspace, run registry, search/filter, tool/thinking/output tracking, event replay, and release handoff cards.
 * Depends on: State, API, showToast, escapeHtml, formatContent, _activityElapsed, toggleMycelialPane, toggleBranchMapPane, workspaceSetOpen, syncWorkspaceLayout
 */

const _ACTIVE_AGENT_RUN_STATUSES = new Set([
    'queued', 'needs_relaunch', 'launching', 'running', 'cancel_requested',
]);
const _AGENT_OUTPUT_TAIL_CHARS = 12000;
const _AGENT_CARD_EST_HEIGHT = 64;
const _AIRLOCK_QUEUE_MAX_AGE_SEC = 24 * 3600;

let _agentViewEpoch = 0;
let _agentRefreshJob = null;
let _agentRenderTimer = null;
let _agentRenderDirty = false;
let _agentFocusedRunId = null;
let _subagentAttentionExpanded = false;
let _agentSearchQuery = '';
let _agentStatusFilter = 'all';
let _agentPaneExpanded = false;
let _agentTickTimer = null;
let _setAgentManagerOpen = null;
let _agentServerCounts = null;
let _agentServerRunsRef = null;
let _agentHasMore = false;
let _agentNextOffset = 0;
let _agentFilteredTotal = 0;
let _agentLoadingMore = false;
let _agentInitialLoading = false;
let _agentLoadedFilter = 'all';
let _agentLoadedQuery = '';
let _agentRenderedLimit = 28;
let _agentSearchDebounceTimer = null;
let _agentQueryEpoch = 0;
let _agentScrollObserver = null;
let _agentAirlockPolicy = { mode: 'strict', blocklist: [] };
let _agentAirlockPolicyConvId = null;
let _agentAirlockPolicyLoaded = false;
let _agentAirlockQueue = [];

function _formatCompactCount(value) {
    const n = Math.max(0, Math.floor(Number(value) || 0));
    if (n < 1000) return String(n);
    if (n < 100000) {
        const k = Math.floor(n / 100) / 10;
        return `${String(k).replace(/\.0$/, '')}k`;
    }
    if (n < 1000000) return `${Math.floor(n / 1000)}k`;
    const m = Math.floor(n / 100000) / 10;
    return `${String(m).replace(/\.0$/, '')}m`;
}

function _agentInitialPageSize() {
    const list = document.getElementById('agent-activity-list');
    const h = list?.clientHeight || Math.max(320, (window.innerHeight || 800) - 160);
    return Math.max(18, Math.min(60, Math.ceil(h / _AGENT_CARD_EST_HEIGHT) + 10));
}

function _agentScrollPageSize() {
    const list = document.getElementById('agent-activity-list');
    const h = list?.clientHeight || Math.max(320, (window.innerHeight || 800) - 160);
    return Math.max(15, Math.min(40, Math.ceil(h / _AGENT_CARD_EST_HEIGHT) + 6));
}

function _agentRunsPageUrl(convId, { limit = _agentInitialPageSize(), offset = 0, status = 'all', query = '' } = {}) {
    const params = new URLSearchParams({
        limit: String(limit),
        offset: String(Math.max(0, offset)),
    });
    if (status && status !== 'all') params.set('status', status);
    if (query) params.set('q', query);
    return `/api/conversations/${convId}/agent-runs?paged=1&${params.toString()}`;
}

function _agentShortRunId(runId) {
    const clean = String(runId || '').replace(/^agent:/, '');
    if (!clean) return '';
    if (/^[0-9a-f]{8}-[0-9a-f]{4}-/i.test(clean)) return clean.slice(0, 8);
    return clean.slice(0, 14);
}

function _isAwaitingReleaseRun(run) {
    const isSensitive = Boolean(run?.access?.sensitive || run?.sensitive);
    if (!isSensitive || run?.human_review_available === false) return false;
    if (run?.pid != null || !['completed', 'failed', 'paused'].includes(run?.status || '')) return false;
    if (run?.released_result || run?.airlock_dismissed_at) return false;
    if (run?.status !== 'completed' && !String(run?.result?.text || '').trim()) return false;
    const ts = Number(run?.completed_at || run?.started_at || run?.created_at || 0);
    if (ts > 0 && ((Date.now() / 1000) - ts) > _AIRLOCK_QUEUE_MAX_AGE_SEC) return false;
    return true;
}

function _runMatchesVisibleBranch(run) {
    if (run?.parent_message_id == null) return true;
    const msgs = Array.isArray(State.messages) ? State.messages : [];
    if (!msgs.length) return true;
    return msgs.some(msg => String(msg?.id) === String(run.parent_message_id));
}

function _agentDisclosureInfo(run) {
    const isSensitive = Boolean(run?.access?.sensitive || run?.sensitive);
    if (!isSensitive) return null;
    let state = run.disclosure_state;
    if (!state) {
        const released = Boolean(run.released_result);
        const canRelease = run.pid == null && ['completed', 'failed', 'paused'].includes(run.status || '');
        state = released ? 'released' : canRelease ? 'awaiting_human_release' : 'withheld';
    }
    if (state === 'released' && (run.release_source === 'auto_guarded' || run.release_source === 'auto_trusted')) {
        return {
            state,
            label: 'Auto-released',
            title: run.release_source === 'auto_guarded'
                ? 'Model visibility: disclosure_state=released (Auto-released · guarded clean scan)'
                : 'Model visibility: disclosure_state=released (Auto-released · trusted local policy)',
        };
    }
    const labels = {
        released: 'Released',
        awaiting_human_release: 'Awaiting release',
        withheld: 'Withheld',
    };
    return { state, label: labels[state] || state.replaceAll('_', ' ') };
}

function _agentHygieneInfo(run) {
    const scan = run?.airlock_scan;
    if (!scan || typeof scan !== 'object') {
        return { scanned: false, clean: false, flagged: false, label: 'Unscanned', title: 'Not scanned yet' };
    }
    if (scan.clean) {
        return {
            scanned: true,
            clean: true,
            flagged: false,
            label: 'Clean',
            title: 'Hygiene scan: no emails, phones, SSNs, secrets, external paths, or blocklist matches.',
        };
    }
    const count = Number(scan.finding_count || scan.findings?.length || 1);
    const cats = Array.isArray(scan.categories) ? scan.categories.slice(0, 3).join(', ') : 'flagged';
    const previews = Array.isArray(scan.findings)
        ? scan.findings.slice(0, 6).map(f => `${f.category}: ${f.match_preview || ''}`).join(' | ')
        : '';
    return {
        scanned: true,
        clean: false,
        flagged: true,
        label: `${count} flag${count === 1 ? '' : 's'}: ${cats}`,
        title: previews || `Hygiene scan flagged: ${cats}`,
    };
}

function _renderAirlockPolicyBar() {
    const mode = _agentAirlockPolicy?.mode || 'strict';
    for (const btn of document.querySelectorAll('[data-airlock-mode]')) {
        const active = btn.dataset.airlockMode === mode;
        btn.classList.toggle('active', active);
        btn.setAttribute('aria-pressed', String(active));
    }
    const blocklist = Array.isArray(_agentAirlockPolicy?.blocklist) ? _agentAirlockPolicy.blocklist : [];
    const input = document.getElementById('agent-airlock-blocklist-input');
    if (input && document.activeElement !== input) {
        input.value = blocklist.join('\n');
    }
    const toggle = document.getElementById('agent-airlock-blocklist-toggle');
    if (toggle) {
        _agentSetText(toggle, blocklist.length ? `Blocklist (${blocklist.length})` : 'Blocklist');
    }
}

async function _loadAgentAirlockPolicy(convId) {
    if (!convId) return;
    try {
        const policy = await API.get(`/api/conversations/${convId}/airlock-policy`);
        if (String(State.currentConvId) !== String(convId)) return;
        if (policy && typeof policy === 'object' && policy.mode) {
            _agentAirlockPolicy = policy;
            _agentAirlockPolicyConvId = String(convId);
            _agentAirlockPolicyLoaded = true;
            _renderAirlockPolicyBar();
        }
    } catch (_) {
        // Older fixture routes or non-browser sessions may omit airlock-policy.
    }
}

function _effectiveAgentAirlockQueue(allRuns = State.agentRuns || []) {
    const byId = new Map();
    for (const run of allRuns) {
        if (run?.run_id) byId.set(String(run.run_id), run);
    }
    for (const qRun of (_agentAirlockQueue || [])) {
        if (!qRun?.run_id) continue;
        const id = String(qRun.run_id);
        if (!byId.has(id)) byId.set(id, qRun);
    }
    const awaiting = [];
    for (const run of byId.values()) {
        if (_isAwaitingReleaseRun(run)) awaiting.push(run);
    }
    awaiting.sort((a, b) => (
        Number(b.completed_at || b.started_at || b.created_at || 0)
        - Number(a.completed_at || a.started_at || a.created_at || 0)
    ));
    return awaiting;
}

function setWorkspaceAgentsOpen(open) {
    if (_setAgentManagerOpen) return _setAgentManagerOpen(Boolean(open));
    const pane = document.getElementById('workspace-agents-pane');
    const panel = document.getElementById('agent-manager-panel');
    const toggle = document.getElementById('btn-agent-manager');
    const next = Boolean(open) && !!State.currentConvId;
    if (pane) pane.hidden = !next;
    panel?.classList.toggle('hidden', !next);
    toggle?.setAttribute('aria-expanded', next ? 'true' : 'false');
    if (typeof syncWorkspaceLayout === 'function') syncWorkspaceLayout();
}
window.setWorkspaceAgentsOpen = setWorkspaceAgentsOpen;

function resetAgentActivity() {
    _subagentAttentionExpanded = false;
    _agentFocusedRunId = null;
    _agentSearchQuery = '';
    _agentStatusFilter = 'all';
    _agentViewEpoch++;
    _agentQueryEpoch++;
    _agentRefreshJob = null;
    _agentServerCounts = null;
    _agentServerRunsRef = null;
    _agentHasMore = false;
    _agentNextOffset = 0;
    _agentFilteredTotal = 0;
    _agentLoadingMore = false;
    _agentInitialLoading = false;
    _agentLoadedFilter = 'all';
    _agentLoadedQuery = '';
    _agentRenderedLimit = _agentInitialPageSize();
    _agentAirlockPolicy = { mode: 'strict', blocklist: [] };
    _agentAirlockPolicyConvId = null;
    _agentAirlockPolicyLoaded = false;
    _agentAirlockQueue = [];
    clearTimeout(_agentSearchDebounceTimer);
    _agentSearchDebounceTimer = null;
    clearTimeout(_agentRenderTimer);
    _agentRenderTimer = null;
    _agentRenderDirty = true;
    clearInterval(_agentTickTimer);
    _agentTickTimer = null;
    const search = document.getElementById('agent-search-input');
    if (search) search.value = '';
    const blockPanel = document.getElementById('agent-airlock-blocklist-panel');
    if (blockPanel) blockPanel.classList.add('hidden');
    const blockToggle = document.getElementById('agent-airlock-blocklist-toggle');
    if (blockToggle) blockToggle.setAttribute('aria-expanded', 'false');
    const blockStatus = document.getElementById('agent-airlock-blocklist-status');
    if (blockStatus) _agentSetText(blockStatus, '');
    _renderAirlockPolicyBar();
    for (const pill of document.querySelectorAll('.agent-filter-pill')) {
        const active = pill.dataset.agentFilter === 'all';
        pill.classList.toggle('active', active);
        pill.setAttribute('aria-selected', String(active));
    }
}

function _scheduleAgentRender(immediate = false) {
    _agentRenderDirty = true;
    if (document.hidden) return;
    if (immediate) {
        clearTimeout(_agentRenderTimer);
        _agentRenderTimer = null;
        renderAgentActivity();
    } else if (_agentRenderTimer == null) {
        _agentRenderTimer = setTimeout(() => {
            _agentRenderTimer = null;
            if (!document.hidden) renderAgentActivity();
        }, 100);
    }
}

document.addEventListener('visibilitychange', () => {
    if (!document.hidden && _agentRenderDirty) _scheduleAgentRender(true);
});

function _agentRunIsCurrent(run, epoch) {
    return epoch === _agentViewEpoch && _sameConvId(run.conversation_id, State.currentConvId)
        && (State.agentRuns || []).includes(run);
}

async function _replayAgentRun(run) {
    if (run.human_review_available === false && (run.sensitive || run.access?.sensitive)) return false;
    if (run._replayJob) return run._replayJob;
    const epoch = _agentViewEpoch;
    const replay = async () => {
        try {
            while (_agentRunIsCurrent(run, epoch)) {
                const after = Number(run._lastSequence || 0);
                if (after >= Number(run._replayTarget || 0)) break;
                const events = await API.get(
                    `/api/agent-runs/${encodeURIComponent(run.run_id)}/events?after_sequence=${after}&limit=500`
                );
                if (!_agentRunIsCurrent(run, epoch)) return false;
                if (!Array.isArray(events) || !events.length) break;
                for (const event of events) {
                    _applyAgentEventToRun(run, {
                        ...(event.payload || {}), type: event.event_kind,
                        event_kind: event.event_kind, sequence: event.sequence,
                        run_id: `agent:${run.run_id}`, _historical: true,
                    });
                }
                _scheduleAgentRender();
                if (Number(run._lastSequence || 0) <= after) break;
            }
            return true;
        } catch (err) {
            console.warn(`[Agent manager] event replay failed for ${run.run_id}`, err);
            return false;
        }
    };
    run._replayJob = replay();
    try { return await run._replayJob; }
    finally { run._replayJob = null; }
}

function hydrateAgentRunsSnapshot(payload, opts = {}) {
    const convId = opts.convId != null ? opts.convId : State.currentConvId;
    if (convId != null && String(convId) !== String(State.currentConvId)) return;
    const append = Boolean(opts.append);
    const filter = opts.filter || 'all';
    const query = opts.query || '';
    const isPaged = payload && !Array.isArray(payload) && Array.isArray(payload.runs);
    const rows = isPaged ? payload.runs : (Array.isArray(payload) ? payload : []);
    const previous = new Map((State.agentRuns || []).map(run => [run.run_id, run]));
    const merged = rows.map(row => {
        const run = previous.get(row.run_id) || {};
        const newerState = Number(run._statusSequence || 0) > Number(row.event_sequence || 0)
            ? { status: run.status, result: run.result, error: run.error,
                pid: run.pid, cancel_requested: run.cancel_requested, failure_kind: run.failure_kind } : {};
        Object.assign(run, row, newerState);
        run._statusSequence = Math.max(Number(run._statusSequence || 0), Number(row.event_sequence || 0));
        run._replayTarget = Math.max(Number(run._replayTarget || 0), Number(row.event_sequence || 0));
        run._countedStatus = row.status || 'queued';
        run._countedUnseen = _agentIsUnseenRow(row);
        run._countedAwaitingRelease = _isAwaitingReleaseRun(row) ? 1 : 0;
        if (!run._lastSequence && !_ACTIVE_AGENT_RUN_STATUSES.has(run.status || 'queued')) {
            run._lastSequence = Number(row.event_sequence || 0);
            if (run._eventsLoaded !== true) run._eventsLoaded = false;
        } else if (run._eventsLoaded !== false && Number(run._lastSequence || 0) >= Number(run._replayTarget || 0)) {
            run._eventsLoaded = true;
        }
        previous.delete(row.run_id);
        return run;
    });
    if (isPaged && !append && Array.isArray(payload.airlock_queue)) {
        _agentAirlockQueue = payload.airlock_queue;
    }
    if (append) {
        const byId = new Map((State.agentRuns || []).map(r => [r.run_id, r]));
        for (const item of merged) {
            if (!byId.has(item.run_id)) State.agentRuns.push(item);
        }
    } else if (filter !== 'all' || query) {
        // Keep active/attention runs or WS-announced runs not yet matching server query filter.
        const activeRemainder = [...previous.values()].filter(r => (
            _ACTIVE_AGENT_RUN_STATUSES.has(r.status || 'queued')
            || _agentNeedsAttention(r)
            || String(r.run_id) === _agentFocusedRunId
            || r._countedStatus == null
        ));
        State.agentRuns = [...merged, ...activeRemainder];
    } else {
        // Keep a focused run or a child announced via WS while this snapshot was in flight.
        const wsRemainder = [...previous.values()].filter(r => (
            String(r.run_id) === _agentFocusedRunId || r._countedStatus == null
        ));
        State.agentRuns = [...merged, ...wsRemainder];
    }
    if (!opts.preservePagination) {
        if (isPaged) {
            if (!append || filter === 'all' && !query) {
                if (payload.counts) _agentServerCounts = { ...payload.counts };
            } else if (payload.counts) {
                _agentServerCounts = { ...payload.counts };
            }
            _agentHasMore = Boolean(payload.has_more);
            _agentNextOffset = Number(payload.next_offset || rows.length);
            _agentFilteredTotal = Number(payload.filtered_total ?? payload.total ?? rows.length);
            _agentLoadedFilter = filter;
            _agentLoadedQuery = query;
        } else {
            _agentServerCounts = null;
            _agentHasMore = false;
            _agentNextOffset = merged.length;
            _agentFilteredTotal = merged.length;
            _agentLoadedFilter = 'all';
            _agentLoadedQuery = '';
        }
    }
    _agentServerRunsRef = State.agentRuns;
}
window.hydrateAgentRunsSnapshot = hydrateAgentRunsSnapshot;

async function refreshAgentRuns(opts = {}) {
    if (!State.currentConvId) return;
    if (!opts.force && !opts.append && _agentRefreshJob) return _agentRefreshJob;
    const job = _refreshAgentRuns(opts);
    if (!opts.append) _agentRefreshJob = job;
    try { await job; }
    finally { if (_agentRefreshJob === job) _agentRefreshJob = null; }
}

async function _refreshAgentRuns(opts = {}) {
    const requestedConv = State.currentConvId;
    const epoch = _agentViewEpoch;
    const pane = document.getElementById('workspace-agents-pane');
    const panel = document.getElementById('agent-manager-panel');
    const panelOpen = !!pane && !pane.hidden && !panel?.classList.contains('hidden');
    const filter = opts.filter ?? (panelOpen ? _agentStatusFilter : 'all');
    const query = opts.query ?? (panelOpen ? _agentSearchQuery.trim() : '');
    const append = Boolean(opts.append);
    const limit = opts.limit ?? (append ? _agentScrollPageSize() : _agentInitialPageSize());
    const offset = opts.offset ?? (append ? _agentNextOffset : 0);
    const queryEpoch = append ? _agentQueryEpoch : ++_agentQueryEpoch;
    try {
        if (panelOpen && (!_agentAirlockPolicyLoaded || _agentAirlockPolicyConvId !== String(requestedConv))) {
            void _loadAgentAirlockPolicy(requestedConv);
        }
        const url = _agentRunsPageUrl(requestedConv, { limit, offset, status: filter, query });
        const [payload, dismissals] = await Promise.all([
            API.get(url),
            append ? Promise.resolve(null) : API.get('/api/agent-notification-dismissals'),
        ]);
        if (Array.isArray(dismissals)) {
            for (const key of dismissals) _agentDismissals.add(key);
        }
        if (epoch !== _agentViewEpoch || String(State.currentConvId) !== String(requestedConv)) return;
        if (queryEpoch !== _agentQueryEpoch) return;
        hydrateAgentRunsSnapshot(payload, { convId: requestedConv, append, filter, query });
        if (!append && _agentFocusedRunId && !(State.agentRuns || []).some(r => String(r.run_id) === _agentFocusedRunId)) {
            try {
                const focused = await API.get(`/api/agent-runs/${encodeURIComponent(_agentFocusedRunId)}`);
                if (focused && _sameConvId(focused.conversation_id, requestedConv) && epoch === _agentViewEpoch) {
                    hydrateAgentRunsSnapshot([focused], {
                        convId: requestedConv,
                        append: true,
                        filter,
                        query,
                        preservePagination: true,
                    });
                }
            } catch (_) {}
        }
        const activeRuns = (State.agentRuns || []).filter(run => (
            _ACTIVE_AGENT_RUN_STATUSES.has(run.status || 'queued')
        ));
        if (State.ws?.readyState === WebSocket.OPEN) {
            for (const run of activeRuns) {
                State.ws.send(JSON.stringify({
                    action: 'subscribe_run',
                    run_id: `agent:${run.run_id}`,
                }));
            }
        }
        _agentInitialLoading = false;
        _scheduleAgentRender(true);
        // Replay only active runs (and any explicitly reopened run) eagerly;
        // completed/failed runs replay lazily when expanded.
        const pending = (State.agentRuns || []).filter(run => (
            Number(run._lastSequence || 0) < Number(run._replayTarget || 0)
            && (_ACTIVE_AGENT_RUN_STATUSES.has(run.status || 'queued') || run._eventsLoaded === true)
        ));
        for (let i = 0; i < pending.length; i += 2) {
            if (epoch !== _agentViewEpoch) return;
            await Promise.all(pending.slice(i, i + 2).map(_replayAgentRun));
        }
        if (epoch === _agentViewEpoch) _scheduleAgentRender(true);
    } catch (err) {
        _agentInitialLoading = false;
        console.warn('[Agent manager] refresh failed', err);
    }
}

function _agentRunOutput(run) {
    if (!_ACTIVE_AGENT_RUN_STATUSES.has(run.status) && run.result?.text) return String(run.result.text);
    if (run.last_output) return String(run.last_output);
    if (typeof run.error === 'string' && run.error) return run.error;
    if (run.error?.message) return String(run.error.message);
    if (typeof run.result === 'string') return run.result;
    for (const key of ['text', 'output', 'message']) {
        if (run.result?.[key]) return String(run.result[key]);
    }
    return '';
}

function _formatShortDuration(seconds) {
    const s = Math.max(0, Math.floor(seconds));
    if (s < 60) return `${s}s`;
    if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
    return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}

function _agentRunElapsedText(run) {
    const active = _ACTIVE_AGENT_RUN_STATUSES.has(run.status || 'queued');
    const start = Number(run.started_at || run.created_at || 0);
    const end = active ? null : Number(run.completed_at || 0);
    const elapsed = !start ? '0s'
        : end && end >= start
            ? _formatShortDuration(end - start)
            : _activityElapsed(start);
    const tokenLabel = Number.isFinite(run._outputTokens) ? ` · out ${run._outputTokens.toLocaleString()} tokens` : '';
    return elapsed + tokenLabel;
}

function _syncAgentElapsedTimer() {
    const pane = document.getElementById('workspace-agents-pane');
    const open = !!pane && !pane.hidden && !document.hidden;
    const hasActive = (State.agentRuns || []).some(run => _ACTIVE_AGENT_RUN_STATUSES.has(run.status || 'queued'));
    if (open && hasActive) {
        if (_agentTickTimer == null) {
            _agentTickTimer = setInterval(() => {
                const p = document.getElementById('workspace-agents-pane');
                if (!p || p.hidden || document.hidden) {
                    clearInterval(_agentTickTimer);
                    _agentTickTimer = null;
                    return;
                }
                const byId = new Map((State.agentRuns || []).map(r => [String(r.run_id), r]));
                for (const card of document.querySelectorAll('#agent-activity-list .agent-run-card')) {
                    const run = byId.get(card.dataset.runId);
                    if (!run || !_ACTIVE_AGENT_RUN_STATUSES.has(run.status || 'queued')) continue;
                    const el = card.querySelector('.agent-elapsed');
                    if (el) _agentSetText(el, _agentRunElapsedText(run));
                }
            }, 1000);
        }
    } else if (_agentTickTimer != null) {
        clearInterval(_agentTickTimer);
        _agentTickTimer = null;
    }
}

async function _replayAgentRunFull(run) {
    if (!run || run._eventsLoaded || run._replayJob) return;
    if ((run.sensitive || run.access?.sensitive) && run.human_review_available === false) return;
    run._lastSequence = 0;
    run._pendingEvents?.clear?.();
    run._tools = [];
    run._toolIndex = new Map();
    run._thinking = '';
    run._compactions = [];
    run.last_output = '';
    const ok = await _replayAgentRun(run);
    if (ok !== false) run._eventsLoaded = true;
    _scheduleAgentRender(true);
}

function _closeAgentManager() {
    const pane = document.getElementById('workspace-agents-pane');
    const panel = document.getElementById('agent-manager-panel');
    const toggle = document.getElementById('btn-agent-manager');
    if (pane) pane.hidden = true;
    panel?.classList.add('hidden');
    _syncAgentElapsedTimer();
    renderAgentAttention(State.agentRuns || []);
    toggle?.setAttribute('aria-expanded', 'false');
    if (typeof syncWorkspaceLayout === 'function') syncWorkspaceLayout();
}

const _agentDismissalsKey = 'exo-agent-notification-dismissals-v1';
function _readAgentDismissals() {
    try {
        const saved = JSON.parse(localStorage.getItem(_agentDismissalsKey) || '[]');
        return Array.isArray(saved) ? saved.filter(item => typeof item === 'string').slice(-2048).map(item => {
            // Previous keys included completed_at, which arrives after live terminal events.
            try { const key = JSON.parse(item); return JSON.stringify(key.slice(0, 3)); }
            catch { return item; }
        }) : [];
    } catch { return []; }
}
const _agentDismissals = new Set(_readAgentDismissals());
function _agentNotificationKey(run) {
    return JSON.stringify([run.run_id, run.status, run.started_at || null]);
}
function _agentHasNotification(run) {
    return ['completed', 'failed'].includes(run.status) && !_agentDismissals.has(_agentNotificationKey(run));
}
function _agentIsUnseenRow(row) {
    return ['completed', 'failed'].includes(row?.status) && !_agentDismissals.has(_agentNotificationKey(row));
}
async function clearAgentNotifications() {
    const keys = (State.agentRuns || []).filter(_agentHasNotification).map(_agentNotificationKey);
    try {
        const saved = await API.post('/api/agent-notification-dismissals', {
            keys,
            conversation_id: State.currentConvId,
        });
        for (const key of saved) _agentDismissals.add(key);
    } catch (error) {
        showToast(error.detail || 'Could not save notification dismissals', 'error');
        return;
    }
    if (_agentServerCounts) {
        _agentServerCounts.unseen_completed = 0;
        _agentServerCounts.unseen_failed = 0;
    }
    for (const run of (State.agentRuns || [])) {
        run._countedUnseen = false;
    }
    for (const key of _readAgentDismissals()) _agentDismissals.add(key);
    while (_agentDismissals.size > 2048) _agentDismissals.delete(_agentDismissals.values().next().value);
    try { localStorage.setItem(_agentDismissalsKey, JSON.stringify([..._agentDismissals])); } catch {}
    renderAgentActivity();
}
window.addEventListener('storage', event => {
    if (event.key !== _agentDismissalsKey) return;
    for (const key of _readAgentDismissals()) _agentDismissals.add(key);
    renderAgentActivity();
});

function _agentAwaitsApproval(run) {
    const ids = Object.keys(run._permissions || {});
    if (ids.length) {
        const notifs = typeof _notifications !== 'undefined' ? _notifications : [];
        return ids.some(id => !notifs.find(n => n.type === 'permission' && n.requestId === id)?.resolved);
    }
    return !!run._permissionPending;
}

function _markAgentPermissionResolved(requestId) {
    if (!requestId) return;
    let changed = false;
    for (const run of (State.agentRuns || [])) {
        if (!run) continue;
        run._resolvedPermissions = run._resolvedPermissions || new Set();
        run._resolvedPermissions.add(requestId);
        if (run._permissions && Object.prototype.hasOwnProperty.call(run._permissions, requestId)) {
            delete run._permissions[requestId];
            run._permissionPending = Object.keys(run._permissions).length > 0;
            changed = true;
        }
    }
    if (changed) _scheduleAgentRender(true);
}
window._markAgentPermissionResolved = _markAgentPermissionResolved;

function _agentNeedsAttention(run) {
    return _agentAwaitsApproval(run) || ['needs_relaunch', 'paused', 'blocked'].includes(run.status);
}

async function openAgentRun(runId) {
    const epoch = _agentViewEpoch;
    const targetId = String(runId || '').replace(/^agent:/, '');
    _agentFocusedRunId = targetId;
    await refreshAgentRuns();
    if (epoch !== _agentViewEpoch) return false;
    if (!(State.agentRuns || []).some(run => String(run.run_id) === targetId)) {
        showToast('This child run is not available in the current conversation.', 'error');
        return false;
    }
    if (_agentSearchQuery || _agentStatusFilter !== 'all') {
        _agentSearchQuery = '';
        _agentStatusFilter = 'all';
        const search = document.getElementById('agent-search-input');
        if (search) search.value = '';
        for (const pill of document.querySelectorAll('.agent-filter-pill')) {
            const active = pill.dataset.agentFilter === 'all';
            pill.classList.toggle('active', active);
            pill.setAttribute('aria-selected', String(active));
        }
    }
    const panel = document.getElementById('agent-manager-panel');
    if (panel?.classList.contains('hidden')) await _setAgentManagerOpen?.(true);
    renderAgentActivity();
    const card = [...document.querySelectorAll('.agent-run-card')].find(node => node.dataset.runId === targetId);
    if (!card) return false;
    const targetRun = (State.agentRuns || []).find(item => String(item.run_id) === targetId);
    card.open = true;
    if (targetRun) _updateAgentCardDetails(card, targetRun);
    card.scrollIntoView({block: 'nearest'});
    return true;
}

function _agentViewOpen() {
    const pane = document.getElementById('workspace-agents-pane');
    const panel = document.getElementById('agent-manager-panel');
    return !!pane && !pane.hidden && !!panel && !panel.classList.contains('hidden');
}

function _ensureAgentScrollLoader(list) {
    let loader = list.querySelector('.agent-scroll-loader');
    if (!loader) {
        loader = document.createElement('div');
        loader.className = 'agent-scroll-loader hidden';
        loader.innerHTML = `<span class="agent-braille-spinner hidden" aria-hidden="true"></span>`
            + `<span class="agent-scroll-loader-text"></span>`
            + `<button type="button" class="agent-load-more-btn hidden">Load more</button>`;
        loader.querySelector('.agent-load-more-btn').addEventListener('click', () => {
            void _loadMoreAgentRuns();
        });
        list.appendChild(loader);
        _bindAgentScrollObserver(list, loader);
    }
    return loader;
}

function _bindAgentScrollObserver(list, loader) {
    if (typeof IntersectionObserver !== 'function') return;
    _agentScrollObserver?.disconnect();
    _agentScrollObserver = new IntersectionObserver(entries => {
        if (!_agentViewOpen() || _agentInitialLoading || _agentLoadingMore || _agentRefreshJob) return;
        if ((_agentHasMore || _agentServerCounts != null)
            && (_agentStatusFilter !== _agentLoadedFilter || _agentSearchQuery.trim() !== _agentLoadedQuery)) return;
        for (const entry of entries) {
            if (entry.isIntersecting && (_agentHasMore || _agentRenderedLimit < _currentFilteredRunCount())) {
                void _loadMoreAgentRuns();
                break;
            }
        }
    }, { root: list, rootMargin: '0px 0px 180px 0px', threshold: 0 });
    _agentScrollObserver.observe(loader);
}

function _currentFilteredRunCount() {
    const query = _agentSearchQuery.trim().toLowerCase();
    return (State.agentRuns || []).filter(run => (
        String(run.run_id) === _agentFocusedRunId
        || (_agentMatchesStatusFilter(run, _agentStatusFilter) && _agentMatchesSearch(run, query))
    )).length;
}

async function _loadMoreAgentRuns() {
    if (_agentLoadingMore || _agentInitialLoading || _agentRefreshJob || !_agentViewOpen()) return;
    if ((_agentHasMore || _agentServerCounts != null)
        && (_agentStatusFilter !== _agentLoadedFilter || _agentSearchQuery.trim() !== _agentLoadedQuery)) return;
    const list = document.getElementById('agent-activity-list');
    const loader = list?.querySelector('.agent-scroll-loader');
    const inMemoryMatches = _currentFilteredRunCount();
    const canRevealLocal = _agentRenderedLimit < inMemoryMatches;
    if (!canRevealLocal && !_agentHasMore) return;

    _agentLoadingMore = true;
    const epoch = _agentViewEpoch;
    const convId = State.currentConvId;
    if (loader) {
        loader.classList.remove('hidden');
        loader.classList.add('is-loading');
        loader.querySelector('.agent-braille-spinner')?.classList.remove('hidden');
        _agentSetText(loader.querySelector('.agent-scroll-loader-text'), 'Loading more agents…');
        loader.querySelector('.agent-load-more-btn')?.classList.add('hidden');
    }
    try {
        if (canRevealLocal && !_agentHasMore) {
            await new Promise(resolve => requestAnimationFrame(resolve));
            if (epoch !== _agentViewEpoch || String(convId) !== String(State.currentConvId)) return;
            _agentRenderedLimit = Math.max(_agentRenderedLimit + _agentScrollPageSize(), _currentFilteredRunCount());
        } else {
            await refreshAgentRuns({
                append: true,
                limit: _agentScrollPageSize(),
                offset: _agentNextOffset,
                status: _agentStatusFilter,
                query: _agentSearchQuery.trim(),
            });
            if (epoch !== _agentViewEpoch || String(convId) !== String(State.currentConvId)) return;
            _agentRenderedLimit = Math.max(_agentRenderedLimit + _agentScrollPageSize(), _currentFilteredRunCount());
        }
    } finally {
        _agentLoadingMore = false;
        if (epoch === _agentViewEpoch && String(convId) === String(State.currentConvId)) {
            renderAgentActivity();
        }
    }
}

function _bindAgentManager() {
    const anchor = document.getElementById('agent-manager-anchor');
    const toggle = document.getElementById('btn-agent-manager');
    const pane = document.getElementById('workspace-agents-pane');
    const panel = document.getElementById('agent-manager-panel');
    const close = document.getElementById('agent-manager-close');
    const expand = document.getElementById('agent-pane-expand');
    const refresh = document.getElementById('agent-activity-refresh');
    const searchInput = document.getElementById('agent-search-input');
    const list = document.getElementById('agent-activity-list');
    if (!anchor || !toggle || !panel || !list || anchor.dataset.bound) return;
    anchor.dataset.bound = '1';
    const clear = document.createElement('button');
    clear.id = 'agent-clear-notifications';
    clear.type = 'button';
    clear.textContent = 'Clear notifications';
    clear.title = 'Dismiss completed and failed counts; keep all agent history';
    clear.addEventListener('click', clearAgentNotifications);
    panel.querySelector('.agent-manager-header-actions').prepend(clear);

    for (const modeBtn of document.querySelectorAll('[data-airlock-mode]')) {
        modeBtn.addEventListener('click', async () => {
            const convId = State.currentConvId;
            const nextMode = modeBtn.dataset.airlockMode;
            if (!convId || !nextMode) return;
            try {
                const updated = await API.put(`/api/conversations/${convId}/airlock-policy`, { mode: nextMode });
                if (String(State.currentConvId) !== String(convId)) return;
                _agentAirlockPolicy = updated;
                _agentAirlockPolicyConvId = String(convId);
                _agentAirlockPolicyLoaded = true;
                _renderAirlockPolicyBar();
                showToast(`Airlock policy set to ${nextMode.replace('_', ' ')}.`, 'success');
            } catch (err) {
                showToast(err.detail || err.message || 'Could not update airlock policy', 'error');
            }
        });
    }
    const blockToggle = document.getElementById('agent-airlock-blocklist-toggle');
    const blockPanel = document.getElementById('agent-airlock-blocklist-panel');
    const blockInput = document.getElementById('agent-airlock-blocklist-input');
    const blockSave = document.getElementById('agent-airlock-blocklist-save');
    const blockStatus = document.getElementById('agent-airlock-blocklist-status');
    blockToggle?.addEventListener('click', () => {
        if (!blockPanel) return;
        const hidden = blockPanel.classList.toggle('hidden');
        blockToggle.setAttribute('aria-expanded', String(!hidden));
        if (!hidden && blockInput) blockInput.focus();
    });
    blockSave?.addEventListener('click', async () => {
        const convId = State.currentConvId;
        if (!convId || !blockInput) return;
        blockSave.disabled = true;
        if (blockStatus) _agentSetText(blockStatus, 'Saving…');
        try {
            const updated = await API.put(`/api/conversations/${convId}/airlock-policy`, {
                mode: _agentAirlockPolicy?.mode || 'strict',
                blocklist: blockInput.value,
            });
            if (String(State.currentConvId) !== String(convId)) return;
            _agentAirlockPolicy = updated;
            _agentAirlockPolicyConvId = String(convId);
            _agentAirlockPolicyLoaded = true;
            _renderAirlockPolicyBar();
            if (blockStatus) _agentSetText(blockStatus, `Saved ${(updated.blocklist || []).length} term(s).`);
        } catch (err) {
            if (blockStatus) _agentSetText(blockStatus, err.detail || err.message || 'Could not save blocklist');
        } finally {
            blockSave.disabled = false;
        }
    });
    document.getElementById('agent-airlock-queue')?.addEventListener('click', _handleAirlockQueueClick);

    const setOpen = async opening => {
        const next = Boolean(opening) && !!State.currentConvId;
        if (!next) {
            _closeAgentManager();
            return;
        }
        if (State.currentView === 'chat') {
            if (typeof toggleMycelialPane === 'function') toggleMycelialPane(false);
            if (typeof toggleBranchMapPane === 'function') toggleBranchMapPane(false);
            if (typeof _workspaceGoalsOpen !== 'undefined') _workspaceGoalsOpen = false;
            workspaceSetOpen('right', false, false);
            if (isMobileDevice()) {
                workspaceSetOpen('left', false, false);
                if (typeof window.closeWorkspaceLeaves === 'function') window.closeWorkspaceLeaves();
            }
        }
        if (pane) pane.hidden = false;
        panel.classList.remove('hidden');
        _agentRenderedLimit = _agentInitialPageSize();
        if (!(State.agentRuns || []).length) _agentInitialLoading = true;
        renderAgentAttention(State.agentRuns || []);
        toggle.setAttribute('aria-expanded', 'true');
        renderAgentActivity();
        _syncAgentElapsedTimer();
        if (typeof syncWorkspaceLayout === 'function') syncWorkspaceLayout();
        await refreshAgentRuns();
    };
    _setAgentManagerOpen = setOpen;
    toggle.addEventListener('click', () => {
        void setOpen(panel.classList.contains('hidden'));
    });
    close?.addEventListener('click', _closeAgentManager);
    expand?.addEventListener('click', () => {
        _agentPaneExpanded = !_agentPaneExpanded;
        pane?.classList.toggle('agents-pane-expanded', _agentPaneExpanded);
        expand.setAttribute('aria-pressed', String(_agentPaneExpanded));
        if (typeof syncWorkspaceLayout === 'function') syncWorkspaceLayout();
    });
    refresh?.addEventListener('click', () => void refreshAgentRuns({ force: true }));
    searchInput?.addEventListener('input', () => {
        _agentSearchQuery = searchInput.value;
        _agentRenderedLimit = _agentInitialPageSize();
        list.scrollTop = 0;
        const trimmed = _agentSearchQuery.trim();
        const needsServer = trimmed !== _agentLoadedQuery || _agentHasMore
            || (_agentServerCounts && _agentServerCounts.all > (State.agentRuns || []).length);
        clearTimeout(_agentSearchDebounceTimer);
        renderAgentActivity();
        if (needsServer) {
            _agentSearchDebounceTimer = setTimeout(() => {
                _agentInitialLoading = true;
                renderAgentActivity();
                void refreshAgentRuns({ force: true, offset: 0, limit: _agentInitialPageSize(), status: _agentStatusFilter, query: trimmed });
            }, trimmed ? 150 : 0);
        }
    });
    for (const pill of document.querySelectorAll('.agent-filter-pill')) {
        pill.addEventListener('click', () => {
            _agentStatusFilter = pill.dataset.agentFilter || 'all';
            _agentRenderedLimit = _agentInitialPageSize();
            list.scrollTop = 0;
            for (const other of document.querySelectorAll('.agent-filter-pill')) {
                const active = other === pill;
                other.classList.toggle('active', active);
                other.setAttribute('aria-selected', String(active));
            }
            const needsServer = _agentStatusFilter !== _agentLoadedFilter || _agentHasMore
                || (_agentServerCounts && _agentServerCounts.all > (State.agentRuns || []).length);
            if (needsServer) _agentInitialLoading = true;
            renderAgentActivity();
            if (needsServer) {
                void refreshAgentRuns({
                    force: true,
                    offset: 0,
                    limit: _agentInitialPageSize(),
                    status: _agentStatusFilter,
                    query: _agentSearchQuery.trim(),
                });
            }
        });
    }
    list.addEventListener('scroll', () => {
        if (!_agentViewOpen() || _agentLoadingMore || _agentInitialLoading || _agentRefreshJob) return;
        if ((_agentHasMore || _agentServerCounts != null)
            && (_agentStatusFilter !== _agentLoadedFilter || _agentSearchQuery.trim() !== _agentLoadedQuery)) return;
        const remaining = list.scrollHeight - list.scrollTop - list.clientHeight;
        if (remaining < 200 && (_agentHasMore || _agentRenderedLimit < _currentFilteredRunCount())) {
            void _loadMoreAgentRuns();
        }
    }, { passive: true });
    list.addEventListener('toggle', event => {
        const card = event.target;
        if (!card?.classList?.contains('agent-run-card') || !card.open) return;
        const run = (State.agentRuns || []).find(item => String(item.run_id) === card.dataset.runId);
        if (run) {
            _updateAgentCardDetails(card, run);
            if (!run._eventsLoaded && Number(run._replayTarget || 0) > 0) {
                void _replayAgentRunFull(run);
            }
        }
    }, true);
    _bindSubagentAttentionBar();
    document.getElementById('agent-dock-attention')?.addEventListener('click', async () => {
        const hasApprovals = _collectSubagentAttentionItems().length > 0
            || (State.agentRuns || []).some(_agentAwaitsApproval);
        if (hasApprovals && State.currentView === 'chat' && panel.classList.contains('hidden')) {
            _subagentAttentionExpanded = true;
            renderSubagentAttentionBar();
            document.getElementById('subagent-attention-bar')?.scrollIntoView({ block: 'nearest' });
            return;
        }
        if (_agentSearchQuery || _agentStatusFilter !== 'all') {
            _agentSearchQuery = '';
            _agentStatusFilter = 'all';
            if (searchInput) searchInput.value = '';
            for (const pill of document.querySelectorAll('.agent-filter-pill')) {
                const active = pill.dataset.agentFilter === 'all';
                pill.classList.toggle('active', active);
                pill.setAttribute('aria-selected', String(active));
            }
        }
        await setOpen(true);
        renderAgentActivity();
        const waiting = list.querySelector('[data-status="permission"]') || list.querySelector('[data-needs-attention="true"]');
        if (waiting) {
            // A permission prompt is answered in "Needs you", so its card stays closed.
            // A paused or stopped run still opens, because its Resume control is in the card.
            if (waiting.dataset.status !== 'permission') {
                waiting.open = true;
                const wRun = (State.agentRuns || []).find(item => String(item.run_id) === waiting.dataset.runId);
                if (wRun) _updateAgentCardDetails(waiting, wRun);
            }
            const attention = document.getElementById('agent-attention');
            (attention && !attention.classList.contains('hidden') ? attention : waiting).scrollIntoView({block: 'nearest'});
        }
    });
    list.addEventListener('input', event => {
        if (!event.target.matches('.agent-release-text')) return;
        const card = event.target.closest('.agent-run-card');
        delete card.dataset.releaseError;
        _updateAgentRelease(card, (State.agentRuns || []).find(run => String(run.run_id) === card.dataset.runId));
    });
    list.addEventListener('click', async event => {
        const summaryClick = event.target.closest('.agent-run-card > summary');
        if (summaryClick) {
            const card = summaryClick.closest('.agent-run-card');
            if (card && !card.open) {
                const run = (State.agentRuns || []).find(item => String(item.run_id) === card.dataset.runId);
                if (run) _updateAgentCardDetails(card, run);
            }
            return;
        }
        const copyIdBtn = event.target.closest('[data-agent-copy-id]');
        if (copyIdBtn) {
            event.preventDefault();
            event.stopPropagation();
            const fullId = copyIdBtn.dataset.agentCopyId || '';
            const origLabel = copyIdBtn.textContent;
            const markCopied = () => {
                copyIdBtn.textContent = 'Copied';
                setTimeout(() => { if (copyIdBtn.isConnected) copyIdBtn.textContent = origLabel; }, 1200);
            };
            if (navigator.clipboard?.writeText) {
                navigator.clipboard.writeText(fullId).then(markCopied).catch(() => {});
            } else {
                const ta = document.createElement('textarea');
                ta.value = fullId;
                ta.style.cssText = 'position:fixed;opacity:0';
                document.body.appendChild(ta);
                ta.select();
                try { if (document.execCommand('copy')) markCopied(); } catch (_) {}
                ta.remove();
            }
            return;
        }
        const useResult = event.target.closest('[data-agent-use-result]');
        if (useResult) {
            event.preventDefault();
            const card = useResult.closest('.agent-run-card');
            const run = (State.agentRuns || []).find(item => String(item.run_id) === card.dataset.runId);
            card.querySelector('.agent-release-text').value = String(run?.result?.text || '').slice(0, 32000);
            _updateAgentRelease(card, run);
            card.querySelector('.agent-release-text').focus();
            if (String(run?.result?.text || '').length > 32000) showToast('The first 32,000 characters were loaded. Edit the draft before sharing.', 'info');
            return;
        }
        const release = event.target.closest('[data-agent-release]');
        if (release) {
            event.preventDefault();
            event.stopPropagation();
            const card = release.closest('.agent-run-card');
            if (!card || card.dataset.releasing === '1') return;
            const text = card.querySelector('.agent-release-text').value.trim();
            if (!text) { showToast('Enter the handoff to release.', 'error'); return; }
            card.dataset.releasing = '1';
            const run = (State.agentRuns || []).find(item => String(item.run_id) === card.dataset.runId);
            delete card.dataset.releaseError;
            _updateAgentRelease(card, run);
            try {
                const convId = State.currentConvId;
                const cursor = State.loomCursor;
                const branchSeq = State._branchSwitchSeq;
                const settings = {};
                _attachCCSettings(settings);
                const parentId = _activeQueueParentId() ?? _currentVisibleLeafId();
                const continuation = await _messageTopologyContract(parentId, 'continue', convId, cursor);
                if (card.dataset.releaseRequestText !== text) {
                    card.dataset.releaseRequestText = text;
                    card.dataset.releaseRequestId = globalThis.crypto?.randomUUID?.() || `handoff-${Date.now()}-${Math.random()}`;
                }
                continuation.client_request_id = card.dataset.releaseRequestId;
                Object.assign(continuation, settings);
                const response = await API.post(`/api/agent-runs/${encodeURIComponent(card.dataset.runId)}/release`, {text, continuation});
                if (run) run.released_result = text;
                if (_sameConvId(convId, State.currentConvId) && branchSeq === State._branchSwitchSeq && response.message) {
                    if (State.loomCursor?.cursor_id === continuation.cursor_id
                        && State.loomCursor?.revision === continuation.cursor_revision) _acceptMessageCursor(response.message, convId);
                    await loadMessages(convId, {preserveView: true});
                }
                showToast(response.message?.queued ? 'Handoff shared. Parent turn queued.' : 'Handoff shared. Parent turn started.', 'success');
            } catch (error) {
                card.dataset.releaseError = error.detail || error.message || 'Could not release handoff. Your draft is still here; try again.';
            } finally {
                delete card.dataset.releasing;
                _updateAgentRelease(card, run);
            }
            return;
        }
        const releaseOnly = event.target.closest('[data-agent-release-only]');
        if (releaseOnly) {
            event.preventDefault();
            event.stopPropagation();
            const card = releaseOnly.closest('.agent-run-card');
            if (!card || card.dataset.releasing === '1') return;
            const text = card.querySelector('.agent-release-text').value.trim();
            if (!text) { showToast('Enter the handoff to release.', 'error'); return; }
            card.dataset.releasing = '1';
            const run = (State.agentRuns || []).find(item => String(item.run_id) === card.dataset.runId);
            delete card.dataset.releaseError;
            _updateAgentRelease(card, run);
            try {
                await _performAgentRelease(run || { run_id: card.dataset.runId }, { text, withContinuation: false });
            } catch (error) {
                card.dataset.releaseError = error.detail || error.message || 'Could not release handoff. Your draft is still here; try again.';
            } finally {
                delete card.dataset.releasing;
                _updateAgentRelease(card, run);
            }
            return;
        }
        const redactDraft = event.target.closest('[data-agent-redact-draft]');
        if (redactDraft) {
            event.preventDefault();
            event.stopPropagation();
            const card = redactDraft.closest('.agent-run-card');
            const editor = card.querySelector('.agent-release-text');
            const run = (State.agentRuns || []).find(item => String(item.run_id) === card.dataset.runId);
            const rawDraft = editor.value || String(run?.result?.text || '');
            if (!rawDraft.trim()) { showToast('Nothing to scan yet.', 'info'); return; }
            redactDraft.disabled = true;
            try {
                const res = await API.post(`/api/agent-runs/${encodeURIComponent(card.dataset.runId)}/scan`, { text: rawDraft });
                if (run && res?.scan) run.airlock_scan = res.scan;
                if (typeof res?.redacted_text === 'string') {
                    editor.value = res.redacted_text;
                }
                _updateAgentRelease(card, run);
                if (res && res.redacted_clean === false) {
                    showToast('Some flagged items could not be auto-redacted; review the draft manually.', 'info');
                }
            } catch (err) {
                showToast(err.detail || err.message || 'Could not scan handoff draft', 'error');
            } finally {
                redactDraft.disabled = false;
            }
            return;
        }
        const review = event.target.closest('[data-agent-permission]');
        if (review) {
            event.preventDefault();
            event.stopPropagation();
            const card = review.closest('.agent-run-card');
            card.open = true;
            (document.getElementById('agent-attention') || card).scrollIntoView({block: 'nearest'});
            return;
        }
        const cancel = event.target.closest('[data-agent-cancel]');
        const resume = event.target.closest('[data-agent-resume]');
        if (!cancel && !resume) return;
        event.preventDefault();
        event.stopPropagation();
        const action = cancel || resume;
        const runId = cancel?.dataset.agentCancel || resume?.dataset.agentResume;
        if (!runId || action.disabled) return;
        const run = _agentRunForEvent(runId);
        const epoch = _agentViewEpoch;
        const statusSequence = Number(run._statusSequence || 0);
        run._actionPending = cancel ? 'cancel' : 'resume';
        action.disabled = true;
        action.textContent = cancel ? 'Stopping…' : 'Resuming…';
        try {
            const verb = cancel ? 'cancel' : 'resume';
            const updated = await API.post(`/api/agent-runs/${encodeURIComponent(runId)}/${verb}`);
            if (_agentRunIsCurrent(run, epoch)) {
                const newerState = Number(run._statusSequence || 0) > statusSequence
                    ? {status: run.status, result: run.result, error: run.error,
                        pid: run.pid, cancel_requested: run.cancel_requested} : {};
                Object.assign(run, updated, newerState);
            }
        } catch (err) {
            if (_agentRunIsCurrent(run, epoch)) {
                showToast(err.detail || err.message || `Could not ${cancel ? 'cancel' : 'resume'} subagent`, 'error');
            }
        } finally {
            run._actionPending = null;
            if (_agentRunIsCurrent(run, epoch)) _scheduleAgentRender(true);
        }
    });
    document.addEventListener('click', event => {
        if (State.currentView !== 'chat' && !panel.classList.contains('hidden')
            && !anchor.contains(event.target) && !pane?.contains(event.target)) {
            _closeAgentManager();
        }
    });
    document.addEventListener('keydown', event => {
        if (event.key !== 'Escape') return;
        if (!panel.classList.contains('hidden')) {
            _closeAgentManager();
            return;
        }
        if (_subagentAttentionExpanded) {
            _subagentAttentionExpanded = false;
            renderSubagentAttentionBar();
        }
    });
}

function _agentMatchesStatusFilter(run, filter) {
    const status = run.status || 'queued';
    if (filter === 'active') return _ACTIVE_AGENT_RUN_STATUSES.has(status);
    if (filter === 'attention') return _agentNeedsAttention(run);
    if (filter === 'airlock') return _isAwaitingReleaseRun(run);
    if (filter === 'completed') return status === 'completed';
    if (filter === 'failed') return status === 'failed' || status === 'cancelled';
    return true;
}

function _agentMatchesSearch(run, query) {
    if (!query) return true;
    const strippedIdQuery = query.replace(/^(?:agent:|#)+/, '');
    const idStr = String(run.run_id || '').toLowerCase();
    const parentStr = String(run.parent_run_id || '').replace(/^agent:/i, '').toLowerCase();
    if (strippedIdQuery && (idStr.includes(strippedIdQuery) || parentStr.includes(strippedIdQuery))) {
        return true;
    }
    const disclosure = _agentDisclosureInfo(run);
    const haystack = [
        run.task,
        run.run_id,
        run.parent_run_id,
        run.effective_harness,
        run.requested_harness,
        run.effective_model,
        run.requested_model,
        run.model_profile,
        run.status,
        run.execution_state,
        run.failure_kind,
        run.queue_reason,
        disclosure?.state,
        disclosure?.label,
        (run.access?.sensitive || run.sensitive) ? 'sensitive local task private' : '',
        run.model_attestation?.status,
        run.model_attestation?.verification_level,
        run.released_result,
        run.result?.text,
        run.error?.message || (typeof run.error === 'string' ? run.error : ''),
        run.last_output,
    ].filter(Boolean).join(' ').toLowerCase();
    return haystack.includes(query);
}

function _buildOrderedAgentRuns(allRuns) {
    const byId = new Map();
    const children = new Map();
    for (const run of allRuns) {
        const id = String(run.run_id || '');
        byId.set(id, run);
        children.set(id, []);
    }
    const roots = [];
    for (const run of allRuns) {
        const id = String(run.run_id || '');
        const parentId = String(run.parent_run_id || '').replace(/^agent:/, '');
        if (parentId && parentId !== id && !parentId.startsWith('gen:') && byId.has(parentId)) {
            children.get(parentId).push(run);
        } else {
            roots.push(run);
        }
    }
    const subtreeStats = new Map();
    const statsFor = (run, seen = new Set()) => {
        const id = String(run.run_id || '');
        if (subtreeStats.has(id)) return subtreeStats.get(id);
        if (seen.has(id)) return { attention: 0, active: 0, ts: 0 };
        const nextSeen = new Set(seen);
        nextSeen.add(id);
        let attention = _agentNeedsAttention(run) ? 1 : 0;
        let active = _ACTIVE_AGENT_RUN_STATUSES.has(run.status || 'queued') ? 1 : 0;
        let ts = Number(run.started_at || run.created_at || 0);
        for (const child of children.get(id) || []) {
            const sub = statsFor(child, nextSeen);
            if (sub.attention) attention = 1;
            if (sub.active) active = 1;
            if (sub.ts > ts) ts = sub.ts;
        }
        const value = { attention, active, ts };
        subtreeStats.set(id, value);
        return value;
    };
    const cmp = (a, b) => {
        const sa = statsFor(a);
        const sb = statsFor(b);
        return (sb.attention - sa.attention) || (sb.active - sa.active) || (sb.ts - sa.ts);
    };
    const ordered = [];
    const visited = new Set();
    const walk = (run, depth) => {
        const id = String(run.run_id || '');
        if (visited.has(id)) return;
        visited.add(id);
        run._depth = Math.min(4, depth);
        ordered.push(run);
        const kids = [...(children.get(id) || [])].sort(cmp);
        for (const child of kids) walk(child, depth + 1);
    };
    for (const root of [...roots].sort(cmp)) walk(root, 0);
    for (const run of allRuns) {
        if (!visited.has(String(run.run_id || ''))) walk(run, 0);
    }
    return ordered;
}

function _agentShortModelLabel(run) {
    const raw = String(run.effective_model || run.requested_model || run.model_profile || run.effective_harness || run.requested_harness || '').trim();
    if (!raw) return '';
    return raw.replace(/^(?:goose:openrouter:|openrouter:|goose:|gemini:|claude:|codex:|llama:)/i, '').split('/').pop().slice(0, 28);
}

function _agentAccessLabel(run) {
    const access = run.access;
    if (!access) return '';
    const parts = [];
    if (access.read?.length) parts.push(`read(${access.read.length})`);
    if (access.write?.length) parts.push(`write(${access.write.length})`);
    if (access.execute) parts.push('exec');
    if (access.sensitive) parts.push('sensitive');
    return parts.length ? ` · Access: ${parts.join(', ')}` : '';
}

function _agentToolArgPreview(argsText) {
    const raw = String(argsText || '').trim();
    if (!raw) return '';
    try {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === 'object') {
            for (const key of ['file_path', 'path', 'target_file', 'AbsolutePath', 'command', 'CommandLine', 'pattern', 'query', 'url', 'task']) {
                if (typeof parsed[key] === 'string' && parsed[key].trim()) {
                    return parsed[key].trim().replace(/\s+/g, ' ').slice(0, 140);
                }
            }
        }
    } catch (_) {}
    return raw.replace(/\s+/g, ' ').slice(0, 140);
}

function _renderAgentTools(details, run) {
    const toolsWrap = details.querySelector('.agent-tools-details');
    const summaryEl = details.querySelector('.agent-tools-summary');
    const listEl = details.querySelector('.agent-tools-list');
    if (!toolsWrap || !summaryEl || !listEl) return;
    const tools = Array.isArray(run._tools) ? run._tools : [];
    toolsWrap.classList.toggle('hidden', tools.length === 0);
    if (!tools.length) {
        if (listEl.childNodes.length) listEl.replaceChildren();
        delete toolsWrap.dataset.signature;
        return;
    }
    const runningCount = tools.filter(t => t.status === 'running').length;
    const errCount = tools.filter(t => t.isError).length;
    const labelParts = [`Tools (${tools.length})`];
    if (runningCount) labelParts.push(`${runningCount} running`);
    if (errCount) labelParts.push(`${errCount} err`);
    _agentSetText(summaryEl, labelParts.join(' · '));
    const sig = tools.map(t => `${t.id}:${t.status}:${t.args.length}:${t.output.length}`).join('|');
    if (toolsWrap.dataset.signature === sig) return;
    toolsWrap.dataset.signature = sig;
    const rows = tools.map(tool => {
        const row = document.createElement('div');
        row.className = `agent-tool-row status-${tool.status || 'done'}`;
        const head = document.createElement('div');
        head.className = 'agent-tool-head';
        const dot = document.createElement('span');
        dot.className = 'agent-tool-dot';
        const name = document.createElement('code');
        name.className = 'agent-tool-name';
        name.textContent = tool.name || 'tool';
        const previewText = _agentToolArgPreview(tool.args);
        const preview = document.createElement('span');
        preview.className = 'agent-tool-args-preview';
        preview.textContent = previewText;
        if (previewText) preview.title = previewText;
        head.append(dot, name, preview);
        row.appendChild(head);
        if (tool.output) {
            const out = document.createElement('pre');
            out.className = 'agent-tool-result';
            out.textContent = tool.output;
            row.appendChild(out);
        }
        return row;
    });
    listEl.replaceChildren(...rows);
}

function _effectiveAgentCounts(allRuns) {
    if (!_agentServerCounts || _agentServerRunsRef !== allRuns) {
        const active = allRuns.filter(run => _ACTIVE_AGENT_RUN_STATUSES.has(run.status || 'queued')).length;
        const attention = allRuns.filter(_agentNeedsAttention).length;
        const awaiting_release = allRuns.filter(_isAwaitingReleaseRun).length;
        const completed = allRuns.filter(run => run.status === 'completed').length;
        const failed = allRuns.filter(run => run.status === 'failed' || run.status === 'cancelled').length;
        const unseen_completed = allRuns.filter(run => run.status === 'completed' && _agentHasNotification(run)).length;
        const unseen_failed = allRuns.filter(run => run.status === 'failed' && _agentHasNotification(run)).length;
        return {
            all: allRuns.length,
            active,
            attention,
            awaiting_release,
            completed,
            failed,
            unseen_completed,
            unseen_failed,
        };
    }
    const counts = {
        all: Number(_agentServerCounts.all || 0),
        active: Number(_agentServerCounts.active || 0),
        attention: Number(_agentServerCounts.attention || 0),
        awaiting_release: Number(_agentServerCounts.awaiting_release || 0),
        completed: Number(_agentServerCounts.completed || 0),
        failed: Number(_agentServerCounts.failed || 0),
        unseen_completed: Number(_agentServerCounts.unseen_completed || 0),
        unseen_failed: Number(_agentServerCounts.unseen_failed || 0),
    };
    for (const run of allRuns) {
        const curStatus = run.status || 'queued';
        const curActive = _ACTIVE_AGENT_RUN_STATUSES.has(curStatus) ? 1 : 0;
        const curAttn = _agentNeedsAttention(run) ? 1 : 0;
        const curAwaiting = _isAwaitingReleaseRun(run) ? 1 : 0;
        const curDone = curStatus === 'completed' ? 1 : 0;
        const curFail = (curStatus === 'failed' || curStatus === 'cancelled') ? 1 : 0;
        const curUnseenDone = (curStatus === 'completed' && _agentHasNotification(run)) ? 1 : 0;
        const curUnseenFail = (curStatus === 'failed' && _agentHasNotification(run)) ? 1 : 0;
        const base = run._countedStatus;
        if (base == null) {
            counts.all += 1;
            counts.active += curActive;
            counts.attention += curAttn;
            counts.awaiting_release += curAwaiting;
            counts.completed += curDone;
            counts.failed += curFail;
            counts.unseen_completed += curUnseenDone;
            counts.unseen_failed += curUnseenFail;
        } else {
            const baseActive = _ACTIVE_AGENT_RUN_STATUSES.has(base) ? 1 : 0;
            const baseAttn = ['needs_relaunch', 'paused', 'blocked'].includes(base) ? 1 : 0;
            const baseAwaiting = Number(run._countedAwaitingRelease || 0);
            const baseDone = base === 'completed' ? 1 : 0;
            const baseFail = (base === 'failed' || base === 'cancelled') ? 1 : 0;
            const baseUnseenDone = (base === 'completed' && run._countedUnseen) ? 1 : 0;
            const baseUnseenFail = (base === 'failed' && run._countedUnseen) ? 1 : 0;
            counts.active += curActive - baseActive;
            counts.attention += curAttn - baseAttn;
            counts.awaiting_release += curAwaiting - baseAwaiting;
            counts.completed += curDone - baseDone;
            counts.failed += curFail - baseFail;
            counts.unseen_completed += curUnseenDone - baseUnseenDone;
            counts.unseen_failed += curUnseenFail - baseUnseenFail;
        }
    }
    for (const k of Object.keys(counts)) counts[k] = Math.max(0, counts[k]);
    return counts;
}

function _updateAgentCardSummary(details, run) {
    const statusName = run.status || 'queued';
    const displayStatus = run._permissionPending ? 'permission' : statusName;
    details.dataset.status = displayStatus;
    details.dataset.needsAttention = String(_agentNeedsAttention(run));
    details.dataset.depth = String(Number(run._depth || 0));
    details.style.setProperty('--agent-indent', `${Number(run._depth || 0) * 14}px`);
    _agentSetText(details.querySelector('.agent-status'), displayStatus === 'permission' ? 'Needs approval' : displayStatus.replaceAll('_', ' '));
    _agentSetText(details.querySelector('.agent-task'), (run.task || '(untitled task)').split('\n')[0].slice(0, 160));
    const runIdStr = String(run.run_id || '');
    const idEl = details.querySelector('.agent-run-id');
    if (idEl) {
        _agentSetText(idEl, _agentShortRunId(runIdStr));
        idEl.title = `Run ID / Job: ${runIdStr}`;
    }
    const disclosure = _agentDisclosureInfo(run);
    const sensitivePill = details.querySelector('.agent-sensitive-pill');
    if (sensitivePill) {
        sensitivePill.classList.toggle('hidden', !disclosure);
        _agentSetText(sensitivePill, 'Sensitive');
    }
    const disclosurePill = details.querySelector('.agent-disclosure-pill');
    if (disclosurePill) {
        disclosurePill.classList.toggle('hidden', !disclosure);
        if (disclosure) {
            disclosurePill.dataset.disclosure = disclosure.state;
            _agentSetText(disclosurePill, disclosure.label);
            disclosurePill.title = disclosure.title || `Model visibility: disclosure_state=${disclosure.state}`;
        } else {
            delete disclosurePill.dataset.disclosure;
        }
    }
    _agentSetText(details.querySelector('.agent-model-pill'), _agentShortModelLabel(run));
    _agentSetText(details.querySelector('.agent-elapsed'), _agentRunElapsedText(run));
    details.querySelector('.agent-elapsed').title = 'Elapsed duration and latest provider output tokens.';
}

function _updateAgentCardDetails(details, run) {
    details.dataset.detailsHydrated = '1';
    const statusName = run.status || 'queued';
    const active = _ACTIVE_AGENT_RUN_STATUSES.has(statusName);
    const runIdStr = String(run.run_id || '');
    const fullIdEl = details.querySelector('.agent-full-id');
    if (fullIdEl) _agentSetText(fullIdEl, runIdStr);
    const copyBtn = details.querySelector('[data-agent-copy-id]');
    if (copyBtn) copyBtn.dataset.agentCopyId = runIdStr;
    const parentEl = details.querySelector('.agent-parent-id');
    const cleanParent = String(run.parent_run_id || '').replace(/^agent:/, '');
    if (parentEl) {
        parentEl.classList.toggle('hidden', !cleanParent);
        if (cleanParent) {
            _agentSetText(parentEl, `Parent: ${_agentShortRunId(cleanParent)}`);
            parentEl.title = `Parent run ID: ${cleanParent}`;
        }
    }
    const modelViewEl = details.querySelector('.agent-model-view-state');
    const disclosure = _agentDisclosureInfo(run);
    if (modelViewEl) {
        const viewParts = [];
        if (disclosure) viewParts.push(`disclosure=${disclosure.state}`);
        if (run.execution_state && run.execution_state !== statusName) viewParts.push(`exec=${run.execution_state}`);
        if (run.failure_kind) viewParts.push(`failure=${run.failure_kind}`);
        const viewText = viewParts.length ? `Model sees: ${viewParts.join(' · ')}` : '';
        _agentSetText(modelViewEl, viewText);
        modelViewEl.classList.toggle('hidden', !viewText);
    }

    const waitLabel = {workspace_conflict: 'Waiting for workspace access', inference_capacity: 'Waiting for inference capacity', worker_capacity: 'Waiting for worker capacity'}[run.queue_reason];
    const evidence = run.model_attestation;
    const evidenceLabel = evidence ? ` · Model evidence: ${evidence.verification_level || 'unknown'} (${evidence.status || 'unknown'})` : '';
    const tokenMeta = Number.isFinite(run._inputTokens) || Number.isFinite(run._outputTokens)
        ? ` · Tokens: ${Number.isFinite(run._inputTokens) ? run._inputTokens.toLocaleString() : '?'} in / ${Number.isFinite(run._outputTokens) ? run._outputTokens.toLocaleString() : '?'} out`
        : '';
    _agentSetText(details.querySelector('.agent-meta'), `${run.effective_harness || run.requested_harness || 'agent'} · ${run.effective_model || run.requested_model || run.model_profile || 'default'}${run.access?.sensitive || run.sensitive ? ' · Sensitive local task' : ''}${_agentAccessLabel(run)}${statusName === 'queued' && waitLabel ? ' · ' + waitLabel : ''}${tokenMeta}${evidenceLabel}`);
    const livePhaseEl = details.querySelector('.agent-live-phase');
    const livePhaseText = active
        ? (run._currentTool ? `Running tool: ${run._currentTool}` : (run._phase || run._statusText || ''))
        : '';
    if (livePhaseEl) {
        _agentSetText(livePhaseEl, livePhaseText);
        livePhaseEl.classList.toggle('hidden', !livePhaseText);
    }
    _renderAgentTools(details, run);
    const thinkingEl = details.querySelector('.agent-thinking-details');
    const thinkingPre = details.querySelector('.agent-thinking-text');
    const thinkingText = String(run._thinking || '').trim();
    if (thinkingEl && thinkingPre) {
        _agentSetText(thinkingPre, thinkingText);
        thinkingEl.classList.toggle('hidden', !thinkingText);
    }
    _agentSetText(details.querySelector('.agent-full-task'), run.task || '');
    const resultText = typeof run.result?.text === 'string' ? run.result.text : '';
    const resultEl = details.querySelector('.agent-full-result');
    const resultWrap = details.querySelector('.agent-result-details');
    if (resultEl && resultWrap) {
        if (!resultText) {
            if (resultEl.innerHTML !== '') resultEl.innerHTML = '';
            delete resultEl.dataset.renderedResult;
        } else if (resultEl.dataset.renderedResult !== resultText) {
            resultEl.innerHTML = typeof formatContent === 'function'
                ? formatContent(resultText).trim()
                : escapeHtml(resultText);
            resultEl.dataset.renderedResult = resultText;
        }
        resultWrap.classList.toggle('hidden', !resultText);
    }
    const privateRun = !!(run.access?.sensitive || run.sensitive);
    const canRelease = privateRun && run.human_review_available !== false && run.pid == null &&
        ['completed', 'failed', 'paused'].includes(statusName);
    details.querySelector('.agent-release').classList.toggle('hidden', !canRelease);
    const notice = details.querySelector('.agent-review-notice');
    const reviewUnavailable = privateRun && run.human_review_available === false;
    _agentSetText(notice, reviewUnavailable
        ? 'Private details are unavailable for this browser request. Open this instance directly; review requires same-origin browser request headers or a valid browser session.'
        : statusName === 'cancel_requested' ? 'Provider exit is not yet confirmed. Workspace access remains held.'
        : run.failure_kind === 'repeated_tool_error' ? 'Paused after repeated identical tool failures. Review the recorded outcomes and change strategy before resuming.' : '');
    notice.classList.toggle('hidden', !notice.textContent);
    _updateAgentRelease(details, run);
    const error = details.querySelector('.agent-error');
    _agentSetText(error, String(run.error?.message || run.error || ''));
    error.classList.toggle('hidden', !run.error);
    const output = details.querySelector('.agent-output');
    const compactions = details.querySelector('.agent-compactions');
    _agentSetText(compactions, (run._compactions || []).join('\n'));
    compactions.classList.toggle('hidden', !run._compactions?.length);
    const outputText = _agentRunOutput(run).slice(-_AGENT_OUTPUT_TAIL_CHARS);
    const hideOutput = !outputText || (!active && !!resultText);
    const canScrollOutput = details.open && !hideOutput;
    const wasAtBottom = canScrollOutput && (output.scrollHeight - output.clientHeight - output.scrollTop < 4);
    const outputScroll = canScrollOutput ? output.scrollTop : 0;
    _agentSetText(output, outputText);
    output.classList.toggle('hidden', hideOutput);
    if (canScrollOutput) output.scrollTop = wasAtBottom ? output.scrollHeight : outputScroll;
    const recoverable = run.pid == null && !run.cancel_requested &&
        (statusName === 'paused' || (statusName === 'failed' && !run.image_request));
    const cancel = details.querySelector('[data-agent-cancel]');
    const resume = details.querySelector('[data-agent-resume]');
    const review = details.querySelector('[data-agent-permission]');
    cancel.classList.toggle('hidden', !active);
    resume.classList.toggle('hidden', !recoverable);
    resume.title = 'Continue from retained evidence; reconcile uncertain tool outcomes before repeating actions';
    review.classList.toggle('hidden', !active || !run._permissionPending);
    cancel.disabled = statusName === 'cancel_requested' || !!run._actionPending;
    resume.disabled = !!run._actionPending;
    _agentSetText(cancel, statusName === 'cancel_requested' || run._actionPending === 'cancel' ? 'Stopping…' : 'Cancel');
    _agentSetText(resume, run._actionPending === 'resume' ? 'Resuming…' : 'Resume');
    details.querySelector('.agent-run-actions').classList.toggle('hidden', !active && !recoverable);
}

function _syncAgentScrollLoader(list, { renderedCount, filteredMatchesCount, effectiveCounts }) {
    const loader = _ensureAgentScrollLoader(list);
    const spinner = loader.querySelector('.agent-braille-spinner');
    const textEl = loader.querySelector('.agent-scroll-loader-text');
    const moreBtn = loader.querySelector('.agent-load-more-btn');
    const query = _agentSearchQuery.trim();
    const totalMatching = (_agentStatusFilter === 'all' && !query && _agentServerCounts)
        ? effectiveCounts.all
        : _agentServerCounts
            ? Math.max(filteredMatchesCount, _agentFilteredTotal || 0)
            : filteredMatchesCount;
    const hasMoreToShow = _agentHasMore || renderedCount < filteredMatchesCount;
    if (_agentInitialLoading || _agentLoadingMore) {
        loader.classList.remove('hidden');
        loader.classList.add('is-loading');
        spinner?.classList.remove('hidden');
        _agentSetText(textEl, renderedCount > 0 ? 'Loading more agents…' : 'Loading agents…');
        textEl.title = textEl.textContent;
        moreBtn?.classList.add('hidden');
    } else if (hasMoreToShow && renderedCount > 0) {
        loader.classList.remove('hidden', 'is-loading');
        spinner?.classList.add('hidden');
        const maxTotal = Math.max(renderedCount, totalMatching);
        _agentSetText(textEl, `Showing ${_formatCompactCount(renderedCount)} of ${_formatCompactCount(maxTotal)}`);
        textEl.title = `Showing ${renderedCount.toLocaleString()} of ${maxTotal.toLocaleString()} matching runs`;
        moreBtn?.classList.remove('hidden');
    } else {
        loader.classList.add('hidden');
        loader.classList.remove('is-loading');
        spinner?.classList.add('hidden');
        moreBtn?.classList.add('hidden');
    }
    list.appendChild(loader);
}

function renderAgentActivity() {
    if (document.hidden) { _agentRenderDirty = true; return; }
    _agentRenderDirty = false;
    const anchor = document.getElementById('agent-manager-anchor');
    const toggle = document.getElementById('btn-agent-manager');
    const pane = document.getElementById('workspace-agents-pane');
    const panel = document.getElementById('agent-manager-panel');
    const list = document.getElementById('agent-activity-list');
    const count = document.getElementById('agent-manager-count');
    if (!anchor || !panel || !list || !count) return;
    _bindAgentManager();

    const hasConv = !!State.currentConvId;
    if (toggle) toggle.disabled = !hasConv;
    if (!hasConv) {
        _closeAgentManager();
    }

    const allRuns = State.agentRuns || [];
    const counts = _effectiveAgentCounts(allRuns);
    const activeCount = counts.active;
    _agentSetText(count, _formatCompactCount(activeCount));
    count.classList.toggle('hidden', activeCount === 0);
    count.title = `${activeCount.toLocaleString()} running or queued`;
    count.setAttribute('aria-label', count.title);
    anchor.classList.toggle('has-active-agents', activeCount > 0);
    const pendingCount = allRuns.reduce((sum, run) => sum + Object.keys(run._permissions || {}).length, 0);
    const finished = counts.unseen_completed;
    const failures = counts.unseen_failed;
    const clearBtn = document.getElementById('agent-clear-notifications');
    if (clearBtn) clearBtn.disabled = finished + failures === 0;
    const status = document.getElementById('agent-dock-status');
    if (status) {
        for (const [kind, total, label] of [['completed', finished, 'completed'], ['failed', failures, 'failed']]) {
            let badge = status.querySelector(`.agent-dock-${kind}`);
            if (!badge) {
                if (!status.querySelector('.agent-dock-badge')) status.replaceChildren();
                badge = document.createElement('span');
                badge.className = `agent-dock-badge agent-dock-${kind}`;
                status.appendChild(badge);
            }
            _agentSetText(badge, _formatCompactCount(total));
            badge.classList.toggle('hidden', total === 0);
            badge.title = `${total.toLocaleString()} ${label}`;
            badge.setAttribute('aria-label', badge.title);
        }
    }
    const attention = document.getElementById('agent-dock-attention');
    // An approval blocks a child until someone answers; a paused or stopped
    // child only waits for a resume. Show them apart so a pause is not read
    // as a permission request. Render the highest-priority flag directly over
    // the running-count slot so the Agents pill and toolbar never resize.
    const approvalCount = allRuns.filter(_agentAwaitsApproval).length;
    const serverStopped = Math.max(0, counts.attention - approvalCount);
    const localStopped = allRuns.filter(run => !_agentAwaitsApproval(run) && _agentNeedsAttention(run)).length;
    const stoppedCount = _agentServerCounts ? Math.max(serverStopped, localStopped) : localStopped;
    const hasAlert = (approvalCount + stoppedCount) > 0;
    const badgeText = approvalCount > 0
        ? `\u2691 ${_formatCompactCount(approvalCount)}`
        : stoppedCount > 0 ? `\u23f8 ${_formatCompactCount(stoppedCount)}` : '';
    if (attention) {
        _agentSetText(attention, badgeText);
        attention.title = [
            approvalCount && `${approvalCount.toLocaleString()} waiting for approval (${pendingCount.toLocaleString()} pending requests)`,
            stoppedCount && `${stoppedCount.toLocaleString()} paused or stopped`,
        ].filter(Boolean).join('; ');
        attention.setAttribute('aria-label', attention.title);
        attention.classList.toggle('has-approvals', approvalCount > 0);
        attention.classList.toggle('has-stopped', stoppedCount > 0);
        attention.classList.toggle('hidden', !hasAlert);
    }
    anchor.classList.toggle('has-attention', approvalCount > 0);
    anchor.classList.toggle('has-alert-badge', hasAlert);
    const badgeSlot = document.getElementById('agent-manager-badge-slot');
    if (badgeSlot) {
        badgeSlot.classList.toggle('has-active', activeCount > 0);
        badgeSlot.classList.toggle('has-alert', hasAlert);
    }
    window.syncBrowserTabState?.();
    renderAgentAttention(allRuns);
    _syncAgentElapsedTimer();
    // A closed panel needs only the badge. Do not allocate/rebuild its cards.
    if ((pane && pane.hidden) || panel.classList.contains('hidden')) return;

    const summaryEl = document.getElementById('agent-pane-summary');
    const doneTotal = counts.completed;
    const failTotal = counts.failed;
    const attnTotal = counts.attention;
    if (summaryEl) {
        const parts = [];
        const exactParts = [];
        if (activeCount) { parts.push(`${_formatCompactCount(activeCount)} active`); exactParts.push(`${activeCount.toLocaleString()} active`); }
        if (attnTotal) { parts.push(`${_formatCompactCount(attnTotal)} needs you`); exactParts.push(`${attnTotal.toLocaleString()} needs you`); }
        if (doneTotal) { parts.push(`${_formatCompactCount(doneTotal)} done`); exactParts.push(`${doneTotal.toLocaleString()} done`); }
        if (failTotal) { parts.push(`${_formatCompactCount(failTotal)} failed`); exactParts.push(`${failTotal.toLocaleString()} failed`); }
        _agentSetText(summaryEl, parts.length ? parts.join(' · ') : 'No runs yet');
        summaryEl.title = exactParts.length ? exactParts.join(' · ') : 'No runs yet';
    }
    const awaitingTotal = counts.awaiting_release || 0;
    const filterCounts = {
        all: counts.all,
        active: activeCount,
        attention: attnTotal,
        airlock: awaitingTotal,
        completed: doneTotal,
        failed: failTotal,
    };
    const filterBaseLabels = { all: 'All', active: 'Active', attention: 'Attention', airlock: 'Airlock', completed: 'Done', failed: 'Failed' };
    for (const pill of document.querySelectorAll('.agent-filter-pill')) {
        const key = pill.dataset.agentFilter;
        const base = filterBaseLabels[key];
        const val = filterCounts[key] ?? 0;
        if (base) {
            _agentSetText(pill, `${base} (${_formatCompactCount(val)})`);
            pill.title = `${base} (${Number(val).toLocaleString()})`;
            if (key === 'airlock') {
                pill.classList.toggle('hidden', val === 0 && _agentStatusFilter !== 'airlock');
            }
        }
    }
    const queueEl = document.getElementById('agent-airlock-queue');
    if (queueEl) {
        _renderAgentAirlockRows(queueEl, _effectiveAgentAirlockQueue(allRuns), { showOpenInAgents: false });
    }

    const query = _agentSearchQuery.trim().toLowerCase();
    const ordered = _buildOrderedAgentRuns(allRuns);
    const filteredRuns = ordered.filter(run => {
        if (String(run.run_id) === _agentFocusedRunId) return true;
        return _agentMatchesStatusFilter(run, _agentStatusFilter) && _agentMatchesSearch(run, query);
    });
    if (_agentFocusedRunId) {
        const focusedIdx = filteredRuns.findIndex(run => String(run.run_id) === _agentFocusedRunId);
        if (focusedIdx >= _agentRenderedLimit) _agentRenderedLimit = focusedIdx + 1;
    }
    const runs = filteredRuns.slice(0, _agentRenderedLimit);

    if (list.dataset.conversationId !== String(State.currentConvId)) {
        list.replaceChildren();
        list.dataset.conversationId = String(State.currentConvId);
    }
    const oldCards = new Map([...list.querySelectorAll('.agent-run-card')].map(el => [el.dataset.runId, el]));
    const scrollTop = list.scrollTop;
    const top = oldCards.size ? list.getBoundingClientRect().top : 0;
    const visibleCard = oldCards.size ? [...oldCards.values()].find(el => el.getBoundingClientRect().bottom > top) : null;
    const visibleOffset = visibleCard ? visibleCard.getBoundingClientRect().top - top : 0;

    if (!runs.length) {
        for (const old of oldCards.values()) old.remove();
        if (_agentInitialLoading || _agentLoadingMore) {
            list.querySelector('.agent-manager-empty')?.remove();
            _syncAgentScrollLoader(list, { renderedCount: 0, filteredMatchesCount: 0, effectiveCounts: counts });
            return;
        }
        const emptyText = counts.all
            ? 'No subagent runs match the current filter.'
            : 'No Loom-managed subagents in this conversation.';
        let empty = list.querySelector('.agent-manager-empty');
        if (!empty) {
            empty = document.createElement('div');
            empty.className = 'agent-manager-empty';
            list.appendChild(empty);
        }
        _agentSetText(empty, emptyText);
        _syncAgentScrollLoader(list, { renderedCount: 0, filteredMatchesCount: 0, effectiveCounts: counts });
        return;
    }
    list.querySelector('.agent-manager-empty')?.remove();

    for (const [index, run] of runs.entries()) {
        const statusName = run.status || 'queued';
        const active = _ACTIVE_AGENT_RUN_STATUSES.has(statusName);
        const details = oldCards.get(String(run.run_id)) || _createAgentCard(run.run_id);
        oldCards.delete(String(run.run_id));
        _updateAgentCardSummary(details, run);
        if (details.open || active || details.dataset.detailsHydrated === '1') {
            _updateAgentCardDetails(details, run);
        }
        if (list.children[index] !== details) list.insertBefore(details, list.children[index] || null);
    }
    for (const old of oldCards.values()) old.remove();
    _syncAgentScrollLoader(list, {
        renderedCount: runs.length,
        filteredMatchesCount: filteredRuns.length,
        effectiveCounts: counts,
    });
    list.scrollTop = scrollTop;
    if (visibleCard?.isConnected) list.scrollTop += visibleCard.getBoundingClientRect().top - top - visibleOffset;
}

function _agentSetText(node, text) {
    if (node.textContent !== text) node.textContent = text;
}

function _updateAgentRelease(card, run) {
    const editor = card.querySelector('.agent-release-text');
    const released = run?.released_result || '';
    if (!card.dataset.releaseInitialized) {
        editor.value = released;
        card.dataset.releaseInitialized = '1';
    } else if (!editor.value.trim() && released && run?.release_source) {
        editor.value = released;
    }
    const text = editor.value.trim();
    _agentSetText(card.querySelector('.agent-release-source-text'), run?.result?.text || 'This run has no text result to load. You can still write a handoff below.');
    const pending = !!card.dataset.releasing;
    const changed = text !== released;
    const button = card.querySelector('[data-agent-release]');
    button.disabled = pending || !text || !changed;
    _agentSetText(button, pending ? 'Sharing…' : released ? 'Share update and continue parent' : 'Share and continue parent');
    const releaseOnlyBtn = card.querySelector('[data-agent-release-only]');
    if (releaseOnlyBtn) {
        releaseOnlyBtn.disabled = pending || !text || !changed;
        _agentSetText(releaseOnlyBtn, pending ? 'Releasing…' : 'Release without new turn');
    }
    card.querySelector('[data-agent-use-result]').disabled = pending || !run?.result?.text;
    editor.readOnly = pending;
    const banner = card.querySelector('.agent-airlock-scan-banner');
    if (banner) {
        const hygiene = _agentHygieneInfo(run);
        const hasAnyText = Boolean(editor.value.trim() || run?.result?.text);
        if (!hasAnyText) {
            banner.classList.add('hidden');
            banner.replaceChildren();
        } else {
            banner.classList.remove('hidden', 'is-clean', 'is-flagged');
            if (hygiene.clean) banner.classList.add('is-clean');
            else if (hygiene.flagged) banner.classList.add('is-flagged');
            const summarySpan = document.createElement('span');
            summarySpan.textContent = hygiene.clean
                ? 'Hygiene scan clean (no PII, secrets, external paths, or blocklist matches).'
                : hygiene.flagged
                    ? `Hygiene flagged (${hygiene.label}): ${hygiene.title}`
                    : 'Draft not scanned yet.';
            const scanBtn = document.createElement('button');
            scanBtn.type = 'button';
            scanBtn.className = 'agent-copy-id-btn';
            scanBtn.dataset.agentRedactDraft = run?.run_id || card.dataset.runId || '';
            scanBtn.textContent = hygiene.flagged ? 'Redact flagged spans' : 'Scan draft';
            banner.replaceChildren(summarySpan, scanBtn);
        }
    }
    _agentSetText(card.querySelector('.agent-release-count'), `${editor.value.length.toLocaleString()} / 32,000 characters`);
    _agentSetText(card.querySelector('.agent-release-preview'), text || 'Your handoff preview will appear here as you type.');
    _agentSetText(card.querySelector('.agent-released-text'), released);
    card.querySelector('.agent-released').classList.toggle('hidden', !released);
    const status = card.querySelector('.agent-release-status');
    status.classList.toggle('has-error', !!card.dataset.releaseError);
    _agentSetText(status, card.dataset.releaseError || (pending ? 'Sharing your handoff…' : released && !changed
        ? (run?.release_source === 'auto_guarded' ? 'Auto-released to parent (guarded · clean scan).'
            : run?.release_source === 'auto_trusted' ? 'Auto-released to parent (trusted local policy).'
            : 'Handoff released to parent.')
        : text ? 'Draft only. Click Share to send exactly the preview below.'
        : released ? 'Your previously shared handoff is unchanged. Write a new draft to update it.'
        : 'Nothing shared yet. Write a handoff or load the result to begin.'));
}

function _hasPendingAttentionRequests() {
    const allRuns = State.agentRuns || [];
    for (const run of allRuns) {
        for (const reqId of Object.keys(run._permissions || {})) {
            const notif = (typeof _notifications !== 'undefined' ? _notifications : []).find(n => n.type === 'permission' && n.requestId === reqId);
            if (!notif || !notif.resolved) return true;
        }
    }
    const notifs = typeof _notifications !== 'undefined' ? _notifications : [];
    const isSubagent = typeof _isSubagentNotification === 'function'
        ? _isSubagentNotification
        : (n => !!(n && (n.agentRunId || n.agent_run_id || String(n.runId || '').startsWith('agent:'))));
    return notifs.some(n => n.type === 'permission' && !n.resolved && isSubagent(n));
}

function _checkCloseAttentionPanel() {
    renderSubagentAttentionBar();
    window.syncBrowserTabState?.();
}
window._checkCloseAttentionPanel = _checkCloseAttentionPanel;

async function _buildReleaseContinuation(convId) {
    const cursor = State.loomCursor;
    const settings = {};
    _attachCCSettings(settings);
    const parentId = _activeQueueParentId() ?? _currentVisibleLeafId();
    const continuation = await _messageTopologyContract(parentId, 'continue', convId, cursor);
    continuation.client_request_id = globalThis.crypto?.randomUUID?.() || `handoff-${Date.now()}-${Math.random()}`;
    Object.assign(continuation, settings);
    return continuation;
}

function _applyReleasedRunLocally(runId, text, source = 'human') {
    const cleanId = String(runId || '');
    let foundInRuns = false;
    for (const item of (State.agentRuns || [])) {
        if (String(item.run_id) === cleanId) {
            foundInRuns = true;
            item.released_result = text;
            item.release_source = source;
            item.disclosure_state = 'released';
        }
    }
    if (!foundInRuns && _agentServerCounts) {
        _agentServerCounts.awaiting_release = Math.max(0, Number(_agentServerCounts.awaiting_release || 0) - 1);
    }
    _agentAirlockQueue = (_agentAirlockQueue || []).filter(item => String(item.run_id) !== cleanId);
}

function _applyDismissedRunsLocally(runIds, { dismissAll = false } = {}) {
    const now = Date.now() / 1000;
    const idSet = new Set((runIds || []).map(id => String(id)));
    const seenInRuns = new Set();
    for (const item of (State.agentRuns || [])) {
        const rid = String(item?.run_id || '');
        if ((dismissAll && _isAwaitingReleaseRun(item)) || idSet.has(rid)) {
            item.airlock_dismissed_at = now;
            seenInRuns.add(rid);
        }
    }
    if (dismissAll) {
        for (const item of (State.agentRuns || [])) {
            if (item && typeof item === 'object') item._countedAwaitingRelease = 0;
        }
        _agentAirlockQueue = [];
        if (_agentServerCounts) _agentServerCounts.awaiting_release = 0;
    } else {
        _agentAirlockQueue = (_agentAirlockQueue || []).filter(item => !idSet.has(String(item.run_id)));
        const offPageCount = [...idSet].filter(rid => !seenInRuns.has(rid)).length;
        if (_agentServerCounts && offPageCount > 0) {
            _agentServerCounts.awaiting_release = Math.max(
                0, Number(_agentServerCounts.awaiting_release || 0) - offPageCount,
            );
        }
    }
}

async function _performAirlockDismiss({ runIds = [], dismissAll = false } = {}) {
    const convId = State.currentConvId;
    if (!convId || (!dismissAll && !runIds.length)) return;
    const payload = dismissAll ? { all: true } : { run_ids: runIds };
    const res = await API.post(`/api/conversations/${convId}/airlock/dismiss`, payload);
    const dismissedIds = Array.isArray(res?.dismissed_ids) ? res.dismissed_ids : [];
    _applyDismissedRunsLocally(dismissedIds.length ? dismissedIds : runIds, { dismissAll });
    renderAgentActivity();
    if (dismissAll || dismissedIds.length > 1) {
        showToast(`Dismissed ${dismissedIds.length || runIds.length} airlock notice(s). Cards remain available below.`, 'info');
    }
}

async function _performAgentRelease(run, { text, withContinuation = false } = {}) {
    const runId = String(run?.run_id || '');
    if (!runId) return null;
    const bodyText = String(text ?? run?.result?.text ?? '').trim();
    if (!bodyText) {
        showToast('Enter the handoff to release.', 'error');
        return null;
    }
    const convId = State.currentConvId;
    const branchSeq = State._branchSwitchSeq;
    const payload = { text: bodyText.slice(0, 32000) };
    let continuation = null;
    if (withContinuation) {
        continuation = await _buildReleaseContinuation(convId);
        payload.continuation = continuation;
    }
    const response = await API.post(`/api/agent-runs/${encodeURIComponent(runId)}/release`, payload);
    _applyReleasedRunLocally(runId, payload.text, response?.release_source || 'human');
    if (withContinuation && _sameConvId(convId, State.currentConvId) && branchSeq === State._branchSwitchSeq && response?.message) {
        if (State.loomCursor?.cursor_id === continuation.cursor_id
            && State.loomCursor?.revision === continuation.cursor_revision) {
            _acceptMessageCursor(response.message, convId);
        }
        await loadMessages(convId, { preserveView: true });
    }
    showToast(
        withContinuation
            ? (response?.message?.queued ? 'Handoff shared. Parent turn queued.' : 'Handoff shared. Parent turn started.')
            : 'Handoff released to waiting parent.',
        'success',
    );
    renderAgentActivity();
    return response;
}

async function _performAgentRedactAndRelease(run) {
    const runId = String(run?.run_id || '');
    if (!runId) return;
    const res = await API.post(`/api/agent-runs/${encodeURIComponent(runId)}/scan`, {});
    if (run && res?.scan) run.airlock_scan = res.scan;
    const redacted = String(res?.redacted_text || '').trim();
    if (!res?.redacted_clean || !redacted) {
        await openAgentRun(runId);
        const card = [...document.querySelectorAll('.agent-run-card')].find(el => el.dataset.runId === runId);
        const rel = card?.querySelector('.agent-release');
        const ed = card?.querySelector('.agent-release-text');
        if (rel) rel.open = true;
        if (ed && redacted) ed.value = redacted.slice(0, 32000);
        if (card) _updateAgentRelease(card, run);
        ed?.focus();
        showToast(
            !redacted
                ? 'Redacted draft is empty; review and edit manually.'
                : 'Automatic redaction could not clear every finding; review and edit manually.',
            'info',
        );
        return;
    }
    await _performAgentRelease(run, { text: redacted, withContinuation: false });
}

async function _performAirlockBatchApproveClean(runIds) {
    const convId = State.currentConvId;
    if (!convId || !runIds.length) return;
    const res = await API.post(`/api/conversations/${convId}/airlock/release-batch`, {
        run_ids: runIds,
        only_clean: true,
    });
    const released = Array.isArray(res?.released_ids) ? res.released_ids : [];
    for (const rid of released) {
        const match = (State.agentRuns || []).find(r => String(r.run_id) === String(rid))
            || (_agentAirlockQueue || []).find(r => String(r.run_id) === String(rid));
        const txt = String(match?.result?.text || '').trim() || '[released]';
        _applyReleasedRunLocally(rid, txt, 'human');
    }
    renderAgentActivity();
    const skippedCount = Array.isArray(res?.skipped) ? res.skipped.length : 0;
    showToast(
        skippedCount
            ? `Released ${released.length} clean handoff(s); ${skippedCount} held for review.`
            : `Released ${released.length} clean handoff(s).`,
        'success',
    );
}

function _renderAgentAirlockRows(container, runs, { showOpenInAgents = false } = {}) {
    if (!container) return;
    if (!runs.length) {
        container.classList.add('hidden');
        container.replaceChildren();
        delete container.dataset.airlockSig;
        return;
    }
    const sig = `${showOpenInAgents ? 'd' : 'q'}:${runs.map(r => `${r.run_id}:${r.airlock_scan?.finding_count ?? 'u'}:${r.released_result ? 1 : 0}:${r.airlock_dismissed_at ? 1 : 0}`).join('|')}`;
    if (container.dataset.airlockSig === sig) {
        container.classList.remove('hidden');
        return;
    }
    delete container.dataset.signature;
    container.dataset.airlockSig = sig;
    container.classList.remove('hidden');

    const head = document.createElement('div');
    head.className = 'agent-airlock-queue-head';
    const title = document.createElement('strong');
    title.className = 'agent-airlock-queue-title';
    title.textContent = `Private handoffs awaiting release (${runs.length})`;
    head.appendChild(title);

    const cleanRunnable = runs.filter(r => r.airlock_scan?.clean && String(r.result?.text || '').trim());
    if (cleanRunnable.length >= 2 || runs.length >= 2) {
        const headActions = document.createElement('div');
        headActions.className = 'agent-airlock-head-actions';
        if (cleanRunnable.length >= 2) {
            const approveAllBtn = document.createElement('button');
            approveAllBtn.type = 'button';
            approveAllBtn.className = 'agent-airlock-approve-all';
            approveAllBtn.dataset.airlockApproveClean = cleanRunnable.map(r => String(r.run_id)).join(',');
            approveAllBtn.textContent = `Approve all clean (${cleanRunnable.length})`;
            headActions.appendChild(approveAllBtn);
        }
        if (runs.length >= 2) {
            const dismissAllBtn = document.createElement('button');
            dismissAllBtn.type = 'button';
            dismissAllBtn.className = 'agent-airlock-dismiss-all';
            dismissAllBtn.dataset.airlockDismissAll = showOpenInAgents ? 'drawer' : 'all';
            dismissAllBtn.dataset.airlockDismissIds = runs.map(r => String(r.run_id)).join(',');
            dismissAllBtn.textContent = 'Dismiss all';
            dismissAllBtn.title = 'Hide awaiting airlock notices; manual release stays available inside each run card';
            headActions.appendChild(dismissAllBtn);
        }
        head.appendChild(headActions);
    }

    const fragment = document.createDocumentFragment();
    fragment.appendChild(head);
    for (const run of runs) {
        const rid = String(run.run_id || '');
        const item = document.createElement('div');
        item.className = 'agent-airlock-item';
        item.dataset.airlockRunId = rid;

        const rowHead = document.createElement('div');
        rowHead.className = 'agent-airlock-item-head';
        const idCode = document.createElement('code');
        idCode.className = 'agent-run-id';
        idCode.textContent = _agentShortRunId(rid);
        idCode.title = `Run ID / Job: ${rid}`;
        const taskSpan = document.createElement('span');
        taskSpan.className = 'agent-airlock-item-task';
        const taskLine = String(run.task || '(untitled task)').split('\n')[0].trim();
        taskSpan.textContent = taskLine;
        taskSpan.title = taskLine;
        const hygiene = _agentHygieneInfo(run);
        const pill = document.createElement('span');
        pill.className = `agent-hygiene-pill ${hygiene.clean ? 'is-clean' : 'is-flagged'}`;
        pill.textContent = hygiene.label;
        pill.title = hygiene.title;
        rowHead.append(idCode, taskSpan, pill);
        item.appendChild(rowHead);

        const rawResult = String(run.result?.text || '').trim();
        const preview = document.createElement('div');
        preview.className = 'agent-airlock-item-preview';
        preview.textContent = rawResult
            ? rawResult.slice(0, 260)
            : 'No final text output (open card to write a custom handoff).';
        item.appendChild(preview);

        const actions = document.createElement('div');
        actions.className = 'agent-airlock-actions';

        const approveCont = document.createElement('button');
        approveCont.type = 'button';
        approveCont.className = 'is-primary';
        approveCont.dataset.airlockApproveContinue = rid;
        approveCont.textContent = 'Approve & continue';
        approveCont.disabled = !rawResult;
        actions.appendChild(approveCont);

        const releaseOnly = document.createElement('button');
        releaseOnly.type = 'button';
        releaseOnly.dataset.airlockReleaseOnly = rid;
        releaseOnly.textContent = 'Release only';
        releaseOnly.title = 'Share with waiting parent tools without starting a new user turn';
        releaseOnly.disabled = !rawResult;
        actions.appendChild(releaseOnly);

        if (hygiene.flagged && rawResult) {
            const redactBtn = document.createElement('button');
            redactBtn.type = 'button';
            redactBtn.className = 'is-warn';
            redactBtn.dataset.airlockRedactRelease = rid;
            redactBtn.textContent = 'Redact & release';
            actions.appendChild(redactBtn);
        }

        const editBtn = document.createElement('button');
        editBtn.type = 'button';
        editBtn.dataset.airlockEdit = rid;
        editBtn.textContent = showOpenInAgents ? 'Open' : 'Edit';
        actions.appendChild(editBtn);

        const dismissBtn = document.createElement('button');
        dismissBtn.type = 'button';
        dismissBtn.className = 'is-dismiss';
        dismissBtn.dataset.airlockDismiss = rid;
        dismissBtn.title = 'Hide from airlock queue; manual release stays available in this run card';
        dismissBtn.textContent = 'Dismiss';
        actions.appendChild(dismissBtn);

        item.appendChild(actions);
        fragment.appendChild(item);
    }
    container.replaceChildren(fragment);
}

async function _handleAirlockQueueClick(event) {
    const batchBtn = event.target.closest('[data-airlock-approve-clean]');
    if (batchBtn) {
        event.preventDefault();
        if (batchBtn.disabled || batchBtn.dataset.releasing === '1') return;
        const ids = String(batchBtn.dataset.airlockApproveClean || '').split(',').filter(Boolean);
        batchBtn.disabled = true;
        batchBtn.dataset.releasing = '1';
        try {
            await _performAirlockBatchApproveClean(ids);
        } catch (err) {
            showToast(err.detail || err.message || 'Could not approve clean handoffs', 'error');
        } finally {
            if (batchBtn.isConnected) {
                batchBtn.disabled = false;
                delete batchBtn.dataset.releasing;
            }
        }
        return;
    }
    const dismissAllBtn = event.target.closest('[data-airlock-dismiss-all]');
    if (dismissAllBtn) {
        event.preventDefault();
        if (dismissAllBtn.disabled || dismissAllBtn.dataset.releasing === '1') return;
        const scope = dismissAllBtn.dataset.airlockDismissAll;
        const ids = String(dismissAllBtn.dataset.airlockDismissIds || '').split(',').filter(Boolean);
        dismissAllBtn.disabled = true;
        dismissAllBtn.dataset.releasing = '1';
        try {
            if (scope === 'drawer') await _performAirlockDismiss({ runIds: ids, dismissAll: false });
            else await _performAirlockDismiss({ dismissAll: true });
        } catch (err) {
            showToast(err.detail || err.message || 'Could not dismiss airlock items', 'error');
        } finally {
            if (dismissAllBtn.isConnected) {
                dismissAllBtn.disabled = false;
                delete dismissAllBtn.dataset.releasing;
            }
        }
        return;
    }
    const approveCont = event.target.closest('[data-airlock-approve-continue]');
    const releaseOnly = event.target.closest('[data-airlock-release-only]');
    const redactBtn = event.target.closest('[data-airlock-redact-release]');
    const editBtn = event.target.closest('[data-airlock-edit]');
    const dismissBtn = event.target.closest('[data-airlock-dismiss]');
    const btn = approveCont || releaseOnly || redactBtn || editBtn || dismissBtn;
    if (!btn) return;
    event.preventDefault();
    const runId = btn.dataset.airlockApproveContinue
        || btn.dataset.airlockReleaseOnly
        || btn.dataset.airlockRedactRelease
        || btn.dataset.airlockEdit
        || btn.dataset.airlockDismiss;
    const run = _effectiveAgentAirlockQueue().find(r => String(r.run_id) === String(runId))
        || (State.agentRuns || []).find(r => String(r.run_id) === String(runId));
    if (editBtn) {
        const opened = await openAgentRun(runId);
        if (opened) {
            const card = [...document.querySelectorAll('.agent-run-card')].find(el => el.dataset.runId === String(runId));
            const rel = card?.querySelector('.agent-release');
            if (rel) {
                rel.open = true;
                const ed = card.querySelector('.agent-release-text');
                if (ed && !ed.value.trim() && run?.result?.text) {
                    ed.value = String(run.result.text).slice(0, 32000);
                    _updateAgentRelease(card, run);
                }
                ed?.focus();
            }
        }
        return;
    }
    const rowEl = btn.closest('.agent-airlock-item');
    if ((!run && !dismissBtn) || btn.disabled || rowEl?.dataset.releasing === '1') return;
    const rowBtns = [...(rowEl?.querySelectorAll('button') || [btn])];
    if (rowEl) rowEl.dataset.releasing = '1';
    for (const itemBtn of rowBtns) itemBtn.disabled = true;
    try {
        if (dismissBtn) await _performAirlockDismiss({ runIds: [String(runId)] });
        else if (redactBtn) await _performAgentRedactAndRelease(run);
        else if (releaseOnly) await _performAgentRelease(run, { withContinuation: false });
        else if (approveCont) await _performAgentRelease(run, { withContinuation: true });
    } catch (err) {
        showToast(err.detail || err.message || 'Could not release handoff', 'error');
    } finally {
        if (rowEl) delete rowEl.dataset.releasing;
        for (const itemBtn of rowBtns) {
            if (itemBtn.isConnected) itemBtn.disabled = false;
        }
    }
}

function _bindSubagentAttentionBar() {
    const bar = document.getElementById('subagent-attention-bar');
    const review = document.getElementById('subagent-attention-review');
    const dismissBtn = document.getElementById('subagent-attention-dismiss');
    const openAgents = document.getElementById('subagent-attention-open-agents');
    const drawer = document.getElementById('subagent-attention-drawer');
    if (!bar || !review || bar.dataset.bound) return;
    bar.dataset.bound = '1';
    review.addEventListener('click', () => {
        _subagentAttentionExpanded = !_subagentAttentionExpanded;
        renderSubagentAttentionBar();
    });
    dismissBtn?.addEventListener('click', async () => {
        const ids = _effectiveAgentAirlockQueue(State.agentRuns || [])
            .filter(_runMatchesVisibleBranch)
            .map(r => String(r.run_id));
        if (!ids.length || dismissBtn.disabled) return;
        dismissBtn.disabled = true;
        try {
            await _performAirlockDismiss({ runIds: ids });
        } catch (err) {
            showToast(err.detail || err.message || 'Could not dismiss airlock notice', 'error');
        } finally {
            if (dismissBtn.isConnected) dismissBtn.disabled = false;
        }
    });
    openAgents?.addEventListener('click', () => {
        _setAgentManagerOpen?.(true);
    });
    drawer?.addEventListener('click', _handleAirlockQueueClick);
}

function _collectSubagentAttentionItems(runs = State.agentRuns || []) {
    const items = [];
    const seen = new Set();
    const notifs = typeof _notifications !== 'undefined' ? _notifications : [];
    for (const run of runs) {
        for (const requestId of Object.keys(run._permissions || {})) {
            const notification = notifs.find(n => n.type === 'permission' && n.requestId === requestId);
            if (notification && !notification.resolved && !seen.has(requestId)) {
                seen.add(requestId);
                items.push({ run, requestId, notification, crossConv: false });
            }
        }
    }
    const isSubagent = typeof _isSubagentNotification === 'function'
        ? _isSubagentNotification
        : (n => !!(n && (n.agentRunId || n.agent_run_id || String(n.runId || '').startsWith('agent:'))));
    for (const notification of notifs) {
        if (notification.type !== 'permission' || notification.resolved || !isSubagent(notification)) continue;
        if (!notification.requestId || seen.has(notification.requestId)) continue;
        seen.add(notification.requestId);
        const run = typeof _subagentRunForNotification === 'function' ? _subagentRunForNotification(notification) : null;
        const crossConv = notification.convId != null && !_sameConvId(notification.convId, State.currentConvId);
        items.push({ run, requestId: notification.requestId, notification, crossConv });
    }
    return items;
}

function renderSubagentAttentionBar() {
    _bindSubagentAttentionBar();
    const bar = document.getElementById('subagent-attention-bar');
    const summary = document.getElementById('subagent-attention-summary');
    const review = document.getElementById('subagent-attention-review');
    const dismissBtn = document.getElementById('subagent-attention-dismiss');
    const openAgents = document.getElementById('subagent-attention-open-agents');
    const drawer = document.getElementById('subagent-attention-drawer');
    if (!bar || !summary || !review || !drawer) return;

    const panel = document.getElementById('agent-manager-panel');
    const panelOpen = !!panel && !panel.classList.contains('hidden');
    const allItems = _collectSubagentAttentionItems();
    const barItems = panelOpen ? allItems.filter(item => item.crossConv) : allItems;
    const awaitingAirlock = (!panelOpen && barItems.length === 0)
        ? _effectiveAgentAirlockQueue(State.agentRuns || []).filter(_runMatchesVisibleBranch)
        : [];

    if (!barItems.length && !awaitingAirlock.length) {
        _subagentAttentionExpanded = false;
        bar.classList.add('hidden');
        drawer.classList.add('hidden');
        dismissBtn?.classList.add('hidden');
        review.setAttribute('aria-expanded', 'false');
        delete drawer.dataset.airlockSig;
        _fillAttention(drawer, [], 0, { hideSourceBadge: true });
        return;
    }

    if (!barItems.length && awaitingAirlock.length > 0) {
        bar.classList.remove('hidden');
        dismissBtn?.classList.remove('hidden');
        if (awaitingAirlock.length === 1) {
            const snippet = awaitingAirlock[0]?.task
                ? String(awaitingAirlock[0].task).split('\n')[0].trim().slice(0, 56)
                : '';
            _agentSetText(
                summary,
                snippet ? `Private handoff ready: "${snippet}"` : '1 private handoff ready to review',
            );
        } else {
            _agentSetText(summary, `${awaitingAirlock.length} private handoffs awaiting release`);
        }
        summary.title = summary.textContent;
        openAgents?.classList.remove('hidden');
        review.setAttribute('aria-expanded', String(_subagentAttentionExpanded));
        _agentSetText(review, _subagentAttentionExpanded ? 'Hide' : 'Review');
        if (_subagentAttentionExpanded) {
            _renderAgentAirlockRows(drawer, awaitingAirlock, { showOpenInAgents: true });
        } else {
            drawer.classList.add('hidden');
            drawer.replaceChildren();
            delete drawer.dataset.airlockSig;
        }
        return;
    }

    dismissBtn?.classList.add('hidden');

    delete drawer.dataset.airlockSig;
    bar.classList.remove('hidden');
    if (barItems.length === 1) {
        const { run, notification, crossConv } = barItems[0];
        const toolName = notification.toolName || 'tool';
        if (crossConv) {
            const convTitle = typeof _convTitleForNotification === 'function'
                ? _convTitleForNotification(notification)
                : `Conversation #${notification.convId}`;
            _agentSetText(summary, `Subagent needs ${toolName} approval in "${convTitle}"`);
        } else {
            // Tool first: a long task name is what the fixed-width pill truncates.
            const taskSnippet = run?.task ? run.task.split('\n')[0].trim().slice(0, 64) : '';
            _agentSetText(summary, taskSnippet
                ? `Subagent needs ${toolName} approval: "${taskSnippet}"`
                : `Subagent needs ${toolName} approval`);
        }
    } else {
        const tools = [...new Set(barItems.map(item => item.notification.toolName || 'tool'))].slice(0, 2).join(', ');
        _agentSetText(summary, `${barItems.length} subagents need approval (${tools})`);
    }
    // The pill has a fixed width, so a long summary is truncated; hover shows all of it.
    summary.title = summary.textContent;
    openAgents?.classList.toggle('hidden', panelOpen || !barItems.some(item => !item.crossConv));
    review.setAttribute('aria-expanded', String(_subagentAttentionExpanded));
    _agentSetText(review, _subagentAttentionExpanded ? 'Hide' : 'Review');
    drawer.classList.toggle('hidden', !_subagentAttentionExpanded);
    if (_subagentAttentionExpanded) {
        _fillAttention(drawer, barItems, barItems.length, { hideSourceBadge: true });
    } else {
        _fillAttention(drawer, [], 0, { hideSourceBadge: true });
    }
}
window.renderSubagentAttentionBar = renderSubagentAttentionBar;

// Pending permission requests from every run, in one section at the top of the
// panel. Subagent notifications never render in an inline window inside the composer.
function renderAgentAttention(runs) {
    const section = document.getElementById('agent-attention');
    const list = document.getElementById('agent-attention-list');
    const strip = document.getElementById('agent-attention-strip');
    if (strip) {
        strip.replaceChildren();
        strip.classList.add('hidden');
    }
    if (!section || !list) return;
    const items = [];
    for (const run of runs) {
        for (const requestId of Object.keys(run._permissions || {})) {
            const notification = _notifications.find(n => n.type === 'permission' && n.requestId === requestId);
            if (notification && !notification.resolved) items.push({ run, requestId, notification });
        }
    }
    const panel = document.getElementById('agent-manager-panel');
    const panelOpen = !!panel && !panel.classList.contains('hidden');
    section.classList.toggle('hidden', !panelOpen || items.length === 0);
    _fillAttention(list, panelOpen ? items : [], items.length, { hideSourceBadge: true });
    _syncAttentionStrip();
    renderSubagentAttentionBar();
}

// Rebuild a container only when its requests change, so a note being typed into a
// prompt is not replaced by an unrelated refresh. Each row is the same permission
// item, so its Allow and Deny buttons work wherever it is shown.
function _fillAttention(container, items, limit = items.length, options = {}) {
    const shown = items.slice(0, limit);
    const signature = `${shown.map(item => item.requestId).join('|')}#${items.length}`;
    if (container.dataset.signature === signature) return;
    container.dataset.signature = signature;
    const rows = shown.map(({ run, requestId, notification, crossConv }) => {
        const row = document.createElement('div');
        row.className = 'agent-attention-item';
        row.dataset.requestId = requestId;
        const header = document.createElement('div');
        header.className = 'agent-attention-item-head';
        const task = document.createElement('div');
        task.className = 'agent-attention-task';
        const convLabel = crossConv && typeof _convTitleForNotification === 'function'
            ? _convTitleForNotification(notification)
            : '';
        const taskLabel = (run?.task || (convLabel ? `From ${convLabel}` : '(untitled task)')).split('\n')[0].slice(0, 120);
        task.textContent = convLabel && run?.task ? `${convLabel} · ${taskLabel}` : taskLabel;
        header.append(task);
        if (crossConv && notification.convId != null && typeof _navigateToActivityBranch === 'function') {
            const openBtn = document.createElement('button');
            openBtn.type = 'button';
            openBtn.className = 'agent-attention-open-conv';
            openBtn.textContent = 'Open';
            openBtn.title = 'Switch to this conversation';
            openBtn.addEventListener('click', () => {
                void _navigateToActivityBranch(notification.convId, notification.draftMsgId || notification.parentId);
            });
            header.append(openBtn);
        }
        row.append(header, _renderPermissionNotifItem(notification, { ...options, hideSubagentContext: true }));
        return row;
    });
    if (items.length > limit) {
        const more = document.createElement('button');
        more.type = 'button';
        more.className = 'agent-attention-more';
        more.textContent = `Open ${items.length - limit} more in Subagents`;
        more.addEventListener('click', () => document.getElementById('agent-dock-attention')?.click());
        rows.push(more);
    }
    container.replaceChildren(...rows);
}

// Subagent notifications always render above the composer in the agent panel.
function _syncAttentionStrip() {
    const strip = document.getElementById('agent-attention-strip');
    if (!strip) return;
    strip.replaceChildren();
    strip.classList.add('hidden');
}

function _createAgentCard(runId) {
    const details = document.createElement('details');
    details.className = 'agent-run-card';
    details.dataset.runId = runId;
    // Static skeleton only; all provider/task content is assigned as text or sanitized Markdown.
    details.innerHTML = `<summary><span class="agent-summary-row1"><span class="agent-status"></span><span class="agent-task"></span><span class="agent-elapsed"></span></span><span class="agent-summary-row2"><code class="agent-run-id"></code><span class="agent-sensitive-pill hidden"></span><span class="agent-disclosure-pill hidden"></span><span class="agent-model-pill"></span></span></summary>
        <div class="agent-run-details"><div class="agent-identity-bar"><span>ID: <code class="agent-full-id"></code></span><button type="button" class="agent-copy-id-btn" data-agent-copy-id="">Copy ID</button><span class="agent-parent-id hidden"></span><span class="agent-model-view-state hidden"></span></div><div class="agent-meta"></div>
        <div class="agent-live-phase hidden" role="status"></div>
        <details class="agent-tools-details hidden"><summary class="agent-tools-summary">Tools</summary><div class="agent-tools-list"></div></details>
        <details class="agent-thinking-details hidden"><summary>Thinking</summary><pre class="agent-thinking-text"></pre></details>
        <details class="agent-task-details"><summary>Full task and inputs</summary><pre class="agent-full-task"></pre></details>
        <details class="agent-result-details hidden"><summary>Full result</summary><div class="agent-full-result markdown-body"></div></details>
        <details class="agent-release hidden"><summary>Release a handoff to the parent</summary>
        <div class="agent-release-body"><div class="agent-airlock-scan-banner hidden" role="status"></div><p class="agent-release-intro">Choose what the parent agent receives. You can share the result as written, or write a shorter handoff.</p>
        <div class="agent-release-step"><strong>1. Review the private result</strong><details class="agent-release-source"><summary>Read the local agent’s result</summary><pre class="agent-release-source-text"></pre></details><button type="button" data-agent-use-result>Load result into draft</button><span class="agent-release-hint">Copies text into the editor. Nothing is sent.</span></div>
        <div class="agent-release-step"><label class="agent-release-label"><strong>2. Edit your handoff</strong><textarea class="agent-release-text" rows="9" maxlength="32000" aria-label="Handoff to release" placeholder="Write the findings, completion evidence, or instructions you want the parent agent to receive…"></textarea></label><span class="agent-release-count"></span></div>
        <div class="agent-release-step"><strong>3. Preview and continue</strong><p>Share &amp; continue starts the parent’s next turn with this handoff. Release without new turn unblocks waiting parent tools only.</p><pre class="agent-release-preview"></pre><div class="agent-release-submit-row"><button type="button" class="agent-release-submit" data-agent-release>Share and continue parent</button><button type="button" data-agent-release-only>Release without new turn</button></div><p class="agent-release-status" role="status" aria-live="polite"></p></div>
        <details class="agent-released hidden"><summary>Currently shared with parent</summary><pre class="agent-released-text"></pre></details>
        <p class="agent-release-hint">Raw logs and other private output remain in this run. Sharing sends only your preview and starts the parent’s next turn. You do not need to send a separate “released” message.</p></div></details>
        <p class="agent-review-notice hidden" role="status"></p>
        <div class="agent-error hidden"></div><pre class="agent-compactions hidden"></pre><pre class="agent-output hidden"></pre>
        <div class="agent-run-actions"><button type="button" data-agent-cancel>Cancel</button>
        <button type="button" data-agent-resume>Resume</button><button type="button" data-agent-permission>Review request</button></div></div>`;
    details.querySelector('[data-agent-cancel]').dataset.agentCancel = runId;
    details.querySelector('[data-agent-resume]').dataset.agentResume = runId;
    details.querySelector('[data-agent-permission]').dataset.agentPermission = runId;
    return details;
}

function _applyAgentEventToRun(run, data) {
    if (!run) return;
    const kind = data.event_kind || data.type || '';
    // Approval UUIDs, not stream sequence numbers, identify permission state.
    // Bridge events and persisted child output have independent sequencers.
    if (!data._historical && (kind === 'permission_request' || kind === 'permission_resolved')) {
        if (!data.request_id) return;
        run._permissions = run._permissions || {};
        run._resolvedPermissions = run._resolvedPermissions || new Set();
        if (kind === 'permission_resolved') {
            run._resolvedPermissions.add(data.request_id);
            delete run._permissions[data.request_id];
        } else if (!run._resolvedPermissions.has(data.request_id)) {
            run._permissions[data.request_id] = data;
        }
        run._permissionPending = Object.keys(run._permissions).length > 0;
        return;
    }
    const sequence = Number(data.sequence || 0);
    if (sequence && sequence <= Number(run._lastSequence || 0)) return;
    run._replayTarget = Math.max(Number(run._replayTarget || 0), sequence);
    if (sequence > Number(run._lastSequence || 0) + 1) {
        run._pendingEvents = run._pendingEvents || new Map();
        // Bound memory while reconnect catches up; overflow is still in SQLite.
        if (run._pendingEvents.size < 512) run._pendingEvents.set(sequence, data);
        if (kind.startsWith('agent_')) _applyAgentPayload(run, data, false);
        return;
    }
    if (sequence) run._lastSequence = sequence;
    run._pendingEvents?.delete(sequence);
    _applyAgentPayload(run, data);
    while (run._pendingEvents?.has(Number(run._lastSequence || 0) + 1)) {
        const next = Number(run._lastSequence || 0) + 1;
        const pending = run._pendingEvents.get(next);
        run._pendingEvents.delete(next);
        run._lastSequence = next;
        _applyAgentPayload(run, pending);
    }
}

function _applyAgentPayload(run, data, includeOutput = true) {
    const kind = data.event_kind || data.type || '';
    const sequence = Number(data.sequence || 0);
    if (kind.startsWith('agent_')) {
        if (sequence && sequence <= Number(run._statusSequence || 0)) return;
        if (sequence) run._statusSequence = sequence;
        // Explicit teardown evidence, never infer process exit merely from a
        // failure label. Older events without this field retain their PID.
        if (Object.prototype.hasOwnProperty.call(data, 'pid')) run.pid = data.pid;
        if (Object.prototype.hasOwnProperty.call(data, 'cancel_requested')) run.cancel_requested = data.cancel_requested;
        if (Object.prototype.hasOwnProperty.call(data, 'failure_kind')) run.failure_kind = data.failure_kind;
        if (['agent_completed', 'agent_failed', 'agent_paused'].includes(kind)) {
            if (data.result) run.result = data.result;
            if (Object.prototype.hasOwnProperty.call(data, 'error')) run.error = data.error;
        }
    }
    if (kind === 'agent_queued') {
        run.status = 'queued';
        run._currentTool = '';
        run._phase = '';
        if (data.task) run.task = data.task;
    } else if (kind === 'agent_waiting') {
        run.queue_reason = data.queue_reason;
    } else if (kind === 'agent_started') {
        run.status = 'running';
        delete run._outputTokens;
        delete run._inputTokens;
        run._currentTool = '';
        run._phase = '';
        run._statusText = '';
        run._tools = [];
        run._toolIndex = new Map();
        run._thinking = '';
        if (data.started_at != null) run.started_at = data.started_at;
        run.queue_reason = null;
        if (data.task) run.task = data.task;
    } else if (kind === 'agent_completed') {
        run.status = data.status || 'completed';
        if (data.disclosure_state) run.disclosure_state = data.disclosure_state;
        if (Object.prototype.hasOwnProperty.call(data, 'release_source')) run.release_source = data.release_source;
        run._currentTool = '';
        run._phase = '';
        if (data.result) run.result = data.result;
    }
    else if (kind === 'agent_released') {
        run.disclosure_state = data.disclosure_state || 'released';
        if (data.release_source) run.release_source = data.release_source;
        if (typeof data.released_result === 'string') run.released_result = data.released_result;
        _agentAirlockQueue = (_agentAirlockQueue || []).filter(item => String(item.run_id) !== String(run.run_id));
    }
    else if (kind === 'agent_cancelled') { run.status = 'cancelled'; run._currentTool = ''; run._phase = ''; }
    else if (kind === 'agent_paused') { run.status = 'paused'; run._currentTool = ''; run._phase = ''; }
    else if (kind === 'agent_failed') { run.status = 'failed'; run.error = data.error || ''; run._currentTool = ''; run._phase = ''; }
    else if (kind === 'agent_stop_failed') { run.status = 'cancel_requested'; run.error = data.error || ''; run._currentTool = ''; run._phase = ''; }
    else if (kind === 'agent_launch_info') {
        for (const key of ['effective_harness', 'effective_model', 'requested_harness', 'requested_model', 'profile']) {
            if (data[key] != null) run[key] = data[key];
        }
    } else if (kind === 'usage') {
        if (Number.isFinite(data.output_tokens)) run._outputTokens = Math.max(0, data.output_tokens);
        if (Number.isFinite(data.input_tokens)) run._inputTokens = Math.max(0, data.input_tokens);
    } else if (includeOutput && kind === 'status') {
        run._statusText = String(data.text || data.message || '').slice(0, 180);
    } else if (includeOutput && kind === 'tool_start') {
        run._tools = run._tools || [];
        run._toolIndex = run._toolIndex || new Map();
        const tid = String(data.tool_id || `tool-${run._tools.length + 1}`);
        let entry = run._toolIndex.get(tid);
        if (!entry) {
            entry = { id: tid, name: String(data.name || 'tool'), args: '', status: 'running', output: '', isError: false };
            run._tools.push(entry);
            run._toolIndex.set(tid, entry);
            while (run._tools.length > 60) {
                const removed = run._tools.shift();
                if (removed) run._toolIndex.delete(removed.id);
            }
        }
        run._currentTool = entry.name;
        run._phase = '';
    } else if (includeOutput && (kind === 'tool_input_delta' || kind === 'tool_input_chunk')) {
        const tid = String(data.tool_id || '');
        const entry = (tid && run._toolIndex?.get(tid)) || run._tools?.at(-1);
        const chunk = data.json ?? data.text ?? data.content ?? '';
        if (entry && chunk && entry.args.length < 2000) {
            entry.args = `${entry.args}${chunk}`.slice(0, 2000);
        }
    } else if (includeOutput && kind === 'tool_result') {
        const tid = String(data.tool_id || '');
        const entry = (tid && run._toolIndex?.get(tid)) || [...(run._tools || [])].reverse().find(t => t.status === 'running');
        if (entry) {
            entry.status = data.is_error ? 'error' : 'done';
            entry.isError = !!data.is_error;
            if (data.content != null) entry.output = String(data.content).slice(0, 1200);
            if (run._currentTool === entry.name) run._currentTool = '';
        }
    } else if (includeOutput && (kind === 'thinking_delta' || kind === 'thinking_chunk')) {
        const chunk = data.text || data.content || '';
        if (chunk) {
            run._thinking = `${run._thinking || ''}${chunk}`.slice(-4000);
            run._phase = 'Thinking…';
        }
    } else if (includeOutput && kind === 'compact_boundary') {
        run._compactions = run._compactions || [];
        run._compactions.push(normalizeCompactHeader(data.text || '[context compacted]'));
    } else if (includeOutput && (kind === 'stream_chunk' || kind === 'text_delta')) {
        run.last_output = `${run.last_output || ''}${data.content || data.text || ''}`.slice(-_AGENT_OUTPUT_TAIL_CHARS);
        run._phase = '';
    }
}

function _desktopPermissionNotice(data) {
    // A child can ask while another conversation is open or the tab is hidden.
    // The dock never auto-opens, so without this the request is silent until
    // the bridge times out and the child fails.
    if (!document.hidden) return;
    if (typeof Notification === 'undefined' || Notification.permission !== 'granted') return;
    try {
        new Notification('Loom — a child agent needs approval', {
            body: `${data.tool_name || 'Tool request'} (child run)`,
            tag: `loom-child-permission-${data.request_id || ''}`,
        });
    } catch (_) { /* never block the prompt on a notification failure */ }
}

async function _syncSingleAgentAirlockState(run) {
    const runId = String(run?.run_id || '');
    if (!runId || run._syncingAirlockRun) return;
    run._syncingAirlockRun = true;
    const epoch = _agentViewEpoch;
    try {
        const fresh = await API.get(`/api/agent-runs/${encodeURIComponent(runId)}`);
        if (!fresh || epoch !== _agentViewEpoch || !_sameConvId(fresh.conversation_id, State.currentConvId)) return;
        Object.assign(run, fresh);
        if (run.released_result) {
            _agentAirlockQueue = (_agentAirlockQueue || []).filter(item => String(item.run_id) !== runId);
        }
        _scheduleAgentRender(true);
    } catch (_) {
    } finally {
        run._syncingAirlockRun = false;
    }
}

function _handleAgentEvent(data) {
    const kind = data.event_kind || data.type;
    if (kind === 'agent_event_batch') {
        for (const item of (data.events || [])) {
            if (item.run_id === data.run_id && item.conv_id === data.conv_id) _handleAgentEvent(item);
        }
        return;
    }
    const sameConv = !data.conv_id || _sameConvId(data.conv_id, State.currentConvId);
    if (kind === 'permission_request') {
        // Approvals surface even when another conversation is open: the dock
        // does not auto-open, so filtering by conversation hid the request.
        addPermissionNotification({ ...data, agent_run_id: data.agent_run_id || data.run_id });
        _desktopPermissionNotice(data);
        window.syncBrowserTabState?.();
        if (!sameConv) return;
    } else if (kind === 'permission_resolved') {
        resolvePermissionNotification(data.request_id, data.allowed, data.feedback || '', data.decision_source);
        if (!sameConv) return;
        _checkCloseAttentionPanel();
        window.syncBrowserTabState?.();
    } else if (!sameConv) {
        return;
    }
    const runId = String(data.run_id || '').replace(/^agent:/, '');
    const listed = (State.agentRuns || []).some(item => String(item.run_id) === runId);
    const run = _agentRunForEvent(data.run_id);
    if (!run) return;
    // An approval from a child this page has not listed (for example, one launched from this
    // page) gets only a placeholder run. Its status and subscription come from a list refresh,
    // so ask for one; the approval itself stays on the placeholder until then.
    if (kind === 'permission_request' && !listed) void refreshAgentRuns();
    _applyAgentEventToRun(run, data);
    if ((kind === 'agent_released' || (['agent_completed', 'agent_failed', 'agent_paused'].includes(kind)
            && Boolean(run.access?.sensitive || run.sensitive)))
        && (run.airlock_scan == null || data.disclosure_state === 'released' || kind === 'agent_released')) {
        void _syncSingleAgentAirlockState(run);
    }
    if (['agent_completed', 'agent_failed', 'agent_cancelled', 'agent_paused', 'agent_stop_failed'].includes(kind)
        && (!data.sequence || Number(data.sequence) >= Number(run._statusSequence || 0))
        && ['completed', 'failed', 'cancelled', 'paused', 'cancel_requested'].includes(run.status)) {
        for (const requestId of Object.keys(run._permissions || {})) {
            _applyAgentEventToRun(run, { type: 'permission_resolved', request_id: requestId });
            resolvePermissionNotification(requestId, false, 'Child run ended before a decision.', 'loom_lifecycle');
        }
        _checkCloseAttentionPanel();
        window.syncBrowserTabState?.();
    }
    if (Number(run._lastSequence || 0) < Number(run._replayTarget || 0)) void _replayAgentRun(run);
    _scheduleAgentRender(kind === 'permission_request' || kind === 'permission_resolved' || kind.startsWith('agent_'));
}
