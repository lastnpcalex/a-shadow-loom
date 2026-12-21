/**
 * Loom — Cascading Harness → Model picker & contextual modifier pills
 *
 * Responsibilities: Group catalog models into canonical harnesses, collapse AGY effort
 * variants, Anthropic [1m] twins, and Goose Smart duplicates into single model entries,
 * manage [Harness] -> [Model] + [1M]/[Smart] pills across all 4 picker slots, and carry
 * over matching models across harness switches.
 * Depends on: EXOModelRegistry, pickerModelGroups, _pickerPreferences, _modelOptionText,
 * _benchmarkOptionText, _benchmarkOrderActive, _preferredModelEffort, _applyUsageToOption,
 * _decorateModelUsage, _geminiEffortVariants, _syncEffortOptionsForModel (app.js, model-controls.js)
 */

const MODEL_PICKER_SLOTS = {
    'cc-model-inline': {
        modelId: 'cc-model-inline',
        harnessId: 'cc-harness-inline',
        effortId: 'cc-effort-inline',
        oneMId: 'cc-1m-inline',
        smartId: 'cc-smart-inline',
    },
    'workspace-new-model': {
        modelId: 'workspace-new-model',
        harnessId: 'workspace-new-harness',
        effortId: 'workspace-new-effort',
        oneMId: 'workspace-new-1m',
        smartId: 'workspace-new-smart',
    },
    'cc-model': {
        modelId: 'cc-model',
        harnessId: 'cc-harness',
        effortId: 'cc-effort',
        oneMId: 'cc-1m',
        smartId: 'cc-smart',
    },
    'cfg-cc-model': {
        modelId: 'cfg-cc-model',
        harnessId: 'cfg-cc-harness',
        effortId: 'cfg-cc-effort',
        oneMId: 'cfg-cc-1m',
        smartId: 'cfg-cc-smart',
    },
};

const _CASCADE_EFFORT_ORDER = ['high', 'medium', 'xhigh', 'low', 'minimal'];
const _CASCADE_EFFORT_RE = /-(minimal|low|medium|high|xhigh|max)$/i;
const _CASCADE_GEMINI_VARIANT_RE = /^(gemini:.+)-(minimal|low|medium|high|xhigh)$/i;
const _CASCADE_LABEL_EFFORT_RE = /\s*\((?:Minimal|Low|Medium|High|XHigh|Extra High)\)\s*$/i;
const _cascadeBucketsBySlot = new Map();
let _cascadeControlsInitialized = false;

function _logicalModelKey(selector) {
    let raw = String(selector || '').trim().toLowerCase().replace(/\[1m\]/g, '');
    if (!raw) return '';
    raw = raw.replace(/^goose:(?:auto|approve|smart_approve|smart-approve|subagents|chat):/i, 'goose:');
    raw = raw.replace(/^goose:/i, '')
        .replace(/^openrouter:/i, '')
        .replace(/^gemini:/i, '')
        .replace(/^dream:/i, '')
        .replace(/^llama:/i, '')
        .replace(/^codex-/i, '');
    if (raw.includes('/')) raw = raw.split('/').pop();
    raw = raw.replace(/\.gguf$/i, '').replace(_CASCADE_EFFORT_RE, '');
    return raw.replace(/[._]/g, '-').replace(/-+/g, '-').replace(/^-|-$/g, '');
}

function _claudeAliasFamily(logicalKey) {
    const key = String(logicalKey || '').toLowerCase();
    if (/^(opus|sonnet|haiku|fable|mythos)$/.test(key)) return key;
    const match = key.match(/^claude-(opus|sonnet|haiku|fable|mythos)(?:-|$)/);
    return match ? match[1] : '';
}

function _logicalModelsCompatible(aSelector, bSelector) {
    const ka = _logicalModelKey(aSelector);
    const kb = _logicalModelKey(bSelector);
    if (!ka || !kb) return false;
    if (ka === kb) return true;
    const fa = _claudeAliasFamily(ka);
    const fb = _claudeAliasFamily(kb);
    if (!fa || fa !== fb) return false;
    // Match bare family alias (opus) to versioned family ID (claude-opus-5-5),
    // but avoid mapping distinct explicit versions (4-6 vs 5-5) across each other.
    return /^(opus|sonnet|haiku|fable|mythos)$/.test(ka) || /^(opus|sonnet|haiku|fable|mythos)$/.test(kb);
}

