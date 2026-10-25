/**
 * Loom — State cards and character state panel
 *
 * Extracted verbatim from static/app.js (formerly lines 3049-3399); classic script, globals preserved.
 * Responsibilities: Field tooltips, state card editor, picker and character-state panel.
 * Depends on: State, API, showToast
 */

const STATE_FIELD_TOOLTIPS = {
    character_state: {
        personality: 'Core traits that drive behavior. Be specific: "sardonic and distrustful" > "complex personality"',
        appearance: 'Physical details for sensory writing. Include clothing, posture, distinctive features.',
        current_mood: 'Emotional baseline — updated by the model each turn. Edit to steer direction.',
        current_goal: 'What the character wants right now. Drives proactive behavior in scenes.',
        physical_state: 'Injuries, exhaustion, position. Grounds the prose physically.',
        speech_pattern: 'How they talk — accent, vocabulary, verbal tics. Keeps dialogue consistent.',
        relationship_to_player: 'How this character feels about the player. Key driver of dialogue tone.',
        secrets: 'What they\'re hiding. Creates subtext and dramatic irony.',
    },
    scene_state: {
        location: 'Where the scene takes place. Be sensory — sounds, smells, lighting.',
        time_of_day: 'Affects atmosphere, lighting, and character energy.',
        atmosphere: 'Emotional texture of the scene. Model updates this as tension shifts.',
        characters_present: 'Who is here. The model won\'t write absent characters if maintained.',
        recent_events: 'What just happened. Prevents repetition, keeps continuity tight.',
        tension_level: 'How charged the scene feels. Guides pacing — low=slow, high=snappy.',
    },
    lore: {
        content: 'Background world info. Referenced when relevant to the current scene.',
    },
};

function flashSaveIndicator(indicatorId) {
    const el = document.getElementById(indicatorId);
    if (!el) return;
    el.textContent = 'saving...';
    el.className = 'save-indicator saving visible';
    el.style.display = 'inline';
    setTimeout(() => {
        el.textContent = '✓ saved';
        el.className = 'save-indicator visible';
        setTimeout(() => {
            el.className = 'save-indicator';
            el.style.display = '';
        }, 3000);
    }, 500);
}

function renderStateCards(targetListId) {
    const listId = targetListId || 'state-cards-list';
    const saveIndicatorId = listId === 'tree-state-cards-list' ? 'tree-state-save-indicator' : 'state-save-indicator';
    const list = document.getElementById(listId);
    if (!list) return;

    if (!State.stateCards || State.stateCards.length === 0) {
        list.innerHTML = '<div class="state-empty">No state cards yet. Use the ⟳ button to seed from your character.</div>';
        return;
    }

    list.innerHTML = State.stateCards.map(card => {
        const data = typeof card.data === 'string' ? JSON.parse(card.data) : card.data;
        const schemaClass = card.schema_id.replace('_', '-');
        const fields = Object.entries(data).map(([k, v]) => {
            const tip = STATE_FIELD_TOOLTIPS[card.schema_id]?.[k] || '';
            return `<div class="state-field" data-card-id="${card.id}" data-field="${escapeHtml(k)}">
                <span class="state-field-key"${tip ? ` title="${escapeHtml(tip)}"` : ''}>${escapeHtml(k)}</span>
                <span class="state-field-value" contenteditable="true" data-original="${escapeHtml(v || '')}">${escapeHtml(v || '—')}</span>
            </div>`;
        }).join('');

        return `<div class="state-card ${schemaClass}" data-card-id="${card.id}">
            <div class="state-card-header">
                <span class="state-card-schema">${escapeHtml(card.schema_id.replace('_', ' '))}</span>
                <span class="state-card-label">${escapeHtml(card.label)}</span>
                <button class="state-card-delete" data-card-id="${card.id}" title="Delete">&times;</button>
            </div>
            <div class="state-card-fields">${fields}</div>
        </div>`;
    }).join('');

    // Wire inline editing
    list.querySelectorAll('.state-field-value').forEach(el => {
        el.addEventListener('blur', async () => {
            const newVal = el.textContent.trim();
            const original = el.dataset.original;
            if (newVal === original || newVal === '—') return;
            const fieldDiv = el.closest('.state-field');
            const cardId = parseInt(fieldDiv.dataset.cardId);
            const field = fieldDiv.dataset.field;
            const card = State.stateCards.find(c => c.id === cardId);
            if (!card) return;
            const data = typeof card.data === 'string' ? JSON.parse(card.data) : card.data;
            data[field] = newVal;
            flashSaveIndicator(saveIndicatorId);
            await API.put(`/api/state/${cardId}`, { data });
            card.data = JSON.stringify(data);
            el.dataset.original = newVal;
            el.classList.add('state-field-updated');
            setTimeout(() => el.classList.remove('state-field-updated'), 1500);
        });
    });

    // Wire delete buttons
    list.querySelectorAll('.state-card-delete').forEach(btn => {
        btn.addEventListener('click', async (e) => {
            e.stopPropagation();
            const cardId = parseInt(btn.dataset.cardId);
            if (!cardId || isNaN(cardId)) { console.warn('[State] No card ID on delete button'); return; }
            try {
                await API.del(`/api/state/${cardId}`);
                State.stateCards = State.stateCards.filter(c => c.id !== cardId);
                renderStateCards();
                showToast('Card deleted');
            } catch (err) {
                console.error('[State] Delete failed:', err);
                showToast('Failed to delete card', 'error');
            }
        });
    });
}

