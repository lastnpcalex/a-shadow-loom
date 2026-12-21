/**
 * Loom — Inline model/effort controls
 *
 * Extracted verbatim from static/app.js (formerly lines 2438-3048); classic script, globals preserved.
 * Responsibilities: Model classification helpers, option builders, inline harness/model/effort selectors.
 * Depends on: State, API, model-registry.js globals
 */

// ── Inline CC Model/Effort Controls ──

function _modelDiscoveryRefreshMessage(data) {
    const labels = {anthropic: 'Anthropic', gemini: 'Antigravity', codex: 'Codex'};
    const parts = [];
    const refreshed = Array.isArray(data.refreshed) ? data.refreshed : [];
    const cached = provider => data.outcomes?.[provider]?.status === 'cached';
    const live = refreshed.filter(provider => !cached(provider)).map(provider => labels[provider] || provider);
    const saved = refreshed.filter(cached).map(provider => labels[provider] || provider);
    if (live.length) parts.push(`Refreshed ${live.join(', ')}`);
    if (saved.length) parts.push(`Used saved list for ${saved.join(', ')} (live check failed)`);
    if (data.skipped && Object.keys(data.skipped).length) {
        const skipped = Object.entries(data.skipped).map(([provider, reason]) => {
            const clean = String(reason).includes('credentials.json') || String(reason).includes('not found')
                ? 'not logged in' : reason;
            return `${labels[provider] || provider} (${clean})`;
        });
        parts.push(`Skipped: ${skipped.join(', ')}`);
    }
    return parts.join('. ') || 'Models refreshed';
}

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
        const convIdStr = String(conv.id || '');
        if (modelSel && modelSel.dataset.activeHarnessConvId !== convIdStr) {
            modelSel.dataset.activeHarness = '';
            delete modelSel.dataset.userHarness;
            delete modelSel.dataset.userPicked;
            modelSel.dataset.activeHarnessConvId = convIdStr;
        }
        const ccModel = _selectedCCModelForBranch(conv) || (isGemini ? 'gemini:gemini-4-hydrogen-medium' : (isCodex ? '' : (isGoose ? 'goose:openrouter:z-ai/glm-5.2' : 'sonnet')));
        const initialEffort = _resolveInlineEffort(ccModel, conv, modelSel);
        if (effortSel) {
            for (const option of effortSel.options) {
                option.hidden = false;
                option.disabled = false;
            }
            if (initialEffort && [...effortSel.options].some(o => o.value === initialEffort)) {
                effortSel.value = initialEffort;
            }
        }
        await populateCCModelDropdowns(ccModel);

        if (State.currentConv !== conv || selectionRevision !== _inlineCCSelectionRevision) return;
        // A no-arg populate (visibilitychange, benchmark rerank, order save)
        // can start while the branch refresh is awaiting its catalog. It bumps
        // the populate sequence, so the branch value is dropped and the select
        // keeps whatever it showed before. Re-assert the branch model after the
        // await; an explicit pick during this window bumps the revision above.
        if (ccModel && modelSel.value !== ccModel) {
            _renderCCModelDropdowns(ccModel, _ccLocalModelState.models, _ccLocalModelState.loaded);
        }
        effortSel.value = _resolveInlineEffort(modelSel.value, conv, modelSel);

        const resolvedModel = modelSel.value;

        const modelSupportsEffort = _modelHasEffortControl(resolvedModel, modelSel);
        // Braid picks its model in Settings (cfg-braid-model); the cc-model/effort
        // selects don't apply, so hide them.
        const harnessSel = document.getElementById('cc-harness-inline');
        if (harnessSel) harnessSel.style.display = isBraid ? 'none' : '';
        modelSel.style.display = isBraid ? 'none' : '';
        effortSel.style.display = (isBraid || !modelSupportsEffort) ? 'none' : '';
        if (typeof _syncCascadeModPills === 'function') _syncCascadeModPills('cc-model-inline');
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

    // Pre-send continuity notice: the server runs the same resume rule the turn
    // will run, so this never re-derives harness identity from a model name.
    const inlineModel = document.getElementById('cc-model-inline');
    void refreshContinuityHint(
        controls.classList.contains('hidden') ? null : conv,
        inlineModel ? inlineModel.value : '');
}

