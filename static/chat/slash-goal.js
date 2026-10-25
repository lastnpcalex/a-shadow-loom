/**
 * Loom — Slash commands, skills and Codex goals
 *
 * Extracted verbatim from static/chat.js (formerly lines 3667-4498); classic script, globals preserved.
 * Responsibilities: Skill cache, slash translation, /goal handling, meta commands and autocomplete.
 * Depends on: State, API, sendMessage (chat/send-queue is still in chat.js)
 */

// ── Skills / Slash Commands ──

let _cachedSkills = null;  // cached from /api/skills
let _cachedSkillsKey = null;

async function _loadSkills() {
    const modelKey = State.currentConv?.cc_model || State.currentConv?.local_model || '';
    const cacheKey = `${State.currentConvId || ''}:${State.currentConv?.mode || ''}:${modelKey}`;
    if (_cachedSkills && _cachedSkillsKey === cacheKey) return _cachedSkills;
    try {
        const convParam = State.currentConvId ? `?conv_id=${State.currentConvId}` : '';
        _cachedSkills = await API.get(`/api/skills${convParam}`);
        _cachedSkillsKey = cacheKey;
    } catch {
        _cachedSkills = [];
        _cachedSkillsKey = cacheKey;
    }
    return _cachedSkills;
}

function _getModeLabel(conv) {
    if (!conv) return 'system';
    const mode = conv.mode || 'weave';
    if (mode.toLowerCase() === 'weave') return mode;
    const agentKind = _agentKindForModel(conv.cc_model || conv.local_model || '', conv);
    if (agentKind) return agentKind;
    return mode;
}


/** Candidates for the "/" autocomplete. Retired sessions do not advertise tools. */
async function _slashCandidates() {
    if (_retiredHarnessMode(State.currentConv)) return [];
    return _loadSkills();
}

function _invalidateSkillsCache() {
    _cachedSkills = null;
    _cachedSkillsKey = null;
}

/**
 * Translate a /slash command into a natural language prompt for CC.
 * Returns null if the input is not a slash command.
 */
function _translateSlashCommand(content, skills) {
    if (!content.startsWith('/')) return null;
    const match = content.match(/^\/(\S+)\s*(.*)?$/);
    if (!match) return null;

    const cmdName = match[1].toLowerCase();
    const args = (match[2] || '').trim();

    const skill = skills.find(s =>
        s.command === `/${cmdName}` || s.name === cmdName
    );

    if (!skill) return null;

    // Meta commands are handled by Loom natively, not sent to CC
    if (skill.mode === 'meta') {
        return { meta: true, skillName: skill.name, args };
    }

    let prompt = skill.prompt_template || `Run the ${skill.name} skill.`;
    prompt = prompt.replace('{args}', args || '');

    // If user provided args and template didn't have {args}, append them
    if (args && !skill.prompt_template?.includes('{args}')) {
        prompt += `\n\nAdditional context: ${args}`;
    }

    return { prompt, skillName: skill.name };
}

function _isCodexConversation() {
    const conv = State.currentConv;
    if (!conv) return false;
    return (conv.mode || '').toLowerCase() === 'codex';
}

function _addChatSystemMessage(html, extraClass = '') {
    const container = document.getElementById('messages');
    if (!container) return;
    const el = document.createElement('div');
    el.className = 'system-message ' + extraClass;
    el.innerHTML = html;
    container.appendChild(el);
    el.scrollIntoView({ behavior: 'smooth' });
}

function _goalPayloadWithBudget(payload) {
    if (!payload.objective) return payload;
    const match = payload.objective.match(/\s+--budget\s+(\d+)\s*$/i);
    if (!match) return payload;
    return {
        ...payload,
        objective: payload.objective.slice(0, match.index).trim(),
        token_budget: Number(match[1]),
    };
}

function _parseGoalCommand(args) {
    const text = (args || '').trim();
    if (!text) return { action: 'get' };

    const parts = text.split(/\s+/);
    const verb = parts[0].toLowerCase();
    const rest = parts.slice(1).join(' ').trim();

    if (['clear', 'reset', 'off'].includes(verb)) return { action: 'clear' };
    if (verb === 'pause') return { action: 'pause' };
    if (verb === 'resume') return { action: 'resume' };
    if (['view', 'show', 'status'].includes(verb)) return { action: 'get' };
    if (['set', 'edit'].includes(verb)) {
        if (!rest) return { error: '/goal needs an objective.' };
        return _goalPayloadWithBudget({ action: 'set', objective: rest });
    }
    return _goalPayloadWithBudget({ action: 'set', objective: text, start: true });
}