function _cascadeBucketMeta(groupName, models, curated = false, sectionId = null) {
    const name = String(groupName || '');
    if (name === 'Benchmark') return {id: 'benchmark', label: '★ Benchmark', isShowcase: true, subgroup: '', order: 0};
    if (name === 'Pareto') return {id: 'pareto', label: '★ Pareto', isShowcase: true, subgroup: '', order: 1};
    if (curated && sectionId) {
        return {id: `section:${sectionId}`, label: name, isShowcase: false, isCurated: true, subgroup: '', order: 5};
    }
    if (/^Anthropic/i.test(name)) {
        const subgroup = /Auto/i.test(name) ? 'Latest' : (/Pinned/i.test(name) ? 'Pinned' : '');
        return {id: 'claude', label: 'Claude Code', isShowcase: false, subgroup, order: 10};
    }
    if (/^Antigravity/i.test(name) || (models.length && models.every(m => /^gemini:/i.test(String(m?.value || ''))))) {
        return {id: 'gemini', label: 'Antigravity', isShowcase: false, subgroup: '', order: 20};
    }
    if (/^ChatGPT Codex|^Codex$/i.test(name)) {
        return {id: 'codex', label: 'Codex', isShowcase: false, subgroup: '', order: 30};
    }
    if (/^Goose ACP/i.test(name)) {
        return {id: 'goose', label: 'Goose', isShowcase: false, subgroup: '', order: 40};
    }
    if (/^OpenRouter$/i.test(name)) {
        return {id: 'openrouter', label: 'OpenRouter', isShowcase: false, subgroup: '', order: 50};
    }
    if (/^Umans AI$/i.test(name)) {
        return {id: 'umans', label: 'Umans AI', isShowcase: false, subgroup: '', order: 60};
    }
    if (name === 'Dream via Claude Code' || name === 'Llama Server') {
        return {id: 'local', label: 'Local', isShowcase: false, subgroup: '', order: 70};
    }
    return {id: `group:${name}`, label: name || 'Models', isShowcase: false, subgroup: '', order: 80};
}

function _cleanCascadeModelLabel(bucketId, model, stripEffort = false) {
    const raw = String(model?.label || model?.value || '');
    if (model?.catalog_label) return raw;
    let label = raw;
    if (bucketId === 'gemini' && stripEffort) {
        label = label.replace(_CASCADE_LABEL_EFFORT_RE, '');
    } else if (bucketId === 'codex') {
        label = label.replace(/^Codex\s*\((.+)\)$/i, '$1');
    } else if (bucketId === 'goose') {
        label = label.replace(/^Goose\s+(?:OpenRouter|Smart)\s+/i, '').replace(/^Goose\s+/i, '');
    } else if (bucketId === 'openrouter') {
        label = label.replace(/^OpenRouter\s+/i, '');
    }
    return label.trim() || raw;
}

