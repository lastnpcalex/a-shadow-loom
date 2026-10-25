/**
 * Loom — Home search and Search Space
 *
 * Extracted verbatim from static/app.js (formerly lines 5196-5733); classic script, globals preserved.
 * Responsibilities: Search Space workspaces/session UI and home search.
 * Depends on: State, API
 */

// ── Home Search ──
function escapeRegex(str) {
    return str.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

let _searchSpaceWorkspaces = [];
let _searchSpaceSession = null;
let _searchSpaceBusy = false;
let _searchSpaceRequestEpoch = 0;
let _searchSpacePendingTimer = null;

function stopSearchSpacePending() {
    clearInterval(_searchSpacePendingTimer);
    _searchSpacePendingTimer = null;
    clearSearchSpaceMotion();
}

function renderSearchSpacePending(question) {
    const transcript = document.getElementById('search-space-transcript');
    const article = document.createElement('article');
    article.className = 'search-space-turn search-space-pending';
    article.setAttribute('aria-busy', 'true');
    const user = document.createElement('div');
    user.className = 'search-space-user';
    user.textContent = question;
    const waiting = document.createElement('div');
    waiting.className = 'search-space-waiting';
    waiting.innerHTML = '<span class="stream-waiting-anim clotho-spinner" aria-hidden="true"></span>' +
        '<span class="search-space-waiting-text" role="status" aria-live="polite">Search sent. Looming results...</span>' +
        '<span class="search-space-elapsed" aria-hidden="true">0s</span>';
    article.append(user, waiting);
    transcript.appendChild(article);
    transcript.scrollTop = transcript.scrollHeight;
    const start = Date.now();
    let frame = 0;
    let lastNotice = -1;
    const paint = () => {
        const seconds = Math.floor((Date.now() - start) / 1000);
        waiting.querySelector('.clotho-spinner').textContent = _CLOTHO_SPINNER_FRAMES[frame];
        frame = (frame + 1) % _CLOTHO_SPINNER_FRAMES.length;
        waiting.querySelector('.search-space-elapsed').textContent = `${seconds}s`;
        const notice = seconds >= 45 ? 2 : seconds >= 15 ? 1 : 0;
        if (notice !== lastNotice) {
            waiting.querySelector('.search-space-waiting-text').textContent = [
                'Search sent. Looming results...',
                'Still looming. Waiting for the search response...',
                'This search is taking longer. You can close this panel to end it.',
            ][notice];
            lastNotice = notice;
        }
    };
    paint();
    _searchSpacePendingTimer = setInterval(paint, _CLOTHO_SPINNER_INTERVAL_MS);
    return article;
}

function searchSpaceRemember(key, value) {
    try { localStorage.setItem(`exo-search-${key}`, JSON.stringify(value)); } catch (_) {}
}

function searchSpaceRecall(key, fallback) {
    try { return JSON.parse(localStorage.getItem(`exo-search-${key}`)) ?? fallback; } catch (_) { return fallback; }
}

function clearSearchSpaceChat() {
    _searchSpaceRequestEpoch += 1;
    stopSearchSpacePending();
    if (_searchSpaceSession?.session_id) {
        API.del(`/api/search-space/sessions/${encodeURIComponent(_searchSpaceSession.session_id)}`).catch(() => {});
    }
    _searchSpaceSession = null;
    document.getElementById('search-space-transcript')?.replaceChildren();
    const answer = document.getElementById('search-space-answer');
    if (answer) answer.textContent = '';
    const sources = document.getElementById('search-space-sources');
    if (sources) sources.replaceChildren();
    const status = document.getElementById('search-space-status');
    if (status) status.textContent = '';
}

function renderSearchSpaceTurn(turn) {
    const transcript = document.getElementById('search-space-transcript');
    const article = document.createElement('article');
    article.className = 'search-space-turn';
    const question = document.createElement('div');
    question.className = 'search-space-user';
    question.textContent = turn.question;
    const answer = document.createElement('div');
    answer.className = 'search-space-reply';
    answer.textContent = turn.answer;
    article.append(question, answer);
    for (const source of turn.sources || []) {
        if (!Number.isSafeInteger(source.conversation_id) || !Number.isSafeInteger(source.message_id)) continue;
        const link = document.createElement('a');
        link.className = 'search-space-source';
        const url = new URL(_loomRouteBase, location.origin);
        url.searchParams.set('conversation', source.conversation_id);
        url.searchParams.set('branch', source.message_id);
        url.searchParams.set('view', 'chat');
        link.href = url.href;
        link.target = '_blank';
        link.rel = 'noopener';
        const date = source.created_at ? new Date(source.created_at * 1000).toLocaleDateString() : '';
        link.textContent = `${source.source} · ${source.conversation_title}${date ? ` · ${date}` : ''}\n${String(source.snippet || '').replace(/[\[\]]/g, '')}`;
        article.appendChild(link);
    }
    transcript.appendChild(article);
    transcript.scrollTop = transcript.scrollHeight;
}

let _searchBranchEpoch = 0;
let _searchBranchTimer;

function scheduleSearchBranchFinder() {
    clearTimeout(_searchBranchTimer);
    const epoch = ++_searchBranchEpoch;
    const host = document.getElementById('search-space-branch-results');
    if (host) host.textContent = 'Finding branches…';
    _searchBranchTimer = setTimeout(() => loadSearchBranchFinder(epoch), 180);
}

async function loadSearchBranchFinder(epoch) {
    const host = document.getElementById('search-space-branch-results');
    const workspace_keys = selectedSearchSpaceKeys();
    if (!workspace_keys.length) {
        if (epoch === _searchBranchEpoch) host.textContent = 'Select a workspace to find branches.';
        return;
    }
    try {
        const rows = await API.post('/api/search-space/branches', {workspace_keys, query: document.getElementById('search-space-branch-query').value.trim()});
        if (epoch !== _searchBranchEpoch) return;
        host.replaceChildren();
        for (const [heading, items] of [['Pinned branches', rows.filter(row => row.pin_id)], ['Recent branches', rows.filter(row => !row.pin_id)]]) {
            const title = document.createElement('h5'); title.textContent = heading; host.append(title);
            if (!items.length) {
                const empty = document.createElement('p'); empty.textContent = heading === 'Pinned branches' ? 'No matching pins.' : 'No matching branches.'; host.append(empty);
            }
            for (const row of items) {
                const link = document.createElement('a'); link.className = 'search-space-branch-link';
                link.href = `/?conversation=${encodeURIComponent(row.conversation_id)}&branch=${encodeURIComponent(row.message_id)}&view=chat`;
                link.textContent = row.label || row.title || 'Untitled branch';
                const preview = document.createElement('small'); preview.textContent = [row.label ? row.title : '', row.preview].filter(Boolean).join(' · ');
                link.append(preview); host.append(link);
            }
        }
    } catch (error) {
        if (epoch === _searchBranchEpoch) host.textContent = 'Could not load branches. Change the search to retry.';
    }
}

function initSearchSpace() {
    const open = document.getElementById('btn-search-space-open');
    const panel = document.getElementById('search-space-panel');
    if (!open || !panel) return;
    document.getElementById('search-space-branch-query')?.addEventListener('input', scheduleSearchBranchFinder);
    document.getElementById('search-space-select-all')?.addEventListener('change', event => {
        if (_searchSpaceBusy) return;
        document.querySelectorAll('#search-space-workspaces input[type="checkbox"]:not(:disabled)').forEach(box => {
            box.checked = event.target.checked;
        });
        updateSearchSpaceRoute();
    });
    open.setAttribute('aria-haspopup', 'dialog');
    open.setAttribute('aria-controls', 'search-space-panel');
    open.setAttribute('aria-expanded', 'false');
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-labelledby', 'search-space-title');
    open.addEventListener('click', async event => {
        event.stopPropagation();
        const host = document.getElementById('workspace-search-host');
        if (host) host.appendChild(panel);
        switchView('search');
        panel.classList.remove('hidden');
        open.setAttribute('aria-expanded', 'true');
        document.getElementById('home-search-results')?.classList.add('hidden');
        await loadSearchSpaceWorkspaces();
        document.getElementById('search-space-question')?.focus();
    });
    panel.addEventListener('click', event => event.stopPropagation());
    panel.addEventListener('keydown', event => {
        if (event.key === 'Escape') document.getElementById('btn-search-space-close')?.click();
    });
    document.getElementById('btn-search-space-close')?.addEventListener('click', () => {
        panel.classList.add('hidden');
        open.setAttribute('aria-expanded', 'false');
        clearSearchSpaceChat();
    });
    document.getElementById('btn-search-space-run')?.addEventListener('click', runSearchSpaceQuery);
    document.getElementById('btn-search-space-new')?.addEventListener('click', () => {
        if (_searchSpaceBusy) return;
        clearSearchSpaceChat();
        document.getElementById('search-space-question')?.focus();
    });
    window.addEventListener('pagehide', () => {
        if (_searchSpaceSession?.session_id) {
            try {
                fetch(`/api/search-space/sessions/${encodeURIComponent(_searchSpaceSession.session_id)}`, {
                    method: 'DELETE',
                    keepalive: true
                });
            } catch (_) {}
        }
    });
    document.getElementById('search-space-question')?.addEventListener('keydown', event => {
        if (event.key === 'Enter' && event.shiftKey && !event.isComposing) { event.preventDefault(); runSearchSpaceQuery(); }
    });
}

const _SEARCH_LOOM_FRAMES = [
    "╴╴╴╴╴╴╴╴╴╴",
    "─╌╌╌╌╌╌╌╌╌",
    "◆╼╌╌╌╌╌╌╌╌",
    "╾◆╼╌╌╌╌╌╌╌",
    "═╾◆╼╌╌╌╌╌╌",
    "══╾◆╼╌╌╌╌╌",
    "═══╾◆╼╌╌╌╌",
    "════╾◆╼╌╌╌",
    "═════╾◆╼╌╌",
    "══════╾◆╼╌",
    "═══════╾◆╼",
    "════════╾◆",
    "═════════╾",
    "══════════",
    "╌╌╌╌╌╌╌╌╌─",
];
let _searchSpaceLoomTimer = null;

function setSearchSpaceMotion(statusEl, text, withShuttle = false) {
    if (!statusEl) return;
    if (_searchSpaceLoomTimer) {
        clearInterval(_searchSpaceLoomTimer);
        _searchSpaceLoomTimer = null;
    }
    const shuttleHtml = withShuttle ? '<span class="loom-anim" aria-hidden="true"></span>' : '';
    statusEl.innerHTML = `
        <span class="loading-spinner search-space-spinner" aria-hidden="true"></span>
        <span class="looming-phase" aria-label="${escapeHtml(text)}">
            ${shuttleHtml}
            <span class="looming-text">${escapeHtml(text)}</span>
            <span class="looming-ellipsis" aria-hidden="true"><span>.</span><span>.</span><span>.</span></span>
        </span>
    `;
    if (withShuttle) {
        let frame = 0;
        const animEl = statusEl.querySelector('.loom-anim');
        if (animEl) {
            animEl.textContent = _SEARCH_LOOM_FRAMES[0];
            _searchSpaceLoomTimer = setInterval(() => {
                frame = (frame + 1) % _SEARCH_LOOM_FRAMES.length;
                if (animEl) animEl.textContent = _SEARCH_LOOM_FRAMES[frame];
            }, 120);
        }
    }
}

function clearSearchSpaceMotion() {
    if (_searchSpaceLoomTimer) {
        clearInterval(_searchSpaceLoomTimer);
        _searchSpaceLoomTimer = null;
    }
}

async function loadSearchSpaceWorkspaces() {
    const host = document.getElementById('search-space-workspaces');
    const status = document.getElementById('search-space-status');
    if (!host || !status) return;
    const rememberedScope = searchSpaceRecall('scope', null);
    setSearchSpaceMotion(status, 'Reading workspace policies');
    try {
        _searchSpaceWorkspaces = await API.get('/api/search-space/workspaces');
        const selected = new Set(
            rememberedScope !== null ? rememberedScope : _searchSpaceWorkspaces.filter(w => w.policy !== 'excluded').map(w => w.workspace_key)
        );
        host.innerHTML = _searchSpaceWorkspaces.map(item => {
            const checked = selected.has(item.workspace_key) && item.policy !== 'excluded';
            return `<div class="search-space-workspace" data-workspace-key="${escapeHtml(item.workspace_key)}">
                <label><input type="checkbox" value="${escapeHtml(item.workspace_key)}" ${item.policy === 'excluded' ? 'disabled' : ''} ${checked ? 'checked' : ''}>
                    <span><b>${escapeHtml(item.project_dir)}</b><small>${item.conversation_count} conversation${item.conversation_count === 1 ? '' : 's'} · ${item.message_count} messages</small></span></label>
                <select aria-label="Search policy for ${escapeHtml(item.project_dir)}">
                    <option value="excluded" ${item.policy === 'excluded' ? 'selected' : ''}>Excluded</option>
                    <option value="cloud" ${item.policy === 'cloud' ? 'selected' : ''}>Cloud search</option>
                    <option value="sensitive" ${item.policy === 'sensitive' ? 'selected' : ''}>Sensitive · local only</option>
                </select>
            </div>`;
        }).join('') || '<div class="search-no-results">No conversation workspaces found.</div>';
        host.querySelectorAll('select').forEach(select => select.addEventListener('change', updateSearchSpacePolicy));
        host.querySelectorAll('input[type="checkbox"]').forEach(box => box.addEventListener('change', updateSearchSpaceRoute));
        status.textContent = '';
        updateSearchSpaceRoute();
        const nonExcluded = _searchSpaceWorkspaces.filter(w => w.policy !== 'excluded');
        const scopeSettings = document.getElementById('search-space-scope-settings');
        if (scopeSettings && nonExcluded.length === 0) {
            scopeSettings.open = true;
        }
    } catch (error) {
        status.textContent = `Could not load workspaces: ${error.message || error}`;
    }
}

async function updateSearchSpacePolicy(event) {
    const row = event.target.closest('[data-workspace-key]');
    const item = _searchSpaceWorkspaces.find(workspace => workspace.workspace_key === row?.dataset.workspaceKey);
    if (!item) return;
    event.target.disabled = true;
    try {
        await API.put('/api/search-space/workspaces/policy', {
            project_dir: item.project_dir,
            policy: event.target.value,
        });
        await loadSearchSpaceWorkspaces();
    } catch (error) {
        showToast(`Search policy failed: ${error.message || error}`, 'error');
        event.target.disabled = false;
    }
}

function selectedSearchSpaceKeys() {
    return [...document.querySelectorAll('#search-space-workspaces input[type="checkbox"]:checked')]
        .map(input => input.value);
}

function updateSearchSpaceRoute() {
    const keys = new Set(selectedSearchSpaceKeys());
    const selectable = [...document.querySelectorAll('#search-space-workspaces input[type="checkbox"]')]
        .filter(box => _searchSpaceWorkspaces.some(item => item.workspace_key === box.value && item.policy !== 'excluded'));
    const selectAll = document.getElementById('search-space-select-all');
    if (selectAll) {
        const count = selectable.filter(box => box.checked).length;
        selectAll.checked = selectable.length > 0 && count === selectable.length;
        selectAll.indeterminate = count > 0 && count < selectable.length;
        selectAll.disabled = _searchSpaceBusy || selectable.length === 0;
    }
    const policies = new Set(
        _searchSpaceWorkspaces.filter(item => keys.has(item.workspace_key)).map(item => item.policy)
    );
    const route = document.getElementById('search-space-route');
    if (!route) return;
    const local = keys.size > 0 && !(policies.size === 1 && policies.has('cloud'));
    route.textContent = !keys.size ? 'Select at least one classified workspace'
        : local ? 'llama-server · local only' : 'GLM 5.3 Flash · OpenRouter';
    route.classList.toggle('sensitive', local);
    searchSpaceRemember('scope', [...keys]);
    scheduleSearchBranchFinder();
    const scopeSettings = document.getElementById('search-space-scope-settings');
    if (scopeSettings) {
        scopeSettings.querySelector('summary').textContent = keys.size ? `Search scope · ${keys.size} workspace${keys.size === 1 ? '' : 's'}` : 'Choose search scope';
    }
}

async function runSearchSpaceQuery() {
    if (_searchSpaceBusy) return;
    const composer = document.getElementById('search-space-question');
    const draft = composer?.value || '';
    const question = draft.trim();
    const keys = selectedSearchSpaceKeys();
    const status = document.getElementById('search-space-status');
    const answer = document.getElementById('search-space-answer');
    const sources = document.getElementById('search-space-sources');
    const run = document.getElementById('btn-search-space-run');
    if (question.length < 2) {
        status.textContent = 'Enter a question to search.';
        return;
    }
    if (!keys.length) {
        status.textContent = 'Select at least one classified workspace in Search scope.';
        const scopeSettings = document.getElementById('search-space-scope-settings');
        if (scopeSettings) scopeSettings.open = true;
        return;
    }
    run.disabled = true;
    _searchSpaceBusy = true;
    document.getElementById('search-space-select-all').disabled = true;
    document.getElementById('btn-search-space-new').disabled = true;
    document.querySelectorAll('#search-space-workspaces input, #search-space-workspaces select').forEach(el => el.disabled = true);
    answer.textContent = '';
    sources.innerHTML = '';
    const epoch = ++_searchSpaceRequestEpoch;
    const needsSession = !_searchSpaceSession || [..._searchSpaceSession.workspace_keys].sort().join(',') !== [...keys].sort().join(',');
    if (needsSession) document.getElementById('search-space-transcript').replaceChildren();
    const pending = renderSearchSpacePending(question);
    composer.value = '';
    composer.disabled = true;
    status.textContent = needsSession ? 'Preparing search...' : 'Search sent. Waiting for results...';
    if (window.matchMedia('(max-width: 760px)').matches) {
        document.getElementById('search-space-scope-settings').open = false;
    }
    try {
        if (needsSession) {
            const session = await API.post('/api/search-space/sessions', {workspace_keys: keys});
            if (epoch !== _searchSpaceRequestEpoch) {
                API.del(`/api/search-space/sessions/${encodeURIComponent(session.session_id)}`).catch(() => {});
                return;
            }
            _searchSpaceSession = session;
            _searchSpaceSession.turns = [];
        }
        status.textContent = 'Search sent. Waiting for results...';
        const result = await API.post(`/api/search-space/sessions/${_searchSpaceSession.session_id}/messages`, {question});
        if (epoch !== _searchSpaceRequestEpoch) return;
        stopSearchSpacePending();
        pending.remove();
        status.textContent = result.route === 'cloud'
            ? 'Searched with GLM 5.3 Flash'
            : 'Searched locally with llama-server';
        status.textContent += ` · ${result.retrieval_mode === 'semantic+keyword' ? 'semantic + keyword' : 'keyword'}${result.notice ? ` · ${result.notice}` : ''}`;
        answer.textContent = '';
        _searchSpaceSession.turns.push(result);
        renderSearchSpaceTurn(result);
    } catch (error) {
        if (epoch !== _searchSpaceRequestEpoch) return;
        stopSearchSpacePending();
        pending.removeAttribute('aria-busy');
        pending.classList.remove('search-space-pending');
        pending.querySelector('.search-space-waiting').textContent = 'Search failed. Your question is kept below; try again.';
        composer.value = draft;
        if (error?.status === 404 || error?.status === 400 && String(error?.detail || '').includes('ended')) {
            _searchSpaceSession = null;
        }
        status.textContent = error.message || String(error);
    } finally {
        stopSearchSpacePending();
        document.getElementById('search-space-question').disabled = false;
        run.disabled = false;
        _searchSpaceBusy = false;
        document.getElementById('btn-search-space-new').disabled = false;
        document.querySelectorAll('#search-space-workspaces select').forEach(el => el.disabled = false);
        document.querySelectorAll('#search-space-workspaces input').forEach(el => {
            el.disabled = _searchSpaceWorkspaces.find(w => w.workspace_key === el.value)?.policy === 'excluded';
        });
        document.getElementById('search-space-select-all').disabled = !_searchSpaceWorkspaces.some(w => w.policy !== 'excluded');
    }
}

let _homeSearchRequestSeq = 0;

function initHomeSearch() {
    const input = document.getElementById('home-search-input');
    const resultsEl = document.getElementById('home-search-results');
    if (!input || !resultsEl) return;
    let timeout = null;
    const clearRestoredSearch = () => {
        _homeSearchRequestSeq += 1;
        input.value = '';
        resultsEl.classList.add('hidden');
        resultsEl.innerHTML = '';
    };
    clearRestoredSearch();
    window.addEventListener('pageshow', clearRestoredSearch);
    setTimeout(clearRestoredSearch, 0);

    input.addEventListener('input', () => {
        _homeSearchRequestSeq += 1;
        clearTimeout(timeout);
        timeout = setTimeout(() => performHomeSearch(), 250);
    });
    input.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
            _homeSearchRequestSeq += 1;
            input.value = '';
            resultsEl.classList.add('hidden');
            resultsEl.innerHTML = '';
        }
    });
    document.addEventListener('click', (e) => {
        if (!e.target.closest('#home-search-container')) {
            _homeSearchRequestSeq += 1;
            resultsEl.classList.add('hidden');
        }
    });
}

