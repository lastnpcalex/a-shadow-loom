/**
 * Loom — Curated model picker editor (Settings)
 *
 * Responsibilities: edit hidden models, custom sections and their order over
 * the canonical catalog; save with revision compare-and-set; keep the draft on
 * a conflict. Presentation only: every entry is an existing catalog selector.
 * Depends on: API, showToast, populateCCModelDropdowns (app.js).
 */

let _modelPickerEditor = null;

function _pickerCatalogIndex(view) {
    const index = new Map();
    for (const group of view.catalog || []) {
        for (const model of group.models || []) {
            if (!index.has(model.value)) index.set(model.value, {...model, source_group: group.group});
        }
    }
    return index;
}

function _pickerSectionId() {
    return 's' + Math.random().toString(36).slice(2, 10);
}

async function openModelPickerEditor() {
    let view;
    try {
        view = await API.get('/api/model-picker');
    } catch (error) {
        showToast('Could not load model picker settings: ' + (error.detail || error.message), 'error');
        return;
    }
    let dialog = document.getElementById('model-picker-editor');
    if (!dialog) {
        dialog = document.createElement('dialog');
        dialog.id = 'model-picker-editor';
        dialog.className = 'model-picker-editor';
        dialog.setAttribute('aria-labelledby', 'model-picker-editor-title');
        dialog.addEventListener('cancel', event => { event.preventDefault(); _closeModelPickerEditor(); });
        document.body.appendChild(dialog);
    }
    _modelPickerEditor = {view, draft: structuredClone(view.preferences), revision: view.revision,
        conflict: null, dirty: false, dialog, query: '', visibility: 'all', collapsed: new Set()};
    _modelPickerEditor.draft.efforts ||= {};
    _modelPickerEditor.draft.labels ||= {};
    _modelPickerEditor.draft.notes ||= {};
    _modelPickerEditor.openAnnotations = new Set();
    _renderModelPickerEditor();
    if (!dialog.open) dialog.showModal();
}

function _closeModelPickerEditor() {
    const editor = _modelPickerEditor;
    if (editor?.dirty && !confirm('Discard unsaved model picker changes?')) return;
    editor?.dialog.close();
    _modelPickerEditor = null;
}

function _pickerChanged(mutate) {
    const editor = _modelPickerEditor;
    mutate(editor.draft);
    editor.dirty = true;
    _renderModelPickerEditor();
}

function _pickerSetHidden(value, hidden) {
    _pickerChanged(draft => {
        draft.hidden = draft.hidden.filter(item => item !== value);
        if (hidden) draft.hidden.push(value);
    });
}

function _pickerMoveModel(value, targetId) {
    _pickerChanged(draft => {
        for (const section of draft.sections) section.models = section.models.filter(item => item !== value);
        const target = draft.sections.find(section => section.id === targetId);
        if (target) target.models.push(value);
    });
}

function _pickerShift(list, index, delta) {
    const next = index + delta;
    if (next < 0 || next >= list.length) return;
    [list[index], list[next]] = [list[next], list[index]];
}

// Rows hide dormant selectors, so moving swaps with the next visible row and
// leaves dormant references where they were.
function _pickerSwapVisible(section, value, delta) {
    const index = _pickerCatalogIndex(_modelPickerEditor.view);
    const visible = section.models.filter(item => index.has(item));
    const neighbor = visible[visible.indexOf(value) + delta];
    if (neighbor === undefined) return;
    const a = section.models.indexOf(value);
    const b = section.models.indexOf(neighbor);
    [section.models[a], section.models[b]] = [section.models[b], section.models[a]];
}

// Presentation text (display name, note) is saved with the entry but edits
// in place: the draft is authoritative, so typing neither re-renders the
// dialog nor loses the focused input.
function _pickerSetAnnotation(field, value, text) {
    const editor = _modelPickerEditor;
    const map = editor.draft[field] || (editor.draft[field] = {});
    const normalized = text.replace(/\s+/g, ' ').trim();
    if ((map[value] || '') === normalized) return normalized;
    if (normalized) map[value] = normalized;
    else delete map[value];
    editor.dirty = true;
    _pickerRefreshSaveState();
    return normalized;
}

function _pickerButton(text, label, onClick, disabled = false) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn-mini';
    button.textContent = text;
    button.setAttribute('aria-label', label);
    button.title = label;
    button.disabled = disabled;
    button.addEventListener('click', onClick);
    return button;
}