function _collapseBucketModels(bucketId, rawEntries, isShowcase) {
    if (isShowcase) {
        return rawEntries.map(({model, subgroup}) => ({
            kind: 'single',
            value: model.value,
            logicalKey: _logicalModelKey(model.value),
            subgroup: subgroup || '',
            model,
        }));
    }
    const entries = [];
    const geminiByStem = new Map();
    const claudeByBase = new Map();
    const gooseByKey = new Map();

    for (const {model, subgroup} of rawEntries) {
        const value = String(model?.value || '');
        const sub = subgroup || '';

        if (bucketId === 'gemini') {
            const gemMatch = value.match(_CASCADE_GEMINI_VARIANT_RE);
            if (gemMatch) {
                const stem = gemMatch[1];
                const effort = gemMatch[2].toLowerCase();
                let entry = geminiByStem.get(stem);
                if (!entry) {
                    entry = {
                        kind: 'variants',
                        stem,
                        logicalKey: _logicalModelKey(stem),
                        subgroup: sub,
                        variants: {},
                        variantModels: {},
                        model,
                    };
                    geminiByStem.set(stem, entry);
                    entries.push(entry);
                }
                if (!entry.variants[effort]) {
                    entry.variants[effort] = value;
                    entry.variantModels[effort] = model;
                }
                continue;
            }
        }

        if (bucketId === 'claude' || bucketId.startsWith('section:')) {
            const is1M = value.endsWith('[1m]');
            const baseVal = is1M ? value.slice(0, -4) : value;
            const pairKey = `${sub}::${baseVal.toLowerCase()}`;
            let entry = claudeByBase.get(pairKey);
            if (!entry) {
                entry = {
                    kind: 'single',
                    value,
                    logicalKey: _logicalModelKey(baseVal),
                    subgroup: sub,
                    model,
                    baseValue: is1M ? null : value,
                    oneMValue: is1M ? value : null,
                    baseModel: is1M ? null : model,
                    oneMModel: is1M ? model : null,
                };
                claudeByBase.set(pairKey, entry);
                entries.push(entry);
            } else if (is1M && !entry.oneMValue) {
                entry.kind = '1m';
                entry.oneMValue = value;
                entry.oneMModel = model;
            } else if (!is1M && !entry.baseValue) {
                entry.kind = '1m';
                entry.baseValue = value;
                entry.baseModel = model;
                entry.model = model;
                entry.value = value;
            }
            continue;
        }

        if (bucketId === 'goose') {
            const isAuto = /^goose:auto:/i.test(value);
            const rest = isAuto ? value.slice('goose:auto:'.length)
                : (/^goose:/i.test(value) ? value.slice('goose:'.length) : value);
            const pairKey = `${sub}::${rest.toLowerCase()}`;
            let entry = gooseByKey.get(pairKey);
            if (!entry) {
                entry = {
                    kind: 'single',
                    value,
                    logicalKey: _logicalModelKey(value),
                    subgroup: sub,
                    model,
                    standardValue: isAuto ? null : value,
                    smartValue: isAuto ? value : null,
                    standardModel: isAuto ? null : model,
                    smartModel: isAuto ? model : null,
                };
                gooseByKey.set(pairKey, entry);
                entries.push(entry);
            } else if (isAuto && !entry.smartValue) {
                entry.kind = 'smart';
                entry.smartValue = value;
                entry.smartModel = model;
            } else if (!isAuto && !entry.standardValue) {
                entry.kind = 'smart';
                entry.standardValue = value;
                entry.standardModel = model;
                entry.model = model;
                entry.value = value;
            }
            continue;
        }

        entries.push({
            kind: 'single',
            value,
            logicalKey: _logicalModelKey(value),
            subgroup: sub,
            model,
        });
    }

    for (const entry of entries) {
        if (entry.kind === 'variants') {
            const availableEfforts = Object.keys(entry.variants);
            if (availableEfforts.length === 1) {
                const onlyEffort = availableEfforts[0];
                entry.model = entry.variantModels[onlyEffort];
                entry.value = entry.variants[onlyEffort];
                entry.fixedEffort = onlyEffort;
            } else {
                const defaultEff = _CASCADE_EFFORT_ORDER.find(e => entry.variants[e]) || availableEfforts[0];
                entry.model = entry.variantModels[defaultEff];
                entry.value = entry.variants[defaultEff];
            }
        } else if (entry.kind === '1m') {
            if (!(entry.baseValue && entry.oneMValue)) {
                entry.kind = 'single';
                entry.value = entry.baseValue || entry.oneMValue;
                entry.model = entry.baseModel || entry.oneMModel;
                entry.baseValue = null;
                entry.oneMValue = null;
            }
        } else if (entry.kind === 'smart') {
            if (!(entry.standardValue && entry.smartValue)) {
                entry.kind = 'single';
                entry.value = entry.standardValue || entry.smartValue;
                entry.model = entry.standardModel || entry.smartModel;
                entry.standardValue = null;
                entry.smartValue = null;
            }
        }
    }
    return entries;
}

