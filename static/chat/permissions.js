/**
 * Loom — Permission prompts and plan/question cards
 *
 * Extracted verbatim from static/chat.js (formerly lines 8909-9161); classic script, globals preserved.
 * Responsibilities: Bridged permission prompt UI, AskUserQuestion and ExitPlanMode rendering.
 * Depends on: State, API, run/branch ownership helpers in chat.js
 */

// ── Permission Prompts ──

// Queued permission prompts that arrived while _reconstructFromSnapshot
// was in flight. Rendering them immediately would attach them to a
// streamingDiv that's about to be destroyed and replaced.
function _drainPendingPermPrompts() {
    const queue = State._pendingPermPrompts;
    if (!queue || !queue.length) return;
    State._pendingPermPrompts = [];
    for (const data of queue) {
        if (!_permissionBelongsToVisibleBranch(data)) continue;
        showPermissionPrompt(data);
    }
}

function showPermissionPrompt(data) {
    if (!_permissionBelongsToVisibleBranch(data)) return;
    // Detect and drop stale streamingDiv ref before attaching a prompt to it.
    if (streamingDiv && !streamingDiv.isConnected) {
        streamingDiv = null;
    }
    // Dedup: reconstruction loop + queued-during-reconstruct replay both fire
    // showPermissionPrompt for the same request_id. Skip if already rendered
    // anywhere in the document (stream div, draft message, etc.).
    if (data.request_id && document.querySelector(`.permission-prompt[data-request-id="${data.request_id}"]`)) {
        return;
    }
    const contentEl = _permissionPromptHost(data);
    if (!contentEl) return;

    const prompt = document.createElement('div');
    prompt.dataset.requestId = data.request_id;

    const toolName = escapeHtml(data.tool_name || 'Unknown');
    const isPlan = data.tool_name === 'ExitPlanMode' || data.tool_name === 'exit_plan_mode';

    if (isPlan) {
        prompt.className = 'permission-prompt plan-prompt';
        let planInput = data.tool_input || {};
        if (typeof planInput === 'string') try { planInput = JSON.parse(planInput); } catch {}
        const planRaw = planInput.plan || planInput.planFilePath || data.input_summary || '';
        const planFileName = planInput.planFilePath ? planInput.planFilePath.split(/[/\\]/).pop() : '';
        // Render plan as markdown if marked is available, otherwise fall back to escaped pre
        const planHtml = (typeof marked !== 'undefined' && planRaw.length > 10)
            ? formatContent(planRaw)
            : '<pre>' + escapeHtml(planRaw) + '</pre>';
        prompt.innerHTML = '<div class="permission-header">' +
            '<span class="permission-icon">&#x1F9F5;</span>' +
            '<span class="permission-title">Plan Ready for Review</span>' +
            (planFileName ? '<span class="plan-filename">' + escapeHtml(planFileName) + '</span>' : '') +
            '</div>' +
            (planRaw ? '<div class="permission-body"><div class="permission-input plan-content">' + planHtml + '</div></div>' : '') +
            '<input class="permission-feedback-input" type="text" maxlength="4000" placeholder="Optional note to the agent">' +
            '<div class="permission-actions">' +
            '<button class="btn-permission allow plan-approve" data-perm-action="allow" data-request-id="' + data.request_id + '">Approve Plan</button>' +
            '<button class="btn-permission deny plan-revise" data-perm-action="deny" data-request-id="' + data.request_id + '">Revise</button>' +
            '</div>';
    } else {
        const isDestructive = data.risk_level === 'destructive';
        prompt.className = 'permission-prompt' + (isDestructive ? ' destructive-permission' : '');
        const inputSummary = escapeHtml(data.input_summary || JSON.stringify(data.tool_input || {}).substring(0, 300));
        const approvalMethod = escapeHtml(data.approval_method || '');
        const riskReason = escapeHtml(data.risk_reason || '');
        const allowAllButton = data.supports_allow_all !== false && permissionSupportsAllowAll(data.tool_name)
            ? '<button class="btn-permission allow-all" data-perm-action="allow-all" data-request-id="' + data.request_id + '">Allow for Branch</button>'
            : '';
        prompt.innerHTML = '<div class="permission-header">' +
            '<span class="permission-icon">' + (isDestructive ? '&#x26A0;' : '&#x1f512;') + '</span>' +
            '<span class="permission-title">' + (isDestructive ? 'Permission Request — Warning' : 'Permission Request') + '</span>' +
            '</div>' +
            '<div class="permission-body">' +
            '<div class="permission-tool">Tool: <strong>' + toolName + '</strong></div>' +
            (approvalMethod ? '<div class="permission-tool">Permission: <strong>' + approvalMethod + '</strong></div>' : '') +
            (riskReason ? '<div class="permission-risk">' + riskReason + '</div>' : '') +
            (data.rule_preview ? '<div class="permission-tool">Branch rule: ' + escapeHtml(data.rule_preview) + '</div>' : '') +
            (inputSummary ? '<div class="permission-input"><pre>' + inputSummary + '</pre></div>' : '') +
            '</div>' +
            '<input class="permission-feedback-input" type="text" maxlength="4000" placeholder="Optional note to the agent">' +
            '<div class="permission-actions">' +
            '<button class="btn-permission allow" data-perm-action="allow" data-request-id="' + data.request_id + '">Allow</button>' +
            '<button class="btn-permission deny" data-perm-action="deny" data-request-id="' + data.request_id + '">Deny</button>' +
            allowAllButton +
            '</div>';
    }

    // Attach button handlers
    prompt.querySelectorAll('.btn-permission').forEach(btn => {
        btn.addEventListener('click', () => {
            const action = btn.dataset.permAction;
            const requestId = btn.dataset.requestId;
            const allow = action === 'allow' || action === 'allow-all';
            const always = action === 'allow-all';
            const feedback = (prompt.querySelector('.permission-feedback-input')?.value || '').trim();

            if (State.ws && State.ws.readyState === WebSocket.OPEN) {
                State.ws.send(JSON.stringify({
                    action: 'permission_response',
                    request_id: requestId,
                    allow: allow,
                    always: always,
                    feedback: feedback,
                }));
            }

            // Disable buttons while waiting
            prompt.querySelectorAll('.btn-permission').forEach(b => b.disabled = true);
            const feedbackInput = prompt.querySelector('.permission-feedback-input');
            if (feedbackInput) feedbackInput.disabled = true;
            prompt.querySelector('.permission-title').textContent =
                allow ? 'Allowed' + (always ? ' (branch)' : '') : 'Denied';
            prompt.classList.add(allow ? 'resolved-allow' : 'resolved-deny');

            // Also clear the notification bell
            resolvePermissionNotification(requestId, allow, feedback);

            // If this was a plan approval, flip dropdown back to Act
            if (prompt.classList.contains('plan-prompt') && allow) {
                const permSel = document.getElementById('cc-permission-mode-inline');
                if (permSel) permSel.value = 'default';
            }
        });
    });

    contentEl.appendChild(prompt);
    scrollToBottom();
}