function _pickerModelRow(model, {sectionId = null, index = 0, count = 0} = {}) {
    const editor = _modelPickerEditor;
    const value = model.value;
    const catalogName = model.label || value;
    const labels = editor.draft.labels || {};
    const notes = editor.draft.notes || {};
    const entry = document.createElement('div');
    entry.className = 'model-picker-entry';
    entry.dataset.search = [value, catalogName, model.source_group, model.catalog_group,
        labels[value], notes[value]].filter(Boolean).join(' ').toLowerCase();
    const row = document.createElement('div');
    row.className = 'model-picker-row';
    row.dataset.value = value;
    // A pruned row stays in place so it can be restored, but reads as pruned.
    row.classList.toggle('model-picker-pruned', editor.draft.hidden.includes(value));
    const show = document.createElement('input');
    show.type = 'checkbox';
    show.checked = !editor.draft.hidden.includes(value);
    show.setAttribute('aria-label', `Show ${catalogName} in pickers`);
    show.addEventListener('change', () => _pickerSetHidden(value, !show.checked));
    const name = document.createElement('span');
    name.className = 'model-picker-name';
    name.textContent = labels[value] || catalogName;
    if (labels[value]) name.title = `Catalog name: ${catalogName}`;
    const source = document.createElement('span');
    source.className = 'model-picker-source';
    // The harness stays visible even under a custom heading.
    source.textContent = model.source_group || '';
    row.append(show, name, source);
    // The default effort travels with the picker entry, so choosing it in any
    // picker preselects that thinking level. An empty value keeps the catalog
    // row's own effort (or the conversation's saved level).
    const effort = document.createElement('select');
    effort.className = 'form-select model-picker-effort';
    effort.setAttribute('aria-label', `Default effort for ${catalogName}`);
    effort.title = 'Default thinking effort when this model is chosen';
    effort.append(new Option('Use default', ''));
    for (const [level, text] of [['low', 'Low'], ['medium', 'Medium'], ['high', 'High'],
                                 ['xhigh', 'Extra high'], ['max', 'Max']]) {
        effort.append(new Option(text, level));
    }
    effort.value = editor.draft.efforts?.[value] || '';
    effort.addEventListener('change', () => _pickerChanged(d => {
        d.efforts = d.efforts || {};
        if (effort.value) d.efforts[value] = effort.value;
        else delete d.efforts[value];
    }));
    row.append(effort);

    // A display label and note rename the entry in every picker without
    // touching the selector. The panel stays folded away so a long list is
    // still scannable; typing updates the draft in place (a re-render would
    // detach the focused input in the middle of its own edit).
    const panel = document.createElement('div');
    panel.className = 'model-picker-annotate';
    const field = ({caption, className, limit, placeholder, initial, aria, hint}) => {
        const wrap = document.createElement('label');
        wrap.className = 'model-picker-field';
        const text = document.createElement('span');
        text.textContent = caption;
        const input = document.createElement('input');
        input.type = 'text';
        input.className = `form-input ${className}`;
        input.maxLength = limit;
        input.placeholder = placeholder;
        input.value = initial;
        input.setAttribute('aria-label', `${aria} for ${catalogName}`);
        input.title = hint;
        wrap.append(text, input);
        return {wrap, input};
    };
    const display = field({caption: 'Display name', className: 'model-picker-label', limit: 80,
        placeholder: catalogName, initial: labels[value] || '', aria: 'Display name',
        hint: 'Shown in the model pickers instead of the catalog name'});
    const note = field({caption: 'Note', className: 'model-picker-note', limit: 200,
        placeholder: 'Shown after the name', initial: notes[value] || '', aria: 'Note',
        hint: 'Optional note shown after the display name in the pickers'});
    const sync = () => row.classList.toggle('model-picker-customized',
        Boolean((editor.draft.labels || {})[value] || (editor.draft.notes || {})[value]));
    display.input.addEventListener('input', () => {
        const text = _pickerSetAnnotation('labels', value, display.input.value);
        name.textContent = text || catalogName;
        name.title = text ? `Catalog name: ${catalogName}` : '';
        sync();
    });
    display.input.addEventListener('change', () => {
        display.input.value = (editor.draft.labels || {})[value] || '';
    });
    note.input.addEventListener('input', () => {
        _pickerSetAnnotation('notes', value, note.input.value);
        sync();
    });
    note.input.addEventListener('change', () => {
        note.input.value = (editor.draft.notes || {})[value] || '';
    });
    panel.append(display.wrap, note.wrap);
    sync();
    const opened = editor.openAnnotations.has(value);
    panel.hidden = !opened;
    const annotate = _pickerButton('Edit', `Display name and note for ${catalogName}`, () => {
        const open = !editor.openAnnotations.has(value);
        if (open) editor.openAnnotations.add(value);
        else editor.openAnnotations.delete(value);
        panel.hidden = !open;
        annotate.setAttribute('aria-expanded', String(open));
        if (open) display.input.focus();
    });
    annotate.classList.add('model-picker-annotate-toggle');
    annotate.setAttribute('aria-expanded', String(opened));
    row.append(annotate);

    if (editor.draft.curated) {
        if (sectionId) {
            const section = editor.draft.sections.find(item => item.id === sectionId);
            row.append(
                _pickerButton('↑', `Move ${model.label} up`, () => _pickerChanged(() => _pickerSwapVisible(section, value, -1)), index === 0),
                _pickerButton('↓', `Move ${model.label} down`, () => _pickerChanged(() => _pickerSwapVisible(section, value, 1)), index === count - 1),
            );
        }
        const move = document.createElement('select');
        move.className = 'form-select model-picker-move';
        move.setAttribute('aria-label', `Section for ${model.label}`);
        move.append(new Option('Unassigned', ''));
        for (const section of editor.draft.sections) move.append(new Option(section.title, section.id));
        move.value = sectionId || '';
        move.addEventListener('change', () => _pickerMoveModel(value, move.value));
        row.append(move);
    }
    entry.append(row, panel);
    return entry;
}