function _buildCascadeBuckets(groups, llamaModels = [], {benchmarkOnly = false, curated = false} = {}) {
    const byId = new Map();
    const ensureBucket = (meta) => {
        let bucket = byId.get(meta.id);
        if (!bucket) {
            bucket = {
                id: meta.id,
                label: meta.label,
                isShowcase: !!meta.isShowcase,
                isCurated: !!meta.isCurated,
                order: meta.order,
                rawEntries: [],
                models: [],
            };
            byId.set(meta.id, bucket);
        }
        return bucket;
    };

    for (const group of groups || []) {
        const models = group.models || [];
        if (!models.length) continue;
        const meta = _cascadeBucketMeta(group.group, models, curated, group.section_id || null);
        const bucket = ensureBucket(meta);
        for (const model of models) {
            bucket.rawEntries.push({model, subgroup: meta.subgroup || ''});
        }
    }

    if (llamaModels && llamaModels.length && !benchmarkOnly) {
        const claudeBucket = ensureBucket({id: 'claude', label: 'Claude Code', isShowcase: false, order: 10});
        for (const name of llamaModels) {
            claudeBucket.rawEntries.push({model: {value: name, label: name}, subgroup: 'Local'});
        }
    }

    const buckets = [...byId.values()];
    for (const bucket of buckets) {
        bucket.models = _collapseBucketModels(bucket.id, bucket.rawEntries, bucket.isShowcase);
    }
    if (!curated) {
        buckets.sort((a, b) => a.order - b.order);
    }
    return buckets.filter(b => b.models.length > 0);
}

function _preferredModState(kind, bucketId) {
    try { return localStorage.getItem(`exo-mod-${kind}:${bucketId}`) === '1'; } catch { return false; }
}

function _rememberModState(kind, bucketId, active) {
    if (!bucketId) return;
    try { localStorage.setItem(`exo-mod-${kind}:${bucketId}`, active ? '1' : '0'); } catch {}
}

function _rememberHarnessModel(bucketId, selector) {
    if (!bucketId || !selector || bucketId === 'benchmark' || bucketId === 'pareto' || bucketId.startsWith('fallback:')) return;
    try { localStorage.setItem(`exo-harness-last-model:${bucketId}`, selector); } catch {}
}

function _lastHarnessModel(bucketId) {
    if (!bucketId) return '';
    try { return localStorage.getItem(`exo-harness-last-model:${bucketId}`) || ''; } catch { return ''; }
}

function _cascadeEntryMatchesSelector(entry, selector) {
    if (!selector || !entry) return false;
    if (entry.value === selector) return true;
    if (entry.baseValue === selector || entry.oneMValue === selector) return true;
    if (entry.standardValue === selector || entry.smartValue === selector) return true;
    return !!(entry.variants && Object.values(entry.variants).includes(selector));
}

function _resolveCascadeEntry(entry, bucket, {targetSelector = '', preferredEffort = ''} = {}) {
    if (targetSelector) {
        if (entry.variants) {
            const hit = Object.entries(entry.variants).find(([, val]) => val === targetSelector);
            if (hit) {
                return {value: hit[1], model: entry.variantModels[hit[0]], effort: hit[0]};
            }
        }
        if (entry.kind === '1m') {
            if (targetSelector === entry.oneMValue) return {value: entry.oneMValue, model: entry.oneMModel};
            if (targetSelector === entry.baseValue) return {value: entry.baseValue, model: entry.baseModel};
        }
        if (entry.kind === 'smart') {
            if (targetSelector === entry.smartValue) return {value: entry.smartValue, model: entry.smartModel};
            if (targetSelector === entry.standardValue) return {value: entry.standardValue, model: entry.standardModel};
        }
        if (entry.value === targetSelector) return {value: entry.value, model: entry.model};
    }

    if (entry.variants) {
        const storedEff = typeof _preferredModelEffort === 'function' ? _preferredModelEffort(entry.stem) : '';
        const eff = (preferredEffort && entry.variants[preferredEffort] && preferredEffort)
            || (storedEff && entry.variants[storedEff] && storedEff)
            || _CASCADE_EFFORT_ORDER.find(e => entry.variants[e])
            || Object.keys(entry.variants)[0];
        return {value: entry.variants[eff], model: entry.variantModels[eff], effort: eff};
    }
    if (entry.kind === '1m') {
        const use1M = _preferredModState('1m', bucket.id);
        return use1M
            ? {value: entry.oneMValue, model: entry.oneMModel}
            : {value: entry.baseValue, model: entry.baseModel};
    }
    if (entry.kind === 'smart') {
        const useSmart = _preferredModState('smart', bucket.id);
        return useSmart
            ? {value: entry.smartValue, model: entry.smartModel}
            : {value: entry.standardValue, model: entry.standardModel};
    }
    return {value: entry.value, model: entry.model};
}