function _permissionPromptHost(data) {
    // During an active stream, permission prompts belong in the draft assistant
    // message. Outside an active stream, render a standalone prompt message
    // without creating/changing streamingDiv; a fake streamingDiv leaks state
    // and can make later turns look split or stuck.
    if (streamingDiv && !streamingDiv.isConnected) {
        streamingDiv = null;
    }
    if (State.isStreaming) {
        if (!streamingDiv) {
            const draft = _ensureLiveStreamDraft(data);
            appendStreamingMessage(
                data.cc_model || data.local_model || draft?.cc_model_used,
                draft?.model_attestation,
                data.draft_msg_id || draft?.id,
            );
        }
        return streamingDiv?.querySelector('.message-content') || null;
    }

    const container = document.getElementById('messages');
    if (!container) return null;
    const host = document.createElement('div');
    host.className = 'message assistant permission-message';
    host.innerHTML = '<div class="message-header">' +
        '<span class="message-role">Loom</span>' +
        '</div>' +
        '<div class="message-content"></div>';
    container.appendChild(host);
    return host.querySelector('.message-content');
}

function resolvePermissionPrompt(requestId, allowed, feedback = '', decisionSource = '') {
    // Update the prompt if it hasn't been updated yet (e.g., from timeout)
    const prompt = document.querySelector(`.permission-prompt[data-request-id="${requestId}"]`);
    if (prompt && !prompt.classList.contains('resolved-allow') && !prompt.classList.contains('resolved-deny')) {
        prompt.querySelectorAll('.btn-permission').forEach(b => b.disabled = true);
        const feedbackInput = prompt.querySelector('.permission-feedback-input');
        if (feedbackInput) {
            if (feedback && !feedbackInput.value) feedbackInput.value = feedback;
            feedbackInput.disabled = true;
        }
        prompt.querySelector('.permission-title').textContent =
            allowed ? 'Allowed' : (decisionSource === 'loom_timeout' ? 'Expired' : 'Denied');
        prompt.classList.add(allowed ? 'resolved-allow' : 'resolved-deny');

        // If this was a plan approval, flip dropdown back to Act
        if (prompt.classList.contains('plan-prompt') && allowed) {
            const permSel = document.getElementById('cc-permission-mode-inline');
            if (permSel) permSel.value = 'default';
        }
    }
}

