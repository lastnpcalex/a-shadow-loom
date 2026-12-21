// Admin-only metadata/approval surface. Never subscribes to or changes a chat cursor.
const supervisionCards = new Map();
const supervisionCancellations = new Map();
const supervisionChildActions = new Map();
const supervisionRunKey = (instance, draft) => JSON.stringify([instance, String(draft)]);
const supervisionChildKey = (instance, runId) => JSON.stringify([instance, String(runId)]);
let supervisionRefresh = null;
let supervisionTimer = null;

function supervisionURL(instance, item, view, exact = true) {
    if (!['http', 'https'].includes(instance.scheme) || !Number.isInteger(instance.port)) return '';
    const url = new URL(location.href);
    url.protocol = instance.scheme + ':';
    url.port = String(instance.port);
    url.pathname = '/';
    url.search = '';
    url.hash = '';
    url.searchParams.set('conversation', String(item.conv_id));
    url.searchParams.set('view', view);
    if (exact && item.branch_id != null) url.searchParams.set('branch', String(item.branch_id));
    if (exact && view === 'chat' && item.kind === 'child' && item.run_id) {
        url.searchParams.set('agent_run', String(item.run_id).replace(/^agent:/, ''));
    }
    return url.href;
}

function supervisionLinks(instance, item) {
    const link = (text, view, exact) => `<a class="btn btn-ghost" href="${esc(supervisionURL(instance, item, view, exact))}" target="_blank" rel="noopener">${esc(text)}</a>`;
    return link('Conversation #' + item.conv_id, 'tree', false)
        + (item.branch_id != null ? link('Branch #' + item.branch_id, 'tree', true) + link('Chat', 'chat', true)
            : (item.kind === 'child' ? link('Chat', 'chat', true) : ''));
}

function supervisionIdentity(instance, item) {
    let extra = '';
    if (item.queue_reason) {
        const waitLabel = {
            workspace_conflict: 'Waiting for workspace access',
            inference_capacity: 'Waiting for inference capacity',
            worker_capacity: 'Waiting for worker capacity',
        }[item.queue_reason] || item.queue_reason;
        extra += `<div class="activity-meta">${esc(waitLabel)}</div>`;
    }
    if (item.model_attestation && typeof item.model_attestation === 'object') {
        const att = item.model_attestation;
        const level = att.verification_level || 'unknown';
        const status = att.status || 'unknown';
        extra += `<div class="activity-meta">Model evidence: ${esc(level)} (${esc(status)})</div>`;
    }
    return `<strong>${esc(item.title)}</strong>
        <div class="activity-meta">${esc(instance.label || instance.instance)} · ${esc(item.mode || item.source || '')} · ${esc(item.model || '')}</div>
        <div class="activity-path">${esc(item.project_dir || 'No workspace folder')}</div>
        <div class="activity-meta">${esc(item.run_id || 'Conversation-scoped request')}</div>`
        + extra;
}

function getOrCreateChildHistoryCard() {
    let card = document.getElementById('child-history-card');
    if (!card) {
        card = document.createElement('div');
        card.className = 'card';
        card.id = 'child-history-card';
        card.innerHTML = `<div class="card-head">
            <h2>Child history <span id="child-history-count" class="count"></span></h2>
        </div>
        <p class="empty-note">Recent child runs. Open Chat to review details or share a handoff.</p>
        <div id="child-history-empty" class="empty-note">No recent child runs.</div>
        <div id="child-history-list"></div>`;
        const gensCard = document.getElementById('generations-list')?.closest('.card');
        if (gensCard && gensCard.parentNode) {
            gensCard.insertAdjacentElement('afterend', card);
        } else {
            document.getElementById('view-activity')?.appendChild(card);
        }
    }
    return card;
}

function supervisionAge(value) {
    if (!value) return '';
    const millis = typeof value === 'number' ? value * 1000 : Date.parse(value);
    if (!Number.isFinite(millis)) return '';
    const age = Math.max(0, Math.floor((Date.now() - millis) / 1000));
    return ` · ${age}s`;
}

