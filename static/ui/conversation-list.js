/**
 * Loom — Home conversation list and folders
 *
 * Extracted verbatim from static/app.js (formerly lines 1526-2057); classic script, globals preserved.
 * Responsibilities: Conversation list render, item cards, folder dropdown.
 * Depends on: State, API, loadConversation (app.js)
 */

// ── Render Conversation List ──
function renderConversationList() {
    const list = document.getElementById('conv-list');
    const empty = document.getElementById('home-empty');
    list.innerHTML = '';

    // Filter by mode
    let convs = State.conversations;
    if (State.convFilter === 'weave') {
        convs = convs.filter(c => c.mode === 'weave' || !c.mode);
    } else if (State.convFilter === 'local') {
        convs = convs.filter(c => c.mode === 'local');
    } else if (State.convFilter === 'hermes') {
        convs = convs.filter(c => c.mode === 'hermes');
    } else if (State.convFilter === 'dream') {
        convs = convs.filter(c => c.mode === 'dream');
    } else if (State.convFilter === 'operator' || State.convFilter === 'nrol') {
        convs = convs.filter(c => !!c.nrol_operator);
    } else if (State.convFilter === 'claude') {
        convs = convs.filter(c => (c.mode === 'claude' || c.mode === 'codex' || c.mode === 'gemini' || c.mode === 'goose' || c.mode === 'umans') && !c.nrol_operator);
    }

    if (convs.length === 0) {
        empty.style.display = '';
        return;
    }
    empty.style.display = 'none';

    // Sort by last edited (desc) within each bucket
    const byRecent = (a, b) => (b.updated_at || 0) - (a.updated_at || 0);

    // Separate starred conversations (shown above everything) — NSFW items
    // are pulled out of starred into their own section below.
    const starred = convs.filter(c => c.starred && !c.nsfw).slice().sort(byRecent);
    const nsfw = convs.filter(c => c.nsfw).slice().sort(byRecent);

    if (starred.length) {
        const starSection = document.createElement('div');
        starSection.className = 'conv-folder-group conv-starred-section';
        const starHeader = document.createElement('div');
        starHeader.className = 'conv-folder-header conv-starred-header';
        const starCollapsed = isFolderCollapsed('__starred__');
        starHeader.innerHTML = `
            <span class="conv-folder-arrow">${starCollapsed ? '▸' : '▾'}</span>
            <span class="conv-folder-icon">★</span>
            <span class="conv-folder-name">Starred</span>
            <span class="conv-folder-count">(${starred.length})</span>
        `;
        starHeader.addEventListener('click', () => {
            toggleFolderCollapsed('__starred__');
            renderConversationList();
        });
        starSection.appendChild(starHeader);
        if (!starCollapsed) {
            const itemsWrap = document.createElement('div');
            itemsWrap.className = 'conv-folder-items';
            for (const conv of starred) {
                itemsWrap.appendChild(buildConvItem(conv));
            }
            starSection.appendChild(itemsWrap);
        }
        list.appendChild(starSection);
    }

    // Not-for-Work section (acts like starred, default collapsed, above folders)
    if (nsfw.length) {
        const nsfwSection = document.createElement('div');
        nsfwSection.className = 'conv-folder-group conv-nsfw-section';
        const nsfwHeader = document.createElement('div');
        nsfwHeader.className = 'conv-folder-header conv-nsfw-header';
        const nsfwCollapsed = isFolderCollapsed('__nsfw__');
        nsfwHeader.innerHTML = `
            <span class="conv-folder-arrow">${nsfwCollapsed ? '▸' : '▾'}</span>
            <span class="conv-folder-icon">\uD83D\uDD1E</span>
            <span class="conv-folder-name">Not for Work</span>
            <span class="conv-folder-count">(${nsfw.length})</span>
        `;
        nsfwHeader.addEventListener('click', () => {
            toggleFolderCollapsed('__nsfw__');
            renderConversationList();
        });
        nsfwSection.appendChild(nsfwHeader);
        if (!nsfwCollapsed) {
            const itemsWrap = document.createElement('div');
            itemsWrap.className = 'conv-folder-items';
            for (const conv of nsfw) {
                itemsWrap.appendChild(buildConvItem(conv));
            }
            nsfwSection.appendChild(itemsWrap);
        }
        list.appendChild(nsfwSection);
    }

    // File-explorer tree wrapper (folders + unfiled leaves)
    const tree = document.createElement('div');
    tree.className = 'conv-tree';
    list.appendChild(tree);

    // Group ALL conversations by folder (starred appear in both sections)
    const folders = {};  // folder name -> [conv, ...]
    const unfiled = [];
    for (const conv of convs) {
        const folder = conv.folder || '';
        if (folder) {
            if (!folders[folder]) folders[folder] = [];
            folders[folder].push(conv);
        } else {
            unfiled.push(conv);
        }
    }

    // Render folder groups — alphabetical. Expanded folders render first as
    // full-width rows; collapsed folders stack as cards below them.
    const folderNames = Object.keys(folders).sort((a, b) => a.localeCompare(b));
    const collapsedStack = document.createElement('div');
    collapsedStack.className = 'conv-folder-stack';

    for (const folderName of folderNames) {
        folders[folderName].sort(byRecent);
        const group = document.createElement('div');
        const collapsed = isFolderCollapsed(folderName);
        group.className = 'conv-folder-group ' + (collapsed ? 'is-collapsed' : 'is-expanded');

        const header = document.createElement('div');
        header.className = 'conv-folder-header';
        header.innerHTML = `
            <span class="conv-folder-arrow">${collapsed ? '▸' : '▾'}</span>
            ${collapsed ? FOLDER_ICON_CLOSED_SVG : FOLDER_ICON_OPEN_SVG}
            <span class="conv-folder-name">${escapeHtml(folderName)}</span>
            <span class="conv-folder-count">(${folders[folderName].length})</span>
            <span class="conv-folder-actions">
                <button class="conv-folder-action-btn conv-folder-rename" title="Rename folder">✎</button>
                <button class="conv-folder-action-btn conv-folder-dissolve" title="Dissolve folder (unfolder all)">✕</button>
            </span>
        `;
        // Collapse/expand on header click (but not on action buttons)
        header.addEventListener('click', (e) => {
            if (e.target.closest('.conv-folder-actions')) return;
            toggleFolderCollapsed(folderName);
            renderConversationList();
        });
        // Rename folder — inline edit, no popup
        header.querySelector('.conv-folder-rename').addEventListener('click', async (e) => {
            e.stopPropagation();
            const nameSpan = header.querySelector('.conv-folder-name');
            const countSpan = header.querySelector('.conv-folder-count');
            const actionsSpan = header.querySelector('.conv-folder-actions');
            // Hide name/count/actions, show inline input
            nameSpan.style.display = 'none';
            countSpan.style.display = 'none';
            actionsSpan.style.display = 'none';
            const inp = document.createElement('input');
            inp.type = 'text';
            inp.className = 'conv-folder-inline-edit';
            inp.value = folderName;
            nameSpan.insertAdjacentElement('afterend', inp);
            inp.focus();
            inp.select();

            const commit = async () => {
                const newName = inp.value.trim();
                inp.remove();
                nameSpan.style.display = '';
                countSpan.style.display = '';
                actionsSpan.style.display = '';
                if (newName && newName !== folderName) {
                    for (const c of folders[folderName]) {
                        try {
                            await API.put(`/api/conversations/${c.id}`, { folder: newName });
                            c.folder = newName;
                        } catch { showToast('Failed to rename folder', 'error'); return; }
                    }
                    State.convFolderCollapsed[newName] = State.convFolderCollapsed[folderName];
                    delete State.convFolderCollapsed[folderName];
                    saveFolderCollapsed();
                    renderConversationList();
                }
            };
            inp.addEventListener('keydown', (ev) => {
                if (ev.key === 'Enter') { ev.preventDefault(); commit(); }
                if (ev.key === 'Escape') { inp.value = folderName; commit(); }
            });
            inp.addEventListener('blur', commit);
        });
        // Dissolve folder (move all conversations to unfiled)
        header.querySelector('.conv-folder-dissolve').addEventListener('click', async (e) => {
            e.stopPropagation();
            if (!await showLoomConfirm({
                title: 'Dissolve folder?',
                message: `Dissolve "${folderName}"? All conversations will be unfiled.`,
                confirmLabel: 'Dissolve',
            })) return;
            for (const c of folders[folderName]) {
                try {
                    await API.put(`/api/conversations/${c.id}`, { folder: '' });
                    c.folder = '';
                } catch { showToast('Failed to dissolve folder', 'error'); return; }
            }
            delete State.convFolderCollapsed[folderName];
            saveFolderCollapsed();
            renderConversationList();
        });
        group.appendChild(header);

        if (!collapsed) {
            const itemsWrap = document.createElement('div');
            itemsWrap.className = 'conv-folder-items';
            for (const conv of folders[folderName]) {
                itemsWrap.appendChild(buildConvItem(conv));
            }
            group.appendChild(itemsWrap);
            tree.appendChild(group);
        } else {
            collapsedStack.appendChild(group);
        }
    }
    if (collapsedStack.childElementCount > 0) {
        tree.appendChild(collapsedStack);
    }

    // Render unfiled conversations as loose leaves under folders, sorted by recency
    unfiled.sort(byRecent);
    if (unfiled.length) {
        const unfiledWrap = document.createElement('div');
        unfiledWrap.className = 'conv-tree-unfiled';
        for (const conv of unfiled) {
            unfiledWrap.appendChild(buildConvItem(conv));
        }
        tree.appendChild(unfiledWrap);
    }
}