function _buildCascadeOptionElement(entry, bucket, resolved) {
    const model = resolved.model || entry.model || {};
    const displayModel = (entry.kind === '1m' && !model.catalog_label)
        ? (entry.baseModel || model)
        : ((entry.kind === 'smart' && !model.catalog_label) ? (entry.standardModel || model) : model);
    const opt = document.createElement('option');
    opt.value = resolved.value;
    if (bucket.isShowcase && model.benchmark) {
        opt.dataset.benchmark = model.benchmark.status;
        opt.textContent = _benchmarkOptionText(model, model.benchmark);
    } else {
        const stripEffort = bucket.id === 'gemini' && entry.kind === 'variants';
        const cleanLabel = _cleanCascadeModelLabel(bucket.id, displayModel, stripEffort);
        opt.textContent = _modelOptionText({...displayModel, label: cleanLabel});
    }
    opt.dataset.logicalKey = entry.logicalKey || _logicalModelKey(resolved.value);
    opt.dataset.bucketId = bucket.id;
    opt.dataset.canonicalLabel = String(model.label || model.catalog_label || '');
    if (entry.variants) {
        opt.dataset.effortVariants = JSON.stringify(entry.variants);
    }
    if (entry.kind === '1m') {
        opt.dataset.baseValue = entry.baseValue;
        opt.dataset.oneMValue = entry.oneMValue;
    }
    if (entry.kind === 'smart') {
        opt.dataset.standardValue = entry.standardValue;
        opt.dataset.smartValue = entry.smartValue;
    }
    if (model.effort) opt.dataset.effort = model.effort;
    if (model.catalog_label) opt.title = `Catalog name: ${model.catalog_label}`;
    return opt;
}

function _renderCascadeBucketToSelect(modelSel, bucket, {targetSelector = '', preferredEffort = ''} = {}) {
    modelSel.replaceChildren();
    const subgroups = [];
    for (const entry of bucket.models) {
        const key = entry.subgroup || '';
        let group = subgroups.find(g => g.label === key);
        if (!group) {
            group = {label: key, entries: []};
            subgroups.push(group);
        }
        group.entries.push(entry);
    }
    const useOptgroups = subgroups.length > 1 || (subgroups.length === 1 && subgroups[0].label);
    let exactOpt = null;
    let fallbackOpt = null;
    for (const sub of subgroups) {
        const container = useOptgroups ? document.createElement('optgroup') : modelSel;
        if (useOptgroups) container.label = sub.label || bucket.label;
        for (const entry of sub.entries) {
            const resolved = _resolveCascadeEntry(entry, bucket, {targetSelector, preferredEffort});
            const opt = _buildCascadeOptionElement(entry, bucket, resolved);
            container.appendChild(opt);
            if (targetSelector && _cascadeEntryMatchesSelector(entry, targetSelector)) {
                if (!bucket.isShowcase || !preferredEffort || !opt.dataset.effort || opt.dataset.effort === preferredEffort) {
                    if (!exactOpt) exactOpt = opt;
                } else if (!fallbackOpt) {
                    fallbackOpt = opt;
                }
            }
        }
        if (useOptgroups) modelSel.appendChild(container);
    }
    const targetOpt = exactOpt || fallbackOpt;
    if (targetOpt) modelSel.selectedIndex = targetOpt.index;
    modelSel.dataset.activeHarness = bucket.id;
    return targetOpt;
}