function _codexGoalFromState() {
    const conv = State.currentConv;
    if (!conv) return null;
    const objective = (conv.codex_goal_objective || '').trim();
    if (!objective) return null;
    return {
        objective,
        status: conv.codex_goal_status || 'active',
        tokenBudget: conv.codex_goal_token_budget || null,
        tokensUsed: conv.codex_goal_tokens_used || 0,
        timeUsedSeconds: conv.codex_goal_time_used_seconds || 0,
    };
}

function _applyCodexGoalResult(data) {
    if (!State.currentConv || !data) return;
    const goal = data.goal || null;
    if (data.thread_id) State.currentConv.claude_session_id = data.thread_id;
    State.currentConv.codex_goal_objective = goal ? goal.objective : null;
    State.currentConv.codex_goal_status = goal ? (goal.status || 'active') : null;
    State.currentConv.codex_goal_token_budget = goal ? (goal.tokenBudget || null) : null;
    State.currentConv.codex_goal_tokens_used = goal ? (goal.tokensUsed || 0) : 0;
    State.currentConv.codex_goal_time_used_seconds = goal ? (goal.timeUsedSeconds || 0) : 0;
    renderCodexGoalRow();
}

function _formatCodexGoalResult(data) {
    const goal = data && data.goal;
    if (!goal) {
        return data && data.action === 'clear'
            ? 'Codex goal cleared.'
            : 'No Codex goal is set.';
    }
    const status = goal.status || 'active';
    const lines = [`Codex goal (${status})`, '', goal.objective || ''];
    if (goal.tokenBudget) lines.push('', `Token budget: ${goal.tokenBudget}`);
    if (goal.tokensUsed || goal.timeUsedSeconds) {
        lines.push(`Progress: ${goal.tokensUsed || 0} tokens, ${goal.timeUsedSeconds || 0}s`);
    }
    return `<pre style="font-size:0.85em;color:var(--text-muted);white-space:pre-wrap">${escapeHtml(lines.join('\n'))}</pre>`;
}

async function _postCodexGoal(payload, { systemMessage = false, toast = true } = {}) {
    const convId = State.currentConvId;
    if (!convId) throw new Error('No conversation selected');
    if (!_isCodexConversation()) throw new Error('/goal is only available for Codex conversations');
    if (toast) showToast(payload.action === 'get' ? 'Reading Codex goal...' : 'Updating Codex goal...');
    const data = await API.post(`/api/conversations/${convId}/codex-goal`, payload);
    if (State.currentConvId === convId) {
        _applyCodexGoalResult(data);
        if (systemMessage) _addChatSystemMessage(_formatCodexGoalResult(data));
    }
    return data;
}

function _codexGoalProgressText(goal) {
    if (!goal) return '0 tokens, 0s';
    const tokens = Number(goal.tokensUsed || 0);
    const seconds = Number(goal.timeUsedSeconds || 0);
    const budget = goal.tokenBudget ? ` / ${goal.tokenBudget}` : '';
    return `${tokens}${budget} tokens, ${seconds}s`;
}

function _setCodexGoalModalBusy(busy) {
    document.querySelectorAll('#modal-codex-goal button, #modal-codex-goal textarea, #modal-codex-goal input')
        .forEach(el => { el.disabled = !!busy; });
    if (!busy) _populateCodexGoalModal();
}