function buildConvItem(conv) {
    const div = document.createElement('div');
    div.className = 'conv-item';

    const isCCMode = conv.mode === 'claude' || conv.mode === 'codex' || conv.mode === 'gemini' || conv.mode === 'goose' || conv.mode === 'umans';
    const ccModel = (conv.cc_model || '').toLowerCase();
    const isNrol = isCCMode && !!(conv.operator_mode ?? conv.nrol_operator);
    const isGemini = isCCMode && !isNrol && ccModel.includes('gemini');
    const isCodex = isCCMode && !isNrol && ccModel.startsWith('codex');
    const isGoose = isCCMode && !isNrol && ccModel.startsWith('goose:');
    const isUmans = isCCMode && !isNrol && ccModel.startsWith('umans-');
    const isOpenRouter = isCCMode && !isNrol && _isOpenRouterModel(ccModel);
    const isClaude = isCCMode && !isNrol && !isGemini && !isCodex && !isGoose && !isUmans && !isOpenRouter;
    const isLocal = conv.mode === 'local';
    const isHermes = conv.mode === 'hermes';
    const isDream = conv.mode === 'dream';
    const isMinimalWeave = conv.mode === 'weave' && truthySetting(conv.system_only);
    const isDreamWeaver = conv.mode === 'weave' && _isDreamEngineModel(conv.local_model);
    const charName = isNrol ? (conv.cc_model || 'Operator')
        : isGemini ? (conv.cc_model || 'Gemini')
        : isCodex ? (conv.cc_model || 'Codex')
        : isGoose ? (conv.cc_model || 'Goose')
        : isUmans ? (conv.cc_model || 'Umans')
        : isOpenRouter ? (conv.cc_model || 'OpenRouter')
        : isClaude ? (conv.cc_model || 'Claude')
        : isLocal ? (conv.local_model || State.loadedModel || 'Llama')
        : isHermes ? (conv.local_model || State.loadedModel || 'Hermes')
        : isDream ? (conv.local_model || 'Dream Space')
        : isMinimalWeave ? 'System prompt'
        : conv.character_id
        ? (State.characters.find(c => c.id === conv.character_id)?.name || conv.character_id)
        : 'Freeform';
    const modeBadge = isNrol ? '<span class="mode-badge" title="Approved extension operator profile">Loom {Operator}</span>'
        : isGemini ? '<span class="mode-badge" title="Antigravity (agy) in the browser">Loom {agy}</span>'
        : isCodex ? '<span class="mode-badge" title="ChatGPT Codex in the browser">Loom {Codex}</span>'
        : isGoose ? '<span class="mode-badge" title="Goose ACP in the browser">Loom {Goose}</span>'
        : isUmans ? '<span class="mode-badge" title="Claude Code powered by Umans AI (api.code.umans.ai)">Umans {Remote}</span>'
        : isOpenRouter ? '<span class="mode-badge" title="Claude Code powered by OpenRouter">Loom {OpenRouter}</span>'
        : isClaude ? '<span class="mode-badge" title="Claude Code in the browser">Loom {Claude}</span>'
        : isLocal ? '<span class="mode-badge" title="Claude Code powered by a local Llama model">Braid {Local}</span>'
        : isHermes ? '<span class="mode-badge" title="Hermes Agent (ACP) powered by a local Llama model">Hermes {Agent}</span>'
        : isDream ? '<span class="mode-badge" title="Hermes Agent space powered by the Dream DiffusionGemma engine">Dream Space {Agent}</span>'
        : isMinimalWeave ? '<span class="mode-badge" title="Minimal Weave: system message plus branch history">Weave {Minimal}</span>'
        : isDreamWeaver ? '<span class="mode-badge" title="Weave chat using the Dream DiffusionGemma engine directly">Dream Weaver</span>'
        : '<span class="mode-badge" title="Structured roleplay with local models">Weave</span>';
    const starred = conv.starred ? 1 : 0;
    const starChar = starred ? '★' : '☆';
    const starClass = starred ? 'conv-star-btn active' : 'conv-star-btn';
    const nsfwOn = conv.nsfw ? 1 : 0;
    const nsfwClass = nsfwOn ? 'conv-nsfw-btn active' : 'conv-nsfw-btn';
    const parallelAgents = !!conv.parallel_agents_enabled;
    const windowTitle = parallelAgents
        ? 'Start a new thread in another Loom window'
        : 'Open in another Loom window';

    const pathFull = conv.project_dir || '';
    const pathShort = pathFull ? pathFull.split(/[\\/]/).slice(-2).join('/') : '';
    const lastLine = conv.updated_at ? `Last: ${formatTimeAgo(conv.updated_at)}` : '';
    const folderTip = [pathFull ? `Path: ${pathFull}` : 'Path: (no working dir)', lastLine, '', 'Click to move to folder'].filter(Boolean).join('\n');
    const pathHtml = pathShort
        ? `<span class="conv-path" title="${escapeHtml(pathFull)}" data-full="${escapeHtml(pathFull)}"><span class="conv-path-short">…/${escapeHtml(pathShort)}</span><span class="conv-path-full">${escapeHtml(pathFull)}</span></span>`
        : '';

    div.innerHTML = `
        <div class="conv-card-top">
            ${modeBadge}
            <div class="conv-card-flags">
                <button class="${starClass}" title="Star">${starChar}</button>
                <button class="${nsfwClass}" title="Mark 18+ / Not for Work">\uD83D\uDD1E</button>
            </div>
        </div>
        <div class="conv-card-body">
            <span class="conv-title-text" title="${escapeHtml(conv.title)}">${escapeHtml(conv.title)}</span>
            <span class="conv-meta" title="${escapeHtml(charName)}">${escapeHtml(charName)}</span>
            ${pathHtml}
        </div>
        <div class="conv-actions">
            <button class="char-action-btn conv-window-btn" title="${windowTitle}">&#8599;</button>
            <button class="char-action-btn conv-folder-btn" title="${escapeHtml(folderTip)}">${FOLDER_ICON_CLOSED_SVG}</button>
            <button class="char-action-btn conv-edit-btn" title="Rename">✎</button>
            <button class="char-action-btn conv-export-btn" title="Export">↓</button>
            <button class="char-action-btn conv-fork-btn" title="Fork into a separate conversation" aria-label="Fork conversation">⑂</button>
            <button class="char-action-btn char-delete-btn conv-delete-btn" title="Delete">✕</button>
        </div>
    `;

    // NSFW toggle
    div.querySelector('.conv-nsfw-btn').addEventListener('click', async (e) => {
        e.stopPropagation();
        const newNsfw = conv.nsfw ? 0 : 1;
        try {
            await API.put(`/api/conversations/${conv.id}`, { nsfw: newNsfw });
            conv.nsfw = newNsfw;
            renderConversationList();
        } catch { showToast('Failed to update NSFW flag', 'error'); }
    });

    // Star toggle
    div.querySelector('.conv-star-btn').addEventListener('click', async (e) => {
        e.stopPropagation();
        const newStarred = conv.starred ? 0 : 1;
        try {
            await API.put(`/api/conversations/${conv.id}`, { starred: newStarred });
            conv.starred = newStarred;
            // Re-sort: starred first, then by updated_at
            State.conversations.sort((a, b) => {
                if ((b.starred || 0) !== (a.starred || 0)) return (b.starred || 0) - (a.starred || 0);
                return (b.updated_at || 0) - (a.updated_at || 0);
            });
            renderConversationList();
        } catch { showToast('Failed to update star', 'error'); }
    });

    // Click title/meta to open
    div.querySelector('.conv-title-text').addEventListener('click', () => openConversationSpace(conv.id));
    div.querySelector('.conv-meta').addEventListener('click', () => openConversationSpace(conv.id));
    div.querySelector('.conv-fork-btn').addEventListener('click', async event => {
        event.stopPropagation();
        try {
            const tree = await API.get(`/api/conversations/${conv.id}/tree`);
            const leaf = [...tree].sort((a, b) => Number(b.id) - Number(a.id))[0];
            if (!leaf) { showToast('Add a message before forking this conversation'); return; }
            const fork = await API.post(`/api/conversations/${conv.id}/fork/${leaf.id}`);
            State.conversations.unshift(fork); renderConversationList();
            showToast(`Fork created: ${fork.title}`);
        } catch (error) { showToast(error.detail || 'Fork failed', 'error'); }
    });

    // Give multi-agent workspaces an explicit, addressable fresh-thread path.
    // The new window must not inherit the database-wide active branch.
    div.querySelector('.conv-window-btn').addEventListener('click', (e) => {
        e.stopPropagation();
        window.open(
            conversationWindowUrl(conv.id, { newThread: parallelAgents }),
            '_blank',
            'noopener',
        );
    });

    // Folder move
    div.querySelector('.conv-folder-btn').addEventListener('click', (e) => {
        e.stopPropagation();
        showFolderDropdown(e.currentTarget, conv);
    });

    // Rename
    div.querySelector('.conv-edit-btn').addEventListener('click', (e) => {
        e.stopPropagation();
        const titleSpan = div.querySelector('.conv-title-text');
        const currentTitle = conv.title || '';
        const input = document.createElement('input');
        input.type = 'text';
        input.value = currentTitle;
        input.className = 'conv-title-input';
        titleSpan.replaceWith(input);
        input.focus();
        input.select();

        const save = async () => {
            const newTitle = input.value.trim() || currentTitle;
            const span = document.createElement('span');
            span.className = 'conv-title-text';
            span.textContent = newTitle;
            span.addEventListener('click', () => openConversationSpace(conv.id));
            input.replaceWith(span);
            if (newTitle !== currentTitle) {
                try {
                    const updated = await API.put(`/api/conversations/${conv.id}`, { title: newTitle });
                    conv.title = updated.title;
                    if (State.currentConv && State.currentConv.id === conv.id) {
                        State.currentConv.title = updated.title;
                        if (typeof syncBrowserTabIdentity === 'function') syncBrowserTabIdentity();
                    }
                } catch { showToast('Failed to rename', 'error'); }
            }
        };
        input.addEventListener('blur', save);
        input.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') input.blur();
            if (e.key === 'Escape') { input.value = currentTitle; input.blur(); }
        });
    });

    // Export
    div.querySelector('.conv-export-btn').addEventListener('click', (e) => {
        e.stopPropagation();
        downloadFile(`/api/conversations/${conv.id}/export`, `${conv.title || 'conversation'}.json`);
    });

    // Delete
    div.querySelector('.conv-delete-btn').addEventListener('click', async (e) => {
        e.stopPropagation();
        if (await showLoomConfirm({
            title: 'Delete conversation?',
            message: 'This removes the conversation and all of its branches.',
            confirmLabel: 'Delete',
        })) {
            await API.del(`/api/conversations/${conv.id}`);
            State.conversations = State.conversations.filter(c => c.id !== conv.id);
            if (State.currentConvId === conv.id) {
                if (State.ws) { State.ws.close(); State.ws = null; }
                State.currentConvId = null;
                State.currentConv = null;
                State.messages = [];
                switchView('home');
            }
            renderConversationList();
        }
    });

    return div;
}