function createPermissionCard(instance, item) {
    const card = document.createElement('article');
    card.className = 'permission-card';
    const raw = typeof item.tool_input === 'string' ? item.tool_input : JSON.stringify(item.tool_input || {}, null, 2);
    const summary = typeof item.input_summary === 'string' ? item.input_summary : JSON.stringify(item.input_summary || '');
    const isPush = item.approval_method === 'loom_file_push' || item.tool_name === 'PushFiles';
    const scopeOptions = item.approval_method === 'loom_file_push' ? item.push_request?.grant_scope_options : null;
    card.innerHTML = `<div class="activity-identity">${supervisionIdentity(instance, item)}</div>
        <div class="activity-links">${supervisionLinks(instance, item)}</div>
        <h3>${esc(item.tool_name || 'Tool request')} <span class="count">${esc(item.profile || '')}</span></h3>
        <pre class="permission-summary">${esc(summary || raw)}</pre>
        ${item.risk_reason ? `<p class="permission-warning">${esc(item.risk_reason)}</p>` : ''}
        <details><summary>Exact arguments and approval scope</summary><pre>${esc(raw)}</pre>
            <p class="permission-rule">${esc(item.rule_preview || 'This request supports one-time approval only.')}</p></details>
        <label class="permission-note">Optional note to the agent (for example, why you are denying)
            <textarea class="text-input" rows="2" maxlength="4000" aria-label="Permission feedback"></textarea></label>
        ${scopeOptions?.length ? '<label class="permission-note">Save folder<select class="text-input permission-push-scope"></select></label>' : ''}
        <div class="permission-actions">
            <button type="button" class="btn btn-green" data-decision="allow">Allow once</button>
            ${item.supports_allow_all ? `<button type="button" class="btn btn-cyan" data-decision="branch">${isPush ? 'Allow always' : 'Allow for Branch'}</button>` : ''}
            <button type="button" class="btn btn-warn" data-decision="deny">Deny</button>
        </div>
        <div class="permission-result empty-note" role="status"></div>`;
    const scopeSelect = card.querySelector('.permission-push-scope');
    if (scopeSelect) {
        for (const opt of scopeOptions) scopeSelect.add(new Option(opt, opt));
        scopeSelect.value = item.push_request.default_grant_dir || scopeOptions[0];
    }
    card.querySelectorAll('[data-decision]').forEach(button => {
        button.addEventListener('click', () => answerAdminPermission(card, button.dataset.decision));
    });
    return card;
}

function setPermissionAvailable(card, available) {
    card._available = available;
    card.classList.toggle('stale', !available);
    card.querySelectorAll('button, .permission-push-scope').forEach(control => { control.disabled = !available || !!card._busy; });
    if (!available) card.querySelector('.permission-result').textContent = 'Instance unavailable — last known request. Refresh before deciding.';
    else if (!card._busy && !card._error) card.querySelector('.permission-result').textContent = '';
}