function _filterModelPickerRows() {
    const editor = _modelPickerEditor;
    if (!editor) return;
    const query = editor.query.trim().toLowerCase();
    const hidden = new Set(editor.draft.hidden);
    let shown = 0;
    const entries = editor.dialog.querySelectorAll('.model-picker-entry');
    for (const entry of entries) {
        const row = entry.matches('.model-picker-row') ? entry : entry.querySelector('.model-picker-row');
        const isHidden = hidden.has(row?.dataset.value);
        const matchesVisibility = editor.visibility === 'all'
            || (editor.visibility === 'hidden' ? isHidden : !isHidden);
        entry.hidden = !matchesVisibility || !String(entry.dataset.search || '').includes(query);
        if (!entry.hidden) shown++;
    }
    for (const section of editor.dialog.querySelectorAll('.model-picker-section')) {
        const rows = [...section.querySelectorAll('.model-picker-entry')];
        section.hidden = (query || editor.visibility !== 'all') && rows.length > 0
            && rows.every(entry => entry.hidden);
        if (query && section.tagName === 'DETAILS' && !section.hidden) section.open = true;
    }
    const count = editor.dialog.querySelector('#model-picker-filter-count');
    if (count) count.textContent = shown ? `${shown} of ${entries.length} entries` : 'No matching models';
}