// ── AskUserQuestion / ExitPlanMode Rendering ──

function renderAskUserQuestion(questions, toolId) {
    if (!streamingDiv) return;
    const contentEl = streamingDiv.querySelector('.message-content');

    for (const q of questions) {
        const block = document.createElement('div');
        block.className = 'ask-question-block';
        block.innerHTML = '<div class="ask-question-header">' + escapeHtml(q.header || 'Question') + '</div>' +
            '<div class="ask-question-text">' + escapeHtml(q.question) + '</div>' +
            '<div class="ask-question-options"></div>';

        const optionsEl = block.querySelector('.ask-question-options');
        for (const opt of (q.options || [])) {
            const btn = document.createElement('button');
            btn.className = 'ask-question-option';
            btn.innerHTML = '<strong>' + escapeHtml(opt.label) + '</strong>' +
                (opt.description ? '<span>' + escapeHtml(opt.description) + '</span>' : '');
            btn.addEventListener('click', () => {
                const input = document.getElementById('user-input');
                input.value = opt.label;
                input.focus();
                // Mark selected
                optionsEl.querySelectorAll('.ask-question-option').forEach(b => b.classList.remove('selected'));
                btn.classList.add('selected');
            });
            optionsEl.appendChild(btn);
        }
        contentEl.appendChild(block);
    }
    scrollToBottom();
}

function renderPlanReady(plan, planFile, toolId) {
    // Show as a persistent bar in the messages container (not inside streamingDiv which
    // gets destroyed on stream_end — by then the user hasn't had a chance to click anything).
    hidePlanBar();
    const container = document.getElementById('messages');
    const bar = document.createElement('div');
    bar.id = 'plan-bar';
    bar.className = 'retry-bar plan-bar';
    bar.innerHTML =
        '<span class="plan-bar-label">Plan ready' +
        (planFile ? ' — <code>' + escapeHtml(planFile) + '</code>' : '') + '</span>' +
        '<button class="btn-small plan-action-btn approve" id="btn-plan-approve">Approve</button>' +
        '<button class="btn-small plan-action-btn revise" id="btn-plan-revise">Revise</button>';

    bar.querySelector('#btn-plan-approve').addEventListener('click', () => {
        hidePlanBar();
        const input = document.getElementById('user-input');
        input.value = 'Approved, proceed with the plan.';
        sendMessage();
    });
    bar.querySelector('#btn-plan-revise').addEventListener('click', () => {
        hidePlanBar();
        const input = document.getElementById('user-input');
        input.value = "I'd like to revise the plan: ";
        input.focus();
        // Move cursor to end
        input.selectionStart = input.selectionEnd = input.value.length;
    });

    container.appendChild(bar);
    scrollToBottom();
}

function hidePlanBar() {
    const existing = document.getElementById('plan-bar');
    if (existing) existing.remove();
}