function renderSupervision(data) {
    if (!data || !Array.isArray(data.instances) || data.instances.some(instance =>
        !instance || typeof instance.instance !== 'string' || typeof instance.available !== 'boolean'
        || (instance.available && (!Array.isArray(instance.generations) || !Array.isArray(instance.permissions))))) {
        throw new Error('Invalid supervision response');
    }
    const instances = data.instances;
    const known = new Set(instances.map(i => i.instance));
    let count = 0;
    let active = 0;
    const generations = document.getElementById('generations-list');
    const generationRows = [];
    const errors = [];
    for (const instance of instances) {
        if (!instance.available) {
            errors.push(`${instance.instance}: ${instance.error || 'unavailable'}`);
            for (const card of supervisionCards.values()) {
                if (card._instance.instance === instance.instance) setPermissionAvailable(card, false);
            }
            continue;
        }
        const live = new Set();
        for (const item of instance.permissions || []) {
            const key = JSON.stringify([instance.instance, item.request_id]);
            live.add(key);
            count++;
            let card = supervisionCards.get(key);
            if (!card) {
                card = createPermissionCard(instance, item);
                supervisionCards.set(key, card);
                document.getElementById('permissions-list').appendChild(card);
            }
            // Keep the same nodes: polling must not discard notes, focus,
            // selection or expanded details while a user is making a decision.
            card._item = item;
            card._instance = instance;
            setPermissionAvailable(card, true);
        }
        for (const [key, card] of supervisionCards) {
            if (card._instance.instance === instance.instance && !live.has(key)) {
                card.remove();
                supervisionCards.delete(key);
            }
        }
        const liveDrafts = new Set((instance.generations || []).filter(item => item.kind !== 'child' && item.draft_msg_id)
            .map(item => supervisionRunKey(instance.instance, item.draft_msg_id)));
        for (const [key, pending] of supervisionCancellations) {
            if (pending.instance === instance.instance && !pending.inFlight && !liveDrafts.has(key)) {
                supervisionCancellations.delete(key);
                showToast(`Turn #${pending.draft} is no longer active.`);
            }
        }
        const liveChildren = new Set((instance.generations || []).filter(item => item.kind === 'child' && item.run_id)
            .map(item => supervisionChildKey(instance.instance, item.run_id)));
        for (const [key, pending] of supervisionChildActions) {
            if (pending.instance === instance.instance && !pending.inFlight) {
                if (pending.action === 'cancel' && !liveChildren.has(key)) {
                    supervisionChildActions.delete(key);
                    showToast(`Child ${pending.runId} is no longer listed as active.`);
                }
            }
        }
        for (const item of instance.generations || []) {
            active++;
            if (item.kind === 'child') {
                const childKey = supervisionChildKey(instance.instance, item.run_id);
                let pending = supervisionChildActions.get(childKey);
                // After an ambiguous failure, only a fresh owner snapshot may
                // re-enable an explicit retry. Never replay the POST automatically.
                if (pending?.phase === 'checking' && !pending.inFlight && item.status !== 'cancelling' && item.status !== 'cancel_requested') {
                    supervisionChildActions.delete(childKey);
                    pending = null;
                }
                const isCancelling = pending?.action === 'cancel' || item.status === 'cancelling' || item.status === 'cancel_requested';
                const isResuming = pending?.action === 'resume';
                let childButtons = '';
                if (isCancelling) {
                    const cancelStatusText = item.status === 'cancel_requested' ? 'Cancel requested…' : 'Cancelling…';
                    childButtons = `<button type="button" class="btn btn-warn" disabled>${esc(cancelStatusText)}</button>`;
                } else {
                    childButtons = `<button type="button" class="btn btn-warn" data-child-instance="${esc(instance.instance)}" data-child-run-id="${esc(item.run_id)}" data-child-conv-id="${esc(item.conv_id)}" data-child-action="cancel">Cancel child</button>`;
                }
                if (item.recovery_allowed) {
                    childButtons += ` <button type="button" class="btn btn-cyan" data-child-instance="${esc(instance.instance)}" data-child-run-id="${esc(item.run_id)}" data-child-conv-id="${esc(item.conv_id)}" data-child-action="resume" ${isResuming ? 'disabled' : ''}>${isResuming ? 'Resuming…' : 'Resume child'}</button>`;
                }
                generationRows.push(`<article class="generation-card">
                    <div class="activity-identity">${supervisionIdentity(instance, item)}</div>
                    <div class="activity-meta">${esc(item.kind || 'child')} · ${esc(item.status)}${item.pid ? ' · PID ' + esc(item.pid) : ''}${supervisionAge(item.started_at)}</div>
                    <div class="activity-links">${supervisionLinks(instance, item)}${childButtons}</div>
                </article>`);
            } else {
                const key = supervisionRunKey(instance.instance, item.draft_msg_id);
                let pending = supervisionCancellations.get(key);
                if (pending?.phase === 'checking' && !pending.inFlight && item.status !== 'cancelling') {
                    supervisionCancellations.delete(key);
                    pending = null;
                }
                const stopping = pending || item.status === 'cancelling';
                generationRows.push(`<article class="generation-card">
                    <div class="activity-identity">${supervisionIdentity(instance, item)}</div>
                    <div class="activity-meta">${esc(item.kind || 'generation')} · ${esc(item.status)}${item.pid ? ' · PID ' + esc(item.pid) : ''}${supervisionAge(item.started_at)}</div>
                    <div class="activity-links">${supervisionLinks(instance, item)}
                    ${item.draft_msg_id ? `<button type="button" class="btn btn-warn" data-kill-instance="${esc(instance.instance)}" data-draft="${esc(item.draft_msg_id)}" ${stopping ? 'disabled' : ''}>${stopping ? 'Cancelling…' : 'Cancel turn'}</button>` : ''}</div>
                </article>`);
            }
        }
    }
    for (const card of supervisionCards.values()) {
        if (!known.has(card._instance.instance)) setPermissionAvailable(card, false);
    }
    const html = generationRows.join('');
    if (generations._html !== html) {
        generations.innerHTML = html;
        generations._html = html;
        generations.querySelectorAll('[data-kill-instance]').forEach(button => button.addEventListener('click', () => cancelAdminGeneration(button)));
        generations.querySelectorAll('[data-child-action]').forEach(button => button.addEventListener('click', () => triggerAdminChildAction(button)));
    }
    const hasChildHistory = instances.some(i => i.available && Array.isArray(i.child_history));
    if (hasChildHistory) {
        const historyCard = getOrCreateChildHistoryCard();
        historyCard.hidden = false;
        const historyRows = [];
        let historyCount = 0;
        for (const instance of instances) {
            if (!instance.available || !Array.isArray(instance.child_history)) continue;
            for (const item of instance.child_history) {
                historyCount++;
                const childKey = supervisionChildKey(instance.instance, item.run_id);
                let pending = supervisionChildActions.get(childKey);
                if (pending?.phase === 'checking' && !pending.inFlight && item.status !== 'cancelling' && item.status !== 'cancel_requested') {
                    supervisionChildActions.delete(childKey);
                    pending = null;
                }
                const isResuming = pending?.action === 'resume';
                let resumeBtn = '';
                if (item.recovery_allowed) {
                    resumeBtn = ` <button type="button" class="btn btn-cyan" data-child-instance="${esc(instance.instance)}" data-child-run-id="${esc(item.run_id)}" data-child-conv-id="${esc(item.conv_id)}" data-child-action="resume" ${isResuming ? 'disabled' : ''}>${isResuming ? 'Resuming…' : 'Resume child'}</button>`;
                }
                historyRows.push(`<article class="generation-card">
                    <div class="activity-identity">${supervisionIdentity(instance, item)}</div>
                    <div class="activity-meta">${esc(item.kind || 'child')} · ${esc(item.status)}${item.pid ? ' · PID ' + esc(item.pid) : ''}${supervisionAge(item.completed_at || item.started_at)}</div>
                    <div class="activity-links">${supervisionLinks(instance, item)}${resumeBtn}</div>
                </article>`);
            }
        }
        const historyList = document.getElementById('child-history-list');
        const historyHtml = historyRows.join('');
        if (historyList && historyList._html !== historyHtml) {
            historyList.innerHTML = historyHtml;
            historyList._html = historyHtml;
            historyList.querySelectorAll('[data-child-action]').forEach(button => button.addEventListener('click', () => triggerAdminChildAction(button)));
        }
        const emptyEl = document.getElementById('child-history-empty');
        if (emptyEl) emptyEl.hidden = historyCount > 0;
        const countEl = document.getElementById('child-history-count');
        if (countEl) countEl.textContent = historyCount ? `(${historyCount})` : '';
    } else {
        const historyCard = document.getElementById('child-history-card');
        if (historyCard) historyCard.hidden = true;
    }
    document.getElementById('activity-status').textContent = errors.join(' · ');
    document.getElementById('permissions-empty').hidden = supervisionCards.size > 0;
    document.getElementById('permissions-empty').textContent = errors.length ? 'No active requests from reachable instances.' : 'No pending permission requests.';
    document.getElementById('generations-empty').hidden = active > 0;
    document.getElementById('generations-empty').textContent = errors.length
        ? 'Generation status unavailable for some instances; no active runs reported by reachable instances.'
        : 'No active generations.';
    document.getElementById('permissions-count').textContent = count ? `(${count})` : '';
    document.getElementById('activity-count').textContent = count ? String(count) : '';
    document.getElementById('gens-count').textContent = active ? `(${active})` : '';
    document.getElementById('activity-summary').textContent = `${count} permissions · ${active} runs${errors.length ? ' · some instances unavailable' : ''}`;
    updateLandedSupervision(instances);
}

