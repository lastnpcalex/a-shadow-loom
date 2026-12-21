/**
 * Loom — New conversation creation
 *
 * Extracted verbatim from static/app.js (formerly lines 2196-2437); classic script, globals preserved.
 * Responsibilities: createConversation, new conversation modal and directory browser.
 * Depends on: State, API, model controls in ui/model-controls.js
 */

// ── Create Conversation ──
async function createConversation() {
    const mode = document.querySelector('#mode-toggle .toggle-btn.active')?.dataset.value || 'weave';
    const title = document.getElementById('new-conv-title').value.trim() || 'New Conversation';
    const parallelAgentsEnabled = !!document.getElementById('parallel-agents-enabled')?.checked;

    if (mode === 'claude') {
        const projectDir = document.getElementById('project-dir').value.trim();
        if (!projectDir) {
            showToast('Working directory is required for Claude mode', 'error');
            return;
        }
        const ccModel = document.getElementById('cc-model').value;
        const ccEffort = document.getElementById('cc-effort').value;
        const conv = await API.post('/api/conversations', {
            title,
            mode: 'claude',
            project_dir: projectDir,
            cc_model: ccModel,
            cc_effort: ccEffort,
            parallel_agents_enabled: parallelAgentsEnabled,
        });
        State.conversations.unshift(conv);
        closeModal('modal-new-conv');
        document.getElementById('new-conv-title').value = '';
        document.getElementById('project-dir').value = '';
        renderConversationList();
        await loadConversation(conv.id);
        switchView('chat');
        return;
    }

    if (mode === 'operator' || mode === 'nrol') {
        const ccModel = document.getElementById('cc-model').value;
        const ccEffort = document.getElementById('cc-effort').value;
        const conv = await API.post('/api/conversations', {
            title,
            mode: 'claude',
            operator_mode: true,
            cc_model: ccModel,
            cc_effort: ccEffort,
        });
        State.conversations.unshift(conv);
        closeModal('modal-new-conv');
        document.getElementById('new-conv-title').value = '';
        renderConversationList();
        await loadConversation(conv.id);
        switchView('chat');
        return;
    }

    if (mode === 'local' || mode === 'hermes' || mode === 'dream') {
        const localModel = document.getElementById('local-model').value;
        if (!localModel) {
            showToast('Select a model', 'error');
            return;
        }
        const localProjectDir = document.getElementById('project-dir').value.trim();
        if (parallelAgentsEnabled && !localProjectDir) {
            showToast('A working directory is required for parallel agents', 'error');
            return;
        }
        const conv = await API.post('/api/conversations', {
            title,
            mode,
            local_model: localModel,
            project_dir: localProjectDir || undefined,
            parallel_agents_enabled: parallelAgentsEnabled,
        });
        State.conversations.unshift(conv);
        closeModal('modal-new-conv');
        document.getElementById('new-conv-title').value = '';
        renderConversationList();
        await loadConversation(conv.id);
        switchView('chat');
        return;
    }

    // Weave mode (unchanged)
    const charId = State.selectedCharacterId;
    const firstTurn = document.querySelector('#first-turn-toggle .toggle-btn.active')?.dataset.value || 'character';
    const customScene = document.getElementById('custom-scene').value.trim();
    const personaId = document.getElementById('persona-select').value || null;
    const styleNudge = 'Natural';
    const localModel = document.getElementById('local-model')?.value || '';
    const systemOnly = !!document.getElementById('weave-system-only')?.checked;
    const minimalOodaEnabled = !!document.getElementById('weave-minimal-ooda-enabled')?.checked;
    const systemPrompt = document.getElementById('weave-system-prompt')?.value.trim() || '';

    const loreIds = [];
    if (!systemOnly) {
        document.querySelectorAll('#lore-checklist input[type="checkbox"]:checked').forEach(cb => {
            loreIds.push(cb.value);
        });
    }

    const conv = await API.post('/api/conversations', {
        title,
        mode: 'weave',
        character_id: systemOnly ? null : charId,
        persona_id: systemOnly ? null : personaId,
        lore_ids: loreIds,
        style_nudge: styleNudge,
        first_turn: systemOnly ? 'user' : firstTurn,
        custom_scene: systemOnly ? null : (customScene || null),
        system_only: systemOnly,
        minimal_ooda_enabled: minimalOodaEnabled,
        system_prompt: systemOnly ? systemPrompt : null,
        local_model: localModel || undefined,
    });

    State.conversations.unshift(conv);
    // A reload after the dialog closes must reopen the conversation just created,
    // even while its tree/model requests are still loading.
    updateLoomRoute(conv.id, null, 'chat');
    closeModal('modal-new-conv');
    document.getElementById('new-conv-title').value = '';
    document.getElementById('custom-scene').value = '';
    resetNewConversationMinimalFields({ resetModel: true });
    State.selectedCharacterId = null;

    await loadConversation(conv.id);
    // New conversation has no forks, go to chat
    switchView('chat');

    // Trigger generation if character goes first and no static greeting was used
    if (!systemOnly && firstTurn === 'character' && charId) {
        const lastMsg = State.messages[State.messages.length - 1];
        if (!lastMsg || lastMsg.role !== 'assistant') {
            // WebSocket may still be connecting — wait for it
            showGenStatus('Generating first response...');
            const sendGenerate = () => {
                if (State.ws && State.ws.readyState === WebSocket.OPEN) {
                    const genMsg = { action: 'generate' };
                    if (typeof _attachCCSettings === 'function') _attachCCSettings(genMsg);
                    State.ws.send(JSON.stringify(genMsg));
                } else {
                    hideGenStatus();
                    showRetryBar('WebSocket not connected');
                }
            };
            if (State.ws && State.ws.readyState === WebSocket.OPEN) {
                sendGenerate();
            } else if (State.ws) {
                State.ws.addEventListener('open', sendGenerate, { once: true });
                // Safety timeout — if WS doesn't connect in 10s, show error
                setTimeout(() => {
                    if (State.ws && State.ws.readyState !== WebSocket.OPEN) {
                        hideGenStatus();
                        showRetryBar('Connection timed out — try again');
                    }
                }, 10000);
            }
        }
    }
}