function _renderModelPickerEditor() {
    const editor = _modelPickerEditor;
    const {dialog, draft} = editor;
    const index = _pickerCatalogIndex(editor.view);
    const scrollTop = dialog.querySelector('.model-picker-body')?.scrollTop || 0;
    dialog.replaceChildren();

    const header = document.createElement('header');
    header.className = 'model-picker-header';
    const title = document.createElement('h3');
    title.id = 'model-picker-editor-title';
    title.textContent = 'Customize model list';
    const status = document.createElement('span');
    status.className = 'model-picker-status';
    status.id = 'model-picker-status';
    status.setAttribute('role', 'status');
    status.textContent = editor.conflict ? 'Changed in another editor. Your draft is kept.'
        : editor.dirty ? 'Unsaved changes' : 'All changes saved';
    header.append(title, status);
    dialog.append(header);

    if (editor.view.empty_fallback) {
        const warning = document.createElement('p');
        warning.className = 'hint model-picker-warning';
        warning.textContent = 'None of your chosen models are currently available, so pickers show all provider groups.';
        dialog.append(warning);
    }
    const hint = document.createElement('p');
    hint.className = 'hint';
    hint.textContent = 'Choose visible models and default effort. Edit a name or note, '
        + 'or use My sections to group and reorder your list.';
    dialog.append(hint);

    const modes = document.createElement('div');
    modes.className = 'model-picker-modes';
    for (const [curated, text] of [[false, 'Provider groups'], [true, 'My sections']]) {
        const label = document.createElement('label');
        const radio = document.createElement('input');
        radio.type = 'radio';
        radio.name = 'model-picker-mode';
        radio.checked = draft.curated === curated;
        radio.addEventListener('change', () => _pickerChanged(d => { d.curated = curated; }));
        label.append(radio, ' ' + text);
        modes.append(label);
    }
    dialog.append(modes);

    const ordering = document.createElement('label');
    ordering.className = 'model-picker-order';
    const order = document.createElement('select');
    order.id = 'model-picker-order';
    order.className = 'form-select';
    order.setAttribute('aria-label', 'Model order');
    order.append(new Option('My model order', 'custom'), new Option('Benchmark list first', 'benchmark'));
    order.value = draft.order || 'custom';
    const orderState = document.createElement('span');
    orderState.id = 'model-picker-order-state';
    orderState.setAttribute('role', 'status');
    order.addEventListener('change', () => {
        editor.draft.order = order.value;
        editor.dirty = true;
        _pickerRefreshSaveState();
    });
    ordering.append('Order ', order, orderState);
    dialog.append(ordering);

    const providerList = document.createElement('label');
    providerList.className = 'model-picker-order';
    const showProviders = document.createElement('input');
    showProviders.type = 'checkbox';
    showProviders.id = 'model-picker-benchmark-providers';
    showProviders.checked = draft.benchmark_providers !== false;
    showProviders.addEventListener('change', () => {
        editor.draft.benchmark_providers = showProviders.checked;
        editor.dirty = true;
        _pickerRefreshSaveState();
    });
    providerList.append(showProviders, ' Show regular model list below benchmarks');
    dialog.append(providerList);

    const filters = document.createElement('div');
    filters.className = 'model-picker-filters';
    const search = document.createElement('input');
    search.type = 'search';
    search.id = 'model-picker-search';
    search.className = 'form-input';
    search.placeholder = 'Search models, providers, or notes';
    search.setAttribute('aria-label', 'Search models');
    search.value = editor.query;
    search.addEventListener('input', () => { editor.query = search.value; _filterModelPickerRows(); });
    const visibility = document.createElement('select');
    visibility.id = 'model-picker-visibility';
    visibility.className = 'form-select';
    visibility.setAttribute('aria-label', 'Model visibility');
    for (const [value, label] of [['all', 'All models'], ['shown', 'Visible models'], ['hidden', 'Hidden models']]) {
        visibility.append(new Option(label, value));
    }
    visibility.value = editor.visibility;
    visibility.addEventListener('change', () => {
        editor.visibility = visibility.value;
        _filterModelPickerRows();
    });
    const count = document.createElement('span');
    count.id = 'model-picker-filter-count';
    count.setAttribute('role', 'status');
    filters.append(search, visibility, count);
    dialog.append(filters);

    const body = document.createElement('div');
    body.className = 'model-picker-body';
    dialog.append(body);
    if (!draft.curated) {
        for (const group of editor.view.catalog || []) {
            const block = document.createElement('details');
            block.className = 'model-picker-section';
            block.open = !editor.collapsed.has(group.group);
            block.addEventListener('toggle', () => {
                if (block.open) editor.collapsed.delete(group.group);
                else editor.collapsed.add(group.group);
            });
            const heading = document.createElement('summary');
            heading.textContent = `${group.group} (${(group.models || []).length})`;
            block.append(heading);
            for (const model of group.models || []) block.append(_pickerModelRow({
                ...model, catalog_group: group.group, source_group: ''}));
            body.append(block);
        }
    } else {
        const tools = document.createElement('div');
        tools.className = 'model-picker-tools';
        tools.append(
            _pickerButton('Start from provider groups', 'Replace sections with the provider groups', () => {
                if (draft.sections.length && !confirm('Replace your sections with the provider groups?')) return;
                _pickerChanged(d => {
                    // Pareto is a cross-provider showcase, not a harness, and it
                    // repeats models that belong to a provider group. Build from
                    // the provider groups first so the first-wins rule below
                    // leaves each model with the group that actually serves it.
                    const groups = [...(editor.view.catalog || [])]
                        .sort((a, b) => Number(a.group === 'Pareto') - Number(b.group === 'Pareto'));
                    d.sections = groups.map(group => ({
                        id: _pickerSectionId(), title: group.group.slice(0, 80),
                        models: (group.models || []).map(m => m.value)
                            .filter((v, i, all) => all.indexOf(v) === i),
                    })).filter(section => section.models.length);
                    // Each selector may sit in one section only.
                    const seen = new Set();
                    for (const section of d.sections) {
                        section.models = section.models.filter(v => !seen.has(v) && seen.add(v));
                    }
                });
            }),
            _pickerButton('Add section', 'Add an empty section', () => _pickerChanged(d => {
                d.sections.push({id: _pickerSectionId(), title: 'New section', models: []});
            })),
        );
        body.append(tools);
        draft.sections.forEach((section, sectionIndex) => {
            const block = document.createElement('section');
            block.className = 'model-picker-section';
            block.dataset.sectionId = section.id;
            const head = document.createElement('div');
            head.className = 'model-picker-section-head';
            const titleInput = document.createElement('input');
            titleInput.className = 'form-input';
            titleInput.value = section.title;
            titleInput.maxLength = 80;
            titleInput.setAttribute('aria-label', 'Section title');
            // Typing must not re-render: rebuilding the dialog would detach the
            // focused input in the middle of its own blur/change handling.
            titleInput.addEventListener('input', () => {
                section.title = titleInput.value;
                editor.dirty = true;
                _pickerRefreshSaveState();
            });
            const present = section.models.filter(value => index.has(value));
            const hidden = new Set(draft.hidden || []);
            const allHidden = present.length > 0 && present.every(value => hidden.has(value));
            const hideAll = _pickerButton(allHidden ? 'Show all' : 'Hide all',
                allHidden ? 'Show all models in this section' : 'Hide all models in this section',
                () => _pickerChanged(d => {
                    if (allHidden) d.hidden = d.hidden.filter(value => !present.includes(value));
                    else {
                        const next = new Set(d.hidden);
                        for (const value of present) next.add(value);
                        d.hidden = [...next];
                    }
                }), !present.length);
            hideAll.dataset.pickerAction = 'hide-section';
            head.append(titleInput, hideAll,
                _pickerButton('↑', `Move section ${section.title} up`, () => _pickerChanged(d => _pickerShift(d.sections, sectionIndex, -1)), sectionIndex === 0),
                _pickerButton('↓', `Move section ${section.title} down`, () => _pickerChanged(d => _pickerShift(d.sections, sectionIndex, 1)), sectionIndex === draft.sections.length - 1),
                _pickerButton('Remove', `Remove section ${section.title}; its models become unassigned`, () => _pickerChanged(d => {
                    d.sections.splice(sectionIndex, 1);
                })));
            block.append(head);
            present.forEach((value, modelIndex) => {
                block.append(_pickerModelRow(index.get(value), {sectionId: section.id,
                    index: modelIndex, count: present.length}));
            });
            if (!present.length) {
                const empty = document.createElement('p');
                empty.className = 'hint';
                empty.textContent = 'Empty sections are not shown in pickers.';
                block.append(empty);
            }
            body.append(block);
        });
        const assigned = new Set(draft.sections.flatMap(section => section.models));
        const unassigned = [...index.values()].filter(model => !assigned.has(model.value));
        const block = document.createElement('section');
        block.className = 'model-picker-section model-picker-unassigned';
        const heading = document.createElement('h4');
        heading.textContent = `Unassigned (${unassigned.length}) — not shown in pickers`;
        block.append(heading);
        for (const model of unassigned) block.append(_pickerModelRow(model));
        body.append(block);
    }

    const dormant = [...new Set([...draft.sections.flatMap(s => s.models), ...draft.hidden,
        ...Object.keys(draft.efforts || {}), ...Object.keys(draft.labels || {}),
        ...Object.keys(draft.notes || {})])]
        .filter(value => !index.has(value));
    if (dormant.length) {
        const block = document.createElement('section');
        block.className = 'model-picker-section model-picker-dormant';
        const heading = document.createElement('h4');
        heading.textContent = 'Not in the current model list';
        const note = document.createElement('p');
        note.className = 'hint';
        note.textContent = 'Kept until model discovery returns them. They are never offered as choices meanwhile.';
        block.append(heading, note);
        for (const value of dormant) {
            const row = document.createElement('div');
            row.className = 'model-picker-entry model-picker-row';
            row.dataset.value = value;
            row.dataset.search = `${value} ${draft.labels?.[value] || ''}`.toLowerCase();
            const name = document.createElement('span');
            name.className = 'model-picker-name';
            const label = draft.labels?.[value];
            name.textContent = label ? `${value} — ${label}` : value;
            row.append(name, _pickerButton('Forget', `Forget ${value}`, () => _pickerChanged(d => {
                d.hidden = d.hidden.filter(item => item !== value);
                for (const section of d.sections) section.models = section.models.filter(item => item !== value);
                for (const field of ['efforts', 'labels', 'notes']) {
                    if (d[field]) delete d[field][value];
                }
            })));
            block.append(row);
        }
        body.append(block);
    }

    const actions = document.createElement('div');
    actions.className = 'model-picker-actions';
    if (editor.conflict) {
        actions.append(_pickerButton('Load their version', 'Discard your draft and load the saved version', () => {
            editor.view = editor.conflict;
            editor.draft = structuredClone(editor.conflict.preferences);
            editor.draft.efforts ||= {};
            editor.draft.labels ||= {};
            editor.draft.notes ||= {};
            editor.openAnnotations = new Set();
            editor.revision = editor.conflict.revision;
            editor.conflict = null;
            editor.dirty = false;
            _renderModelPickerEditor();
        }));
    }
    const save = _pickerButton(editor.conflict ? 'Save mine anyway' : 'Save', 'Save model picker', _saveModelPickerEditor, !editor.dirty);
    save.id = 'model-picker-save';
    actions.append(
        _pickerButton('↻ Refresh models', 'Rediscover provider models, then reload this list', _refreshModelPickerCatalog),
        save,
        _pickerButton('Close', 'Close model picker editor', _closeModelPickerEditor),
    );
    dialog.append(actions);
    _filterModelPickerRows();
    _syncPickerOrderButton();
    body.scrollTop = scrollTop;
}