function _syncCascadeModPills(modelId) {
    const slot = MODEL_PICKER_SLOTS[modelId];
    if (!slot) return;
    const modelSel = document.getElementById(slot.modelId);
    const oneMBtn = document.getElementById(slot.oneMId);
    const smartBtn = document.getElementById(slot.smartId);
    const opt = modelSel?.selectedOptions?.[0] || null;
    const modelHidden = !modelSel || modelSel.style.display === 'none';

    if (oneMBtn) {
        const can1M = !modelHidden && !!(opt?.dataset?.baseValue && opt?.dataset?.oneMValue);
        const on = can1M && opt.value === opt.dataset.oneMValue;
        oneMBtn.classList.toggle('hidden', !can1M);
        oneMBtn.classList.toggle('active', on);
        oneMBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
        oneMBtn.textContent = '1M';
        oneMBtn.disabled = !!modelSel?.disabled;
    }
    if (smartBtn) {
        const canSmart = !modelHidden && !!(opt?.dataset?.standardValue && opt?.dataset?.smartValue);
        const on = canSmart && opt.value === opt.dataset.smartValue;
        smartBtn.classList.toggle('hidden', !canSmart);
        smartBtn.classList.toggle('active', on);
        smartBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
        smartBtn.textContent = 'Smart';
        smartBtn.disabled = !!modelSel?.disabled;
    }
}

function _findOwnerBucket(buckets, selector, {preferredHarness = '', preferredEffort = '', preferBenchmark = false} = {}) {
    if (!buckets.length) return null;
    const hasMatch = (bucket) => bucket.models.some(entry => _cascadeEntryMatchesSelector(entry, selector));
    if (preferredHarness) {
        const preferred = buckets.find(b => b.id === preferredHarness);
        if (preferred && hasMatch(preferred)) {
            if (!preferred.isShowcase || !preferredEffort
                || preferred.models.some(e => _cascadeEntryMatchesSelector(e, selector) && (!e.model?.effort || e.model.effort === preferredEffort))) {
                return preferred;
            }
        }
    }
    if (preferBenchmark) {
        const bench = buckets.find(b => b.id === 'benchmark');
        if (bench && bench.models.some(e => _cascadeEntryMatchesSelector(e, selector)
            && (!preferredEffort || !e.model?.effort || e.model.effort === preferredEffort))) {
            return bench;
        }
    }
    const canonical = buckets.find(b => !b.isShowcase && hasMatch(b));
    if (canonical) return canonical;
    const anyShowcase = buckets.find(b => b.isShowcase && hasMatch(b));
    return anyShowcase || null;
}

function _syncCascadeSlot(modelId, {
    buckets = [],
    selectedValue = '',
    preferredEffort = '',
    preferredHarness = '',
    fallbackBucket = null,
    preferBenchmark = false,
    explicitSelection = true,
} = {}) {
    const slot = MODEL_PICKER_SLOTS[modelId];
    if (!slot) return;
    const modelSel = document.getElementById(slot.modelId);
    const harnessSel = document.getElementById(slot.harnessId);
    if (!modelSel) return;

    const allBuckets = fallbackBucket ? [...buckets, fallbackBucket] : [...buckets];
    _cascadeBucketsBySlot.set(modelId, allBuckets);

    if (harnessSel) {
        harnessSel.replaceChildren();
        for (const bucket of allBuckets) {
            const opt = document.createElement('option');
            opt.value = bucket.id;
            opt.textContent = bucket.label;
            harnessSel.appendChild(opt);
        }
    }

    const benchBucket = preferBenchmark ? allBuckets.find(b => b.id === 'benchmark') : null;
    let targetBucket = fallbackBucket;
    let effectiveTargetSelector = selectedValue;
    if (!targetBucket && benchBucket && !explicitSelection) {
        targetBucket = benchBucket;
        effectiveTargetSelector = '';
    }
    if (!targetBucket && selectedValue) {
        targetBucket = _findOwnerBucket(allBuckets, selectedValue, {preferredHarness, preferredEffort, preferBenchmark});
    }
    if (!targetBucket) {
        targetBucket = benchBucket || allBuckets[0] || null;
    }

    if (!targetBucket) {
        modelSel.replaceChildren();
        _syncCascadeModPills(modelId);
        return;
    }
    if (harnessSel) harnessSel.value = targetBucket.id;
    _renderCascadeBucketToSelect(modelSel, targetBucket, {
        targetSelector: effectiveTargetSelector,
        preferredEffort,
    });
    _syncCascadeModPills(modelId);
}