function _populateCodexGoalModal() {
    const goal = _codexGoalFromState();
    const status = goal ? (goal.status || 'active') : 'none';
    const statusEl = document.getElementById('codex-goal-window-status');
    const objectiveEl = document.getElementById('codex-goal-objective-input');
    const budgetEl = document.getElementById('codex-goal-budget-input');
    const progressEl = document.getElementById('codex-goal-progress');
    const toggleBtn = document.getElementById('btn-codex-goal-modal-toggle');
    const clearBtn = document.getElementById('btn-codex-goal-modal-clear');
    const startBtn = document.getElementById('btn-codex-goal-modal-start');

    if (statusEl) {
        statusEl.dataset.status = status;
        statusEl.textContent = goal ? `Goal ${status}` : 'No goal set';
    }
    if (objectiveEl) objectiveEl.value = goal?.objective || '';
    if (budgetEl) budgetEl.value = goal?.tokenBudget || '';
    if (progressEl) progressEl.textContent = _codexGoalProgressText(goal);
    if (toggleBtn) {
        toggleBtn.textContent = status === 'paused' ? 'Resume' : 'Pause';
        toggleBtn.disabled = !goal;
    }
    if (clearBtn) clearBtn.disabled = !goal;
    if (startBtn) startBtn.disabled = !goal || status === 'paused';
}

async function openCodexGoalWindow({ refresh = false, focus = false } = {}) {
    if (!_isCodexConversation()) {
        showToast('/goal is only available for Codex conversations', 'error');
        return;
    }
    _populateCodexGoalModal();
    const modal = document.getElementById('modal-codex-goal');
    if (modal) modal.classList.remove('hidden');
    if (refresh) {
        try {
            _setCodexGoalModalBusy(true);
            await _postCodexGoal({ action: 'get' }, { systemMessage: false, toast: false });
            _populateCodexGoalModal();
        } catch (err) {
            const msg = err.detail || err.message || 'Codex goal command failed';
            showToast(msg, 'error');
        } finally {
            _setCodexGoalModalBusy(false);
        }
    }
    if (focus) {
        setTimeout(() => document.getElementById('codex-goal-objective-input')?.focus(), 0);
    }
}

function renderCodexGoalRow() {
    const row = document.getElementById('codex-goal-row');
    if (!row) return;
    row.classList.add('hidden');
    const statusEl = document.getElementById('codex-goal-status');
    const objectiveEl = document.getElementById('codex-goal-objective');
    const editBtn = document.getElementById('btn-codex-goal-edit');
    const toggleBtn = document.getElementById('btn-codex-goal-toggle');
    const clearBtn = document.getElementById('btn-codex-goal-clear');
    const isCodex = _isCodexConversation();
    if (!isCodex) return;
    row.classList.toggle('hidden', State.currentView !== 'chat' || !_codexGoalFromState());
    if (typeof syncWorkspaceLayout === 'function') syncWorkspaceLayout();

    const goal = _codexGoalFromState();
    const status = goal ? (goal.status || 'active') : 'none';
    if (statusEl) statusEl.textContent = status;
    if (objectiveEl) {
        objectiveEl.textContent = goal ? goal.objective : 'No goal set';
        objectiveEl.title = goal ? goal.objective : 'No Codex goal set';
    }
    if (editBtn) editBtn.textContent = goal ? 'Edit' : 'Set';
    if (toggleBtn) {
        const paused = status === 'paused';
        toggleBtn.textContent = paused ? 'Resume' : 'Pause';
        toggleBtn.disabled = !goal;
        toggleBtn.title = paused ? 'Resume Codex goal' : 'Pause Codex goal';
    }
    if (clearBtn) clearBtn.disabled = !goal;
    _populateCodexGoalModal();
}