// ── State Card Picker (shared by conv + character panels) ──

const SCHEMA_DEFAULT_FIELDS = {
    character_state: { personality: '', appearance: '', current_mood: '', goals: '', relationships: '', physical_situation: '' },
    scene_state: { location: '', time_of_day: '', atmosphere: '', present_characters: '', recent_events: '' },
    lore: { content: '' },
    persona_state: { description: '', appearance: '', goals: '' },
};

function showStateCardPicker(convId, onDone, charId) {
    // Remove any existing picker
    document.getElementById('state-card-picker')?.remove();

    const picker = document.createElement('div');
    picker.id = 'state-card-picker';
    picker.className = 'state-card-picker';

    let options = `
        <div class="picker-section">New Card</div>
        <div class="picker-option" data-schema="character_state" data-action="new">+ Character State</div>
        <div class="picker-option" data-schema="scene_state" data-action="new">+ Scene State</div>
        <div class="picker-option" data-schema="lore" data-action="new">+ Lore Entry</div>
        <div class="picker-option" data-schema="persona_state" data-action="new">+ Persona State</div>
    `;

    // Add existing personas to insert
    if (State.personas && State.personas.length > 0) {
        options += '<div class="picker-section">Insert Persona</div>';
        for (const p of State.personas) {
            options += `<div class="picker-option" data-schema="persona_state" data-action="insert-persona" data-id="${p.id}">⟶ ${escapeHtml(p.name)}</div>`;
        }
    }

    // Add existing lore to insert
    if (State.lore && State.lore.length > 0) {
        options += '<div class="picker-section">Insert Lore</div>';
        for (const l of State.lore) {
            options += `<div class="picker-option" data-schema="lore" data-action="insert-lore" data-id="${l.id}">⟶ ${escapeHtml(l.name)}</div>`;
        }
    }

    picker.innerHTML = options;
    document.body.appendChild(picker);

    // Position near the add button
    // Find the triggering button — could be char editor, conv panel, or tree sidebar
    const addBtn = charId
        ? document.getElementById('btn-char-state-add')
        : (document.getElementById('btn-tree-state-add') || document.getElementById('btn-state-add'));
    if (addBtn) {
        const rect = addBtn.getBoundingClientRect();
        const top = Math.min(rect.bottom + 4, window.innerHeight - 420);
        const right = Math.max(0, window.innerWidth - rect.right);
        picker.style.top = Math.max(8, top) + 'px';
        picker.style.right = right + 'px';
    } else {
        picker.style.top = '80px';
        picker.style.right = '20px';
    }

    picker.addEventListener('click', async (e) => {
        const opt = e.target.closest('.picker-option');
        if (!opt) return;
        const action = opt.dataset.action;
        const schema = opt.dataset.schema;

        try {
            if (action === 'new') {
                // Show inline label input instead of prompt()
                opt.innerHTML = `<input class="picker-label-input" type="text" placeholder="Enter label..." autofocus>`;
                const input = opt.querySelector('input');
                input.focus();
                input.addEventListener('click', (ev) => ev.stopPropagation());
                const submitLabel = async () => {
                    const label = input.value.trim();
                    if (!label) { picker.remove(); return; }
                    const defaultData = SCHEMA_DEFAULT_FIELDS[schema] || {};
                    if (charId) {
                        await API.post(`/api/characters/${charId}/state`, { schema_id: schema, label, data: {...defaultData} });
                    } else {
                        await API.post(`/api/conversations/${convId}/state`, { schema_id: schema, label, data: {...defaultData} });
                    }
                    showToast('Card added');
                    if (onDone) await onDone();
                    picker.remove();
                };
                input.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') submitLabel(); if (ev.key === 'Escape') picker.remove(); });
                input.addEventListener('blur', () => setTimeout(() => { if (document.contains(picker)) picker.remove(); }, 200));
                return; // Don't fall through to the picker.remove() below
            } else if (action === 'insert-persona') {
                const persona = State.personas.find(p => p.id === opt.dataset.id);
                if (!persona) { picker.remove(); return; }
                const endpoint = charId
                    ? `/api/characters/${charId}/state`
                    : `/api/conversations/${convId}/state`;
                await API.post(endpoint, {
                    schema_id: 'persona_state', label: persona.name,
                    data: { description: persona.content || '', appearance: '', goals: '' },
                });
            } else if (action === 'insert-lore') {
                const lore = State.lore.find(l => l.id === opt.dataset.id);
                if (!lore) { picker.remove(); return; }
                const endpoint = charId
                    ? `/api/characters/${charId}/state`
                    : `/api/conversations/${convId}/state`;
                await API.post(endpoint, {
                    schema_id: 'lore', label: lore.name,
                    data: { content: lore.content || '' }, is_readonly: true,
                });
            }
            showToast('Card added');
            if (onDone) await onDone();
        } catch (err) {
            showToast('Failed to add card', 'error');
        }
        picker.remove();
    });

    // Close on outside click
    setTimeout(() => {
        document.addEventListener('click', function close(e) {
            if (!picker.contains(e.target)) {
                picker.remove();
                document.removeEventListener('click', close);
            }
        });
    }, 0);
}