// ── Pre-send session continuity ────────────────────────────────────────
// The composer shows a short notice when the selected model would rebuild this
// branch's history: a harness handoff, a model handoff, or a turn that cannot
// resume natively. The chip sits beside the model picker; its popover carries the
// full sentence. A fresh branch is not a rebuild, so it shows nothing there.
let _continuityHintSeq = 0;
let _continuityHintKey = '';

// Created in JS beside the model picker, so the shared entry page keeps no task-specific
// markup. The chip names the boundary briefly; its popover holds the full sentence.
function _continuityHintElement() {
    let pill = document.getElementById('continuity-hint');
    if (pill) return pill;
    const picker = document.getElementById('cc-model-inline');
    if (!picker) return null;
    const wrap = document.createElement('span');
    wrap.id = 'continuity-hint-wrap';
    wrap.className = 'hidden';
    pill = document.createElement('button');
    pill.id = 'continuity-hint';
    pill.type = 'button';
    pill.className = 'hidden';
    pill.setAttribute('aria-expanded', 'false');
    pill.setAttribute('aria-controls', 'continuity-hint-detail');
    const detail = document.createElement('span');
    detail.id = 'continuity-hint-detail';
    detail.setAttribute('role', 'status');
    detail.hidden = true;
    const close = () => {
        detail.hidden = true;
        pill.setAttribute('aria-expanded', 'false');
    };
    pill.addEventListener('click', event => {
        event.stopPropagation();
        const open = detail.hidden;
        detail.hidden = !open;
        pill.setAttribute('aria-expanded', String(open));
    });
    document.addEventListener('click', event => {
        if (!wrap.contains(event.target)) close();
    });
    document.addEventListener('keydown', event => {
        if (event.key === 'Escape' && !detail.hidden) {
            close();
            pill.focus();
        }
    });
    wrap.append(pill, detail);
    const effortAnchor = document.getElementById('cc-effort-inline');
    (effortAnchor || picker).insertAdjacentElement('afterend', wrap);
    return pill;
}

// The short name shown on the chip; the popover repeats it in full.
function _continuityHintLabel(preview) {
    if (!preview || preview.kind !== 'rebuild') return '';
    const reason = preview.reason;
    if (reason === 'provider_boundary') return 'Harness switch';
    if (reason === 'model_boundary') return 'Model switch';
    if (reason === 'assistant_failed' || reason === 'partial_failed') return 'Last turn did not finish';
    if (reason === 'assistant_empty' || reason === 'assistant_error') return 'Last turn cannot resume';
    if (['assistant_without_session', 'legacy_unscoped_session', 'model_unscoped_session'].includes(reason)) {
        return 'No resumable session';
    }
    return 'History rebuild';
}

function _hideContinuityHint() {
    const pill = document.getElementById('continuity-hint');
    const wrap = document.getElementById('continuity-hint-wrap');
    const detail = document.getElementById('continuity-hint-detail');
    if (pill) {
        pill.classList.add('hidden');
        pill.textContent = '';
        pill.removeAttribute('title');
        pill.dataset.kind = '';
        pill.setAttribute('aria-expanded', 'false');
    }
    if (detail) {
        detail.hidden = true;
        detail.textContent = '';
    }
    if (wrap) wrap.classList.add('hidden');
}

