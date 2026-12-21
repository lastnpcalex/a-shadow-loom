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
    const isPush = data.approval_method === 'loom_file_push' || data.tool_name === 'PushFiles';
    let selectedGrantDir = '';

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
    } else if (isPush) {
        const formatPushBytes = bytes => {
            const n = Number(bytes);
            if (!Number.isFinite(n) || n < 0) return '';
            if (n < 1024) return `${n} B`;
            if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
            if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
            return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
        };
        const isDestructive = data.risk_level === 'destructive';
        prompt.className = 'permission-prompt push-prompt' + (isDestructive ? ' destructive-permission' : '');
        const pushReq = data.push_request || data.tool_input?.push_request || {};
        const files = Array.isArray(pushReq.files) ? pushReq.files : [];
        const scopeOptions = Array.isArray(pushReq.grant_scope_options) ? pushReq.grant_scope_options : [];
        selectedGrantDir = pushReq.default_grant_dir || scopeOptions[0] || '';
        const riskReason = escapeHtml(data.risk_reason || '');
        const canAlways = data.supports_allow_all !== false && scopeOptions.length > 0;
        const rowsHtml = files.map(f => {
            const sizeText = formatPushBytes(f.bytes);
            const badges = [
                f.will_overwrite
                    ? '<span class="push-file-badge is-overwrite">OVERWRITE</span>'
                    : '<span class="push-file-badge is-new">NEW</span>',
                f.will_create_dir ? '<span class="push-file-badge is-folder">+FOLDER</span>' : '',
            ].filter(Boolean).join(' ');
            return '<div class="push-file-row">' +
                '<div class="push-file-src"><code>' + escapeHtml(f.source_rel || '') + '</code>' +
                (sizeText ? '<span class="push-file-size">' + escapeHtml(sizeText) + '</span>' : '') +
                '<span class="push-file-badges">' + badges + '</span></div>' +
                '<div class="push-file-dst">&rarr; <code>' + escapeHtml(f.destination || '') + '</code></div>' +
                '</div>';
        }).join('');
        // Grant folders are untrusted path text. The pills are built with DOM
        // properties below; only static markup and escaped text use innerHTML.
        const pillsHtml = canAlways
            ? '<div class="push-scope-picker">' +
              '<div class="push-scope-label">Folder saved if you click Allow always:</div>' +
              '<div class="push-scope-pills"></div>' +
              '<div class="push-scope-hint">Saves <code></code> (and subfolders) for this workspace across restarts.</div>' +
              '</div>'
            : (data.rule_preview ? '<div class="permission-tool">' + escapeHtml(data.rule_preview) + '</div>' : '');
        const allowAlwaysBtn = canAlways
            ? '<button type="button" class="btn-permission allow-all" data-perm-action="allow-all">Allow always</button>'
            : '';
        prompt.innerHTML = '<div class="permission-header">' +
            '<span class="permission-icon">' + (isDestructive ? '&#x26A0;' : '&#x1F4E4;') + '</span>' +
            '<span class="permission-title">' + (isDestructive ? 'File Push Request — Warning' : 'File Push Request') + '</span>' +
            '</div>' +
            '<div class="permission-body">' +
            (riskReason ? '<div class="permission-risk">' + riskReason + '</div>' : '') +
            '<div class="push-file-list">' + (rowsHtml || '<pre>' + escapeHtml(data.input_summary || '') + '</pre>') + '</div>' +
            pillsHtml +
            '</div>' +
            '<input class="permission-feedback-input" type="text" maxlength="4000" placeholder="Optional note to the agent">' +
            '<div class="permission-actions">' +
            '<button type="button" class="btn-permission allow" data-perm-action="allow">Allow once</button>' +
            allowAlwaysBtn +
            '<button type="button" class="btn-permission deny" data-perm-action="deny">Deny</button>' +
            '</div>';
        prompt.querySelectorAll('.btn-permission').forEach(btn => {
            btn.dataset.requestId = String(data.request_id ?? '');
        });
        const pillsHost = prompt.querySelector('.push-scope-pills');
        if (pillsHost) {
            scopeOptions.forEach((rawOpt, idx) => {
                const opt = String(rawOpt ?? '');
                const active = opt === selectedGrantDir || (!selectedGrantDir && idx === 0);
                const btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'push-scope-pill' + (active ? ' active' : '');
                btn.dataset.grantDir = opt;
                btn.title = opt;
                btn.setAttribute('aria-pressed', active ? 'true' : 'false');
                btn.textContent = opt;
                pillsHost.appendChild(btn);
            });
        }
        const initialHintCode = prompt.querySelector('.push-scope-hint code');
        if (initialHintCode) initialHintCode.textContent = selectedGrantDir;
        prompt.querySelectorAll('.push-scope-pill').forEach(pill => {
            pill.addEventListener('click', () => {
                selectedGrantDir = pill.dataset.grantDir || '';
                prompt.querySelectorAll('.push-scope-pill').forEach(other => {
                    const isActive = other === pill;
                    other.classList.toggle('active', isActive);
                    other.setAttribute('aria-pressed', isActive ? 'true' : 'false');
                });
                const hintCode = prompt.querySelector('.push-scope-hint code');
                if (hintCode) hintCode.textContent = selectedGrantDir;
            });
        });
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

            if (!State.ws || State.ws.readyState !== WebSocket.OPEN) {
                showToast('Reconnect before responding to this request.', 'error');
                return;
            }
            const wsPayload = {
                action: 'permission_response',
                request_id: requestId,
                allow, always, feedback,
            };
            if (isPush && always && selectedGrantDir) {
                wsPayload.grant_dir = selectedGrantDir;
            }
            State.ws.send(JSON.stringify(wsPayload));
            window._lastPermissionUiDismissAt = Date.now();
            resolvePermissionPrompt(requestId, allow);
            resolvePermissionNotification(requestId, allow, feedback);
        });
    });

    // Show newest pending requests first.
    contentEl.insertBefore(prompt, contentEl.firstChild);
    scrollToBottom();
}