// ── Character State Panel (Tier 1 — Global) ──

async function openCharacterStatePanel(charId, charName) {
    State._editingCharId = charId;
    const nameEl = document.getElementById('char-state-name');
    if (nameEl) nameEl.textContent = charName;
    switchView('char-state');
    await renderCharacterStateCards(charId);
}

async function renderCharacterStateCards(charId) {
    const list = document.getElementById('char-state-cards-list');
    if (!list) return;

    const cards = await API.get(`/api/characters/${charId}/state`);

    if (!cards || cards.length === 0) {
        list.innerHTML = '<div class="state-empty">No global state cards. Click + to add one.</div>';
        return;
    }

    // Group cards by schema
    const SCHEMA_LABELS = { character_state: 'Characters', scene_state: 'Scenes', lore: 'Lore', persona_state: 'Personas' };
    const grouped = {};
    for (const card of cards) {
        if (!grouped[card.schema_id]) grouped[card.schema_id] = [];
        grouped[card.schema_id].push(card);
    }

    let html = '';
    for (const [schemaId, schemaCards] of Object.entries(grouped)) {
        const sectionLabel = SCHEMA_LABELS[schemaId] || schemaId.replace('_', ' ');
        html += `<div class="state-section">
            <div class="state-section-header">${escapeHtml(sectionLabel)}</div>
            <div class="state-section-cards">`;
        for (const card of schemaCards) {
            const data = typeof card.data === 'string' ? JSON.parse(card.data) : card.data;
            const schemaClass = card.schema_id.replace('_', '-');
            const fields = Object.entries(data).map(([k, v]) => {
                const tip = STATE_FIELD_TOOLTIPS[card.schema_id]?.[k] || '';
                return `<div class="state-field" data-card-id="${card.id}" data-field="${escapeHtml(k)}">
                    <span class="state-field-key"${tip ? ` title="${escapeHtml(tip)}"` : ''}>${escapeHtml(k)}</span>
                    <span class="state-field-value" contenteditable="true" data-original="${escapeHtml(v || '')}">${escapeHtml(v || '—')}</span>
                </div>`;
            }).join('');
            html += `<div class="state-card ${schemaClass}" data-card-id="${card.id}">
                <div class="state-card-header">
                    <span class="state-card-label">${escapeHtml(card.label)}</span>
                    <button class="state-card-delete" data-card-id="${card.id}" title="Delete">&times;</button>
                </div>
                <div class="state-card-fields">${fields}</div>
            </div>`;
        }
        html += '</div></div>';
    }
    list.innerHTML = html;

    // Wire inline editing
    list.querySelectorAll('.state-field-value').forEach(el => {
        el.addEventListener('blur', async () => {
            const newVal = el.textContent.trim();
            const original = el.dataset.original;
            if (newVal === original || newVal === '—') return;
            const fieldDiv = el.closest('.state-field');
            const cardId = parseInt(fieldDiv.dataset.cardId);
            const field = fieldDiv.dataset.field;
            const card = cards.find(c => c.id === cardId);
            if (!card) return;
            const cardData = typeof card.data === 'string' ? JSON.parse(card.data) : card.data;
            cardData[field] = newVal;
            flashSaveIndicator('char-state-save-indicator');
            await API.put(`/api/character-state/${cardId}`, { data: cardData });
            card.data = JSON.stringify(cardData);
            el.dataset.original = newVal;
            el.classList.add('state-field-updated');
            setTimeout(() => el.classList.remove('state-field-updated'), 1500);
        });
    });

    // Wire delete
    list.querySelectorAll('.state-card-delete').forEach(btn => {
        btn.addEventListener('click', async (e) => {
            e.stopPropagation();
            const cardId = parseInt(btn.dataset.cardId);
            if (!cardId || isNaN(cardId)) { console.warn('[State] No card ID on delete button'); return; }
            try {
                await API.del(`/api/character-state/${cardId}`);
                await renderCharacterStateCards(charId);
                showToast('Card deleted');
            } catch (err) {
                console.error('[State] Delete failed:', err);
                showToast('Failed to delete card', 'error');
            }
        });
    });
}

// Wire character state panel buttons on DOMContentLoaded
document.addEventListener('DOMContentLoaded', () => {
    const backBtn = document.getElementById('btn-char-state-back');
    if (backBtn) backBtn.addEventListener('click', () => switchView('home'));
    const addBtn = document.getElementById('btn-char-state-add');
    if (addBtn) addBtn.addEventListener('click', () => {
        const charId = State._editingCharId;
        if (!charId) return;
        showStateCardPicker(null, () => renderCharacterStateCards(charId), charId);
    });
});