function _decorateHarnessUsage(modelId, snapshot) {
    const slot = MODEL_PICKER_SLOTS[modelId];
    if (!slot || !snapshot) return;
    const harnessSel = document.getElementById(slot.harnessId);
    const buckets = _cascadeBucketsBySlot.get(modelId);
    if (!harnessSel || !buckets || typeof _usageWindowsForModel !== 'function') return;

    const now = Date.now() / 1000;
    const isSpent = (model) => {
        const windows = _usageWindowsForModel(model, snapshot);
        if (!windows.length) return false;
        const live = windows.filter(w => !w.resets_at || w.resets_at > now);
        const worst = live.reduce((a, b) => (b.used_percent > (a?.used_percent ?? -1) ? b : a), null);
        return !!(worst && worst.used_percent >= _PROVIDER_USAGE_FULL_PERCENT);
    };

    for (const opt of Array.from(harnessSel.options)) {
        const bucket = buckets.find(b => b.id === opt.value);
        if (!bucket || bucket.isShowcase || bucket.id.startsWith('fallback:')) {
            opt.style.removeProperty('color');
            opt.removeAttribute('title');
            delete opt.dataset.usage;
            continue;
        }
        const leafModels = bucket.rawEntries.map(e => e.model).filter(m => m && m.value);
        const allSpent = leafModels.length > 0 && leafModels.every(isSpent);
        if (allSpent) {
            opt.dataset.usage = 'full';
            opt.style.setProperty('color', 'var(--text-muted)', 'important');
            opt.title = 'Quota is used up for models in this harness until the next reset.';
        } else {
            opt.style.removeProperty('color');
            opt.removeAttribute('title');
            delete opt.dataset.usage;
        }
    }
}

function selectCascadeModel(modelId, selector, {preferredHarness, preferredEffort = '', dispatch = false} = {}) {
    const slot = MODEL_PICKER_SLOTS[modelId];
    if (!slot) return false;
    const modelSel = document.getElementById(slot.modelId);
    const harnessSel = document.getElementById(slot.harnessId);
    const effortSel = document.getElementById(slot.effortId);
    const buckets = _cascadeBucketsBySlot.get(modelId);
    if (!modelSel || !buckets || !buckets.length) return false;

    const effort = preferredEffort || effortSel?.value || '';
    const bucket = _findOwnerBucket(buckets, selector, {
        preferredHarness: preferredHarness !== undefined ? preferredHarness : (modelSel.dataset.activeHarness || ''),
        preferredEffort: effort,
    });
    if (!bucket) return false;

    if (harnessSel) harnessSel.value = bucket.id;
    if (preferredHarness) modelSel.dataset.userHarness = bucket.id;
    if (modelId === 'cc-model-inline' && typeof State !== 'undefined' && State.currentConv?.id != null) {
        modelSel.dataset.activeHarnessConvId = String(State.currentConv.id);
    }
    delete modelSel.dataset.userPicked;
    _renderCascadeBucketToSelect(modelSel, bucket, {targetSelector: selector, preferredEffort: effort});
    if (typeof _decorateModelUsage === 'function') _decorateModelUsage();
    _syncCascadeModPills(modelId);
    if (dispatch) modelSel.dispatchEvent(new Event('change', {bubbles: true}));
    return true;
}