// ── Open New Conversation Modal ──
async function openNewConvModal() {
    renderCharacterGrid();
    renderPersonaSelect();
    renderLoreChecklist();
    document.querySelectorAll('#first-turn-toggle .toggle-btn').forEach(b => b.classList.remove('active'));
    document.querySelector('#first-turn-toggle .toggle-btn[data-value="character"]').classList.add('active');
    document.getElementById('custom-scene').value = '';
    resetNewConversationMinimalFields({ resetModel: true });
    // Reset mode toggle to Loom
    document.querySelectorAll('#mode-toggle .toggle-btn').forEach(b => b.classList.remove('active'));
    document.querySelector('#mode-toggle .toggle-btn[data-value="claude"]').classList.add('active');
    document.getElementById('project-dir-group').classList.remove('hidden');
    document.getElementById('project-dir').value = State.config?.instance?.workspace_root || '';
    document.getElementById('parallel-agents-group')?.classList.remove('hidden');
    const parallelToggle = document.getElementById('parallel-agents-enabled');
    if (parallelToggle) parallelToggle.checked = false;
    document.getElementById('cc-model-group').classList.remove('hidden');
    document.getElementById('cc-effort-group').classList.remove('hidden');

    const ccSel = document.getElementById('cc-model');
    if (ccSel) {
        ccSel.dataset.activeHarness = '';
        delete ccSel.dataset.userHarness;
        delete ccSel.dataset.userPicked;
    }

    await Promise.all([
        populateCCModelDropdowns('sonnet'),
        fetchLocalModels()
    ]);

    document.getElementById('cc-effort').value = 'high';
    document.getElementById('local-model-group').classList.add('hidden');
    showWeaveFields(false);
    openModal('modal-new-conv');
}

async function loadDirBrowser(path) {
    const browser = document.getElementById('dir-browser');
    browser.classList.remove('hidden');
    browser.innerHTML = '<div class="dir-loading">Loading...</div>';

    try {
        const data = await API.get(`/api/browse-dirs?path=${encodeURIComponent(path)}`);
        let html = '';

        // Current path display (clickable to refresh)
        if (data.current) {
            html += `<div class="dir-current" data-dir-path="${escapeHtml(data.current)}" title="Click to refresh">${escapeHtml(data.current)}</div>`;
        }

        // Navigation
        html += '<div class="dir-list">';

        // Select current directory button (prominent)
        if (data.current) {
            html += `<div class="dir-entry dir-select" data-dir-select="${escapeHtml(data.current)}">&#x2714; Use this folder</div>`;
        }

        // Parent directory link
        if (data.parent !== null && data.parent !== undefined) {
            html += `<div class="dir-entry dir-parent" data-dir-path="${escapeHtml(data.parent)}"><svg class="dir-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z"/></svg> ..</div>`;
        }

        // Subdirectories
        for (const dir of data.dirs) {
            html += `<div class="dir-entry" data-dir-path="${escapeHtml(dir.path)}"><svg class="dir-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z"/><path d="M3 9h18"/></svg> ${escapeHtml(dir.name)}</div>`;
        }

        if (data.dirs.length === 0 && !data.error) {
            html += '<div class="dir-empty">No subdirectories</div>';
        }
        if (data.error) {
            html += `<div class="dir-error">${escapeHtml(data.error)}</div>`;
        }

        html += '</div>';
        browser.innerHTML = html;

        // Event delegation for directory entries
        browser.querySelectorAll('[data-dir-path]').forEach(el => {
            el.addEventListener('click', () => loadDirBrowser(el.dataset.dirPath));
        });
        browser.querySelectorAll('[data-dir-select]').forEach(el => {
            el.addEventListener('click', () => {
                document.getElementById('project-dir').value = el.dataset.dirSelect;
                browser.classList.add('hidden');
            });
        });
    } catch (err) {
        browser.innerHTML = `<div class="dir-error">Failed to browse: ${err.message}</div>`;
    }
}
