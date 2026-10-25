/**
 * Loom — Inline model/effort controls
 *
 * Extracted verbatim from static/app.js (formerly lines 2438-3048); classic script, globals preserved.
 * Responsibilities: Model classification helpers, option builders, inline harness/model/effort selectors.
 * Depends on: State, API, model-registry.js globals
 */

// ── Inline CC Model/Effort Controls ──

function _retiredHarnessMode(conv) {
    return ['hermes', 'dream', 'prometheus'].includes(String(conv?.mode || '').toLowerCase());
}

async function updateInlineCCControls(conv) {
    const selectionRevision = _inlineCCSelectionRevision;
    const controls = document.getElementById('cc-inline-controls');
    const weaveControls = document.getElementById('weave-inline-controls');
    const statePanelChat = document.getElementById('btn-state-panel-chat');
    if (!controls) return;
    // Hide all inline control bars up front; the active mode's branch reveals its own.
    controls.classList.add('hidden');
    weaveControls?.classList.add('hidden');
    document.getElementById('retired-harness-notice')?.classList.toggle('hidden', !_retiredHarnessMode(conv));

    // Weave-only bits; minimal Weave hides the full RP controls.
    const _oodaLabel = document.getElementById('ooda-toggle-inline')?.closest('.ooda-toggle');
    const _backstageBtn = document.getElementById('btn-backstage');
    const _branchCountCtl = document.getElementById('branch-count-control');
    const _setWeaveOnlyBits = (show) => {
        _oodaLabel?.classList.toggle('hidden', !show);
        _backstageBtn?.classList.toggle('hidden', !show);
        _branchCountCtl?.classList.toggle('hidden', !show);
    };

    if (conv && (conv.mode === 'claude' || conv.mode === 'local' || conv.mode === 'codex' || conv.mode === 'gemini' || conv.mode === 'goose' || conv.mode === 'umans' || conv.mode === 'openrouter')) {
        const isBraid = conv.mode === 'local';
        const modelName = conv.cc_model || '';
        const agentKind = (typeof _agentKindForModel === 'function') ? _agentKindForModel(modelName, conv) : '';
        const isCodex = conv.mode === 'codex' || agentKind === 'codex';
        const isGemini = conv.mode === 'gemini' || agentKind === 'gemini';
        const isGoose = conv.mode === 'goose' || agentKind === 'goose';
        controls.classList.remove('hidden');
        weaveControls?.classList.add('hidden');
        setBranchCount(1);  // CC / Braid / Codex / Gemini: always single branch
        const modelSel = document.getElementById('cc-model-inline');
        const effortSel = document.getElementById('cc-effort-inline');
        const ccModel = _selectedCCModelForBranch(conv) || (isGemini ? 'gemini:gemini-3.7-flash-medium' : (isCodex ? '' : (isGoose ? 'goose:openrouter:z-ai/glm-5.2' : 'sonnet')));
        await populateCCModelDropdowns(ccModel);

        if (State.currentConv !== conv || selectionRevision !== _inlineCCSelectionRevision) return;
        effortSel.value = _geminiEffortVariants(modelSel.value).find(item=>item.value===modelSel.value)?.effort
            || _preferredModelEffort(modelSel.value) || conv.cc_effort || 'high';

        const resolvedModel = modelSel.value;

        const modelSupportsEffort = _supportsEffortValue(resolvedModel) || _geminiEffortVariants(resolvedModel).length > 1;
        // Braid picks its model in Settings (cfg-braid-model); the cc-model/effort
        // selects don't apply, so hide them.
        modelSel.style.display = isBraid ? 'none' : '';
        effortSel.style.display = (isBraid || !modelSupportsEffort) ? 'none' : '';
        _syncEffortOptionsForModel('cc-effort-inline', resolvedModel);
        _syncMatchingModelOption(modelSel, effortSel.value);
        statePanelChat?.classList.add('hidden');
    } else if (conv && conv.mode === 'weave') {
        const isMinimalWeave = truthySetting(conv.system_only);
        controls.classList.add('hidden');
        weaveControls?.classList.remove('hidden');
        _setWeaveOnlyBits(!isMinimalWeave);
        const oodaToggle = document.getElementById('ooda-toggle-inline');
        if (oodaToggle) oodaToggle.checked = !!conv.ooda_enabled && !isMinimalWeave;
        if (conv.ooda_enabled && !isMinimalWeave) {
            statePanelChat?.classList.remove('hidden');
        } else {
            statePanelChat?.classList.add('hidden');
        }
        // Populate Weave model dropdown and inline settings
        const weaveSel = document.getElementById('weave-model-inline');
        if (weaveSel) {
            _populateWeaveModelDropdown(weaveSel, conv.local_model || '');
        }
    } else {
        controls.classList.add('hidden');
        weaveControls?.classList.add('hidden');
        statePanelChat?.classList.add('hidden');
    }

    // Update file input accept types based on mode
    const fileInput = document.getElementById('file-input');
    if (fileInput && conv) {
        if (conv.mode === 'weave') {
            fileInput.accept = 'image/*,.md,.txt';
        } else {
            fileInput.accept = 'image/*,.md,.txt,.pdf,.json,.csv,.py,.js,.ts,.html,.css,.yaml,.yml,.xml,.sh,.bat,.ps1,.docx,.xlsx';
        }
    }

    // Canvas preview visibility
    if (typeof updateCanvasVisibility === 'function') updateCanvasVisibility();
}