function _handleHarnessChange(slot) {
    const harnessSel = document.getElementById(slot.harnessId);
    const modelSel = document.getElementById(slot.modelId);
    const effortSel = document.getElementById(slot.effortId);
    const buckets = _cascadeBucketsBySlot.get(slot.modelId) || [];
    if (!harnessSel || !modelSel) return;

    const targetBucket = buckets.find(b => b.id === harnessSel.value);
    if (!targetBucket) return;
    modelSel.dataset.userPicked = '1';
    modelSel.dataset.userHarness = targetBucket.id;
    if (slot.modelId === 'cc-model-inline' && typeof State !== 'undefined' && State.currentConv?.id != null) {
        modelSel.dataset.activeHarnessConvId = String(State.currentConv.id);
    }

    const prevSelector = modelSel.value;
    const prevEffort = effortSel?.value || '';
    const prev1M = prevSelector.includes('[1m]');

    _renderCascadeBucketToSelect(modelSel, targetBucket, {preferredEffort: prevEffort});
    if (typeof _decorateModelUsage === 'function') _decorateModelUsage();

    const options = Array.from(modelSel.options);
    const usable = (opt) => !opt.disabled && opt.dataset.usage !== 'full';
    let chosen = options.find(opt => usable(opt) && _logicalModelsCompatible(prevSelector, opt.value))
        || options.find(opt => !opt.disabled && _logicalModelsCompatible(prevSelector, opt.value))
        || options.find(opt => _logicalModelsCompatible(prevSelector, opt.value));

    if (chosen) {
        if (prev1M && chosen.dataset.oneMValue && chosen.dataset.baseValue) {
            chosen.value = chosen.dataset.oneMValue;
        }
        if (chosen.dataset.effortVariants) {
            try {
                const variants = JSON.parse(chosen.dataset.effortVariants);
                if (prevEffort && variants[prevEffort]) chosen.value = variants[prevEffort];
            } catch {}
        }
    } else {
        const lastForHarness = _lastHarnessModel(targetBucket.id);
        if (lastForHarness) {
            chosen = options.find(opt => usable(opt) && (opt.value === lastForHarness || _logicalModelsCompatible(lastForHarness, opt.value)))
                || options.find(opt => !opt.disabled && (opt.value === lastForHarness || _logicalModelsCompatible(lastForHarness, opt.value)));
        }
    }
    if (!chosen) {
        chosen = options.find(usable) || options.find(opt => !opt.disabled) || options[0] || null;
    }

    if (chosen) modelSel.selectedIndex = chosen.index;
    if (typeof _decorateModelUsage === 'function') _decorateModelUsage();
    _syncCascadeModPills(slot.modelId);
    modelSel.dispatchEvent(new Event('change', {bubbles: true}));
}

function _handleModToggle(slot, kind) {
    const modelSel = document.getElementById(slot.modelId);
    const opt = modelSel?.selectedOptions?.[0];
    if (!modelSel || !opt) return;

    let nextValue = '';
    let nextActive = false;
    if (kind === '1m' && opt.dataset.baseValue && opt.dataset.oneMValue) {
        nextActive = opt.value !== opt.dataset.oneMValue;
        nextValue = nextActive ? opt.dataset.oneMValue : opt.dataset.baseValue;
    } else if (kind === 'smart' && opt.dataset.standardValue && opt.dataset.smartValue) {
        nextActive = opt.value !== opt.dataset.smartValue;
        nextValue = nextActive ? opt.dataset.smartValue : opt.dataset.standardValue;
    }
    if (!nextValue || nextValue === opt.value) return;

    opt.value = nextValue;
    for (const candidate of Array.from(modelSel.options)) {
        if (candidate === opt) continue;
        if (kind === '1m' && candidate.dataset.baseValue && candidate.dataset.oneMValue) {
            candidate.value = nextActive ? candidate.dataset.oneMValue : candidate.dataset.baseValue;
        } else if (kind === 'smart' && candidate.dataset.standardValue && candidate.dataset.smartValue) {
            candidate.value = nextActive ? candidate.dataset.smartValue : candidate.dataset.standardValue;
        }
    }
    _rememberModState(kind, modelSel.dataset.activeHarness || '', nextActive);
    if (typeof _decorateModelUsage === 'function') _decorateModelUsage();
    _syncCascadeModPills(slot.modelId);
    modelSel.dispatchEvent(new Event('change', {bubbles: true}));
}

function _initModelCascadeControls() {
    if (_cascadeControlsInitialized) return;
    _cascadeControlsInitialized = true;
    for (const slot of Object.values(MODEL_PICKER_SLOTS)) {
        const harnessSel = document.getElementById(slot.harnessId);
        const oneMBtn = document.getElementById(slot.oneMId);
        const smartBtn = document.getElementById(slot.smartId);
        if (harnessSel) {
            harnessSel.addEventListener('change', () => _handleHarnessChange(slot));
        }
        if (oneMBtn) {
            oneMBtn.addEventListener('click', () => _handleModToggle(slot, '1m'));
        }
        if (smartBtn) {
            smartBtn.addEventListener('click', () => _handleModToggle(slot, 'smart'));
        }
    }
}