function _permissionPromptHost(data) {
    // During an active stream, anchor permission prompts in a dedicated dock
    // directly above .stream-thinking-footer ("Looming...") so subsequent tool
    // calls or streaming output in .message-content never bury pending prompts.
    // Outside an active stream, reuse a bottom-anchored standalone prompt card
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
        if (!streamingDiv) return null;
        let dock = streamingDiv.querySelector(':scope > .permission-prompt-dock');
        if (!dock) {
            dock = document.createElement('div');
            dock.className = 'permission-prompt-dock';
        }
        const footer = streamingDiv.querySelector(':scope > .stream-thinking-footer, :scope > .message-footer');
        streamingDiv.insertBefore(dock, footer || null);
        return dock;
    }

    const container = document.getElementById('messages');
    if (!container) return null;
    let host = container.querySelector(':scope > .message.permission-message');
    if (!host) {
        host = document.createElement('div');
        host.className = 'message assistant permission-message';
        host.innerHTML = '<div class="message-header">' +
            '<span class="message-role">Loom</span>' +
            '</div>' +
            '<div class="message-content permission-prompt-dock"></div>';
    }
    const planBar = container.querySelector(':scope > #plan-bar');
    container.insertBefore(host, planBar || null);
    return host.querySelector('.permission-prompt-dock') || host.querySelector('.message-content');
}

function resolvePermissionPrompt(requestId, allowed) {
    // A decision can arrive while the stream card is still being rebuilt.
    if (State._pendingPermPrompts?.length) {
        State._pendingPermPrompts = State._pendingPermPrompts.filter(p => p.request_id !== requestId);
    }
    const prompt = document.querySelector(`.permission-prompt[data-request-id="${requestId}"]`);
    if (!prompt) return;
    if (prompt.classList.contains('plan-prompt') && allowed) {
        const permSel = document.getElementById('cc-permission-mode-inline');
        if (permSel) permSel.value = 'default';
    }
    const host = prompt.closest('.permission-message');
    prompt.remove();
    if (host && !host.querySelector('.permission-prompt')) host.remove();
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