// Treat both alias (opus/sonnet/haiku) and full IDs (claude-fable-5,
// claude-opus-4-6, etc.) as
// Anthropic for UI gating. Mirrors model_context.is_anthropic() server-side.
function _isAnthropicValue(v) {
    return EXOModelRegistry.resolve(v).backend === 'anthropic';
}
function _isOpusValue(v) {
    if (!v) return false;
    const base = (v.includes('[') ? v.split('[')[0] : v).toLowerCase();
    return base === 'opus' || base.startsWith('claude-opus-');
}
function _isCodexValue(v) {
    return EXOModelRegistry.resolve(v).mode === 'codex';
}
function _isUmansValue(v) {
    return EXOModelRegistry.resolve(v).mode === 'umans';
}
function _isGooseValue(v) {
    return EXOModelRegistry.resolve(v).mode === 'goose';
}
function _isOpenRouterValue(v) {
    return _isOpenRouterModel(v);
}
// Anthropic, Codex, OpenRouter, and Goose-backed models can take a
// thinking-effort knob. Gemini/local models do not use this control.
function _supportsEffortValue(v) {
    const declared = EXOModelRegistry.resolve(v).capabilities?.effort;
    if (typeof declared === 'boolean') return declared;
    return _isAnthropicValue(v) || _isCodexValue(v) || _isOpenRouterValue(v) || _isGooseValue(v);
}
function _allowsXhighEffortValue(v) {
    const declared = EXOModelRegistry.resolve(v).capabilities?.xhigh;
    if (typeof declared === 'boolean') return declared;
    return _isOpusValue(v) || _isCodexValue(v) || _isOpenRouterValue(v) || _isGooseValue(v);
}
function _allowsMaxEffortValue(v) {
    const declared = EXOModelRegistry.resolve(v).capabilities?.max;
    if (typeof declared === 'boolean') return declared;
    return _isOpusValue(v) || _isCodexValue(v) || _isOpenRouterValue(v) || _isGooseValue(v);
}
function _geminiEffortVariants(model, select = document.getElementById('cc-model-inline')) {
    const match=String(model || '').match(/^(gemini:.+)-(low|medium|high|xhigh)$/);
    if(!match || !select)return [];
    return [...select.options].filter(option=>!option.disabled).flatMap(option=>{
        const variant=option.value.match(/^(gemini:.+)-(low|medium|high|xhigh)$/);
        return variant && variant[1]===match[1]?[{value:option.value,effort:variant[2]}]:[];
    });
}
function _syncEffortOptionsForModel(selectId, model) {
    const effortSel = document.getElementById(selectId);
    if (!effortSel) return;
    const variants=selectId==='cc-effort-inline'?_geminiEffortVariants(model):[];
    for(const option of effortSel.options) {
        option.hidden=variants.length>1 && !variants.some(item=>item.effort===option.value);
        option.disabled=option.hidden;
    }
    if(variants.length>1) {
        if(!variants.some(item=>item.effort===effortSel.value))effortSel.value=variants.find(item=>item.value===model)?.effort || variants[0].effort;
        return;
    }
    const maxOpt = effortSel.querySelector('option[value="max"]');
    const xhighOpt = effortSel.querySelector('option[value="xhigh"]');
    const allowMax = _allowsMaxEffortValue(model);
    const allowXhigh = _allowsXhighEffortValue(model);
    if (maxOpt) maxOpt.disabled = !allowMax;
    if (xhighOpt) xhighOpt.disabled = !allowXhigh;
    if (effortSel.value === 'max' && !allowMax) {
        effortSel.value = allowXhigh ? 'xhigh' : 'high';
    } else if (effortSel.value === 'xhigh' && !allowXhigh) {
        effortSel.value = 'high';
    }
}

