/**
 * Loom — Persona, lore and character library
 *
 * Extracted verbatim from static/app.js (formerly lines 4648-5195); classic script, globals preserved.
 * Responsibilities: Persona select, lore checklist, character/persona/lore grids and modals, import/download helpers.
 * Depends on: State, API, character_loader REST endpoints
 */

// ── Persona Select ──
function renderPersonaSelect() {
    const select = document.getElementById('persona-select');
    select.innerHTML = '<option value="">None</option>';
    for (const p of State.personas) {
        const opt = document.createElement('option');
        opt.value = p.id;
        opt.textContent = p.name;
        select.appendChild(opt);
    }
}

// ── Lore Checklist ──
function renderLoreChecklist() {
    const container = document.getElementById('lore-checklist');
    container.innerHTML = '';
    for (const entry of State.lore) {
        const label = document.createElement('label');
        label.className = 'lore-check';
        label.innerHTML = `
            <input type="checkbox" value="${escapeHtml(entry.id)}">
            <span>${escapeHtml(entry.name)}</span>
        `;
        container.appendChild(label);
    }
}

// ── Home Characters Grid ──
function renderHomeCharacters() {
    const grid = document.getElementById('home-char-grid');
    if (!grid) return;
    grid.innerHTML = '';

    for (const char of State.characters) {
        const card = document.createElement('div');
        card.className = 'char-card home-char-card';
        const initial = char.name ? char.name[0].toUpperCase() : '?';
        const tags = Array.isArray(char.tags) ? char.tags.join(', ') : '';
        const hasAvatar = char.avatar && char.avatar !== 'null';
        const avatarHtml = hasAvatar
            ? `<div class="char-avatar" style="background-image: url('${char.avatar}'); background-size: cover; background-position: center;"></div>`
            : `<div class="char-avatar">${initial}</div>`;
        card.innerHTML = `
            <div class="char-card-main">
                ${avatarHtml}
                <div class="char-name">${escapeHtml(char.name)}</div>
                <div class="char-tags">${escapeHtml(tags)}</div>
            </div>
            <div class="char-card-actions">
                <button class="char-action-btn char-state-btn" title="State Cards">▣</button>
                <button class="char-action-btn char-copy-btn" title="Duplicate">⧉</button>
                <button class="char-action-btn char-edit-btn" title="Edit">✎</button>
                <button class="char-action-btn char-export-btn" title="Export">↓</button>
                <button class="char-action-btn char-delete-btn" title="Delete">✕</button>
            </div>
        `;
        // Click main area → start new conversation with this character
        card.querySelector('.char-card-main').addEventListener('click', async () => {
            State.selectedCharacterId = char.id;
            await openNewConvModal();
        });
        // Edit button
        card.querySelector('.char-edit-btn').addEventListener('click', (e) => {
            e.stopPropagation();
            openCharacterModal(char.id);
        });
        // Export button
        card.querySelector('.char-export-btn').addEventListener('click', (e) => {
            e.stopPropagation();
            downloadFile(`/api/characters/${char.id}/export`, `${char.id}.md`);
        });
        // Delete button
        card.querySelector('.char-delete-btn').addEventListener('click', async (e) => {
            e.stopPropagation();
            if (!await showLoomConfirm({
                title: 'Delete character?',
                message: `Delete character "${char.name}"? This cannot be undone.`,
                confirmLabel: 'Delete',
            })) return;
            try {
                await API.del(`/api/characters/${char.id}`);
                State.characters = State.characters.filter(c => c.id !== char.id);
                renderHomeCharacters();
                showToast('Character deleted');
            } catch (err) {
                showToast('Failed to delete character', 'error');
            }
        });
        // State cards button
        card.querySelector('.char-state-btn').addEventListener('click', (e) => {
            e.stopPropagation();
            openCharacterStatePanel(char.id, char.name);
        });
        // Duplicate button
        card.querySelector('.char-copy-btn').addEventListener('click', async (e) => {
            e.stopPropagation();
            try {
                const newChar = await API.post(`/api/characters/${char.id}/duplicate`);
                State.characters.push(newChar);
                renderHomeCharacters();
                showToast(`Duplicated as "${newChar.name}"`);
            } catch (err) {
                showToast('Failed to duplicate', 'error');
            }
        });
        // Avatar click → upload
        const avatarEl = card.querySelector('.char-avatar');
        avatarEl.addEventListener('click', (e) => {
            e.stopPropagation();
            const input = document.createElement('input');
            input.type = 'file';
            input.accept = 'image/*';
            input.onchange = async () => {
                if (!input.files[0]) return;
                try {
                    const result = await API.upload(input.files[0]);
                    await API.put(`/api/characters/${char.id}`, { ...char, avatar: result.url });
                    char.avatar = result.url;
                    renderHomeCharacters();
                } catch { showToast('Failed to upload avatar', 'error'); }
            };
            input.click();
        });
        grid.appendChild(card);
    }

    if (State.characters.length === 0) {
        grid.innerHTML = '<div class="home-empty-hint">No characters yet. Create one to get started.</div>';
    }
}