async function answerAdminPermission(card, decision) {
    if (card._busy || !card._available) return;
    const item = card._item;
    const instance = card._instance.instance;
    const result = card.querySelector('.permission-result');
    card._busy = true;
    card._error = false;
    setPermissionAvailable(card, true);
    result.textContent = 'Sending decision…';
    try {
        const body = {
            conv_id: item.conv_id, run_id: item.run_id,
            allow: decision !== 'deny', always: decision === 'branch',
            feedback: card.querySelector('textarea').value,
        };
        if ((item.approval_method === 'loom_file_push' || item.tool_name === 'PushFiles') && body.allow && body.always) {
            const grantDir = card.querySelector('.permission-push-scope')?.value
                || item.push_request?.default_grant_dir || item.push_request?.grant_scope_options?.[0];
            if (grantDir) body.grant_dir = grantDir;
        }
        const response = await fetch(`/api/supervision/${encodeURIComponent(instance)}/permissions/${encodeURIComponent(item.request_id)}`, {
            method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Loom-Admin': '1' },
            body: JSON.stringify(body), signal: AbortSignal.timeout(15000),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || data.error || `HTTP ${response.status}`);
        result.textContent = 'Decision recorded.';
        // Retain disabled controls until the authoritative next snapshot
        // removes this resolved request (do not invite a second click).
    } catch (error) {
        card._busy = false;
        card._error = true;
        result.textContent = String(error.message || error);
        setPermissionAvailable(card, false);
        result.textContent = `${error.message || error} Refresh to check current state.`;
    }
    await refreshSupervision();
}

async function cancelAdminGeneration(button) {
    const instance = button.dataset.killInstance;
    const draft = button.dataset.draft;
    const key = supervisionRunKey(instance, draft);
    if (supervisionCancellations.has(key)) return;
    if (!await confirmDialog(`Cancel turn #${draft} on ${instance}? Partial assistant context is discarded and queued work is paused.`, 'Cancel turn')) return;
    if (supervisionCancellations.has(key)) return;
    const pending = { instance, draft, inFlight: true, phase: 'cancelling' };
    supervisionCancellations.set(key, pending);
    button.disabled = true;
    button.textContent = 'Cancelling…';
    try {
        const response = await fetch(`/api/supervision/${encodeURIComponent(instance)}/generations/${encodeURIComponent(draft)}/kill`, {
            method: 'POST', headers: { 'X-Loom-Admin': '1' }, signal: AbortSignal.timeout(45000),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || data.error || 'Cancellation response unavailable');
        showToast(data.status === 'killed' ? 'Provider stopped; confirming run cleanup…' : 'Cancellation in progress…');
    } catch (error) {
        pending.phase = 'checking';
        showToast('Response unavailable; checking the turn. No cancellation was retried.');
    } finally {
        pending.inFlight = false;
        await refreshSupervision();
    }
}

async function triggerAdminChildAction(button) {
    const instance = button.dataset.childInstance;
    const runId = button.dataset.childRunId;
    const convId = Number(button.dataset.childConvId);
    const action = button.dataset.childAction;
    if (!instance || !runId || !Number.isInteger(convId) || !['cancel', 'resume'].includes(action)) return;
    const key = supervisionChildKey(instance, runId);
    if (supervisionChildActions.has(key)) return;
    const verb = action === 'cancel' ? 'Cancel' : 'Resume';
    if (!await confirmDialog(`${verb} child ${runId} on ${instance}?`, `${verb} child`)) return;
    if (supervisionChildActions.has(key)) return;
    const pending = { instance, runId, convId, action, inFlight: true, phase: action === 'cancel' ? 'cancelling' : 'resuming' };
    supervisionChildActions.set(key, pending);
    button.disabled = true;
    button.textContent = action === 'cancel' ? 'Cancelling…' : 'Resuming…';
    try {
        const response = await fetch(`/api/supervision/${encodeURIComponent(instance)}/agent-runs/${encodeURIComponent(runId)}/${encodeURIComponent(action)}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-Loom-Admin': '1' },
            body: JSON.stringify({ conv_id: convId }),
            signal: AbortSignal.timeout(action === 'cancel' ? 45000 : 15000),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || data.error || `${verb} response unavailable`);
        pending.phase = 'checking';
        showToast(action === 'cancel' ? 'Child cancellation requested…' : 'Child resumed.');
    } catch (error) {
        pending.phase = 'checking';
        showToast(`Response unavailable; checking child state. No ${action} was retried.`);
    } finally {
        pending.inFlight = false;
        await refreshSupervision();
    }
}

function refreshSupervision() {
    if (supervisionRefresh) return supervisionRefresh;
    if (document.hidden) return Promise.resolve();
    clearTimeout(supervisionTimer);
    supervisionRefresh = (async () => {
        try {
            const response = await fetch('/api/supervision', { cache: 'no-store', signal: AbortSignal.timeout(10000) });
            if (!response.ok) {
                const error = new Error(`HTTP ${response.status}`);
                error.status = response.status;
                throw error;
            }
            renderSupervision(await response.json());
        } catch (error) {
            markLandedUnavailable();
            document.getElementById('activity-status').textContent = error.status === 404
                ? 'The running admin backend does not support this Activity dashboard (HTTP 404). Refreshing the page cannot load backend code; an admin process update is needed.'
                : `Supervision unavailable (${error.message || 'request failed'}). Last-known data may be stale; actions are disabled until refreshed.`;
            for (const card of supervisionCards.values()) setPermissionAvailable(card, false);
            const generations = document.getElementById('generations-list');
            generations.querySelectorAll('.generation-card').forEach(card => card.classList.add('stale'));
            generations.querySelectorAll('button').forEach(button => { button.disabled = true; });
            // Re-enable controls on the next valid snapshot even if its HTML is otherwise identical.
            generations._html = null;
            const historyList = document.getElementById('child-history-list');
            if (historyList) {
                historyList.querySelectorAll('.generation-card').forEach(card => card.classList.add('stale'));
                historyList.querySelectorAll('button').forEach(button => { button.disabled = true; });
                historyList._html = null;
            }
            document.getElementById('permissions-empty').hidden = supervisionCards.size > 0;
            document.getElementById('permissions-empty').textContent = 'Permission status unavailable — not confirmed empty.';
            document.getElementById('generations-empty').hidden = generations.children.length > 0;
            document.getElementById('generations-empty').textContent = 'Generation status unavailable — not confirmed idle.';
            document.getElementById('permissions-count').textContent = '';
            document.getElementById('gens-count').textContent = '';
            document.getElementById('activity-count').textContent = '?';
            document.getElementById('activity-summary').textContent = 'Activity unavailable';
        } finally {
            supervisionRefresh = null;
            if (!document.hidden && document.getElementById('view-activity')?.classList.contains('active')) {
                supervisionTimer = setTimeout(refreshSupervision, 5000);
            }
        }
    })();
    return supervisionRefresh;
}

document.addEventListener('visibilitychange', () => {
    if (document.hidden) clearTimeout(supervisionTimer);
    else refreshSupervision();
});
