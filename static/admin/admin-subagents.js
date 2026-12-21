// Subagent model preferences: the machine-wide order, visibility and harness
// priority list_subagent_models returns. Ordering only changes priority; a
// disabled model/harness is hidden from child agents and refused at launch.
(() => {
    const card = document.getElementById('subagent-order-card');
    if (!card) return;
    const groupsEl = document.getElementById('subagent-order-groups');
    const status = document.getElementById('subagent-order-status');
    const summaryEl = document.getElementById('subagent-order-summary');
    const dirtyEl = document.getElementById('subagent-order-dirty');
    const saveButton = document.getElementById('btn-subagent-order-save');
    const resetButton = document.getElementById('btn-subagent-order-reset');
    const HARNESS_LABELS = {
        claude: 'Claude Code', codex: 'Codex', gemini: 'Antigravity',
        goose: 'Goose ACP', openrouter: 'OpenRouter', local: 'Local llama',
        umans: 'Umans', 'dream-claude': 'Dream through Claude',
    };
    const HARNESS_ORDER = ['claude', 'codex', 'gemini', 'goose', 'openrouter',
        'local', 'umans', 'dream-claude'];
    let state = null;
    let baseline = '{}';
    let loading = false;
    let saveBusy = false;
    let drag = null;
    let flash = null;

    const esc = value => String(value ?? '').replace(/[&<>"']/g,
        ch => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));

    function harnessNames() {
        const names = HARNESS_ORDER.filter(name => (state?.harnesses?.[name] || []).length);
        for (const name of Object.keys(state?.harnesses || {})) {
            if (name && !HARNESS_ORDER.includes(name) && state.harnesses[name].length) names.push(name);
        }
        return names;
    }

    function harnessCatalogIndex(name) {
        const index = HARNESS_ORDER.indexOf(name);
        return index < 0 ? HARNESS_ORDER.length : index;
    }

    function groupRank(name) {
        if (state.disabledHarnesses.has(name)) return 2;
        if (state.disfavoredHarnesses.has(name)) return 1;
        return 0;
    }

    function displayedHarnessNames() {
        return harnessNames().slice().sort((a, b) => {
            const rank = groupRank(a) - groupRank(b);
            if (rank) return rank;
            return harnessCatalogIndex(a) - harnessCatalogIndex(b);
        });
    }

    function enabledModels(harness) {
        return (state.harnesses[harness] || []).filter(value => !state.disabledModels.has(value));
    }

    function disabledModelsFor(harness) {
        return (state.harnesses[harness] || []).filter(value => state.disabledModels.has(value));
    }

    function flatOrder() {
        const order = [];
        for (const name of harnessNames()) {
            for (const value of state.harnesses[name] || []) order.push(value);
        }
        return order;
    }

    function preferences() {
        return {
            order: flatOrder(),
            disabled_models: Array.from(state.disabledModels),
            disabled_harnesses: Array.from(state.disabledHarnesses).sort(),
            disfavored_harnesses: Array.from(state.disfavoredHarnesses).sort(),
        };
    }

    function snapshot() {
        return JSON.stringify(preferences());
    }

    function updateDirty() {
        if (!state) return;
        const dirty = snapshot() !== baseline;
        if (dirtyEl) {
            dirtyEl.hidden = !dirty;
            dirtyEl.textContent = 'Unsaved changes';
        }
        if (saveButton) saveButton.classList.toggle('has-changes', dirty && !saveBusy);
    }

    function renderSummary() {
        if (!summaryEl || !state) return;
        const names = harnessNames();
        const total = names.reduce((count, name) => count + (state.harnesses[name] || []).length, 0);
        const enabled = names.reduce((count, name) => count + enabledModels(name).length, 0);
        const parts = [
            `${total} model${total === 1 ? '' : 's'} across ${names.length} harness${names.length === 1 ? '' : 'es'}`,
            `${enabled} enabled`,
        ];
        if (state.disabledModels.size) parts.push(`${state.disabledModels.size} disabled`);
        if (state.disabledHarnesses.size) parts.push(`${state.disabledHarnesses.size} harness${state.disabledHarnesses.size === 1 ? '' : 'es'} disabled`);
        if (state.disfavoredHarnesses.size) parts.push(`${state.disfavoredHarnesses.size} disfavored`);
        summaryEl.textContent = parts.join(' · ');
    }

    function render(focus) {
        if (!state) return;
        const names = displayedHarnessNames();
        const known = new Set();
        for (const name of harnessNames()) {
            for (const value of state.harnesses[name] || []) known.add(value);
        }
        const orphans = Array.from(state.disabledModels).filter(value => !known.has(value));
        if (!names.length && !orphans.length) {
            groupsEl.innerHTML = '<p class="empty-note">No launchable child models were returned.</p>';
            renderSummary();
            updateDirty();
            return;
        }
        const sections = names.map(name => renderHarness(name, focus));
        if (orphans.length) {
            const rows = orphans.map(value => `
                <div class="subagent-order-row is-disabled" data-harness="" data-value="${esc(value)}">
                    <span class="subagent-order-name">${esc(value)}</span>
                    <button type="button" class="btn btn-ghost subagent-model-action" data-model-action="enable" aria-label="Enable ${esc(value)}">Enable</button>
                </div>`).join('');
            sections.push(`
                <section class="subagent-order-group subagent-order-orphans" data-harness="">
                    <header class="subagent-order-group-head">
                        <div class="subagent-harness-title">
                            <h3>Disabled selectors not in the current catalog <span class="port-tag">${orphans.length}</span></h3>
                        </div>
                    </header>
                    <p class="empty-note">Kept so a returning model stays hidden; enable one to clear the preference.</p>
                    ${rows}
                </section>`);
        }
        groupsEl.innerHTML = sections.join('');
        focusAfterRender(focus);
        renderSummary();
        updateDirty();
    }

    function renderHarness(name, focus) {
        const all = state.harnesses[name] || [];
        const enabled = enabledModels(name);
        const disabled = disabledModelsFor(name);
        const harnessDisabled = state.disabledHarnesses.has(name);
        const disfavored = state.disfavoredHarnesses.has(name);
        const flashHarness = flash && flash.harness === name && !flash.value;
        const label = HARNESS_LABELS[name] || name;
        const badges = [
            disfavored ? '<span class="subagent-badge is-disfavored" title="Sorted after favored harnesses; still usable">Disfavored</span>' : '',
            harnessDisabled ? '<span class="subagent-badge is-disabled">Disabled</span>' : '',
        ].join('');
        const header = `
            <header class="subagent-order-group-head">
                <div class="subagent-harness-title">
                    <h3>${esc(label)} <span class="port-tag">${enabled.length}/${all.length}</span></h3>
                    ${badges}
                </div>
                <div class="subagent-harness-actions">
                    <button type="button" class="btn btn-ghost subagent-toggle-btn${disfavored ? ' is-active' : ''}"
                        data-harness-action="disfavor" aria-pressed="${disfavored}"
                        title="${disfavored ? 'Favor this harness again' : 'Keep usable, but sort after favored harnesses and tell agents'}">${disfavored ? 'Favor' : 'Disfavor'}</button>
                    <button type="button" class="btn btn-ghost subagent-toggle-btn${harnessDisabled ? ' is-active is-danger' : ''}"
                        data-harness-action="disable" aria-pressed="${harnessDisabled}"
                        title="${harnessDisabled ? 'Offer this harness to child agents again' : 'Hide this harness from child agents and refuse launches'}">${harnessDisabled ? 'Enable harness' : 'Disable harness'}</button>
                </div>
            </header>`;
        if (harnessDisabled) {
            return `<section class="subagent-order-group is-disabled${flashHarness ? ' is-flash' : ''}" data-harness="${esc(name)}">${header}
                <p class="empty-note">Disabled — child agents cannot see or launch this harness. Its ${all.length} model${all.length === 1 ? '' : 's'} keep the saved order for re-enabling.</p>
            </section>`;
        }
        const rows = enabled.map((value, index) => {
            const isFlash = flash && flash.harness === name && flash.value === value;
            return `
                <div class="subagent-order-row${index === 0 ? ' is-recommended' : ''}${isFlash ? ' is-flash' : ''}"
                    draggable="true" data-harness="${esc(name)}" data-value="${esc(value)}" tabindex="0"
                    title="Drag to reorder, or use the buttons">
                    <span class="subagent-drag-handle" aria-hidden="true">&#8942;</span>
                    <span class="subagent-order-index">${index + 1}</span>
                    <span class="subagent-order-name">${esc(value)}</span>
                    ${index === 0 ? '<span class="subagent-badge is-recommended">Recommended</span>' : ''}
                    <span class="subagent-row-actions">
                        <button type="button" class="btn btn-ghost subagent-move-btn" data-move="top"
                            title="Move to top" aria-label="Move ${esc(value)} to top"${index === 0 ? ' disabled' : ''}>Top</button>
                        <button type="button" class="btn btn-ghost subagent-move-btn" data-move="up"
                            title="Move up" aria-label="Move ${esc(value)} up"${index === 0 ? ' disabled' : ''}>&#8593;</button>
                        <button type="button" class="btn btn-ghost subagent-move-btn" data-move="down"
                            title="Move down" aria-label="Move ${esc(value)} down"${index === enabled.length - 1 ? ' disabled' : ''}>&#8595;</button>
                        <button type="button" class="btn btn-ghost subagent-move-btn" data-move="bottom"
                            title="Move to end" aria-label="Move ${esc(value)} to end"${index === enabled.length - 1 ? ' disabled' : ''}>End</button>
                        <button type="button" class="btn btn-ghost subagent-model-action" data-model-action="disable"
                            title="Hide from child agents (reversible)" aria-label="Disable ${esc(value)}">Disable</button>
                    </span>
                </div>`;
        }).join('');
        const disabledBlock = disabled.length ? `
            <div class="subagent-order-disabled">
                <div class="subagent-order-disabled-head">Disabled models <span class="port-tag">${disabled.length}</span></div>
                ${disabled.map(value => {
                    const isFlash = flash && flash.harness === name && flash.value === value;
                    return `
                    <div class="subagent-order-row is-disabled${isFlash ? ' is-flash' : ''}" data-harness="${esc(name)}" data-value="${esc(value)}">
                        <span class="subagent-order-name">${esc(value)}</span>
                        <button type="button" class="btn btn-ghost subagent-model-action" data-model-action="enable"
                            aria-label="Enable ${esc(value)}">Enable</button>
                    </div>`;
                }).join('')}
            </div>` : '';
        const emptyNote = !enabled.length
            ? '<p class="empty-note subagent-no-enabled">No enabled models in this harness; child agents cannot see it until one is enabled.</p>'
            : '';
        return `<section class="subagent-order-group${disfavored ? ' is-disfavored' : ''}${flashHarness ? ' is-flash' : ''}" data-harness="${esc(name)}">
            ${header}
            ${disfavored ? '<p class="empty-note subagent-disfavored-note">Disfavored — still usable, sorted after favored harnesses and flagged in agent guidance.</p>' : ''}
            ${emptyNote}
            ${rows ? `<div class="subagent-order-list">${rows}</div>` : ''}
            ${disabledBlock}
        </section>`;
    }

    function focusAfterRender(focus) {
        if (!focus) return;
        for (const section of groupsEl.querySelectorAll('.subagent-order-group')) {
            if (section.dataset.harness !== focus.harness) continue;
            if (focus.harnessAction) {
                section.querySelector(`[data-harness-action="${focus.harnessAction}"]`)?.focus({preventScroll: true});
                return;
            }
            for (const row of section.querySelectorAll('.subagent-order-row')) {
                if (row.dataset.value !== focus.value) continue;
                let target = null;
                if (focus.move) {
                    target = row.querySelector(`[data-move="${focus.move}"]:not([disabled])`)
                        || row.querySelector('[data-move]:not([disabled])');
                } else if (focus.modelAction) {
                    target = row.querySelector(`[data-model-action="${focus.modelAction}"]`);
                }
                (target || row).focus({preventScroll: true});
                return;
            }
        }
    }

    function announce(message) {
        if (status) status.textContent = message;
    }

    function reorderEnabled(harness, nextEnabled) {
        const list = state.harnesses[harness];
        let cursor = 0;
        for (let index = 0; index < list.length; index += 1) {
            if (!state.disabledModels.has(list[index])) list[index] = nextEnabled[cursor++];
        }
    }

    function applyMove(harness, value, target, focus) {
        const enabled = enabledModels(harness);
        const from = enabled.indexOf(value);
        if (from < 0 || target < 0 || target >= enabled.length || target === from) return;
        const next = enabled.slice();
        next.splice(from, 1);
        next.splice(target, 0, value);
        reorderEnabled(harness, next);
        flash = {harness, value};
        render(focus);
        const label = HARNESS_LABELS[harness] || harness;
        const suffix = target === 0 ? ' (now recommended)' : '';
        announce(`Moved "${value}" to #${target + 1} of ${enabled.length}${suffix} in ${label}. Save changes to apply.`);
    }

    function applyDrop(harness, value, targetValue, after) {
        const list = state.harnesses[harness];
        if (!Array.isArray(list)) return;
        const enabled = enabledModels(harness);
        const from = enabled.indexOf(value);
        if (from < 0 || value === targetValue) return;
        const remaining = enabled.filter(item => item !== value);
        const targetIndex = remaining.indexOf(targetValue);
        if (targetIndex < 0) return;
        remaining.splice(after ? targetIndex + 1 : targetIndex, 0, value);
        reorderEnabled(harness, remaining);
        const finalIndex = remaining.indexOf(value);
        flash = {harness, value};
        render({harness, value});
        const label = HARNESS_LABELS[harness] || harness;
        const suffix = finalIndex === 0 ? ' (now recommended)' : '';
        announce(`Moved "${value}" to #${finalIndex + 1} of ${remaining.length}${suffix} in ${label}. Save changes to apply.`);
    }

    function toggleHarness(harness, action, focus) {
        const collection = action === 'disable'
            ? state.disabledHarnesses
            : state.disfavoredHarnesses;
        const adding = !collection.has(harness);
        if (adding) collection.add(harness);
        else collection.delete(harness);
        flash = {harness, value: null};
        render(focus);
        const label = HARNESS_LABELS[harness] || harness;
        if (action === 'disable') {
            announce(adding
                ? `Disabled harness ${label} — hidden from child agents and refused at launch. Save changes to apply.`
                : `Enabled harness ${label}. Save changes to apply.`);
        } else {
            announce(adding
                ? `Disfavored harness ${label} — still usable, sorted after favored harnesses. Save changes to apply.`
                : `Favored harness ${label} again. Save changes to apply.`);
        }
    }

    function toggleModel(harness, value, action, focus) {
        if (action === 'disable') state.disabledModels.add(value);
        else state.disabledModels.delete(value);
        flash = {harness, value};
        render(focus);
        announce(action === 'disable'
            ? `Disabled "${value}" — hidden from child agents and refused at launch. Save changes to apply.`
            : `Enabled "${value}". Save changes to apply.`);
    }

    async function load() {
        if (loading) return;
        loading = true;
        announce('Loading subagent models.');
        try {
            const response = await fetch('/api/subagent/models', {cache: 'no-store'});
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
            state = {
                harnesses: data.harnesses || {},
                disabledModels: new Set(data.disabled_models || []),
                disabledHarnesses: new Set(data.disabled_harnesses || []),
                disfavoredHarnesses: new Set(data.disfavored_harnesses || []),
            };
            baseline = snapshot();
            flash = null;
            render();
            const count = flatOrder().length;
            const saved = (data.order || []).length;
            announce(`${count} models across ${harnessNames().length} harnesses. ${saved ? `${saved} ordered selectors saved.` : 'No saved order; catalog order is active.'}`);
        } catch (error) {
            announce(`Could not load subagent models: ${error.message}`);
        } finally {
            loading = false;
        }
    }

    async function save(overrideBody) {
        if (!state || saveBusy) return;
        saveBusy = true;
        if (saveButton) saveButton.disabled = true;
        if (resetButton) resetButton.disabled = true;
        const body = overrideBody || preferences();
        announce('Saving on Main and every Loom.');
        try {
            const response = await fetch('/api/subagent/order', {
                method: 'PUT',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(body),
            });
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
            const failed = (data.instances || []).filter(item => item.status !== 'applied');
            const message = failed.length
                ? `Saved on Main; ${failed.map(item => `${item.label}: ${item.error || item.status}`).join('; ')}`
                : `Saved on Main and ${data.instances.length} other Loom${data.instances.length === 1 ? '' : 's'}.`;
            await load();
            announce(message);
        } catch (error) {
            announce(`Save failed: ${error.message}`);
        } finally {
            saveBusy = false;
            if (saveButton) saveButton.disabled = false;
            if (resetButton) resetButton.disabled = false;
            updateDirty();
        }
    }

    function clearDropMarkers() {
        for (const row of groupsEl.querySelectorAll('.drop-before, .drop-after, .is-dragging')) {
            row.classList.remove('drop-before', 'drop-after', 'is-dragging');
        }
    }

    groupsEl.addEventListener('click', event => {
        if (!state) return;
        const harnessButton = event.target.closest('[data-harness-action]');
        if (harnessButton) {
            const section = harnessButton.closest('.subagent-order-group');
            if (!section) return;
            const harness = section.dataset.harness;
            const action = harnessButton.dataset.harnessAction;
            toggleHarness(harness, action, {harness, harnessAction: action});
            return;
        }
        const moveButton = event.target.closest('[data-move]');
        if (moveButton) {
            const row = moveButton.closest('.subagent-order-row');
            if (!row) return;
            const harness = row.dataset.harness;
            const value = row.dataset.value;
            const enabled = enabledModels(harness);
            const index = enabled.indexOf(value);
            if (index < 0) return;
            const mode = moveButton.dataset.move;
            let target = index;
            if (mode === 'top') target = 0;
            else if (mode === 'bottom') target = enabled.length - 1;
            else if (mode === 'up') target = index - 1;
            else if (mode === 'down') target = index + 1;
            applyMove(harness, value, target, {harness, value, move: mode});
            return;
        }
        const modelButton = event.target.closest('[data-model-action]');
        if (modelButton) {
            const row = modelButton.closest('.subagent-order-row');
            if (!row) return;
            const harness = row.dataset.harness;
            const value = row.dataset.value;
            const action = modelButton.dataset.modelAction;
            toggleModel(harness, value, action, {harness, value, modelAction: action === 'disable' ? 'enable' : 'disable'});
        }
    });

    groupsEl.addEventListener('dragstart', event => {
        if (!state) return;
        const row = event.target.closest?.('.subagent-order-row');
        if (!row || row.classList.contains('is-disabled')) return;
        const harness = row.dataset.harness;
        if (state.disabledHarnesses.has(harness)) return;
        drag = {harness, value: row.dataset.value};
        row.classList.add('is-dragging');
        if (event.dataTransfer) {
            event.dataTransfer.effectAllowed = 'move';
            try { event.dataTransfer.setData('text/plain', drag.value); } catch (_) { /* ignore */ }
        }
    });

    groupsEl.addEventListener('dragover', event => {
        if (!drag) return;
        const row = event.target.closest?.('.subagent-order-row');
        if (!row || row.classList.contains('is-disabled')) return;
        if (row.dataset.harness !== drag.harness || row.dataset.value === drag.value) return;
        event.preventDefault();
        if (event.dataTransfer) event.dataTransfer.dropEffect = 'move';
        const rect = row.getBoundingClientRect();
        const after = (event.clientY - rect.top) > rect.height / 2;
        clearDropMarkers();
        row.classList.add(after ? 'drop-after' : 'drop-before');
    });

    groupsEl.addEventListener('drop', event => {
        if (!drag) return;
        const row = event.target.closest?.('.subagent-order-row');
        if (!row || row.classList.contains('is-disabled')) return;
        if (row.dataset.harness !== drag.harness || row.dataset.value === drag.value) return;
        event.preventDefault();
        const rect = row.getBoundingClientRect();
        const after = (event.clientY - rect.top) > rect.height / 2;
        const pending = drag;
        drag = null;
        clearDropMarkers();
        applyDrop(pending.harness, pending.value, row.dataset.value, after);
    });

    groupsEl.addEventListener('dragend', () => {
        drag = null;
        clearDropMarkers();
    });

    document.getElementById('btn-subagent-order-reload')?.addEventListener('click', load);
    saveButton?.addEventListener('click', () => {
        if (state) save(preferences());
    });
    resetButton?.addEventListener('click', () => {
        if (!state) return;
        if (confirm('Reset subagent order, disfavored/disabled harnesses and disabled models to defaults on every Loom?')) {
            save({order: [], disabled_models: [], disabled_harnesses: [], disfavored_harnesses: []});
        }
    });

    window.loadSubagentOrder = load;
    load();
})();