// ── Character Creator/Editor Modal ──
async function openCharacterModal(charId) {
    const isEdit = !!charId;
    document.getElementById('char-modal-title').textContent = isEdit ? 'Edit Character' : 'Create Character';
    document.getElementById('char-edit-id').value = charId || '';

    if (isEdit) {
        const char = State.characters.find(c => c.id === charId);
        if (!char) return;
        document.getElementById('char-name').value = char.name || '';
        document.getElementById('char-tags').value = Array.isArray(char.tags) ? char.tags.join(', ') : '';
        document.getElementById('char-personality').value = char.personality || '';
        document.getElementById('char-scenario').value = char.scenario || '';
        document.getElementById('char-greeting').value = char.greeting || '';
        // Reconstruct example messages text
        const examples = char.example_messages || [];
        let exText = '';
        let exNum = 0;
        for (let i = 0; i < examples.length; i++) {
            if (examples[i].role === 'user') {
                exNum++;
                if (exNum > 1) exText += '\n';
                exText += `## Example ${exNum}\n`;
            }
            exText += `${examples[i].role}: ${examples[i].content}\n`;
        }
        document.getElementById('char-examples').value = exText.trim();
        // Populate state card fields from Tier 1
        try {
            const stateCards = await API.get(`/api/characters/${charId}/state`);
            const charCard = stateCards.find(c => c.schema_id === 'character_state');
            if (charCard) {
                const d = typeof charCard.data === 'string' ? JSON.parse(charCard.data) : charCard.data;
                document.getElementById('char-appearance').value = d.appearance || '';
                document.getElementById('char-goals').value = d.goals || '';
                document.getElementById('char-relationships').value = d.relationships || '';
            }
        } catch {}
    } else {
        document.getElementById('char-name').value = '';
        document.getElementById('char-tags').value = '';
        document.getElementById('char-personality').value = '';
        document.getElementById('char-appearance').value = '';
        document.getElementById('char-goals').value = '';
        document.getElementById('char-relationships').value = '';
        document.getElementById('char-scenario').value = '';
        document.getElementById('char-greeting').value = '';
        document.getElementById('char-examples').value = '';
    }

    openModal('modal-char-edit');
}