function _syncMatchingModelOption(sel, effort) {
    if (!sel) return;
    const variant=_geminiEffortVariants(sel.value,sel).find(item=>item.effort===effort);
    if(variant){sel.value=variant.value;return;}
    const val = sel.value;
    const matchingOpts = Array.from(sel.options).filter(opt => opt.value === val);
    if (matchingOpts.length > 1) {
        const exact = matchingOpts.find(opt => opt.dataset.effort === effort);
        if (exact) {
            sel.selectedIndex = exact.index;
        } else {
            const fallback = matchingOpts.find(opt => !opt.dataset.effort) || matchingOpts[0];
            sel.selectedIndex = fallback.index;
        }
    }
}

function _modelsMatch(a, b) {
    if (!a || !b) return false;
    const norm = (s) => s.toLowerCase()
        .replace(/\.gguf$/i, '')
        .replace(/[:\-_.]/g, '');
    const na = norm(a);
    const nb = norm(b);
    return na === nb || na.includes(nb) || nb.includes(na);
}

function _isDreamEngineModel(model) {
    const m = (model || '').toLowerCase();
    return m.includes('diffusiongemma') || m.includes('diffusion-gemma');
}

function _isOpenRouterModel(model) {
    return EXOModelRegistry.resolve(model).mode === 'openrouter';
}

function _gooseRouteModelValue(model) {
    const raw = String(model || '').trim();
    if (!raw || _isGooseValue(raw)) return raw;
    if (_isOpenRouterValue(raw)) {
        const id = EXOModelRegistry.resolve(raw).model_id || raw.replace(/^openrouter:/i, '');
        return `goose:openrouter:${id}`;
    }
    if (raw.toLowerCase().endsWith('.gguf')) {
        return `goose:llama:${raw}`;
    }
    if (raw.toLowerCase().startsWith('dream:')) {
        return `goose:dream:${raw.slice('dream:'.length)}`;
    }
    if (_isDreamEngineModel(raw)) {
        return `goose:dream:${raw}`;
    }
    return raw;
}

function _modelRuntimeCtx(model) {
    const ctx = model && model.runtime && Number(model.runtime.n_ctx || 0);
    return ctx ? `${ctx.toLocaleString()} ctx` : '';
}

function _modelOptionLabel(model, labelPrefix = '') {
    const base = model && typeof model === 'object'
        ? (model.label || model.name || model.value || '')
        : String(model || '');
    if (!model || typeof model !== 'object') return `${labelPrefix}${base}`;
    const tags = [];
    if ((model.backend || 'llama') === 'llama') {
        if (model.loaded) tags.push('loaded');
        else if (model.configured) tags.push('configured');
        else if (model.disabled) tags.push('not loaded');
        const ctx = _modelRuntimeCtx(model);
        if (ctx) tags.push(ctx);
    } else if (model.backend === 'dream') {
        tags.push(model.loaded ? 'loaded' : 'offline');
    }
    return `${labelPrefix}${base}${tags.length ? ` (${tags.join(', ')})` : ''}`;
}

