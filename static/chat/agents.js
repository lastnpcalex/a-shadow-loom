/**
 * Loom — Loom-managed child agent activity
 *
 * Extracted verbatim from static/chat.js (formerly lines 1554-2293); classic script, globals preserved.
 * Responsibilities: Agent-run registry, manager popover, event replay, release handoff cards and dismissals.
 * Depends on: State, API, showToast; handleWSMessage (chat.js) routes agent events here
 */

const _ACTIVE_AGENT_RUN_STATUSES = new Set([
    'queued', 'needs_relaunch', 'launching', 'running', 'cancel_requested',
]);

function _agentManagerTarget() {
    const mode = String(State.currentConv?.mode || '').toLowerCase();
    if (mode === 'hermes' || mode === 'weave') return document.getElementById('weave-inline-controls');
    if (mode === 'dream') return document.getElementById('dream-inline-controls');
    if (['claude', 'local', 'codex', 'gemini', 'goose', 'umans', 'openrouter'].includes(mode)) {
        return document.getElementById('cc-inline-controls');
    }
    return null;
}

let _agentViewEpoch = 0;
let _agentRefreshJob = null;
let _agentRenderTimer = null;
let _agentRenderDirty = false;
let _agentFocusedRunId = null;

function resetAgentActivity() {
    _agentFocusedRunId = null;
    _agentViewEpoch++;
    _agentRefreshJob = null;
    clearTimeout(_agentRenderTimer);
    _agentRenderTimer = null;
    _agentRenderDirty = true;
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
    if (run.human_review_available === false && (run.sensitive || run.access?.sensitive)) return;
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
                if (!_agentRunIsCurrent(run, epoch)) return;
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
        } catch (err) {
            console.warn(`[Agent manager] event replay failed for ${run.run_id}`, err);
        }
    };
    run._replayJob = replay();
    try { await run._replayJob; }
    finally { run._replayJob = null; }
}

async function refreshAgentRuns() {
    if (!State.currentConvId) return;
    if (_agentRefreshJob) return _agentRefreshJob;
    const job = _refreshAgentRuns();
    _agentRefreshJob = job;
    try { await job; }
    finally { if (_agentRefreshJob === job) _agentRefreshJob = null; }
}