async function saveCharacter() {
    const editId = document.getElementById('char-edit-id').value;
    const name = document.getElementById('char-name').value.trim();
    if (!name) {
        showToast('Character name is required', 'error');
        return;
    }

    // Preserve existing avatar when editing
    const existingChar = editId ? State.characters.find(c => c.id === editId) : null;
    const data = {
        name,
        tags: document.getElementById('char-tags').value,
        personality: document.getElementById('char-personality').value,
        scenario: document.getElementById('char-scenario').value,
        greeting: document.getElementById('char-greeting').value,
        example_messages_raw: document.getElementById('char-examples').value,
        avatar: existingChar?.avatar || null,
        // State card fields
        _appearance: document.getElementById('char-appearance')?.value || '',
        _goals: document.getElementById('char-goals')?.value || '',
        _relationships: document.getElementById('char-relationships')?.value || '',
    };

    try {
        let saved;
        if (editId) {
            saved = await API.put(`/api/characters/${editId}`, data);
        } else {
            saved = await API.post('/api/characters', data);
        }

        // Auto-create/update Tier 1 state cards from character data
        const charId = saved.id;
        const existingCards = await API.get(`/api/characters/${charId}/state`);
        if (existingCards.length === 0) {
            // Seed initial state cards from the character fields
            await API.post(`/api/characters/${charId}/state`, {
                schema_id: 'character_state', label: saved.name,
                data: {
                    personality: data.personality || '',
                    appearance: data._appearance || '',
                    current_mood: '',
                    goals: data._goals || '',
                    relationships: data._relationships || '',
                    physical_situation: '',
                },
            });
            if (data.scenario) {
                await API.post(`/api/characters/${charId}/state`, {
                    schema_id: 'scene_state', label: 'default',
                    data: {
                        location: '',
                        time_of_day: '',
                        atmosphere: '',
                        present_characters: '',
                        recent_events: data.scenario,
                    },
                });
            }
        }

        // Refresh character list
        State.characters = await API.get('/api/characters');
        renderHomeCharacters();
        closeModal('modal-char-edit');
        showToast(editId ? 'Character updated' : 'Character created');
    } catch (err) {
        showToast('Failed to save character', 'error');
        console.error(err);
    }
}


// ── Home Personas Grid ──
function renderHomePersonas() {
    const grid = document.getElementById('home-persona-grid');
    if (!grid) return;
    grid.innerHTML = '';

    for (const persona of State.personas) {
        const card = document.createElement('div');
        card.className = 'char-card home-persona-card';
        const initial = persona.name ? persona.name[0].toUpperCase() : '?';
        const tags = Array.isArray(persona.tags) ? persona.tags.join(', ') : '';
        const pHasAvatar = persona.avatar && persona.avatar !== 'null';
        const pAvatarHtml = pHasAvatar
            ? `<div class="char-avatar persona-avatar" style="background-image: url('${persona.avatar}'); background-size: cover; background-position: center;"></div>`
            : `<div class="char-avatar persona-avatar">${initial}</div>`;
        card.innerHTML = `
            <div class="char-card-main">
                ${pAvatarHtml}
                <div class="char-name">${escapeHtml(persona.name)}</div>
                <div class="char-tags">${escapeHtml(tags)}</div>
            </div>
            <div class="char-card-actions">
                <button class="char-action-btn char-edit-btn" title="Edit">✎</button>
                <button class="char-action-btn char-export-btn" title="Export">↓</button>
                <button class="char-action-btn char-delete-btn" title="Delete">✕</button>
            </div>
        `;
        card.querySelector('.char-edit-btn').addEventListener('click', (e) => {
            e.stopPropagation();
            openPersonaModal(persona.id);
        });
        card.querySelector('.char-export-btn').addEventListener('click', (e) => {
            e.stopPropagation();
            downloadFile(`/api/personas/${persona.id}/export`, `${persona.id}.md`);
        });
        card.querySelector('.char-delete-btn').addEventListener('click', async (e) => {
            e.stopPropagation();
            if (!await showLoomConfirm({
                title: 'Delete persona?',
                message: `Delete persona "${persona.name}"? This cannot be undone.`,
                confirmLabel: 'Delete',
            })) return;
            try {
                await API.del(`/api/personas/${persona.id}`);
                State.personas = State.personas.filter(p => p.id !== persona.id);
                renderHomePersonas();
                showToast('Persona deleted');
            } catch (err) {
                showToast('Failed to delete persona', 'error');
            }
        });
        grid.appendChild(card);
    }

    if (State.personas.length === 0) {
        grid.innerHTML = '<div class="home-empty-hint">No personas yet. Create one to define who you are in the RP.</div>';
    }
}