function _appendModelOption(select, model, labelPrefix = '') {
    const opt = document.createElement('option');
    opt.value = model && typeof model === 'object'
        ? (model.value || model.name || model.label || '')
        : model;
    opt.textContent = _modelOptionLabel(model, labelPrefix);
    if (model && typeof model === 'object') {
        opt.disabled = !!model.disabled;
        if (model.backend) opt.dataset.backend = model.backend;
        if (model.loaded !== undefined) opt.dataset.loaded = model.loaded ? '1' : '0';
        if (model.configured !== undefined) opt.dataset.configured = model.configured ? '1' : '0';
        if (model.title) opt.title = model.title;
    }
    select.appendChild(opt);
    return opt;
}

function _appendModelGroup(select, label, models, labelPrefix = '') {
    if (!models.length) return;
    const group = document.createElement('optgroup');
    group.label = label;
    for (const model of models) {
        _appendModelOption(group, model, labelPrefix);
    }
    select.appendChild(group);
}

// Per-render memo for /api/local/all-models. The settings Promise.all fires
// this 5x in the same tick (4 Weave dropdowns + populateCCModelDropdowns);
// without the memo each fires its own request, all racing the same backend
// refresh. _allModelsFetch is null'd by _invalidateModelCaches on every open.
let _allModelsFetch = null;
function _fetchAllModelsOnce() {
    if (!_allModelsFetch) {
        _allModelsFetch = API.get('/api/local/all-models').catch(() => ({models: []}));
    }
    return _allModelsFetch;
}

async function _fetchSelectableLocalModels(includeDream = true, includeOpenRouter = true, includeLlama = true) {
    try {
        const data = await _fetchAllModelsOnce();
        const models = data.models || [];
        const llamaModels = models.filter(m => (m.backend || 'llama') === 'llama');
        const dreamModels = includeDream ? models.filter(m => m.backend === 'dream') : [];
        return {
            llama: includeLlama ? llamaModels.filter(m => m.loaded || m.configured) : [],
            unavailableLlama: includeLlama ? llamaModels.filter(m => !m.loaded && !m.configured) : [],
            dream: dreamModels.filter(m => m.loaded),
            unavailableDream: dreamModels.filter(m => !m.loaded),
            openrouter: includeOpenRouter ? models.filter(m => m.backend === 'openrouter') : [],
        };
    } catch {
        return { llama: [], unavailableLlama: [], dream: [], unavailableDream: [], openrouter: [] };
    }
}

// Inline Weave/Braid model dropdown — populated from Llama Server
async function _populateWeaveModelDropdown(select, currentModel, includeDream = true, includeOpenRouter = true, includeLlama = true) {
    if (!select) return;
    const selectable = await _fetchSelectableLocalModels(includeDream, includeOpenRouter, includeLlama);
    const allModels = [...selectable.llama, ...selectable.dream, ...selectable.openrouter];
    const prev = select.value;
    select.innerHTML = '<option value="">Local Model</option>';

    _appendModelGroup(select, 'Llama Server', selectable.llama);
    _appendModelGroup(select, 'Dream Engine', selectable.dream);
    _appendModelGroup(select, 'OpenRouter', selectable.openrouter);

    let target = currentModel || prev || '';
    if (target) {
        const match = allModels.find(m => target === m.name || _modelsMatch(target, m.name));
        if (match) {
            target = match.name;
        } else {
            const unavailable = [...selectable.unavailableLlama, ...selectable.unavailableDream]
                .find(m => target === m.name || _modelsMatch(target, m.name));
            if (unavailable) {
                const group = document.createElement('optgroup');
                group.label = 'Unavailable';
                _appendModelOption(group, {
                    ...unavailable,
                    disabled: true,
                    title: `${unavailable.name} is saved here but is not loaded right now.`,
                });
                select.appendChild(group);
                target = unavailable.name;
            } else {
                target = '';
            }
        }
    }
    if (!target && allModels.length === 1) {
        target = allModels[0].name;
    }
    select.value = target;
    const titleParts = [];
    if (includeLlama) titleParts.push('Llama Server');
    if (includeDream) titleParts.push('Dream Engine');
    if (includeOpenRouter) titleParts.push('OpenRouter');
    select.title = `${(titleParts.length ? titleParts.join(', ') : 'Model')} model`;
}