async function _refreshAgentRuns() {
    const requestedConv = State.currentConvId;
    const epoch = _agentViewEpoch;
    try {
        const [rows, dismissals] = await Promise.all([
            API.get(`/api/conversations/${requestedConv}/agent-runs`),
            API.get('/api/agent-notification-dismissals'),
        ]);
        for (const key of dismissals) _agentDismissals.add(key);
        if (epoch !== _agentViewEpoch || String(State.currentConvId) !== String(requestedConv)) return;
        const previous = new Map((State.agentRuns || []).map(run => [run.run_id, run]));
        if (!Array.isArray(rows)) return;
        const merged = rows.map(row => {
            const run = previous.get(row.run_id) || {};
            const newerState = Number(run._statusSequence || 0) > Number(row.event_sequence || 0)
                ? { status: run.status, result: run.result, error: run.error,
                    pid: run.pid, cancel_requested: run.cancel_requested, failure_kind: run.failure_kind } : {};
            Object.assign(run, row, newerState);
            run._statusSequence = Math.max(Number(run._statusSequence || 0), Number(row.event_sequence || 0));
            run._replayTarget = Math.max(Number(run._replayTarget || 0), Number(row.event_sequence || 0));
            // A completed result is already a full snapshot; don't replay its
            // entire token/tool history just to show a preview on a fresh page.
            if (!run._lastSequence && run.result?.text && !_ACTIVE_AGENT_RUN_STATUSES.has(run.status)) {
                run._lastSequence = Number(row.event_sequence || 0);
            }
            previous.delete(row.run_id);
            return run;
        });
        // A child may be announced while this HTTP snapshot is in flight.
        State.agentRuns = [...merged, ...previous.values()];
        const activeRuns = State.agentRuns.filter(run => (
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
        _scheduleAgentRender(true);
        // Replay terminal runs too: a child may have finished while the tab was
        // disconnected. Limit simultaneous history requests to two per page.
        const pending = State.agentRuns.filter(run => Number(run._lastSequence || 0) < Number(run._replayTarget || 0));
        for (let i = 0; i < pending.length; i += 2) {
            if (epoch !== _agentViewEpoch) return;
            await Promise.all(pending.slice(i, i + 2).map(_replayAgentRun));
        }
        if (epoch === _agentViewEpoch) _scheduleAgentRender(true);
    } catch (err) {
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

function _closeAgentManager() {
    const panel = document.getElementById('agent-manager-panel');
    const toggle = document.getElementById('btn-agent-manager');
    panel?.classList.add('hidden');
    toggle?.setAttribute('aria-expanded', 'false');
    document.getElementById('workspace-agents')?.setAttribute('aria-expanded', 'false');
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
async function clearAgentNotifications() {
    const keys = (State.agentRuns || []).filter(_agentHasNotification).map(_agentNotificationKey);
    try {
        const saved = await API.post('/api/agent-notification-dismissals', {keys});
        for (const key of saved) _agentDismissals.add(key);
    } catch (error) {
        showToast(error.detail || 'Could not save notification dismissals', 'error');
        return;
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

function _agentNeedsAttention(run) {
    return !!(Object.keys(run._permissions || {}).length || run._permissionPending
        || ['needs_relaunch', 'paused', 'blocked'].includes(run.status));
}

async function openAgentRun(runId) {
    const epoch = _agentViewEpoch;
    const targetId = String(runId || '').replace(/^agent:/, '');
    await refreshAgentRuns();
    if (epoch !== _agentViewEpoch) return false;
    if (!(State.agentRuns || []).some(run => String(run.run_id) === targetId)) {
        showToast('This child run is not available in the current conversation.', 'error');
        return false;
    }
    _agentFocusedRunId = targetId;
    renderAgentActivity();
    const panel = document.getElementById('agent-manager-panel');
    if (panel?.classList.contains('hidden')) document.getElementById('btn-agent-manager')?.click();
    renderAgentActivity();
    const card = [...document.querySelectorAll('.agent-run-card')].find(node => node.dataset.runId === targetId);
    if (!card) return false;
    card.open = true;
    card.scrollIntoView({block: 'nearest'});
    return true;
}

function _bindAgentManager() {
    const anchor = document.getElementById('agent-manager-anchor');
    const toggle = document.getElementById('btn-agent-manager');
    const panel = document.getElementById('agent-manager-panel');
    const close = document.getElementById('agent-manager-close');
    const refresh = document.getElementById('agent-activity-refresh');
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

    const setOpen = async opening => {
        panel.classList.toggle('hidden', !opening);
        toggle.setAttribute('aria-expanded', opening ? 'true' : 'false');
        document.getElementById('workspace-agents')?.setAttribute('aria-expanded', String(opening));
        if (opening) {
            if (State.currentView === 'chat') {
                workspaceSetOpen('right', false, false);
                if (isMobileDevice()) {
                    workspaceSetOpen('left', false, false);
                    setWorkspaceCanvasOpen(false);
                }
            }
            renderAgentActivity();
            if (typeof syncWorkspaceLayout === 'function') syncWorkspaceLayout();
            await refreshAgentRuns();
        } else if (typeof syncWorkspaceLayout === 'function') syncWorkspaceLayout();
    };
    toggle.addEventListener('click', () => setOpen(panel.classList.contains('hidden')));
    close?.addEventListener('click', _closeAgentManager);
    refresh?.addEventListener('click', refreshAgentRuns);
    document.getElementById('agent-dock-attention')?.addEventListener('click', async () => {
        await setOpen(true);
        renderAgentActivity();
        const waiting = list.querySelector('[data-status="permission"]') || list.querySelector('[data-needs-attention="true"]');
        if (waiting) {
            waiting.open = true;
            (waiting.querySelector('.agent-permissions > *') || waiting).scrollIntoView({block: 'nearest'});
        }
    });
    list.addEventListener('input', event => {
        if (!event.target.matches('.agent-release-text')) return;
        const card = event.target.closest('.agent-run-card');
        delete card.dataset.releaseError;
        _updateAgentRelease(card, (State.agentRuns || []).find(run => String(run.run_id) === card.dataset.runId));
    });
    list.addEventListener('click', async event => {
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
        const review = event.target.closest('[data-agent-permission]');
        if (review) {
            event.preventDefault();
            event.stopPropagation();
            const card = review.closest('.agent-run-card');
            card.open = true;
            card.querySelector('.agent-permissions')?.scrollIntoView({block: 'nearest'});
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
        if (State.currentView !== 'chat' && !panel.classList.contains('hidden') && !anchor.contains(event.target)) {
            _closeAgentManager();
        }
    });
    document.addEventListener('keydown', event => {
        if (event.key === 'Escape' && !panel.classList.contains('hidden')) _closeAgentManager();
    });
}

function renderAgentActivity() {
    if (document.hidden) { _agentRenderDirty = true; return; }
    _agentRenderDirty = false;
    const anchor = document.getElementById('agent-manager-anchor');
    const panel = document.getElementById('agent-manager-panel');
    const list = document.getElementById('agent-activity-list');
    const count = document.getElementById('agent-manager-count');
    if (!anchor || !panel || !list || !count) return;
    _bindAgentManager();

    const target = _agentManagerTarget();
    anchor.classList.toggle('hidden', !target);
    if (!target) {
        _closeAgentManager();
        return;
    }
    const placement = target;
    if (State.currentView === 'chat') {
        const canvas = placement.querySelector('#btn-canvas-toggle');
        if (anchor.parentElement !== placement || (canvas && anchor.nextElementSibling !== canvas)) placement.insertBefore(anchor, canvas);
    } else if (anchor.parentElement !== placement) placement.appendChild(anchor);

    const allRuns = State.agentRuns || [];
    const activeCount = allRuns.filter(run => _ACTIVE_AGENT_RUN_STATUSES.has(run.status || 'queued')).length;
    _agentSetText(count, String(activeCount));
    count.classList.toggle('hidden', activeCount === 0);
    count.title = `${activeCount} running or queued`;
    count.setAttribute('aria-label', count.title);
    const workspaceCount = document.getElementById('workspace-agent-count');
    if (workspaceCount) {
        _agentSetText(workspaceCount, String(activeCount));
        workspaceCount.classList.toggle('hidden', activeCount === 0);
    }
    anchor.classList.toggle('has-active-agents', activeCount > 0);
    const pendingCount = allRuns.reduce((sum, run) => sum + Object.keys(run._permissions || {}).length, 0);
    const finished = allRuns.filter(run => run.status === 'completed' && _agentHasNotification(run)).length;
    const failures = allRuns.filter(run => run.status === 'failed' && _agentHasNotification(run)).length;
    document.getElementById('agent-clear-notifications').disabled = finished + failures === 0;
    const status = document.getElementById('agent-dock-status');
    for (const [kind, total, label] of [['completed', finished, 'completed'], ['failed', failures, 'failed']]) {
        let badge = status.querySelector(`.agent-dock-${kind}`);
        if (!badge) {
            if (!status.querySelector('.agent-dock-badge')) status.replaceChildren();
            badge = document.createElement('span');
            badge.className = `agent-dock-badge agent-dock-${kind}`;
            status.appendChild(badge);
        }
        _agentSetText(badge, String(total));
        badge.classList.toggle('hidden', total === 0);
        badge.title = `${total} ${label}`;
        badge.setAttribute('aria-label', badge.title);
    }
    const attention = document.getElementById('agent-dock-attention');
    const attentionCount = allRuns.filter(_agentNeedsAttention).length;
    _agentSetText(attention, `! ${attentionCount}`);
    attention.title = `${attentionCount} agents need attention (${pendingCount} pending approvals)`;
    attention.setAttribute('aria-label', attention.title);
    attention.classList.toggle('hidden', !attentionCount);
    // A closed panel needs only the badge. Do not allocate/rebuild its cards.
    if (panel.classList.contains('hidden')) return;
    const runs = [...allRuns].sort((a, b) =>
        Number(_agentNeedsAttention(b)) - Number(_agentNeedsAttention(a)) ||
        Number(_ACTIVE_AGENT_RUN_STATUSES.has(b.status)) - Number(_ACTIVE_AGENT_RUN_STATUSES.has(a.status))
    ).filter((run, index) => index < 20 || _agentNeedsAttention(run) || String(run.run_id) === _agentFocusedRunId);
    const runMap = new Map(runs.map(run => [String(run.run_id), run]));
    const depthFor = (run, seen = new Set()) => {
        const runId = String(run.run_id || '');
        const parentId = String(run.parent_run_id || '').replace(/^agent:/, '');
        if (!parentId || parentId.startsWith('gen:') || seen.has(runId)) return 0;
        const parent = runMap.get(parentId);
        if (!parent) return 0;
        return Math.min(4, 1 + depthFor(parent, new Set([...seen, runId])));
    };
    for (const run of runs) run._depth = depthFor(run);
    if (list.dataset.conversationId !== String(State.currentConvId)) {
        list.replaceChildren();
        list.dataset.conversationId = String(State.currentConvId);
    }
    const oldCards = new Map([...list.querySelectorAll('.agent-run-card')].map(el => [el.dataset.runId, el]));
    const scrollTop = list.scrollTop;
    const top = list.getBoundingClientRect().top;
    const visibleCard = [...oldCards.values()].find(el => el.getBoundingClientRect().bottom > top);
    const visibleOffset = visibleCard ? visibleCard.getBoundingClientRect().top - top : 0;

    if (!runs.length) {
        if (!list.querySelector('.agent-manager-empty')) {
            const empty = document.createElement('div');
            empty.className = 'agent-manager-empty';
            empty.textContent = 'No Loom-managed subagents in this conversation.';
            list.replaceChildren(empty);
        }
        return;
    }
    list.querySelector('.agent-manager-empty')?.remove();

    for (const [index, run] of runs.entries()) {
        const statusName = run.status || 'queued';
        const displayStatus = run._permissionPending ? 'permission' : statusName;
        const details = oldCards.get(String(run.run_id)) || _createAgentCard(run.run_id);
        oldCards.delete(String(run.run_id));
        details.dataset.status = displayStatus;
        details.dataset.needsAttention = String(_agentNeedsAttention(run));
        details.style.setProperty('--agent-indent', `${Number(run._depth || 0) * 12}px`);
        _agentSetText(details.querySelector('.agent-status'), displayStatus === 'permission' ? 'Needs approval' : displayStatus.replaceAll('_', ' '));
        _agentSetText(details.querySelector('.agent-task'), (run.task || '(untitled task)').split('\n')[0].slice(0, 140));
        const tokenLabel = Number.isFinite(run._outputTokens) ? ` · out ${run._outputTokens.toLocaleString()} tokens` : '';
        _agentSetText(details.querySelector('.agent-elapsed'), _activityElapsed(run.started_at || run.created_at) + tokenLabel);
        details.querySelector('.agent-elapsed').title = 'Output tokens: latest provider usage report; update frequency depends on the backend.';
        const waitLabel = {workspace_conflict: 'Waiting for workspace access', inference_capacity: 'Waiting for inference capacity', worker_capacity: 'Waiting for worker capacity'}[run.queue_reason];
        const evidence = run.model_attestation;
        const evidenceLabel = evidence ? ` · Model evidence: ${evidence.verification_level || 'unknown'} (${evidence.status || 'unknown'})` : '';
        _agentSetText(details.querySelector('.agent-meta'), `${run.effective_harness || run.requested_harness || 'agent'} · ${run.effective_model || run.requested_model || run.model_profile || 'default'}${run.access?.sensitive || run.sensitive ? ' · Sensitive local task' : ''}${statusName === 'queued' && waitLabel ? ' · ' + waitLabel : ''}${evidenceLabel}`);
        _agentSetText(details.querySelector('.agent-full-task'), run.task || '');
        _agentSetText(details.querySelector('.agent-full-result'), typeof run.result?.text === 'string' ? run.result.text : '');
        details.querySelector('.agent-result-details').classList.toggle('hidden', !run.result?.text);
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
        const outputText = _agentRunOutput(run).slice(-1600);
        const wasAtBottom = output.scrollHeight - output.clientHeight - output.scrollTop < 4;
        const outputScroll = output.scrollTop;
        _agentSetText(output, outputText);
        output.classList.toggle('hidden', !outputText);
        output.scrollTop = wasAtBottom ? output.scrollHeight : outputScroll;
        const active = _ACTIVE_AGENT_RUN_STATUSES.has(statusName);
        const recoverable = run.pid == null && !run.cancel_requested &&
            (statusName === 'paused' || (statusName === 'failed' && !run.image_request));
        const cancel = details.querySelector('[data-agent-cancel]');
        const resume = details.querySelector('[data-agent-resume]');
        const review = details.querySelector('[data-agent-permission]');
        cancel.classList.toggle('hidden', !active);
        resume.classList.toggle('hidden', !recoverable);
        resume.title = 'Continue from retained evidence; reconcile uncertain tool outcomes before repeating actions';
        review.classList.toggle('hidden', !active || !run._permissionPending);
        if (run._permissionPending && !details.dataset.autoOpenedPermission) {
            details.open = true;
            details.dataset.autoOpenedPermission = '1';
        } else if (!run._permissionPending) {
            delete details.dataset.autoOpenedPermission;
        }
        _renderAgentPermissions(details, run);
        cancel.disabled = statusName === 'cancel_requested' || !!run._actionPending;
        resume.disabled = !!run._actionPending;
        _agentSetText(cancel, statusName === 'cancel_requested' || run._actionPending === 'cancel' ? 'Stopping…' : 'Cancel');
        _agentSetText(resume, run._actionPending === 'resume' ? 'Resuming…' : 'Resume');
        details.querySelector('.agent-run-actions').classList.toggle('hidden', !active && !recoverable);
        if (list.children[index] !== details) list.insertBefore(details, list.children[index] || null);
    }
    for (const old of oldCards.values()) old.remove();
    list.scrollTop = scrollTop;
    if (visibleCard?.isConnected) list.scrollTop += visibleCard.getBoundingClientRect().top - top - visibleOffset;
}

function _agentSetText(node, text) {
    if (node.textContent !== text) node.textContent = text;
}

function _updateAgentRelease(card, run) {
    const editor = card.querySelector('.agent-release-text');
    if (!card.dataset.releaseInitialized) {
        editor.value = run?.released_result || '';
        card.dataset.releaseInitialized = '1';
    }
    const text = editor.value.trim();
    const released = run?.released_result || '';
    _agentSetText(card.querySelector('.agent-release-source-text'), run?.result?.text || 'This run has no text result to load. You can still write a handoff below.');
    const pending = !!card.dataset.releasing;
    const changed = text !== released;
    const button = card.querySelector('[data-agent-release]');
    button.disabled = pending || !text || !changed;
    _agentSetText(button, pending ? 'Sharing…' : released ? 'Share update and continue parent' : 'Share and continue parent');
    card.querySelector('[data-agent-use-result]').disabled = pending || !run?.result?.text;
    editor.readOnly = pending;
    _agentSetText(card.querySelector('.agent-release-count'), `${editor.value.length.toLocaleString()} / 32,000 characters`);
    _agentSetText(card.querySelector('.agent-release-preview'), text || 'Your handoff preview will appear here as you type.');
    _agentSetText(card.querySelector('.agent-released-text'), released);
    card.querySelector('.agent-released').classList.toggle('hidden', !released);
    const status = card.querySelector('.agent-release-status');
    status.classList.toggle('has-error', !!card.dataset.releaseError);
    _agentSetText(status, card.dataset.releaseError || (pending ? 'Sharing your handoff…' : released && !changed
        ? 'Handoff released to parent.' : text ? 'Draft only. Click Share to send exactly the preview below.' : released ? 'Your previously shared handoff is unchanged. Write a new draft to update it.' : 'Nothing shared yet. Write a handoff or load the result to begin.'));
}

function _renderAgentPermissions(card, run) {
    const container = card.querySelector('.agent-permissions');
    const pending = new Set(Object.keys(run._permissions || {}));
    for (const node of [...container.children]) if (!pending.has(node.dataset.requestId)) node.remove();
    for (const requestId of pending) {
        if ([...container.children].some(node => node.dataset.requestId === requestId)) continue;
        const notification = _notifications.find(n => n.type === 'permission' && n.requestId === requestId);
        if (!notification) continue;
        const node = _renderPermissionNotifItem(notification);
        node.dataset.requestId = requestId;
        container.appendChild(node);
    }
}

function _createAgentCard(runId) {
    const details = document.createElement('details');
    details.className = 'agent-run-card';
    details.dataset.runId = runId;
    // Static skeleton only; all provider/task content is assigned as text.
    details.innerHTML = `<summary><span class="agent-status"></span><span class="agent-task"></span><span class="agent-elapsed"></span></summary>
        <div class="agent-run-details"><div class="agent-permissions"></div><div class="agent-meta"></div><details class="agent-task-details"><summary>Full task and inputs</summary><pre class="agent-full-task"></pre></details>
        <details class="agent-result-details hidden"><summary>Full result</summary><pre class="agent-full-result"></pre></details>
        <details class="agent-release hidden"><summary>Release a handoff to the parent</summary>
        <div class="agent-release-body"><p class="agent-release-intro">Choose what the parent agent receives. You can share the result as written, or write a shorter handoff.</p>
        <div class="agent-release-step"><strong>1. Review the private result</strong><details class="agent-release-source"><summary>Read the local agent’s result</summary><pre class="agent-release-source-text"></pre></details><button type="button" data-agent-use-result>Load result into draft</button><span class="agent-release-hint">Copies text into the editor. Nothing is sent.</span></div>
        <div class="agent-release-step"><label class="agent-release-label"><strong>2. Edit your handoff</strong><textarea class="agent-release-text" rows="9" maxlength="32000" aria-label="Handoff to release" placeholder="Write the findings, completion evidence, or instructions you want the parent agent to receive…"></textarea></label><span class="agent-release-count"></span></div>
        <div class="agent-release-step"><strong>3. Preview and continue</strong><p>This text becomes a new user turn for the parent. If the parent is running, the turn is queued. Sharing an update sends another turn.</p><pre class="agent-release-preview"></pre><button type="button" class="agent-release-submit" data-agent-release>Share and continue parent</button><p class="agent-release-status" role="status" aria-live="polite"></p></div>
        <details class="agent-released hidden"><summary>Currently shared with parent</summary><pre class="agent-released-text"></pre></details>
        <p class="agent-release-hint">Raw logs and other private output remain in this run. Sharing sends only your preview and starts the parent’s next turn. You do not need to send a separate “released” message.</p></div></details>
        <p class="agent-review-notice hidden" role="status"></p>
        <div class="agent-error hidden"></div><pre class="agent-output hidden"></pre>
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
        if (data.task) run.task = data.task;
    } else if (kind === 'agent_waiting') {
        run.queue_reason = data.queue_reason;
    } else if (kind === 'agent_started') {
        run.status = 'running';
        delete run._outputTokens;
        if (data.started_at != null) run.started_at = data.started_at;
        run.queue_reason = null;
        if (data.task) run.task = data.task;
    } else if (kind === 'agent_completed') {
        run.status = data.status || 'completed';
        if (data.result) run.result = data.result;
    }
    else if (kind === 'agent_cancelled') run.status = 'cancelled';
    else if (kind === 'agent_paused') run.status = 'paused';
    else if (kind === 'agent_failed') { run.status = 'failed'; run.error = data.error || ''; }
    else if (kind === 'agent_stop_failed') { run.status = 'cancel_requested'; run.error = data.error || ''; }
    else if (kind === 'agent_launch_info') {
        for (const key of ['effective_harness', 'effective_model', 'requested_harness', 'requested_model', 'profile']) {
            if (data[key] != null) run[key] = data[key];
        }
    } else if (kind === 'usage' && Number.isFinite(data.output_tokens)) {
        run._outputTokens = Math.max(0, data.output_tokens);
    } else if (includeOutput && (kind === 'stream_chunk' || kind === 'text_delta')) {
        run.last_output = `${run.last_output || ''}${data.content || data.text || ''}`.slice(-1600);
    }
}

function _handleAgentEvent(data) {
    if (data.conv_id && !_sameConvId(data.conv_id, State.currentConvId)) return;
    if ((data.event_kind || data.type) === 'agent_event_batch') {
        for (const item of (data.events || [])) {
            if (item.run_id === data.run_id && item.conv_id === data.conv_id) _handleAgentEvent(item);
        }
        return;
    }
    const run = _agentRunForEvent(data.run_id);
    if (!run) return;
    _applyAgentEventToRun(run, data);
    const kind = data.event_kind || data.type;
    if (kind === 'permission_request' && run._permissions?.[data.request_id]) {
        addPermissionNotification({ ...data, agent_run_id: run.run_id });
    } else if (kind === 'permission_resolved') {
        resolvePermissionNotification(data.request_id, data.allowed, data.feedback || '', data.decision_source);
    } else if (['agent_completed', 'agent_failed', 'agent_cancelled', 'agent_paused', 'agent_stop_failed'].includes(kind)
        && (!data.sequence || Number(data.sequence) >= Number(run._statusSequence || 0))
        && ['completed', 'failed', 'cancelled', 'paused', 'cancel_requested'].includes(run.status)) {
        for (const requestId of Object.keys(run._permissions || {})) {
            _applyAgentEventToRun(run, { type: 'permission_resolved', request_id: requestId });
            resolvePermissionNotification(requestId, false, 'Child run ended before a decision.', 'loom_lifecycle');
        }
    }
    if (Number(run._lastSequence || 0) < Number(run._replayTarget || 0)) void _replayAgentRun(run);
    _scheduleAgentRender(kind === 'permission_request' || kind === 'permission_resolved' || kind.startsWith('agent_'));
}