// ── Persona Creator/Editor Modal ──
function openPersonaModal(personaId) {
    const isEdit = !!personaId;
    document.getElementById('persona-modal-title').textContent = isEdit ? 'Edit Persona' : 'Create Persona';
    document.getElementById('persona-edit-id').value = personaId || '';

    if (isEdit) {
        const persona = State.personas.find(p => p.id === personaId);
        if (!persona) return;
        document.getElementById('persona-name').value = persona.name || '';
        document.getElementById('persona-tags').value = Array.isArray(persona.tags) ? persona.tags.join(', ') : '';
        // Parse structured content back into fields
        let content = persona.content || '';
        let appearance = '', goals = '';
        const appMatch = content.match(/\n## Appearance\n([\s\S]*?)(?=\n## |$)/);
        if (appMatch) { appearance = appMatch[1].trim(); content = content.replace(appMatch[0], ''); }
        const goalMatch = content.match(/\n## Goals\n([\s\S]*?)(?=\n## |$)/);
        if (goalMatch) { goals = goalMatch[1].trim(); content = content.replace(goalMatch[0], ''); }
        document.getElementById('persona-content').value = content.trim();
        document.getElementById('persona-appearance').value = appearance;
        document.getElementById('persona-goals').value = goals;
    } else {
        document.getElementById('persona-name').value = '';
        document.getElementById('persona-tags').value = '';
        document.getElementById('persona-content').value = '';
        document.getElementById('persona-appearance').value = '';
        document.getElementById('persona-goals').value = '';
    }

    openModal('modal-persona-edit');
}


async function savePersona() {
    const editId = document.getElementById('persona-edit-id').value;
    const name = document.getElementById('persona-name').value.trim();
    if (!name) {
        showToast('Persona name is required', 'error');
        return;
    }

    const appearance = document.getElementById('persona-appearance')?.value?.trim() || '';
    const goals = document.getElementById('persona-goals')?.value?.trim() || '';
    const description = document.getElementById('persona-content').value.trim();
    // Store structured data as content with markers for parsing back
    let content = description;
    if (appearance) content += `\n\n## Appearance\n${appearance}`;
    if (goals) content += `\n\n## Goals\n${goals}`;
    const data = {
        name,
        tags: document.getElementById('persona-tags').value,
        content,
    };

    try {
        if (editId) {
            await API.put(`/api/personas/${editId}`, data);
        } else {
            await API.post('/api/personas', data);
        }

        State.personas = await API.get('/api/personas');
        renderHomePersonas();
        closeModal('modal-persona-edit');
        showToast(editId ? 'Persona updated' : 'Persona created');
    } catch (err) {
        showToast('Failed to save persona', 'error');
        console.error(err);
    }
}


// ── Home Lore Grid ──
function renderHomeLore() {
    const grid = document.getElementById('home-lore-grid');
    if (!grid) return;
    grid.innerHTML = '';

    for (const entry of State.lore) {
        const card = document.createElement('div');
        card.className = 'char-card home-lore-card';
        const initial = entry.name ? entry.name[0].toUpperCase() : '?';
        const tags = Array.isArray(entry.tags) ? entry.tags.join(', ') : '';
        const lHasAvatar = entry.avatar && entry.avatar !== 'null';
        const lAvatarHtml = lHasAvatar
            ? `<div class="char-avatar lore-avatar" style="background-image: url('${entry.avatar}'); background-size: cover; background-position: center;"></div>`
            : `<div class="char-avatar lore-avatar">${initial}</div>`;
        card.innerHTML = `
            <div class="char-card-main">
                ${lAvatarHtml}
                <div class="char-name">${escapeHtml(entry.name)}</div>
                <div class="char-tags">${escapeHtml(tags)}</div>
            </div>
            <div class="char-card-actions">
                <button class="char-action-btn char-edit-btn" title="Edit">✎</button>
                <button class="char-action-btn char-export-btn" title="Export">↓</button>
                <button class="char-action-btn char-delete-btn" title="Delete">✕</button>
            </div>
        `;
        card.querySelector('.char-edit-btn').addEventListener('click', (e) => {
            e.stopPropagation();
            openLoreModal(entry.id);
        });
        card.querySelector('.char-export-btn').addEventListener('click', (e) => {
            e.stopPropagation();
            downloadFile(`/api/lore/${entry.id}/export`, `${entry.id}.md`);
        });
        card.querySelector('.char-delete-btn').addEventListener('click', async (e) => {
            e.stopPropagation();
            if (!await showLoomConfirm({
                title: 'Delete lore entry?',
                message: `Delete lore entry "${entry.name}"? This cannot be undone.`,
                confirmLabel: 'Delete',
            })) return;
            try {
                await API.del(`/api/lore/${entry.id}`);
                State.lore = State.lore.filter(l => l.id !== entry.id);
                renderHomeLore();
                showToast('Lore entry deleted');
            } catch (err) {
                showToast('Failed to delete lore entry', 'error');
            }
        });
        grid.appendChild(card);
    }

    if (State.lore.length === 0) {
        grid.innerHTML = '<div class="home-empty-hint">No lore entries yet. Add world history, locations, or factions.</div>';
    }
}


// ── Lore Creator/Editor Modal ──
function openLoreModal(loreId) {
    const isEdit = !!loreId;
    document.getElementById('lore-modal-title').textContent = isEdit ? 'Edit Lore Entry' : 'Create Lore Entry';
    document.getElementById('lore-edit-id').value = loreId || '';

    if (isEdit) {
        const entry = State.lore.find(l => l.id === loreId);
        if (!entry) return;
        document.getElementById('lore-name').value = entry.name || '';
        document.getElementById('lore-tags').value = Array.isArray(entry.tags) ? entry.tags.join(', ') : '';
        document.getElementById('lore-content').value = entry.content || '';
    } else {
        document.getElementById('lore-name').value = '';
        document.getElementById('lore-tags').value = '';
        document.getElementById('lore-content').value = '';
    }

    openModal('modal-lore-edit');
}


async function saveLore() {
    const editId = document.getElementById('lore-edit-id').value;
    const name = document.getElementById('lore-name').value.trim();
    if (!name) {
        showToast('Lore entry name is required', 'error');
        return;
    }

    const data = {
        name,
        tags: document.getElementById('lore-tags').value,
        content: document.getElementById('lore-content').value,
    };

    try {
        if (editId) {
            await API.put(`/api/lore/${editId}`, data);
        } else {
            await API.post('/api/lore', data);
        }

        State.lore = await API.get('/api/lore');
        renderHomeLore();
        closeModal('modal-lore-edit');
        showToast(editId ? 'Lore entry updated' : 'Lore entry created');
    } catch (err) {
        showToast('Failed to save lore entry', 'error');
        console.error(err);
    }
}


// ── Download / Import Helpers ──

async function downloadFile(url, filename) {
    try {
        const res = await fetch(url);
        if (!res.ok) throw new Error(`Download failed: ${res.status}`);
        const blob = await res.blob();
        const a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(a.href);
    } catch (err) {
        showToast('Download failed', 'error');
        console.error(err);
    }
}

function importFile(url, accept, refreshFn) {
    const input = document.createElement('input');
    input.type = 'file';
    input.accept = accept;
    input.addEventListener('change', async () => {
        const file = input.files[0];
        if (!file) return;
        const form = new FormData();
        form.append('file', file);
        try {
            const res = await fetch(url, { method: 'POST', body: form });
            if (!res.ok) throw new Error(`Import failed: ${res.status}`);
            await refreshFn();
            showToast('Imported successfully');
        } catch (err) {
            showToast('Import failed', 'error');
            console.error(err);
        }
    });
    input.click();
}