function initBranchCountPill() {
    _setupBranchPillClick(document.getElementById('branch-count-control'));
}

/** Wire up click-to-cycle on any branch count pill element */
function _setupBranchPillClick(pill) {
    if (!pill) return;
    pill.addEventListener('click', () => {
        const steps = [1, 2, 3, 4, 5];
        const idx = steps.indexOf(State.branchCount);
        const next = steps[(idx + 1) % steps.length];
        setBranchCount(next);
    });
}

function setBranchCount(n) {
    n = Math.max(1, Math.min(5, n));
    State.branchCount = n;
    // Update all branch-count pills on the page
    document.querySelectorAll('.branch-count-value').forEach(el => el.textContent = n);
    document.querySelectorAll('.branch-count-pill').forEach(el => el.classList.toggle('active', n > 1));
}

function _preferredModelEffort(model) {
    try { return localStorage.getItem(`exo-model-effort:${model}`); } catch { return null; }
}

let _inlineCCSelectionRevision = 0;

function initInlineCCControls() {
    const modelSel = document.getElementById('cc-model-inline');
    const effortSel = document.getElementById('cc-effort-inline');
    if (!modelSel || !effortSel) return;
    const saves = new Map();

    async function saveCC(field, value) {
        if (!State.currentConvId || !State.currentConv) return;
        const targetConv = State.currentConv;
        const targetId = State.currentConvId;
        const patch = typeof field === 'object' ? {...field} : { [field]: value };
        if (patch.cc_model && targetConv.mode === 'goose') patch.cc_model = _gooseRouteModelValue(patch.cc_model);
        Object.assign(targetConv, patch);
        // Serialize writes within a chat; late responses must never restore old controls.
        const pending = (saves.get(targetId) || Promise.resolve()).then(() =>
            API.put(`/api/conversations/${targetId}`, patch));
        saves.set(targetId, pending.catch(() => {}));
        try {
            await pending;
        } catch { showToast('Failed to update', 'error'); }
    }

    function _syncEffortVisibility(model) {
        effortSel.style.display = (_supportsEffortValue(model) || _geminiEffortVariants(model).length>1) ? '' : 'none';
        _syncEffortOptionsForModel('cc-effort-inline', model);
    }

    modelSel.addEventListener('change', async () => {
        const revision = ++_inlineCCSelectionRevision;
        ++_ccDropdownPopulateSeq;
        const targetConv = State.currentConv;
        const selectedModel = modelSel.value;
        const selectedOpt = modelSel.selectedOptions[0];
        const presetEffort = selectedOpt?.dataset?.effort || _geminiEffortVariants(selectedModel).find(item=>item.value===selectedModel)?.effort
            || _preferredModelEffort(selectedModel) || effortSel.value || 'high';
        _rememberExplicitCCModel(State.currentConvId, selectedModel);
        if (presetEffort) {
            effortSel.value = presetEffort;
            if (targetConv) targetConv.cc_effort = presetEffort;
        }
        _syncEffortVisibility(selectedModel);
        _syncMatchingModelOption(modelSel, effortSel.value);
        try { localStorage.setItem(`exo-model-effort:${selectedModel}`, effortSel.value); } catch {}
        await saveCC({cc_model: selectedModel, cc_effort: effortSel.value});
        if (State.currentConv !== targetConv || revision !== _inlineCCSelectionRevision) return;
        if (typeof _invalidateSkillsCache === 'function') _invalidateSkillsCache();
        // Update local state immediately so generate messages include the new model
        if (State.currentConv) {
            await updateInlineCCControls(State.currentConv);
            if (typeof renderConversationList === 'function') renderConversationList();
            if (typeof renderMessages === 'function') renderMessages();
        }
    });
    effortSel.addEventListener('change', async () => {
        ++_inlineCCSelectionRevision;
        ++_ccDropdownPopulateSeq;
        const effort = effortSel.value;
        try { localStorage.setItem(`exo-model-effort:${modelSel.value}`, effort); } catch {}
        if (State.currentConv) State.currentConv.cc_effort = effort;
        _syncMatchingModelOption(modelSel, effort);
        _rememberExplicitCCModel(State.currentConvId, modelSel.value);
        await saveCC({cc_effort:effort,cc_model:modelSel.value});
    });

    // Llama Server models are now appended by populateCCModelDropdowns()

    // OODA toggle
    const oodaToggle = document.getElementById('ooda-toggle-inline');
    if (oodaToggle) {
        oodaToggle.addEventListener('change', async () => {
            if (!State.currentConvId || !State.currentConv) return;
            const enabled = oodaToggle.checked ? 1 : 0;
            try {
                await API.put(`/api/conversations/${State.currentConvId}`, { ooda_enabled: enabled });
                State.currentConv.ooda_enabled = enabled;
                await updateInlineCCControls(State.currentConv);
                if (enabled) {
                    // Auto-seed state cards on first enable
                    const existing = await API.get(`/api/conversations/${State.currentConvId}/state`);
                    if (existing.length === 0) {
                        await API.post(`/api/conversations/${State.currentConvId}/state/seed`);
                        showToast('OODA enabled — state cards seeded from character');
                    } else {
                        showToast('OODA enabled');
                    }
                    State.stateCards = await API.get(`/api/conversations/${State.currentConvId}/state`);
                } else {
                    showToast('OODA disabled');
                }
            } catch { showToast('Failed to toggle OODA', 'error'); }
        });
    }

    // Weave model dropdown
    const weaveSel = document.getElementById('weave-model-inline');
    if (weaveSel) {
        weaveSel.addEventListener('change', async () => {
            if (!State.currentConvId || !State.currentConv) return;
            const model = weaveSel.value || null;
            try {
                // Save conversation model pinning
                await API.put(`/api/conversations/${State.currentConvId}`, { local_model: model });
                State.currentConv.local_model = model;

                const selectedOption = weaveSel.selectedOptions && weaveSel.selectedOptions[0];
                const selectedBackend = selectedOption?.dataset?.backend
                    || (_isOpenRouterModel(model) ? 'openrouter' : (_isDreamEngineModel(model) ? 'dream' : 'llama'));

                // If they chose a Llama Server model, restart Llama Server with it.
                // Remote OpenRouter models are saved as a Weave model pin and
                // Dream models route through the Dream sidecar; neither has a
                // local llama-server restart to perform here.
                if (model && selectedBackend === 'llama') {
                    showLoading(`Restarting Llama Server with ${model}...`);
                    try {
                        // Update global config first so the restart command picks it up
                        await API.put('/api/config', { llama_model: model, vision_model: model });

                        const adminUrl = _localUrl(location.protocol.slice(0, -1), 3002, '/tools/llama-restart');
                        const resp = await fetch(adminUrl, { method: 'POST', credentials: 'include' });
                        const data = await resp.json().catch(() => ({}));

                        if (data.status === 'ok') {
                            showToast('Llama Server restarted successfully.');
                            try { await API.post('/api/local/refresh-models', {}); } catch {}
                            if (typeof _invalidateModelCaches === 'function') _invalidateModelCaches();
                            await checkHealth();
                        } else {
                            showToast('Llama Server restart failed: ' + (data.output || 'unknown error'), 'error');
                        }
                    } catch (err) {
                        showToast('Failed to restart server: ' + (err.message || err), 'error');
                    } finally {
                        hideLoading();
                    }
                }
            } catch { showToast('Failed to update model', 'error'); }
        });
    }

    // Branch count pill (Weave/OODA only)
    initBranchCountPill();

    // Notification bell for background generation landings + permission requests
    if (typeof _initNotifications === 'function') _initNotifications();

    // Slash command autocomplete — preload skills cache in background
    if (typeof _initSlashAutocomplete === 'function') _initSlashAutocomplete();
    if (typeof _loadSkills === 'function') _loadSkills();

    // Highlight-to-reply: floating Reply button + quote chip (all chat modes)
    if (typeof _initHighlightReply === 'function') _initHighlightReply();

    // Chat state panel (bottom sheet)
    const statePanel = document.getElementById('state-panel');
    const chatStateBtn = document.getElementById('btn-state-panel-chat');
    if (chatStateBtn && statePanel) {
        chatStateBtn.addEventListener('click', async () => {
            statePanel.classList.toggle('hidden');
            if (!statePanel.classList.contains('hidden')) {
                const leafMsg = State.messages?.filter(m => m.role !== 'system').slice(-1)[0];
                if (leafMsg && State.currentConvId) {
                    try {
                        State.stateCards = await API.get(`/api/conversations/${State.currentConvId}/branch-state/${leafMsg.id}`);
                    } catch {
                        State.stateCards = await API.get(`/api/conversations/${State.currentConvId}/state`);
                    }
                }
                renderStateCards();
            }
        });
    }

    // Tree state sidebar (right panel)
    const treeStateBtn = document.getElementById('btn-state-panel-tree');
    const treeSidebar = document.getElementById('tree-state-sidebar');
    if (treeStateBtn && treeSidebar) {
        treeStateBtn.addEventListener('click', async () => {
            treeSidebar.classList.toggle('hidden');
            if (!treeSidebar.classList.contains('hidden')) {
                if (State.currentConvId) {
                    try {
                        State.stateCards = await API.get(`/api/conversations/${State.currentConvId}/state`);
                    } catch {}
                }
                renderStateCards('tree-state-cards-list');
            }
        });
        const closeBtn = document.getElementById('btn-tree-state-close');
        if (closeBtn) closeBtn.addEventListener('click', () => treeSidebar.classList.add('hidden'));
        const seedBtn = document.getElementById('btn-tree-state-seed');
        if (seedBtn) seedBtn.addEventListener('click', async () => {
            if (!State.currentConvId) return;
            await API.post(`/api/conversations/${State.currentConvId}/state/seed`);
            State.stateCards = await API.get(`/api/conversations/${State.currentConvId}/state`);
            renderStateCards('tree-state-cards-list');
            showToast('State cards seeded');
        });
        const addBtn = document.getElementById('btn-tree-state-add');
        if (addBtn) addBtn.addEventListener('click', () => {
            if (!State.currentConvId) return;
            showStateCardPicker(State.currentConvId, async () => {
                State.stateCards = await API.get(`/api/conversations/${State.currentConvId}/state`);
                renderStateCards('tree-state-cards-list');
            });
        });
    }

    // State panel buttons
    const stateCloseBtn = document.getElementById('btn-state-close');
    if (stateCloseBtn) stateCloseBtn.addEventListener('click', () => statePanel?.classList.add('hidden'));

    const stateSeedBtn = document.getElementById('btn-state-seed');
    if (stateSeedBtn) {
        stateSeedBtn.addEventListener('click', async () => {
            if (!State.currentConvId) return;
            await API.post(`/api/conversations/${State.currentConvId}/state/seed`);
            State.stateCards = await API.get(`/api/conversations/${State.currentConvId}/state`);
            renderStateCards();
            showToast('State cards seeded');
        });
    }

    const stateAddBtn = document.getElementById('btn-state-add');
    if (stateAddBtn) {
        stateAddBtn.addEventListener('click', () => {
            if (!State.currentConvId) return;
            showStateCardPicker(State.currentConvId, async () => {
                State.stateCards = await API.get(`/api/conversations/${State.currentConvId}/state`);
                renderStateCards();
            });
        });
    }
}