async function performHomeSearch() {
    const input = document.getElementById('home-search-input');
    const resultsEl = document.getElementById('home-search-results');
    const query = input.value.trim();
    const requestSeq = ++_homeSearchRequestSeq;
    if (query.length < 2) {
        resultsEl.classList.add('hidden');
        resultsEl.innerHTML = '';
        return;
    }
    try {
        const results = await API.get(`/api/search?q=${encodeURIComponent(query)}`);
        if (requestSeq !== _homeSearchRequestSeq || input.value.trim() !== query) return;
        renderSearchResults(results, query);
    } catch (e) {
        console.error('Home search error:', e);
    }
}

function renderSearchResults(results, query) {
    const resultsEl = document.getElementById('home-search-results');
    resultsEl.innerHTML = '';
    resultsEl.classList.remove('hidden');

    if (!results || results.length === 0) {
        resultsEl.innerHTML = '<div class="search-no-results">No results found</div>';
        return;
    }

    const re = new RegExp('(' + escapeRegex(query) + ')', 'gi');

    for (const r of results) {
        const item = document.createElement('div');
        item.className = 'search-result-item';

        const modeClass = r.mode === 'gemini' || r.mode === 'goose' || r.mode === 'umans' ? 'claude' : (r.mode || 'weave');
        const modeLabel = r.mode === 'claude' || r.mode === 'gemini' || r.mode === 'goose' || r.mode === 'umans' ? 'Loom' : r.mode === 'local' ? 'Braid' : r.mode === 'hermes' ? 'Hermes' : r.mode === 'dream' ? 'Dream Space' : r.mode === 'codex' ? 'Codex' : 'Weave';
        const titleHtml = escapeHtml(r.title || 'Untitled').replace(re, '<mark>$1</mark>');

        let snippetHtml = '';
        if (r.snippet && r.message_id) {
            const roleLabel = r.role === 'user' ? 'You' : r.role === 'assistant' ? 'AI' : 'Sys';
            snippetHtml = `<div class="search-result-snippet"><b>${roleLabel}:</b> ${escapeHtml(r.snippet).replace(re, '<mark>$1</mark>')}</div>`;
        }

        item.innerHTML = `
            <div class="search-result-title">
                <span class="search-result-badge ${modeClass}">${modeLabel}</span>
                ${titleHtml}
            </div>
            ${snippetHtml}
        `;

        item.addEventListener('click', async () => {
            resultsEl.classList.add('hidden');
            document.getElementById('home-search-input').value = '';
            if (r.message_id && typeof TREE !== 'undefined') {
                TREE._pendingPanToMsgId = r.message_id;
            }
            await loadConversation(r.conversation_id);
            switchView('tree');
        });

        resultsEl.appendChild(item);
    }
}