function _pickerRefreshSaveState() {
    const editor = _modelPickerEditor;
    const save = document.getElementById('model-picker-save');
    if (save) save.disabled = !editor.dirty;
    const status = document.getElementById('model-picker-status');
    if (status && !editor.conflict) status.textContent = 'Unsaved changes';
}

async function _refreshModelPickerCatalog() {
    const editor = _modelPickerEditor;
    try {
        const result = await API.post('/api/cc-models/refresh?provider=all', {});
        showToast(_modelDiscoveryRefreshMessage(result));
    } catch (error) {
        // Failed discovery keeps the last known list; preferences are untouched.
        showToast('Refresh failed; the existing model list was kept: ' + (error.detail || error.message), 'error');
    }
    try {
        const view = await API.get('/api/model-picker');
        if (_modelPickerEditor !== editor) return;
        editor.view = {...view, preferences: editor.view.preferences};
        if (!editor.dirty) { editor.draft = structuredClone(view.preferences); editor.revision = view.revision; }
        _renderModelPickerEditor();
        await populateCCModelDropdowns();
    } catch {}
}

async function _saveModelPickerEditor() {
    const editor = _modelPickerEditor;
    if (editor.saving) return;
    editor.saving = true;
    const save = document.getElementById('model-picker-save');
    if (save) save.disabled = true;
    const revision = editor.conflict ? editor.conflict.revision : editor.revision;
    const sent = JSON.stringify(editor.draft);
    let response;
    try {
        response = await fetch('/api/model-picker', {
            method: 'PUT', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({revision, preferences: editor.draft}),
        });
    } catch (error) {
        showToast('Could not save: ' + error.message, 'error');
        return;
    } finally {
        editor.saving = false;
        if (save && _modelPickerEditor === editor) save.disabled = !editor.dirty;
    }
    if (_modelPickerEditor !== editor) return;
    if (response.status === 409) {
        editor.conflict = await response.json();
        _renderModelPickerEditor();
        return;
    }
    if (!response.ok) {
        const error = await apiError(response, 'PUT', '/api/model-picker');
        showToast('Could not save: ' + (error.detail || error.message), 'error');
        return;
    }
    const view = await response.json();
    editor.view = view;
    editor.revision = view.revision;
    editor.conflict = null;
    // Edits made while the save was in flight stay in the draft, still unsaved.
    if (JSON.stringify(editor.draft) === sent) {
        editor.draft = structuredClone(view.preferences);
        editor.dirty = false;
    }
    _renderModelPickerEditor();
    await populateCCModelDropdowns();
    showToast('Model picker saved');
}