function initCodexGoalControls() {
    const viewBtn = document.getElementById('btn-codex-goal-view');
    const editBtn = document.getElementById('btn-codex-goal-edit');
    const toggleBtn = document.getElementById('btn-codex-goal-toggle');
    const clearBtn = document.getElementById('btn-codex-goal-clear');
    const modalSaveBtn = document.getElementById('btn-codex-goal-modal-save');
    const modalToggleBtn = document.getElementById('btn-codex-goal-modal-toggle');
    const modalClearBtn = document.getElementById('btn-codex-goal-modal-clear');
    const modalStartBtn = document.getElementById('btn-codex-goal-modal-start');
    if (!viewBtn || viewBtn.dataset.codexGoalBound === '1') return;
    viewBtn.dataset.codexGoalBound = '1';

    viewBtn.addEventListener('click', () => openCodexGoalWindow({ refresh: true }));

    editBtn?.addEventListener('click', () => openCodexGoalWindow({ refresh: true, focus: true }));

    modalSaveBtn?.addEventListener('click', async () => {
        const text = (document.getElementById('codex-goal-objective-input')?.value || '').trim();
        if (!text) {
            showToast('/goal needs an objective.', 'error');
            return;
        }
        const budgetRaw = (document.getElementById('codex-goal-budget-input')?.value || '').trim();
        const payload = { action: 'set', objective: text };
        if (budgetRaw) payload.token_budget = Number(budgetRaw);
        try {
            _setCodexGoalModalBusy(true);
            await _postCodexGoal(payload, { systemMessage: false });
            _populateCodexGoalModal();
            showToast('Codex goal updated');
        } catch (err) {
            const msg = err.detail || err.message || 'Codex goal command failed';
            showToast(msg, 'error');
        } finally {
            _setCodexGoalModalBusy(false);
        }
    });

    const toggleGoal = async () => {
        const current = _codexGoalFromState();
        if (!current) return;
        const action = current.status === 'paused' ? 'resume' : 'pause';
        try {
            _setCodexGoalModalBusy(true);
            await _postCodexGoal({ action }, { systemMessage: false });
            _populateCodexGoalModal();
            showToast(action === 'resume' ? 'Codex goal resumed' : 'Codex goal paused');
        } catch (err) {
            const msg = err.detail || err.message || 'Codex goal command failed';
            showToast(msg, 'error');
        } finally {
            _setCodexGoalModalBusy(false);
        }
    };
    toggleBtn?.addEventListener('click', toggleGoal);
    modalToggleBtn?.addEventListener('click', toggleGoal);

    clearBtn?.addEventListener('click', () => openCodexGoalWindow({ refresh: false }));

    modalClearBtn?.addEventListener('click', async () => {
        if (!_codexGoalFromState()) return;
        try {
            _setCodexGoalModalBusy(true);
            await _postCodexGoal({ action: 'clear' }, { systemMessage: false });
            _populateCodexGoalModal();
            showToast('Codex goal cleared');
        } catch (err) {
            const msg = err.detail || err.message || 'Codex goal command failed';
            showToast(msg, 'error');
        } finally {
            _setCodexGoalModalBusy(false);
        }
    });

    modalStartBtn?.addEventListener('click', async () => {
        const current = _codexGoalFromState();
        if (!current || current.status === 'paused') return;
        document.getElementById('modal-codex-goal')?.classList.add('hidden');
        try {
            await _startCodexGoalTurn(current.objective);
        } catch (err) {
            const msg = err.detail || err.message || 'Failed to start Codex goal';
            showToast(msg, 'error');
        }
    });

    renderCodexGoalRow();
}

async function _startCodexGoalTurn(objective) {
    if (!objective) return;
    const convId = State.currentConvId;
    const parentId = _currentVisibleLeafId();
    const payload = {
        role: 'user',
        content: objective,
        send_intent: 'continue',
        generation_count: State.branchCount || 1,
        launch_generation: true,
    };
    Object.assign(payload, await _messageTopologyContract(parentId, 'continue', convId));
    _attachCCSettings(payload);
    const msg = await API.post(`/api/conversations/${convId}/messages`, payload);
    _acceptMessageCursor(msg, convId);
    if (!_sameConvId(State.currentConvId, convId)) return;
    if (msg.queued) _queuedGeneration = msg;
    if (!State.messages.some(existing => _sameMessageId(existing.id, msg.id))) {
        State.messages.push(msg);
    }
    renderMessages();
    scrollToBottom(true);
    if (msg.queued) {
        showToast('Goal queued behind the running turn');
        return;
    }
    showGenStatus('Starting goal...');
    if (!Array.isArray(msg.generation_ids)) {
        _triggerParallelGenerate(1, msg.id, {
            convId,
            threadId: msg.loom_thread_id,
        });
    }
}

/**
 * Handle meta commands that Loom processes natively (not sent to CC).
 */