function _continuityHintText(preview) {
    if (!preview || preview.kind !== 'rebuild') return '';
    const source = preview.source_harness || '';
    const target = preview.target_harness || '';
    const handoff = source && target && source !== target ? `${source} → ${target}` : '';
    if (preview.reason === 'provider_boundary') {
        return handoff ? `ⓘ ${handoff} · history rebuild` : 'ⓘ Harness switch · history rebuild';
    }
    if (preview.reason === 'model_boundary') return 'ⓘ Model switch · history rebuild';
    if (preview.reason === 'assistant_failed' || preview.reason === 'partial_failed') {
        return 'ⓘ Last turn did not finish · history rebuild';
    }
    if (preview.reason === 'assistant_empty' || preview.reason === 'assistant_error') {
        return 'ⓘ Last turn cannot resume · history rebuild';
    }
    if (['assistant_without_session', 'legacy_unscoped_session', 'model_unscoped_session'].includes(preview.reason)) {
        return 'ⓘ No resumable session · history rebuild';
    }
    return 'ⓘ This turn rebuilds history';
}

// A turn just finished: forget the cached answer so the next refresh asks again.
function invalidateContinuityHint() {
    _continuityHintKey = '';
}

async function refreshContinuityHint(conv, model) {
    const pill = _continuityHintElement();
    if (!pill) return;
    const applicable = !!(conv && model && State.currentConvId
        && conv.mode !== 'local' && conv.mode !== 'weave');
    const leaf = applicable && typeof _currentVisibleLeafId === 'function'
        ? _currentVisibleLeafId() : null;
    if (!applicable || leaf == null) {
        ++_continuityHintSeq;
        _continuityHintKey = '';
        _hideContinuityHint();
        return;
    }
    const convId = State.currentConvId;
    // A finished turn keeps its leaf id, so the stream state is part of the key.
    const key = `${convId}:${leaf}:${model}:${State.isStreaming ? 'live' : 'idle'}`;
    if (key === _continuityHintKey) return;
    const seq = ++_continuityHintSeq;
    try {
        const query = new URLSearchParams({model, parent_id: String(leaf)});
        const preview = await API.get(`/api/conversations/${convId}/continuity?${query}`);
        if (seq !== _continuityHintSeq) return;
        _continuityHintKey = key;
        const text = _continuityHintText(preview);
        if (!text) {
            _hideContinuityHint();
            // Keep the decision visible to the layout/tests without a pill.
            pill.dataset.kind = preview.kind || '';
            return;
        }
        pill.textContent = `ⓘ ${_continuityHintLabel(preview)}`;
        const detail = document.getElementById('continuity-hint-detail');
        if (detail) detail.textContent = text;
        pill.dataset.kind = preview.kind;
        pill.title = 'The selected model starts a new native session, so Loom replays this branch into it.';
        pill.classList.remove('hidden');
        document.getElementById('continuity-hint-wrap')?.classList.remove('hidden');
    } catch {
        if (seq !== _continuityHintSeq) return;
        // A host without the preview route shows nothing rather than guessing.
        _continuityHintKey = key;
        _hideContinuityHint();
    }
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
// Highest effort an Anthropic model accepts: 'max', 'xhigh' (xhigh and max),
// 'max-only' (Opus/Sonnet 4.6), or 'high'. Aliases and the Fable/Mythos
// families resolve to the newest model, which takes every level.
function _anthropicEffortCeiling(v) {
    const base = String(v || '').split('[')[0].toLowerCase();
    if (/^(opus|sonnet|haiku|fable|mythos)$/.test(base) || /^claude-(fable|mythos)-/.test(base)) return 'xhigh';
    const match = base.match(/^claude-(opus|sonnet|haiku)-(\d+)(?:-(\d))?/);
    if (!match) return 'high';
    const major = Number(match[2]), minor = Number(match[3] || 0);
    if (major >= 5 || (major === 4 && minor >= 7)) return 'xhigh';
    if (major === 4 && minor === 6 && match[1] !== 'haiku') return 'max-only';
    return 'high';
}
function _allowsXhighEffortValue(v) {
    const declared = EXOModelRegistry.resolve(v).capabilities?.xhigh;
    if (typeof declared === 'boolean') return declared;
    if (_isAnthropicValue(v)) return _anthropicEffortCeiling(v) === 'xhigh';
    if (/^gemini:.+-xhigh$/i.test(String(v || '').trim())) return true;
    return _isOpusValue(v) || _isCodexValue(v) || _isOpenRouterValue(v) || _isGooseValue(v);
}
function _allowsMaxEffortValue(v) {
    const declared = EXOModelRegistry.resolve(v).capabilities?.max;
    if (typeof declared === 'boolean') return declared;
    if (_isAnthropicValue(v)) return _anthropicEffortCeiling(v) !== 'high';
    return _isOpusValue(v) || _isCodexValue(v) || _isOpenRouterValue(v) || _isGooseValue(v);
}
const _MODEL_SELECT_FOR_EFFORT = {
    'cc-effort-inline': 'cc-model-inline',
    'cc-effort': 'cc-model',
    'cfg-cc-effort': 'cfg-cc-model',
    'workspace-new-effort': 'workspace-new-model',
};
function _fixedGeminiEffort(model) {
    const match = String(model || '').trim().match(/^gemini:.+-(minimal|low|medium|high|xhigh)$/i);
    return match ? match[1].toLowerCase() : '';
}
function _resolveInlineEffort(model, conv, modelSelect) {
    const fixedGemini = _fixedGeminiEffort(model);
    let effort = _geminiEffortVariants(model, modelSelect).find(item => item.value === model)?.effort
        || fixedGemini
        || _preferredModelEffort(model)
        || conv?.cc_effort
        || 'high';
    if (!fixedGemini) {
        if (effort === 'max' && !_allowsMaxEffortValue(model)) {
            effort = _allowsXhighEffortValue(model) ? 'xhigh' : 'high';
        } else if (effort === 'xhigh' && !_allowsXhighEffortValue(model)) {
            effort = 'high';
        }
    }
    return effort;
}
function _geminiEffortVariants(model, select = document.getElementById('cc-model-inline')) {
    const match=String(model || '').match(/^(gemini:.+)-(minimal|low|medium|high|xhigh)$/i);
    if(!match || !select)return [];
    const selectedOpt = select.selectedOptions?.[0];
    if (selectedOpt?.dataset?.effortVariants) {
        try {
            const map = JSON.parse(selectedOpt.dataset.effortVariants);
            const values = Object.values(map);
            if (values.includes(model) || values.some(v => v.toLowerCase().startsWith(match[1].toLowerCase() + '-'))) {
                return Object.entries(map).map(([effort, value]) => ({value, effort}));
            }
        } catch {}
    }
    return [...select.options].filter(option=>!option.disabled).flatMap(option=>{
        const variant=option.value.match(/^(gemini:.+)-(minimal|low|medium|high|xhigh)$/i);
        return variant && variant[1]===match[1]?[{value:option.value,effort:variant[2].toLowerCase()}]:[];
    });
}
function _selectedOptgroupLabel(select) {
    const opt = select?.selectedOptions?.[0];
    const parent = opt?.parentElement;
    if (parent && String(parent.tagName || '').toUpperCase() === 'OPTGROUP') {
        return String(parent.label || '');
    }
    const active = select?.dataset?.activeHarness;
    if (active === 'pareto') return 'Pareto';
    if (active === 'benchmark') return 'Benchmark';
    return '';
}
function _chartEffortTargets(select) {
    const groupLabel = _selectedOptgroupLabel(select);
    if (groupLabel !== 'Pareto' && groupLabel !== 'Benchmark') return [];
    const selectedOpt = select.selectedOptions[0];
    const parent = selectedOpt?.parentElement;
    const inOptgroup = parent && String(parent.tagName || '').toUpperCase() === 'OPTGROUP';
    return [...select.options].filter(opt =>
        (!inOptgroup || opt.parentElement === parent) && !opt.disabled && opt.dataset?.effort
    );
}
function _selectModelOption(sel, targetOpt) {
    if (!sel || !targetOpt) return;
    if (typeof sel.selectedIndex === 'number' && typeof targetOpt.index === 'number') {
        sel.selectedIndex = targetOpt.index;
    } else {
        sel.value = targetOpt.value;
    }
}
function _modelHasEffortControl(model, modelSelect) {
    if (_supportsEffortValue(model)) return true;
    if (_geminiEffortVariants(model, modelSelect).length > 1) return true;
    return new Set(_chartEffortTargets(modelSelect).map(opt => opt.dataset.effort)).size > 1;
}
function _presetEffortForModel(modelSelect, fallback = '') {
    if (!modelSelect) return fallback;
    const selectedOpt = modelSelect.selectedOptions?.[0];
    const value = modelSelect.value;
    return selectedOpt?.dataset?.effort
        || _geminiEffortVariants(value, modelSelect).find(item => item.value === value)?.effort
        || fallback;
}
function _syncEffortOptionsForModel(selectId, model) {
    const effortSel = document.getElementById(selectId);
    if (!effortSel) return;
    const modelSel = document.getElementById(_MODEL_SELECT_FOR_EFFORT[selectId] || 'cc-model-inline');
    const variants = _geminiEffortVariants(model, modelSel);
    if (variants.length > 1) {
        for (const option of effortSel.options) {
            option.hidden = !variants.some(item => item.effort === option.value);
            option.disabled = option.hidden;
        }
        if (!variants.some(item => item.effort === effortSel.value)) {
            effortSel.value = variants.find(item => item.value === model)?.effort || variants[0].effort;
        }
        return;
    }
    const isFixedGemini = /^gemini:.+-(low|medium|high|xhigh)$/i.test(String(model || '').trim());
    const chartTargets = isFixedGemini && !_supportsEffortValue(model) ? _chartEffortTargets(modelSel) : [];
    if (chartTargets.length > 0) {
        const ownEffort = variants[0]?.effort || modelSel?.selectedOptions?.[0]?.dataset?.effort || '';
        const allowed = new Set(chartTargets.map(opt => opt.dataset.effort));
        if (ownEffort) allowed.add(ownEffort);
        for (const option of effortSel.options) {
            option.hidden = !allowed.has(option.value);
            option.disabled = option.hidden;
        }
        if (!allowed.has(effortSel.value)) {
            effortSel.value = ownEffort || chartTargets[0].dataset.effort;
        }
        return;
    }
    for (const option of effortSel.options) {
        option.hidden = false;
        option.disabled = false;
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
    const selectedOpt = sel.selectedOptions?.[0];
    if (selectedOpt?.dataset?.effortVariants) {
        try {
            const variants = JSON.parse(selectedOpt.dataset.effortVariants);
            if (variants[effort] && selectedOpt.value !== variants[effort]) {
                selectedOpt.value = variants[effort];
                if (typeof _decorateModelUsage === 'function') _decorateModelUsage();
                return;
            }
            if (variants[effort]) return;
        } catch {}
    }
    const variants = _geminiEffortVariants(sel.value, sel);
    const variant = variants.find(item => item.effort === effort);
    if (variant) {
        if (selectedOpt?.value === variant.value && (!selectedOpt.dataset?.effort || selectedOpt.dataset.effort === effort)) {
            return;
        }
        const matchingVariantOpts = Array.from(sel.options).filter(opt => opt.value === variant.value && !opt.disabled);
        const exactVariant = matchingVariantOpts.find(opt => opt.dataset?.effort === effort)
            || matchingVariantOpts[0];
        _selectModelOption(sel, exactVariant || {value: variant.value});
        return;
    }
    const val = sel.value;
    const matchingOpts = Array.from(sel.options).filter(opt => opt.value === val && !opt.disabled);
    if (matchingOpts.length > 1) {
        const exact = matchingOpts.find(opt => opt.dataset?.effort === effort);
        if (exact) {
            _selectModelOption(sel, exact);
            return;
        }
        const fallback = matchingOpts.find(opt => !opt.dataset?.effort);
        if (fallback) {
            _selectModelOption(sel, fallback);
            return;
        }
    }
    if (!_supportsEffortValue(val)) {
        const chartTarget = _chartEffortTargets(sel).find(opt => opt.dataset.effort === effort);
        if (chartTarget) {
            _selectModelOption(sel, chartTarget);
            return;
        }
    }
    const activeHarness = sel.dataset?.activeHarness;
    if (selectedOpt?.dataset?.effort === effort) return;
    if ((activeHarness === 'pareto' || activeHarness === 'benchmark')
        && selectedOpt?.dataset?.effort && selectedOpt.dataset.effort !== effort
        && typeof selectCascadeModel === 'function') {
        const buckets = typeof _cascadeBucketsBySlot !== 'undefined' ? (_cascadeBucketsBySlot.get(sel.id) || []) : [];
        const providerBucket = buckets.find(b => !b.isShowcase && b.models.some(e =>
            _cascadeEntryMatchesSelector(e, val)
            || (e.variants && e.variants[effort] && _logicalModelKey(e.stem) === _logicalModelKey(val))));
        if (providerBucket) {
            const matchEntry = providerBucket.models.find(e =>
                _cascadeEntryMatchesSelector(e, val)
                || (e.variants && e.variants[effort] && _logicalModelKey(e.stem) === _logicalModelKey(val)));
            const targetVal = matchEntry?.variants?.[effort] || val;
            selectCascadeModel(sel.id, targetVal, {preferredHarness: providerBucket.id, preferredEffort: effort});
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
        effortSel.style.display = _modelHasEffortControl(model, modelSel) ? '' : 'none';
        _syncEffortOptionsForModel('cc-effort-inline', model);
    }

    modelSel.addEventListener('change', async () => {
        const revision = ++_inlineCCSelectionRevision;
        ++_ccDropdownPopulateSeq;
        modelSel.dataset.userPicked = '1';
        const targetConv = State.currentConv;
        if (targetConv?.id != null) modelSel.dataset.activeHarnessConvId = String(targetConv.id);
        const selectedModel = modelSel.value;
        const selectedOpt = modelSel.selectedOptions[0];
        // A spent quota is a warning, not a locked door: the snapshot can lag
        // the provider and the window may reset while the user is deciding.
        if (selectedOpt?.dataset?.usage === 'full') {
            showToast(`${selectedOpt.textContent} — the provider may refuse this turn until the window resets.`, 7000);
        }
        const presetEffort = selectedOpt?.dataset?.effort || _geminiEffortVariants(selectedModel).find(item=>item.value===selectedModel)?.effort
            || _preferredModelEffort(selectedModel) || effortSel.value || 'high';
        _rememberExplicitCCModel(State.currentConvId, selectedModel);
        if (presetEffort) {
            effortSel.value = presetEffort;
            if (targetConv) targetConv.cc_effort = presetEffort;
        }
        _syncEffortVisibility(selectedModel);
        _syncMatchingModelOption(modelSel, effortSel.value);
        if (typeof _syncCascadeModPills === 'function') _syncCascadeModPills('cc-model-inline');
        if (typeof _rememberHarnessModel === 'function') _rememberHarnessModel(modelSel.dataset?.activeHarness, modelSel.value);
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
        const prevModel = modelSel.value;
        _syncMatchingModelOption(modelSel, effort);
        if (modelSel.value !== prevModel) {
            _syncEffortVisibility(modelSel.value);
        }
        try { localStorage.setItem(`exo-model-effort:${modelSel.value}`, effortSel.value); } catch {}
        if (State.currentConv) {
            State.currentConv.cc_effort = effortSel.value;
            State.currentConv.cc_model = modelSel.value;
        }
        _rememberExplicitCCModel(State.currentConvId, modelSel.value);
        if (typeof _syncCascadeModPills === 'function') _syncCascadeModPills('cc-model-inline');
        if (typeof _rememberHarnessModel === 'function') _rememberHarnessModel(modelSel.dataset?.activeHarness, modelSel.value);
        await saveCC({cc_effort: effortSel.value, cc_model: modelSel.value});
        if (modelSel.value !== prevModel && State.currentConv && typeof _invalidateSkillsCache === 'function') {
            _invalidateSkillsCache();
        }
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