function showFolderDropdown(anchorBtn, conv) {
    // Remove any existing dropdown
    document.querySelectorAll('.conv-move-dropdown').forEach(d => d.remove());

    const dropdown = document.createElement('div');
    dropdown.className = 'conv-move-dropdown';

    // Collect existing folder names
    const existingFolders = [...new Set(
        State.conversations.map(c => c.folder).filter(f => f)
    )].sort();

    // "No folder" option
    let html = `<div class="conv-move-option" data-folder="">— No folder —</div>`;
    for (const f of existingFolders) {
        const active = conv.folder === f ? ' active' : '';
        html += `<div class="conv-move-option${active}" data-folder="${escapeHtml(f)}">${escapeHtml(f)}</div>`;
    }
    html += `<div class="conv-move-option conv-move-new">+ New folder...</div>`;
    dropdown.innerHTML = html;

    // Position relative to anchor, but append to body to avoid overflow clipping
    const rect = anchorBtn.getBoundingClientRect();
    dropdown.style.position = 'fixed';
    dropdown.style.top = (rect.bottom + 4) + 'px';
    dropdown.style.left = rect.left + 'px';
    // Flip left if it would overflow the viewport
    document.body.appendChild(dropdown);
    const dRect = dropdown.getBoundingClientRect();
    if (dRect.right > window.innerWidth - 8) {
        dropdown.style.left = (rect.right - dRect.width) + 'px';
    }

    // Handle clicks
    dropdown.querySelectorAll('.conv-move-option:not(.conv-move-new)').forEach(opt => {
        opt.addEventListener('click', async (e) => {
            e.stopPropagation();
            const folder = opt.dataset.folder;
            try {
                await API.put(`/api/conversations/${conv.id}`, { folder });
                conv.folder = folder;
                renderConversationList();
            } catch { showToast('Failed to move', 'error'); }
            dropdown.remove();
        });
    });

    dropdown.querySelector('.conv-move-new').addEventListener('click', (e) => {
        e.stopPropagation();
        const newOpt = dropdown.querySelector('.conv-move-new');
        // Replace "+ New folder..." text with inline input
        newOpt.innerHTML = '';
        const inp = document.createElement('input');
        inp.type = 'text';
        inp.className = 'conv-folder-inline-edit';
        inp.placeholder = 'Folder name';
        newOpt.appendChild(inp);
        inp.focus();

        const commit = () => {
            const name = inp.value.trim();
            if (name) {
                API.put(`/api/conversations/${conv.id}`, { folder: name }).then(() => {
                    conv.folder = name;
                    renderConversationList();
                }).catch(() => showToast('Failed to move', 'error'));
            }
            dropdown.remove();
        };
        inp.addEventListener('keydown', (ev) => {
            ev.stopPropagation();
            if (ev.key === 'Enter') { ev.preventDefault(); commit(); }
            if (ev.key === 'Escape') { dropdown.remove(); }
        });
        inp.addEventListener('blur', commit);
    });

    // Close on outside click
    const closeDropdown = (e) => {
        if (!dropdown.contains(e.target)) {
            dropdown.remove();
            document.removeEventListener('click', closeDropdown);
        }
    };
    setTimeout(() => document.addEventListener('click', closeDropdown), 0);
}