function _handleMetaCommand(name, args) {
    function addSystemMessage(html, extraClass = '') {
        _addChatSystemMessage(html, extraClass);
    }

    switch (name) {
        case 'plan':
            if (!State.currentConvId) {
                showToast('No conversation selected', 'error');
                break;
            }
            API.get(`/api/conversations/${State.currentConvId}/artifacts`).then(res => {
                const artifacts = res.artifacts || [];
                const planFile = artifacts.find(a => a.name.toLowerCase() === 'implementation_plan.md');
                if (!planFile) {
                    addSystemMessage('No active implementation plan (`implementation_plan.md`) found. Run a slash command or ask the assistant to create a plan first.');
                    return;
                }
                fetch(`/api/conversations/${State.currentConvId}/file?path=${encodeURIComponent(planFile.path)}`)
                    .then(r => {
                        if (!r.ok) throw new Error(r.statusText);
                        return r.text();
                    })
                    .then(content => {
                        previewArtifact(planFile.name, content);
                    })
                    .catch(err => showToast('Failed to load plan: ' + err, 'error'));
            }).catch(err => showToast('Failed to check workspace artifacts: ' + err, 'error'));
            break;
        case 'tasks':
        case 'task':
            if (!State.currentConvId) {
                showToast('No conversation selected', 'error');
                break;
            }
            API.get(`/api/conversations/${State.currentConvId}/artifacts`).then(res => {
                const artifacts = res.artifacts || [];
                const taskFile = artifacts.find(a => a.name.toLowerCase() === 'task.md' || a.name.toLowerCase() === 'tasks.md');
                if (!taskFile) {
                    addSystemMessage('No active task list found. Create a `task.md` file in the workspace to get started.');
                    return;
                }
                fetch(`/api/conversations/${State.currentConvId}/file?path=${encodeURIComponent(taskFile.path)}`)
                    .then(r => {
                        if (!r.ok) throw new Error(r.statusText);
                        return r.text();
                    })
                    .then(content => {
                        const cleanHtml = formatContent(content);
                        addSystemMessage(`<div class="markdown-body" style="font-size:0.9em;color:var(--text-secondary)">${cleanHtml}</div>`, 'task-list-system');
                    })
                    .catch(err => showToast('Failed to load task file: ' + err, 'error'));
            }).catch(err => showToast('Failed to check workspace artifacts: ' + err, 'error'));
            break;
        case 'goal': {
            if (!State.currentConvId) {
                showToast('No conversation selected', 'error');
                break;
            }
            if (!_isCodexConversation()) {
                showToast('/goal is only available for Codex conversations', 'error');
                break;
            }
            const payload = _parseGoalCommand(args);
            if (payload.error) {
                addSystemMessage(escapeHtml(payload.error));
                showToast(payload.error, 'error');
                break;
            }
            _postCodexGoal(payload, { systemMessage: true }).then(data => {
                if (payload.start && data.goal && payload.objective) {
                    showToast('Starting Codex goal...');
                    _startCodexGoalTurn(payload.objective).catch(err => {
                        const msg = err.detail || err.message || 'Failed to start Codex goal';
                        addSystemMessage(escapeHtml(msg));
                        showToast(msg, 'error');
                    });
                } else {
                    if (payload.action === 'get') showToast(data.goal ? 'Codex goal loaded' : 'No active Codex goal');
                    else if (payload.action === 'clear') showToast('Codex goal cleared');
                    else if (payload.action === 'pause') showToast('Codex goal paused');
                    else if (payload.action === 'resume') showToast('Codex goal resumed');
                    else showToast(data.goal ? 'Codex goal updated' : 'No active Codex goal');
                }
            }).catch(err => {
                const msg = err.detail || err.message || 'Codex goal command failed';
                addSystemMessage(escapeHtml(msg));
                showToast(msg, 'error');
            });
            break;
        }
        case 'artifacts':
        case 'artifact':
            if (!State.currentConvId) {
                showToast('No conversation selected', 'error');
                break;
            }
            if (name === 'artifact' && args) {
                const targetName = args.trim().toLowerCase();
                API.get(`/api/conversations/${State.currentConvId}/artifacts`).then(res => {
                    const artifacts = res.artifacts || [];
                    const match = artifacts.find(a => a.name.toLowerCase() === targetName || a.name.toLowerCase().replace('.md', '') === targetName);
                    if (!match) {
                        showToast(`Artifact "${args}" not found`, 'error');
                        return;
                    }
                    fetch(`/api/conversations/${State.currentConvId}/file?path=${encodeURIComponent(match.path)}`)
                        .then(r => {
                            if (!r.ok) throw new Error(r.statusText);
                            return r.text();
                        })
                        .then(content => {
                            previewArtifact(match.name, content);
                        })
                        .catch(err => showToast('Failed to load artifact: ' + err, 'error'));
                }).catch(err => showToast('Failed to list artifacts: ' + err, 'error'));
                break;
            }
            API.get(`/api/conversations/${State.currentConvId}/artifacts`).then(res => {
                const artifacts = res.artifacts || [];
                if (artifacts.length === 0) {
                    addSystemMessage('No planning or artifact files found in this workspace.');
                    return;
                }
                let html = `<div style="font-size:0.9em;color:var(--text-secondary)">`;
                html += `<strong style="color:var(--cyan)">Project Artifacts:</strong><ul style="margin:8px 0;padding-left:20px;list-style-type:square">`;
                artifacts.forEach(a => {
                    const sizeKB = Math.round(a.size / 102) / 10;
                    html += `<li style="margin-bottom:4px">`
                        + `<a href="#" class="artifact-link" data-path="${escapeHtml(a.path)}" data-name="${escapeHtml(a.name)}" style="color:var(--cyan);text-decoration:underline">${escapeHtml(a.name)}</a> `
                        + `<span style="font-size:0.8em;color:var(--text-dim)">(${sizeKB} KB)</span>`
                        + `</li>`;
                });
                html += `</ul></div>`;
                addSystemMessage(html);
            }).catch(err => {
                showToast('Failed to fetch artifacts: ' + err, 'error');
            });
            break;
        case 'help':
            // Alias for /skills — show all available commands
            _handleMetaCommand('skills', args);
            break;
        case 'skills':
            _loadSkills().then(skills => {
                const lines = skills.map(s =>
                    `${s.command}  [${s.source}/${s.mode || 'headless'}]  ${s.description || ''}`
                );
                showToast(`${skills.length} commands available`, 3000);
                // Show as a system message in chat
                const container = document.getElementById('messages-container');
                if (container) {
                    const el = document.createElement('div');
                    el.className = 'system-message';
                    el.innerHTML = `<pre style="font-size:0.85em;color:var(--text-dim);white-space:pre-wrap">`
                        + `Available commands (${skills.length}):\n\n`
                        + escapeHtml(lines.join('\n'))
                        + `</pre>`;
                    container.appendChild(el);
                    el.scrollIntoView({ behavior: 'smooth' });
                }
            });
            break;
        case 'status':
            showToast(State.isGenerating ? 'Generation in progress...' : 'Idle — no active generation');
            break;
        case 'stats':
        case 'usage':
            API.get('/api/health').then(h => {
                showToast(`Uptime: ${Math.round((h.uptime || 0) / 60)}m | Conversations: ${h.conversations || '?'}`, 4000);
            }).catch(() => showToast('Could not fetch stats'));
            break;
        case 'permissions':
            showToast('Permissions are managed via the notification bell', 3000);
            break;
        case 'export':
            if (State.currentConvId) {
                window.open(`/api/conversations/${State.currentConvId}/export`, '_blank');
                showToast('Exporting conversation...');
            } else {
                showToast('No conversation selected');
            }
            break;
        case 'settings':
            // Open settings panel if it exists
            const settingsBtn = document.querySelector('[data-action="settings"]') || document.getElementById('settings-btn');
            if (settingsBtn) settingsBtn.click();
            else showToast('Settings panel not available');
            break;
        case 'fast':
            showToast('Fast mode toggle — configure in conversation settings', 3000);
            break;
        case 'passes':
            showToast('Review passes — configure in conversation settings', 3000);
            break;
        case 'privacy':
            showToast('Privacy settings — configure in Claude Code directly', 3000);
            break;
        case 'hooks':
            API.get('/api/cc-hooks').then(data => {
                const container = document.getElementById('messages-container');
                if (!container) { showToast('Could not display hooks'); return; }
                const el = document.createElement('div');
                el.className = 'system-message';
                const hookEntries = data.hooks || {};
                if (Object.keys(hookEntries).length === 0) {
                    el.innerHTML = `<pre style="font-size:0.85em;color:var(--text-dim);white-space:pre-wrap">No CC hooks configured.\n\nSearched:\n${(data.paths || []).map(p => '  ' + p).join('\n')}</pre>`;
                } else {
                    let lines = 'CC Hooks:\n\n';
                    for (const [file, hooks] of Object.entries(hookEntries)) {
                        lines += `── ${file} ──\n`;
                        for (const [event, rules] of Object.entries(hooks)) {
                            lines += `  ${event}:\n`;
                            const ruleList = Array.isArray(rules) ? rules : [rules];
                            for (const rule of ruleList) {
                                const cmd = rule.command || rule.cmd || JSON.stringify(rule);
                                const matcher = rule.matcher ? ` (${rule.matcher})` : '';
                                lines += `    → ${cmd}${matcher}\n`;
                            }
                        }
                        lines += '\n';
                    }
                    el.innerHTML = `<pre style="font-size:0.85em;color:var(--text-dim);white-space:pre-wrap">${escapeHtml(lines)}</pre>`;
                }
                container.appendChild(el);
                el.scrollIntoView({ behavior: 'smooth' });
            }).catch(() => showToast('Failed to read hooks config'));
            break;
        case 'compact': {
            const cursor = State.loomCursor;
            const parentId = _currentVisibleLeafId();
            if (!State.ws || State.ws.readyState !== WebSocket.OPEN) {
                showToast('Reconnect before preparing a checkpoint', 'error');
                break;
            }
            if (!cursor || cursor.leaf_message_id !== parentId || parentId == null) {
                showToast('Select the exact branch to compact first', 'error');
                break;
            }
            State.ws.send(JSON.stringify({
                action: 'compact', parent_id: parentId,
                client_instance_id: _loomClientInstanceId,
                loom_thread_id: cursor.thread_id, cursor_revision: cursor.revision,
                focus: args || '',
            }));
            showToast('Preparing checkpoint on the configured local model...', 5000);
            break;
        }
        case 'clear': {
            // Start a fresh branch from the current point
            if (!State.currentConvId) { showToast('No conversation selected'); break; }
            const leaf = State.messages[State.messages.length - 1];
            if (!leaf) { showToast('No messages to branch from'); break; }
            API.post(`/api/conversations/${State.currentConvId}/messages`, {
                role: 'system',
                content: '[Fresh branch started by user]',
                parent_id: leaf.id,
            }).then(marker => {
                switchToBranch(marker.id, marker.id);
                showToast('Fresh branch started');
            }).catch(() => showToast('Failed to create branch', 'error'));
            break;
        }
        case 'compact-test': {
            // Simulate full compact branching flow — creates a real system message
            if (!State.currentConvId) { showToast('No conversation selected'); break; }
            const ctLeaf = State.messages[State.messages.length - 1];
            if (!ctLeaf) { showToast('No messages to compact from'); break; }
            API.post(`/api/conversations/${State.currentConvId}/messages`, {
                role: 'system',
                content: '[CC context compactified (test) — 185,000 tokens before]',
                parent_id: ctLeaf.id,
            }).then(marker => {
                showToast('Compact test — switching to new branch', 3000);
                switchToBranch(marker.id, marker.id);
            }).catch(() => showToast('Failed to create test compact marker', 'error'));
            break;
        }
        default:
            showToast(`/${name} is handled locally but not yet implemented`, 3000);
    }
}

/**
 * Initialize slash command autocomplete on the input textarea.
 */
function _initSlashAutocomplete() {
    const input = document.getElementById('user-input');
    const container = document.getElementById('input-area') || input.parentElement;

    // Create autocomplete dropdown
    const dropdown = document.createElement('div');
    dropdown.id = 'slash-autocomplete';
    dropdown.className = 'slash-autocomplete hidden';
    container.style.position = 'relative';
    container.appendChild(dropdown);

    let _selectedIdx = -1;
    let _currentMatches = [];

    input.addEventListener('input', async () => {
        const val = input.value;
        if (!val.startsWith('/') || val.includes('\n')) {
            dropdown.classList.add('hidden');
            _currentMatches = [];
            return;
        }
        const query = val.slice(1).toLowerCase();
        // Show loading spinner on first fetch
        if (!_cachedSkills) {
            dropdown.innerHTML = '<div class="slash-item slash-loading"><span class="slash-desc">Loading commands...</span></div>';
            dropdown.classList.remove('hidden');
        }
        const skills = await _slashCandidates();
        // Filter by prefix first (for Tab completion), then fuzzy
        const prefixMatches = skills.filter(s =>
            s.name.toLowerCase().startsWith(query) ||
            (s.command || '').toLowerCase().startsWith('/' + query)
        );
        const fuzzyMatches = query
            ? skills.filter(s =>
                !prefixMatches.includes(s) && (
                    s.name.toLowerCase().includes(query) ||
                    (s.description || '').toLowerCase().includes(query)
                )
              )
            : [];
        const matches = [...prefixMatches, ...fuzzyMatches].slice(0, 15);
        if (!query) matches.splice(0, matches.length, ...skills.slice(0, 31));
        _currentMatches = matches;

        if (matches.length === 0) {
            dropdown.classList.add('hidden');
            return;
        }

        _selectedIdx = -1;
        dropdown.innerHTML = '';
        matches.forEach((skill, i) => {
            const item = document.createElement('div');
            item.className = 'slash-item';
            let sourceClass = 'system';
            let sourceLabel = 'system';
            if (skill.source === 'user') {
                sourceClass = 'user';
                sourceLabel = 'user';
            } else if (skill.mode === 'meta') {
                sourceClass = 'meta';
                sourceLabel = 'loom';
            } else if (skill.mode === 'hermes') {
                sourceClass = 'hermes';
                sourceLabel = 'hermes';
            } else if (State.currentConv) {
                const label = _getModeLabel(State.currentConv);
                sourceClass = label;
                sourceLabel = label;
            }
            const modeClass = skill.mode === 'meta' ? 'meta' : '';
            const sourceTag = `<span class="slash-source ${sourceClass} ${modeClass}">${sourceLabel}</span>`;
            item.innerHTML =
                `<span class="slash-cmd">${escapeHtml(skill.command || '/' + skill.name)}</span>` +
                sourceTag +
                `<span class="slash-desc">${escapeHtml(skill.description || '').substring(0, 80)}</span>`;
            item.addEventListener('click', () => {
                input.value = (skill.command || '/' + skill.name) + ' ';
                dropdown.classList.add('hidden');
                input.focus();
            });
            item.addEventListener('mouseenter', () => {
                dropdown.querySelectorAll('.slash-item').forEach(el => el.classList.remove('selected'));
                item.classList.add('selected');
                _selectedIdx = i;
            });
            dropdown.appendChild(item);
        });
        dropdown.classList.remove('hidden');
    });

    // Keyboard navigation
    input.addEventListener('keydown', (e) => {
        if (dropdown.classList.contains('hidden')) return;
        const items = dropdown.querySelectorAll('.slash-item');
        if (e.key === 'ArrowDown') {
            e.preventDefault();
            _selectedIdx = Math.min(_selectedIdx + 1, items.length - 1);
            items.forEach((el, i) => el.classList.toggle('selected', i === _selectedIdx));
        } else if (e.key === 'ArrowUp') {
            e.preventDefault();
            _selectedIdx = Math.max(_selectedIdx - 1, 0);
            items.forEach((el, i) => el.classList.toggle('selected', i === _selectedIdx));
        } else if (e.key === 'Tab') {
            // CLI-style tab completion: fill to longest common prefix
            e.preventDefault();
            if (_currentMatches.length === 0) return;
            if (_selectedIdx >= 0) {
                // Item highlighted — select it directly
                items[_selectedIdx].click();
                return;
            }
            // Find longest common prefix among match names
            const names = _currentMatches.map(s => s.name.toLowerCase());
            let prefix = names[0];
            for (let i = 1; i < names.length; i++) {
                while (!names[i].startsWith(prefix)) {
                    prefix = prefix.slice(0, -1);
                }
                if (!prefix) break;
            }
            if (_currentMatches.length === 1) {
                // Single match — complete fully with trailing space
                input.value = '/' + _currentMatches[0].name + ' ';
                dropdown.classList.add('hidden');
            } else if (prefix.length > input.value.length - 1) {
                // Extend to common prefix
                input.value = '/' + prefix;
                input.dispatchEvent(new Event('input'));
            }
        } else if (e.key === 'Enter' && _selectedIdx >= 0) {
            e.preventDefault();
            items[_selectedIdx].click();
        } else if (e.key === 'Escape') {
            dropdown.classList.add('hidden');
        }
    });

    // Close on outside click
    document.addEventListener('click', (e) => {
        if (!container.contains(e.target)) dropdown.classList.add('hidden');
    });
}
