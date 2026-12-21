/**
 * Loom - Mycelium Swarm UI (Network Graph, Narrator Overview, #seq Board, Pareto/Quota Models)
 *
 * Classic script loaded after chat.js; globals preserved.
 * Responsibilities: Workspace-scoped Mycelium Swarm panel, interactive SVG topology graph,
 *   Narrator view.json overview rendering, live #seq message board with human posting, and
 *   Pareto Frontier + Live Quota model selector matrix.
 * Depends on: State, API, showToast, escapeHtml; handleWSMessage (chat.js) routes swarm_updated events here.
 */

let _mycelialOpen = false;
let _mycelialExpanded = false;
let _mycelialTab = 'network';
let _mycelialData = null;
window._mycelialData = null;
let _mycelialModelsData = null;
let _mycelialModelsError = '';
let _mycelialModelsAll = false;
let _mycelialSelectedNode = null;
let _mycelialChannelFilter = '*';
let _mycelialRefreshJob = null;
let _mycelialRefreshConvId = null;
let _mycelialRefreshQueued = false;
let _mycelialEpoch = 0;
let _mycelialLastConvId = null;
let _mycelialSelectedSwarmId = null;
let _mycelialActionBusy = false;

function _setMycelialData(nextData) {
    _mycelialData = nextData;
    window._mycelialData = nextData;
}

function _mycelialEsc(val) {
    if (typeof escapeHtml === 'function') return escapeHtml(String(val ?? ''));
    return String(val ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
}

function _mycelialSafeToken(val, fallback = 'empty') {
    const clean = String(val || fallback).toLowerCase().replace(/[^a-z0-9_-]/g, '');
    return clean || fallback;
}

function _mycelialErrText(err, fallback) {
    const detail = err && err.detail;
    if (typeof detail === 'string' && detail.trim()) return detail.trim();
    if (detail && typeof detail === 'object') {
        try { return JSON.stringify(detail); } catch (_) {}
    }
    if (err && typeof err.message === 'string' && err.message.trim()) return err.message.trim();
    return fallback;
}

function _normMycelialDir(dir) {
    const raw = String(dir || '').trim().toLowerCase().replace(/\\/g, '/').replace(/\/+/g, '/');
    return raw.length > 1 ? raw.replace(/\/+$/, '') : raw;
}

function toggleMycelialPane(forceOpen) {
    const pane = document.getElementById('workspace-mycelial-pane');
    if (!pane) return;
    const next = typeof forceOpen === 'boolean' ? forceOpen : !_mycelialOpen;
    _mycelialOpen = next;
    pane.hidden = !next;
    const btn = document.getElementById('workspace-mycelial');
    if (btn) btn.setAttribute('aria-expanded', String(next));
    if (next) {
        if (typeof _closeAgentManager === 'function') _closeAgentManager();
        if (typeof _branchMapOpen !== 'undefined' && _branchMapOpen && typeof toggleBranchMapPane === 'function') {
            toggleBranchMapPane(false);
        }
        if (typeof isMobileDevice === 'function' && isMobileDevice()) {
            if (typeof window.closeWorkspaceLeaves === 'function') window.closeWorkspaceLeaves();
            if (typeof _workspaceGoalsOpen !== 'undefined') _workspaceGoalsOpen = false;
            if (typeof workspaceSetOpen === 'function') {
                workspaceSetOpen('left', false, false);
                workspaceSetOpen('right', false, false);
            }
        } else if (window.innerWidth < 1750 && typeof workspaceSetOpen === 'function') {
            workspaceSetOpen('right', false, false);
        }
        refreshMycelialSwarm({ includeModels: _mycelialTab === 'models' });
    }
    if (typeof syncWorkspaceLayout === 'function') syncWorkspaceLayout();
}

function setMycelialTab(tab) {
    _mycelialTab = tab || 'network';
    for (const btn of document.querySelectorAll('.mycelial-tab-btn')) {
        const active = btn.dataset.tab === _mycelialTab;
        btn.classList.toggle('active', active);
        btn.setAttribute('aria-selected', String(active));
    }
    if (_mycelialTab === 'models' && !_mycelialModelsData) {
        loadMycelialModels(_mycelialModelsAll);
    }
    renderMycelialPane();
}

async function refreshMycelialSwarm(opts = {}) {
    if (!State.currentConvId && !State.currentConv?.project_dir) {
        _setMycelialData(null);
        _mycelialModelsData = null;
        _mycelialModelsError = '';
        _mycelialLastConvId = null;
        if (_mycelialOpen) {
            _mycelialOpen = false;
            const pane = document.getElementById('workspace-mycelial-pane');
            if (pane) pane.hidden = true;
            const btn = document.getElementById('workspace-mycelial');
            if (btn) btn.setAttribute('aria-expanded', 'false');
        }
        _updateMycelialBadge();
        return null;
    }

    const reqConvId = State.currentConvId;
    if (String(reqConvId) !== String(_mycelialLastConvId) && _mycelialLastConvId !== null) {
        _setMycelialData(null);
        _mycelialModelsData = null;
        _mycelialModelsError = '';
        _mycelialSelectedNode = null;
        _mycelialSelectedSwarmId = null;
        _mycelialChannelFilter = '*';
        _updateMycelialBadge();
        if (_mycelialOpen) renderMycelialPane();
    }

    if (_mycelialRefreshJob && String(_mycelialRefreshConvId) === String(reqConvId)) {
        if (opts.force || opts.includeModels) {
            _mycelialRefreshQueued = true;
        }
        const res = await _mycelialRefreshJob;
        if (opts.includeModels && !_mycelialModelsData) {
            await loadMycelialModels(_mycelialModelsAll);
        }
        return res;
    }

    const myEpoch = ++_mycelialEpoch;
    _mycelialRefreshConvId = reqConvId;
    _mycelialRefreshQueued = false;

    const job = (async () => {
        try {
            const qs = new URLSearchParams();
            if (reqConvId) qs.set('conv_id', String(reqConvId));
            if (_mycelialSelectedSwarmId) qs.set('swarm_id', String(_mycelialSelectedSwarmId));
            const qsText = qs.toString() ? `?${qs.toString()}` : '';
            let data;
            try {
                data = await API.get(`/api/swarms${qsText}`);
            } catch (fetchErr) {
                if (_mycelialSelectedSwarmId && (fetchErr?.status === 404 || fetchErr?.status === 403)) {
                    _mycelialSelectedSwarmId = null;
                    const fallbackQs = reqConvId ? `?conv_id=${encodeURIComponent(reqConvId)}` : '';
                    data = await API.get(`/api/swarms${fallbackQs}`);
                } else {
                    throw fetchErr;
                }
            }
            if (myEpoch !== _mycelialEpoch || String(State.currentConvId) !== String(reqConvId)) {
                return null;
            }
            _setMycelialData(data);
            _mycelialLastConvId = reqConvId;
            _updateMycelialBadge();
            if (opts.includeModels || (_mycelialOpen && _mycelialTab === 'models' && !_mycelialModelsData)) {
                await loadMycelialModels(_mycelialModelsAll);
            }
            if (_mycelialOpen) renderMycelialPane();
            return data;
        } catch (err) {
            if (myEpoch === _mycelialEpoch && String(State.currentConvId) === String(reqConvId)) {
                _mycelialLastConvId = reqConvId;
            }
            console.warn('[Mycelium] Failed to refresh swarm state:', err);
            return null;
        }
    })();

    _mycelialRefreshJob = job;
    try {
        return await job;
    } finally {
        if (_mycelialRefreshJob === job) {
            _mycelialRefreshJob = null;
            _mycelialRefreshConvId = null;
            if (_mycelialRefreshQueued && String(State.currentConvId) === String(reqConvId)) {
                _mycelialRefreshQueued = false;
                refreshMycelialSwarm({ includeModels: _mycelialTab === 'models' });
            }
        }
    }
}

async function loadMycelialModels(allModels = false) {
    _mycelialModelsAll = !!allModels;
    _mycelialModelsError = '';
    const reqConvId = State.currentConvId;
    try {
        const qs = new URLSearchParams();
        if (reqConvId) qs.set('conv_id', String(reqConvId));
        if (_mycelialModelsAll) qs.set('all', 'true');
        const res = await API.get(`/api/swarms/models?${qs.toString()}`);
        if (String(State.currentConvId) !== String(reqConvId)) return;
        _mycelialModelsData = res;
        if (_mycelialOpen && _mycelialTab === 'models') renderMycelialPane();
    } catch (err) {
        if (String(State.currentConvId) !== String(reqConvId)) return;
        _mycelialModelsError = _mycelialErrText(err, 'Could not load model catalog');
        console.warn('[Mycelium] Failed to load Pareto/Quota models:', err);
        if (_mycelialOpen && _mycelialTab === 'models') renderMycelialPane();
    }
}

function _updateMycelialBadge() {
    const badge = document.getElementById('workspace-mycelial-badge');
    const btn = document.getElementById('workspace-mycelial');
    if (btn) btn.disabled = !State.currentConvId;
    if (!badge) return;
    const status = _mycelialData?.status || 'empty';
    const members = (_mycelialData && Array.isArray(_mycelialData.members)) ? _mycelialData.members : [];
    const activeMembers = members.filter(m => m.state !== 'killed');
    const nonCoordActive = activeMembers.filter(m => m.name !== 'coordinator');
    const workingCount = activeMembers.filter(m => m.state === 'working').length;
    const isIdlePlaceholder = nonCoordActive.length === 0 && workingCount === 0 && !(_mycelialData?.latest_seq > 0);
    if (
        !_mycelialData
        || status === 'empty'
        || status === 'archived'
        || (status === 'completed' && workingCount === 0)
        || activeMembers.length === 0
        || isIdlePlaceholder
    ) {
        badge.textContent = '';
        badge.classList.add('hidden');
        badge.classList.remove('is-working');
        return;
    }
    badge.textContent = workingCount > 0 ? `${workingCount}/${activeMembers.length}` : String(activeMembers.length);
    badge.classList.remove('hidden');
    badge.classList.toggle('is-working', workingCount > 0);
}

function handleSwarmWSUpdate(msg) {
    if (!msg) return;
    const currentDir = _normMycelialDir(State.currentConv?.project_dir);
    const msgDir = _normMycelialDir(msg.project_dir);
    const sameConv = msg.conversation_id != null && State.currentConvId != null
        && String(msg.conversation_id) === String(State.currentConvId);
    const sameDir = Boolean(currentDir && msgDir && currentDir === msgDir);
    const sameSwarm = Boolean(msg.swarm_id && _mycelialData?.swarm_id && _mycelialData.swarm_id === msg.swarm_id);
    if (msg.type === 'swarm_deleted' && msg.swarm_id && msg.swarm_id === _mycelialSelectedSwarmId) {
        _mycelialSelectedSwarmId = null;
    }
    if (sameConv || sameDir || sameSwarm) {
        refreshMycelialSwarm({ force: true });
    }
}
window.handleSwarmWSUpdate = handleSwarmWSUpdate;

function renderMycelialPane() {
    const pane = document.getElementById('workspace-mycelial-pane');
    if (!pane || pane.hidden) return;
    pane.classList.toggle('mycelial-expanded', _mycelialExpanded);

    const titleEl = document.getElementById('mycelial-swarm-title');
    const statusEl = document.getElementById('mycelial-swarm-status');
    const countsEl = document.getElementById('mycelial-roster-summary');
    const editTitleBtn = document.getElementById('mycelial-edit-title');
    const newSwarmBtn = document.getElementById('mycelial-new-swarm');
    const clearBtn = document.getElementById('mycelial-clear-swarm');
    const body = document.getElementById('mycelial-tab-body');
    if (!body) return;

    const data = _mycelialData || { status: 'empty', members: [], channels: [], posts: [], view: {}, graph: { nodes: [], edges: [] } };
    const members = data.members || [];
    const activeMembers = members.filter(m => m.state !== 'killed');
    const working = activeMembers.filter(m => m.state === 'working').length;
    const waiting = activeMembers.filter(m => m.state === 'waiting').length;
    const stopped = activeMembers.filter(m => m.state === 'stopped').length;
    const isArchived = data.status === 'archived';
    const isInactive = !data.swarm_id || data.status === 'empty' || isArchived;
    const swarms = Array.isArray(data.swarms) ? data.swarms : [];

    if (titleEl) {
        titleEl.textContent = data.title || (data.swarm_id ? `Swarm ${data.swarm_id.slice(-6)}` : 'Workspace Mycelium Network');
    }
    if (statusEl) {
        const st = _mycelialSafeToken(data.status || 'empty');
        statusEl.textContent = st;
        statusEl.className = `mycelial-status-pill status-${st}`;
    }
    if (editTitleBtn) editTitleBtn.hidden = isInactive;
    if (newSwarmBtn) newSwarmBtn.hidden = !data.swarm_id || data.status === 'empty';
    if (clearBtn) {
        clearBtn.hidden = isInactive;
    }
    if (countsEl) {
        countsEl.textContent = isArchived
            ? `${members.length} members (archived) \u00b7 #${data.latest_seq || 0}`
            : (activeMembers.length
                ? `${working} working \u00b7 ${waiting} waiting${stopped ? ` \u00b7 ${stopped} stopped` : ''} \u00b7 #${data.latest_seq || 0}`
                : 'No active swarm yet');
    }

    _renderMycelialSwitcher(swarms, data);

    if (_mycelialTab !== 'board') {
        body.dataset.renderedTab = _mycelialTab;
    }

    if (_mycelialTab === 'network') {
        _renderMycelialNetwork(body, data);
    } else if (_mycelialTab === 'overview') {
        _renderMycelialOverview(body, data);
    } else if (_mycelialTab === 'board') {
        _renderMycelialBoard(body, data);
    } else if (_mycelialTab === 'models') {
        _renderMycelialModels(body);
    }
}

function _formatMycelialSwarmOption(sw) {
    const label = sw.title || `Swarm ${String(sw.swarm_id || '').slice(-6)}`;
    const seq = Number(sw.latest_seq || 0);
    const posts = Number(sw.post_count || 0);
    const meta = posts ? `#${seq}` : 'empty';
    return `${label} (${sw.status}, ${meta})`;
}

function _renderMycelialSwitcher(swarms, data) {
    const bar = document.getElementById('mycelial-switcher-bar');
    const sel = document.getElementById('mycelial-swarm-select');
    const archivedActions = document.getElementById('mycelial-archived-actions');
    const backBtn = document.getElementById('mycelial-back-active');
    if (!bar || !sel) return;

    const hasArchived = swarms.some(s => s.status === 'archived');
    const showBar = swarms.length > 1 || hasArchived;
    bar.hidden = !showBar;
    if (!showBar) {
        sel.innerHTML = '';
        if (archivedActions) archivedActions.hidden = true;
        return;
    }

    const activeSwarms = swarms.filter(s => s.status !== 'archived');
    const archivedSwarms = swarms.filter(s => s.status === 'archived');
    const currentId = data.swarm_id || '';
    const optionsParts = [];
    if (!currentId) {
        optionsParts.push('<option value="">— No active swarm selected —</option>');
    }
    if (activeSwarms.length) {
        optionsParts.push(`<optgroup label="Active / Completed">${activeSwarms.map(s =>
            `<option value="${_mycelialEsc(s.swarm_id)}"${s.swarm_id === currentId ? ' selected' : ''}>${_mycelialEsc(_formatMycelialSwarmOption(s))}</option>`
        ).join('')}</optgroup>`);
    }
    if (archivedSwarms.length) {
        optionsParts.push(`<optgroup label="Archived">${archivedSwarms.map(s =>
            `<option value="${_mycelialEsc(s.swarm_id)}"${s.swarm_id === currentId ? ' selected' : ''}>${_mycelialEsc(_formatMycelialSwarmOption(s))}</option>`
        ).join('')}</optgroup>`);
    }
    sel.innerHTML = optionsParts.join('');

    const isArchived = data.status === 'archived' && Boolean(currentId);
    if (archivedActions) archivedActions.hidden = !isArchived;
    if (backBtn) backBtn.hidden = !(isArchived && activeSwarms.length > 0);
}

function _renderMycelialNetwork(host, data) {
    const graph = data.graph || { nodes: [], edges: [], clusters: [] };
    const nodes = graph.nodes || [];
    const edges = graph.edges || [];
    const channels = data.channels || [];
    const swarms = Array.isArray(data.swarms) ? data.swarms : [];
    const archivedSwarms = swarms.filter(s => s.status === 'archived');

    if (!nodes.length) {
        const archivedHtml = archivedSwarms.length
            ? `
                <div class="mycelial-archived-list">
                    <div class="mycelial-archived-list-head">
                        <h5>Archived Swarms (${archivedSwarms.length})</h5>
                        <span>Read-only snapshots preserved in this workspace</span>
                    </div>
                    ${archivedSwarms.map(sw => {
                        const title = sw.title || `Swarm ${String(sw.swarm_id || '').slice(-6)}`;
                        const posts = Number(sw.post_count || 0);
                        const membersCount = Number(sw.member_count || 0);
                        const when = sw.updated_at ? new Date(sw.updated_at * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '';
                        return `
                            <div class="mycelial-archived-item" data-swarm-id="${_mycelialEsc(sw.swarm_id)}">
                                <div class="mycelial-archived-item-info">
                                    <strong>${_mycelialEsc(title)}</strong>
                                    <span class="mycelial-archived-meta"><code>${_mycelialEsc(sw.swarm_id)}</code> \u00b7 ${posts} posts \u00b7 ${membersCount} members${when ? ` \u00b7 ${_mycelialEsc(when)}` : ''}</span>
                                </div>
                                <div class="mycelial-archived-item-actions">
                                    <button type="button" class="btn-mini" data-swarm-inspect="${_mycelialEsc(sw.swarm_id)}">Inspect</button>
                                    <button type="button" class="btn-mini" data-swarm-reopen="${_mycelialEsc(sw.swarm_id)}">Reopen</button>
                                    <button type="button" class="btn-mini" data-swarm-fork="${_mycelialEsc(sw.swarm_id)}">Fork</button>
                                    <button type="button" class="btn-mini btn-danger" data-swarm-delete="${_mycelialEsc(sw.swarm_id)}">Delete</button>
                                </div>
                            </div>
                        `;
                    }).join('')}
                </div>
            `
            : '';

        host.innerHTML = `
            <div class="mycelial-empty-state">
                <div class="mycelial-empty-icon">\u2b21</div>
                <h4>No Active Mycelium Swarm in This Workspace</h4>
                <p>Launch a multi-agent swarm from chat with <code>/swarm &lt;goal&gt;</code>, or initialize a board below to coordinate parallel workers across Claude Code, Codex, Antigravity, Goose, and Local models.</p>
                <div class="mycelial-empty-actions">
                    <button type="button" class="btn-primary btn-small" id="mycelial-init-btn">+ Initialize Workspace Swarm</button>
                    <button type="button" class="btn-secondary btn-small" id="mycelial-open-models-btn">Inspect Pareto + Quota Models</button>
                </div>
            </div>
            ${archivedHtml}
        `;
        host.querySelector('#mycelial-init-btn')?.addEventListener('click', createOrTitleMycelialSwarm);
        host.querySelector('#mycelial-open-models-btn')?.addEventListener('click', () => setMycelialTab('models'));
        host.querySelectorAll('[data-swarm-inspect]').forEach(btn => {
            btn.addEventListener('click', () => selectMycelialSwarm(btn.dataset.swarmInspect));
        });
        host.querySelectorAll('[data-swarm-reopen]').forEach(btn => {
            btn.addEventListener('click', () => reopenMycelialSwarm(btn.dataset.swarmReopen));
        });
        host.querySelectorAll('[data-swarm-fork]').forEach(btn => {
            btn.addEventListener('click', () => forkMycelialSwarm(btn.dataset.swarmFork));
        });
        host.querySelectorAll('[data-swarm-delete]').forEach(btn => {
            btn.addEventListener('click', () => deleteMycelialSwarm(btn.dataset.swarmDelete));
        });
        return;
    }

    const width = 460;
    const hub = nodes.find(node => node.id === 'coordinator') || nodes[0];
    const others = nodes.filter(node => node !== hub);
    const height = 100 + Math.ceil(others.length / 2) * 54;
    const posMap = new Map([[hub.id, { x: width / 2, y: 64, r: 18, inward: 0 }]]);
    others.forEach((node, index) => {
        const inward = index % 2 === 0 ? 1 : -1;
        posMap.set(node.id, {
            x: width / 2 - inward * 68, y: 116 + Math.floor(index / 2) * 54, r: 14, inward,
        });
    });

    const selectedId = posMap.has(_mycelialSelectedNode) ? _mycelialSelectedNode : null;
    let svgEdges = '';
    let selectedEdges = '';
    for (const edge of edges) {
        const source = posMap.get(edge.source);
        const target = posMap.get(edge.target);
        if (!source || !target || source === target) continue;
        const kind = _mycelialSafeToken(edge.kind, 'spawn');
        const bend = ({ mention: -0.38, citation: 0.38, fork: 0.65 })[kind] || 0;
        const start = _mycelialEdgePort(source, target, bend - 0.12);
        const end = _mycelialEdgePort(target, source, bend + 0.12);
        const d = `M ${start.x} ${start.y} C ${start.cx} ${start.cy} ${end.cx} ${end.cy} ${end.x} ${end.y}`;
        const related = edge.source === selectedId || edge.target === selectedId;
        const muted = selectedId && !related ? ' muted' : '';
        const path = `<path class="mycelial-edge edge-${kind}${muted}" d="${d}" marker-end="url(#mycelial-arrow-${kind})"><title>@${_mycelialEsc(edge.source)} → @${_mycelialEsc(edge.target)} · ${_mycelialEsc(kind)} ${_mycelialEsc(edge.label)}</title></path>`;
        if (related) selectedEdges += path;
        else svgEdges += path;
    }

    let svgNodes = '';
    for (const node of nodes) {
        const pt = posMap.get(node.id);
        const { r, inward } = pt;
        const isSelected = selectedId === node.id;
        const labelWidth = inward ? 132 : 240;
        const labelX = inward === 0 ? -labelWidth / 2 : inward > 0 ? -r - 9 - labelWidth : r + 9;
        const align = inward === 0 ? 'center' : inward > 0 ? 'right' : 'left';
        const shortModel = String(node.model || node.harness || '')
            .replace(/^(?:goose:openrouter:|openrouter:|goose:|gemini:|claude:|codex:|llama:)/i, '')
            .split('/')
            .pop();
        const safeState = _mycelialSafeToken(node.state, 'waiting');
        const safeRole = _mycelialSafeToken(node.role, 'worker');
        svgNodes += `
            <g class="mycelial-node state-${safeState} role-${safeRole}${isSelected ? ' selected' : ''}"
               data-node-id="${_mycelialEsc(node.id)}" transform="translate(${pt.x}, ${pt.y})" tabindex="0" role="button"
               aria-pressed="${isSelected}" aria-label="Swarm member ${_mycelialEsc(node.label)} (${_mycelialEsc(node.state)})">
                <title>${_mycelialEsc(node.label)} · ${_mycelialEsc(node.model || node.harness)}</title>
                ${node.state === 'working' ? `<circle class="mycelial-node-pulse" r="${r + 6}"></circle>` : ''}
                <circle class="mycelial-node-ring" r="${r}"></circle>
                ${node.id === 'coordinator'
                    ? '<image class="mycelial-node-icon" href="/static/exoloom/mycelium-fruiting-body.svg" x="-17" y="-17" width="34" height="34" aria-hidden="true"></image>'
                    : `<text class="mycelial-node-icon" y="4" text-anchor="middle">${_nodeGlyph(node)}</text>`}
                <foreignObject x="${labelX}" y="${inward ? -25 : -62}" width="${labelWidth}" height="${inward ? 50 : 38}">
                    <div class="mycelial-node-caption" xmlns="http://www.w3.org/1999/xhtml" style="text-align:${align}">
                        <div class="mycelial-node-title">${_mycelialEsc(node.label)}</div>
                        <div class="mycelial-node-sub">${_mycelialEsc(shortModel)}</div>
                    </div>
                </foreignObject>
            </g>
        `;
    }

    const targetNodeId = selectedId || hub.id;
    const selectedMember = (data.members || []).find(m => m.name === targetNodeId)
        || (nodes.find(n => n.id === targetNodeId) ? {
            name: targetNodeId,
            role: nodes.find(n => n.id === targetNodeId).role || 'human',
            state: nodes.find(n => n.id === targetNodeId).state || 'waiting',
            harness: nodes.find(n => n.id === targetNodeId).harness || 'browser',
            model: nodes.find(n => n.id === targetNodeId).model || 'human',
            workspace_mode: 'inherit',
            channels: ['main'],
            brief: '',
        } : (data.members || [])[0]);
    const channelPills = channels.map(ch =>
        `<span class="mycelial-channel-chip" title="${_mycelialEsc(ch.topic || '')}">#${_mycelialEsc(ch.channel)} <small>(${(ch.subscribers || []).includes('*') ? 'all' : (ch.subscribers || []).length})</small></span>`
    ).join('');
    const connectionsOpen = host.querySelector('.mycelial-connections')?.open;

    host.innerHTML = `
        <div class="mycelial-network-wrap">
            <div class="mycelial-graph-stage">
                <svg id="mycelial-graph-svg" viewBox="0 0 ${width} ${height}" preserveAspectRatio="xMidYMid meet" aria-label="Mycelium Swarm topology graph">
                    <defs>
                        <marker id="mycelial-arrow-spawn" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse">
                            <path d="M 0 1 L 10 5 L 0 9 z" fill="rgba(160, 174, 192, 0.5)"/>
                        </marker>
                        <marker id="mycelial-arrow-mention" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                            <path d="M 0 1 L 10 5 L 0 9 z" fill="#00f5d4"/>
                        </marker>
                        <marker id="mycelial-arrow-citation" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                            <path d="M 0 1 L 10 5 L 0 9 z" fill="#c084fc"/>
                        </marker>
                        <marker id="mycelial-arrow-fork" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                            <path d="M 0 1 L 10 5 L 0 9 z" fill="#fbbf24"/>
                        </marker>
                    </defs>
                    <g class="mycelial-edges-layer">${svgEdges}${selectedEdges}</g>
                    <g class="mycelial-nodes-layer">${svgNodes}</g>
                </svg>
                <div class="mycelial-graph-legend">
                    <span><i class="dot state-working"></i> working</span>
                    <span><i class="dot state-waiting"></i> waiting</span>
                    <span><i class="dot state-stopped"></i> stopped</span>
                    <span><i class="line-mention"></i> @mention</span>
                    <span><i class="line-citation"></i> #seq ref</span>
                </div>
            </div>
            <div class="mycelial-channels-bar">
                <strong>Channels:</strong> ${channelPills || '<span class="mycelial-channel-chip">#main</span>'}
            </div>
            ${selectedMember ? _renderMemberInspector(selectedMember, data) : ''}
        </div>
    `;

    host.querySelectorAll('.mycelial-node').forEach(el => {
        const selectNode = (restoreFocus) => {
            _mycelialSelectedNode = el.dataset.nodeId;
            renderMycelialPane();
            if (restoreFocus) {
                const nextEl = host.querySelector(`.mycelial-node[data-node-id="${CSS.escape(_mycelialSelectedNode)}"]`);
                nextEl?.focus();
            }
        };
        el.addEventListener('click', () => selectNode(false));
        el.addEventListener('keydown', ev => {
            if (ev.key === 'Enter' || ev.key === ' ') {
                ev.preventDefault();
                selectNode(true);
            }
        });
    });

    const connections = host.querySelector('.mycelial-connections');
    if (connectionsOpen && connections) connections.open = true;

    host.querySelector('#mycelial-inspector-mention')?.addEventListener('click', ev => {
        const name = ev.currentTarget.dataset.member;
        setMycelialTab('board');
        const input = document.getElementById('mycelial-post-input');
        if (input) {
            input.value = `@${name} ` + input.value;
            input.focus();
        }
    });
    host.querySelector('#mycelial-inspector-kill')?.addEventListener('click', ev => {
        killMycelialMember(ev.currentTarget.dataset.member);
    });
}

// End curves at the rings and keep their control points in the central aisle.
function _mycelialEdgePort(node, peer, bend) {
    const angle = node.inward
        ? (node.inward > 0 ? 0 : Math.PI) + node.inward * bend
        : Math.atan2(peer.y - node.y, peer.x - node.x) + bend;
    const dx = Math.cos(angle);
    const dy = Math.sin(angle);
    return {
        x: node.x + dx * (node.r + 2), y: node.y + dy * (node.r + 2),
        cx: node.x + dx * (node.r + 48), cy: node.y + dy * (node.r + 48),
    };
}

function _nodeGlyph(node) {
    if (node.role === 'narrator') return '📖';
    if (node.role === 'monitor') return '⏱';
    if (node.role === 'verifier') return '✔';
    if (node.role === 'human') return '👤';
    return '⚙';
}

function _renderMemberInspector(member, data) {
    const nowText = (data.view?.now || {})[member.name] || member.state;
    const connections = (data.graph?.edges || []).filter(edge =>
        edge.source !== edge.target && (edge.source === member.name || edge.target === member.name));
    const isArchived = data.status === 'archived';
    const canKill = !isArchived && member.name !== 'coordinator' && member.role !== 'human' && member.state !== 'killed';
    const safeState = _mycelialSafeToken(member.state, 'waiting');
    return `
        <div class="mycelial-inspector-card" data-member="${_mycelialEsc(member.name)}">
            <div class="mycelial-inspector-head">
                <div>
                    <strong>@${_mycelialEsc(member.name)}</strong>
                    <span class="mycelial-role-badge">${_mycelialEsc(member.role)}</span>
                    <span class="mycelial-status-pill status-${safeState}">${_mycelialEsc(member.state)}</span>
                </div>
                ${isArchived ? '' : `<div class="mycelial-inspector-actions">
                    <button type="button" class="btn-mini" id="mycelial-inspector-mention" data-member="${_mycelialEsc(member.name)}">@Mention on Board</button>
                    ${canKill ? `<button type="button" class="btn-mini btn-danger" id="mycelial-inspector-kill" data-member="${_mycelialEsc(member.name)}">Kill Worker</button>` : ''}
                </div>`}
            </div>
            <div class="mycelial-inspector-meta">
                <span><strong>Harness:</strong> <code>${_mycelialEsc(member.harness || 'default')}</code></span>
                <span><strong>Model:</strong> <code>${_mycelialEsc(member.model || 'inherited')}</code></span>
                <span><strong>Workspace:</strong> <code>${_mycelialEsc(member.workspace_mode || 'inherit')}</code></span>
                <span><strong>Channels:</strong> ${_mycelialEsc((member.channels || ['main']).map(c => '#' + c).join(', '))}</span>
            </div>
            <div class="mycelial-inspector-now"><strong>Now:</strong> ${_mycelialEsc(nowText)}</div>
            ${connections.length ? `<details class="mycelial-connections"><summary>Connections (${connections.length})</summary>
                <ul>${connections.map(edge => `<li>@${_mycelialEsc(edge.source)} → @${_mycelialEsc(edge.target)} · ${_mycelialEsc(edge.kind)} ${_mycelialEsc(edge.label)}</li>`).join('')}</ul></details>` : ''}
            ${member.brief ? `<details class="mycelial-inspector-brief"><summary>Assignment Brief</summary><pre>${_mycelialEsc(member.brief)}</pre></details>` : ''}
        </div>
    `;
}

function _renderMycelialOverview(host, data) {
    const view = data.view || {};
    const rawPct = Number(view.overall_progress);
    const pct = Number.isFinite(rawPct) ? Math.round(Math.max(0, Math.min(1, rawPct)) * 100) : 0;
    const workstreams = Array.isArray(view.workstreams) ? view.workstreams : [];
    const attention = Array.isArray(view.attention) ? view.attention : [];
    const reel = Array.isArray(view.reel) ? view.reel : [];
    const nowMap = (view.now && typeof view.now === 'object') ? view.now : {};

    const attentionHtml = attention.length
        ? `<div class="mycelial-overview-section">
            <h4>Needs Attention</h4>
            <div class="mycelial-attention-cards">
                ${attention.map(item => `
                    <div class="mycelial-attention-card level-${_mycelialSafeToken(item.level, 'info')}">
                        <strong>${_mycelialEsc(item.title || 'Notice')}</strong>
                        <p>${_mycelialEsc(item.detail || '')}</p>
                    </div>
                `).join('')}
            </div>
           </div>`
        : '';

    const wsHtml = workstreams.length
        ? workstreams.map(ws => {
            const rawWpct = Number(ws.progress);
            const wpct = Number.isFinite(rawWpct) ? Math.round(Math.max(0, Math.min(1, rawWpct)) * 100) : 0;
            const refs = (Array.isArray(ws.refs) ? ws.refs : [])
                .filter(r => Number.isFinite(Number(r)))
                .map(r => `<button type="button" class="mycelial-seq-link" data-seq="${Number(r)}">#${Number(r)}</button>`)
                .join(' ');
            return `
                <div class="mycelial-workstream-card state-${_mycelialSafeToken(ws.state, 'active')}">
                    <div class="mycelial-ws-top">
                        <strong>${_mycelialEsc(ws.title || ws.id)}</strong>
                        <span class="mycelial-ws-meta">@${_mycelialEsc(ws.owner || 'worker')} \u00b7 #${_mycelialEsc(ws.channel || 'main')} \u00b7 ${_mycelialEsc(ws.state || 'active')} (${wpct}%)</span>
                    </div>
                    <div class="mycelial-progress-track"><div class="mycelial-progress-fill" style="width:${wpct}%"></div></div>
                    <p class="mycelial-ws-summary">${_mycelialEsc(ws.summary || '')} ${refs}</p>
                </div>
            `;
        }).join('')
        : '<p class="mycelial-muted">Workstreams appear here automatically as workers are added and the narrator synthesizes board updates.</p>';

    const nowEntries = Object.entries(nowMap);
    const nowHtml = nowEntries.length
        ? `<div class="mycelial-now-grid">
            ${nowEntries.map(([name, status]) => `
                <div class="mycelial-now-item">
                    <span class="mycelial-now-agent">@${_mycelialEsc(name)}</span>
                    <span class="mycelial-now-text">${_mycelialEsc(status)}</span>
                </div>
            `).join('')}
           </div>`
        : '<p class="mycelial-muted">No live agent activity yet.</p>';

    const reelHtml = reel.length
        ? `<ul class="mycelial-reel-list">
            ${reel.map(item => `
                <li>
                    <button type="button" class="mycelial-seq-link" data-seq="${Number(item.seq) || 0}">#${Number(item.seq) || 0}</button>
                    <strong>@${_mycelialEsc(item.by)}</strong>: ${_mycelialEsc(item.headline)}
                </li>
            `).join('')}
           </ul>`
        : '<p class="mycelial-muted">No board highlights yet.</p>';

    host.innerHTML = `
        <div class="mycelial-overview-wrap">
            <div class="mycelial-goal-banner">
                <div class="mycelial-goal-head">
                    <span class="mycelial-phase-badge">${_mycelialEsc(view.phase || 'orienting')}</span>
                    <strong>${_mycelialEsc(view.goal || data.title || 'Workspace Mycelium Swarm')}</strong>
                    <span class="mycelial-goal-pct">${pct}%</span>
                </div>
                <div class="mycelial-progress-track"><div class="mycelial-progress-fill" style="width:${pct}%"></div></div>
                <p class="mycelial-running-summary">${_mycelialEsc(view.running_summary || 'No summary generated yet.')}</p>
            </div>
            ${attentionHtml}
            <div class="mycelial-overview-section">
                <h4>Workstreams</h4>
                <div class="mycelial-workstreams-list">${wsHtml}</div>
            </div>
            <div class="mycelial-overview-section">
                <h4>Live Agent Status (Now)</h4>
                ${nowHtml}
            </div>
            <div class="mycelial-overview-section">
                <h4>Recent Board Reel</h4>
                ${reelHtml}
            </div>
        </div>
    `;

    host.querySelectorAll('.mycelial-seq-link').forEach(btn => {
        btn.addEventListener('click', () => {
            const targetSeq = Number(btn.dataset.seq);
            _mycelialChannelFilter = '*';
            setMycelialTab('board');
            requestAnimationFrame(() => {
                const postEl = document.querySelector(`.mycelial-post-card[data-seq="${targetSeq}"]`);
                if (postEl) {
                    postEl.scrollIntoView({ behavior: 'smooth', block: 'center' });
                    postEl.classList.add('mycelial-post-highlight');
                    setTimeout(() => postEl.classList.remove('mycelial-post-highlight'), 1800);
                }
            });
        });
    });
}

function _bindMycelialBoardFeedEvents(host) {
    host.querySelectorAll('.mycelial-ch-filter').forEach(btn => {
        btn.addEventListener('click', () => {
            const nextCh = btn.dataset.ch || '*';
            _mycelialChannelFilter = nextCh;
            renderMycelialPane();
            const restored = host.querySelector(`.mycelial-ch-filter[data-ch="${CSS.escape(nextCh)}"]`);
            restored?.focus();
        });
    });

    host.querySelectorAll('.mycelial-seq-inline').forEach(btn => {
        btn.addEventListener('click', () => {
            const seq = Number(btn.dataset.seq);
            const target = host.querySelector(`.mycelial-post-card[data-seq="${seq}"]`);
            if (target) {
                target.scrollIntoView({ behavior: 'smooth', block: 'center' });
                target.classList.add('mycelial-post-highlight');
                setTimeout(() => target.classList.remove('mycelial-post-highlight'), 1800);
            }
        });
    });
}

function _renderMycelialBoard(host, data) {
    const posts = Array.isArray(data.posts) ? data.posts : [];
    const channels = (Array.isArray(data.channels) && data.channels.length)
        ? data.channels
        : [{ channel: 'main', topic: 'Main coordination board' }];
    if (_mycelialChannelFilter !== '*' && !channels.some(c => c.channel === _mycelialChannelFilter)) {
        _mycelialChannelFilter = '*';
    }
    const filteredPosts = _mycelialChannelFilter === '*'
        ? posts
        : posts.filter(p => p.channel === _mycelialChannelFilter);

    const filterBtns = [
        `<button type="button" class="mycelial-ch-filter${_mycelialChannelFilter === '*' ? ' active' : ''}" data-ch="*">All (${posts.length})</button>`,
        ...channels.map(c => {
            const cnt = posts.filter(p => p.channel === c.channel).length;
            return `<button type="button" class="mycelial-ch-filter${_mycelialChannelFilter === c.channel ? ' active' : ''}" data-ch="${_mycelialEsc(c.channel)}">#${_mycelialEsc(c.channel)} (${cnt})</button>`;
        }),
    ].join('');

    const maxSeq = Math.max(Number(data.latest_seq || 0), ...posts.map(p => Number(p.seq || 0)), 0);
    const postsHtml = filteredPosts.length
        ? filteredPosts.map(p => {
            const formattedBody = _mycelialEsc(p.text)
                .replace(/(?<![A-Za-z0-9_&/#])#([1-9]\d{0,4})(?![A-Za-z0-9_])/g, (full, digits) => {
                    const num = Number(digits);
                    if (num >= 1 && (maxSeq === 0 || num <= maxSeq)) {
                        return `<button type="button" class="mycelial-seq-inline" data-seq="${num}">#${num}</button>`;
                    }
                    return full;
                })
                .replace(/(?<![A-Za-z0-9_.-])@(#?[A-Za-z0-9_][A-Za-z0-9_-]*)/g, '<span class="mycelial-mention-pill">@$1</span>');
            const timeStr = p.created_at ? new Date(p.created_at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '';
            return `
                <article class="mycelial-post-card kind-${_mycelialSafeToken(p.kind, 'post')}" data-seq="${Number(p.seq)}">
                    <header class="mycelial-post-head">
                        <span class="mycelial-post-seq">#${Number(p.seq)}</span>
                        <strong class="mycelial-post-sender">@${_mycelialEsc(p.sender)}</strong>
                        <span class="mycelial-post-channel">#${_mycelialEsc(p.channel)}</span>
                        <time class="mycelial-post-time">${_mycelialEsc(timeStr)}</time>
                    </header>
                    <div class="mycelial-post-body">${formattedBody}</div>
                </article>
            `;
        }).join('')
        : '<p class="mycelial-muted">No messages on this channel yet. Post below to start or steer the swarm.</p>';

    const isArchived = data.status === 'archived';
    const existingWrap = host.dataset.renderedTab === 'board' ? host.querySelector('.mycelial-board-wrap') : null;
    const existingIsArchived = existingWrap ? !existingWrap.querySelector('#mycelial-board-form') : null;
    if (existingWrap && existingIsArchived === isArchived) {
        const filtersEl = existingWrap.querySelector('.mycelial-board-filters');
        const feedEl = existingWrap.querySelector('#mycelial-board-feed');
        const channelSel = existingWrap.querySelector('#mycelial-post-channel');
        const wasNearBottom = feedEl ? (feedEl.scrollHeight - feedEl.scrollTop - feedEl.clientHeight < 48) : true;
        const prevScrollTop = feedEl ? feedEl.scrollTop : 0;
        const prevSelectedChannel = channelSel?.value
            || (_mycelialChannelFilter !== '*' ? _mycelialChannelFilter : 'main');

        if (filtersEl) filtersEl.innerHTML = filterBtns;
        if (feedEl) {
            feedEl.innerHTML = postsHtml;
            if (wasNearBottom) {
                feedEl.scrollTop = feedEl.scrollHeight;
            } else {
                feedEl.scrollTop = prevScrollTop;
            }
        }
        if (channelSel) {
            channelSel.innerHTML = channels.map(c =>
                `<option value="${_mycelialEsc(c.channel)}"${prevSelectedChannel === c.channel ? ' selected' : ''}>#${_mycelialEsc(c.channel)}</option>`
            ).join('');
        }
        _bindMycelialBoardFeedEvents(host);
        return;
    }

    const channelOptions = channels.map(c =>
        `<option value="${_mycelialEsc(c.channel)}"${_mycelialChannelFilter === c.channel ? ' selected' : ''}>#${_mycelialEsc(c.channel)}</option>`
    ).join('');

    const footerHtml = isArchived
        ? `<div class="mycelial-board-readonly">
                <span>This swarm is archived and read-only.</span>
                <div class="mycelial-archived-item-actions">
                    <button type="button" class="btn-mini" id="mycelial-board-reopen">Reopen</button>
                    <button type="button" class="btn-mini" id="mycelial-board-fork">Fork New</button>
                </div>
           </div>`
        : `<form class="mycelial-board-composer" id="mycelial-board-form">
                <div class="mycelial-composer-row">
                    <select id="mycelial-post-channel" aria-label="Target channel">${channelOptions}</select>
                    <input type="text" id="mycelial-post-input" placeholder="Post to board (e.g. @coordinator prioritize tests, or @narrator user feedback: ...)" autocomplete="off" required>
                    <button type="submit" class="btn-primary btn-small" id="mycelial-post-send">Post</button>
                </div>
            </form>`;

    host.dataset.renderedTab = 'board';
    host.innerHTML = `
        <div class="mycelial-board-wrap">
            <div class="mycelial-board-filters">${filterBtns}</div>
            <div class="mycelial-board-feed" id="mycelial-board-feed" role="log" aria-live="polite">${postsHtml}</div>
            ${footerHtml}
        </div>
    `;

    _bindMycelialBoardFeedEvents(host);
    host.querySelector('#mycelial-board-form')?.addEventListener('submit', submitMycelialPost);
    host.querySelector('#mycelial-board-reopen')?.addEventListener('click', () => reopenMycelialSwarm(data.swarm_id));
    host.querySelector('#mycelial-board-fork')?.addEventListener('click', () => forkMycelialSwarm(data.swarm_id));
}

function _mycelialParetoBadge(m) {
    const rawStatus = String(m?.pareto_status || '').toLowerCase();
    const benchSuffix = m?.benchmark_id ? ` (${m.benchmark_id})` : '';
    if (rawStatus === 'frontier') {
        return `<span class="mycelial-pareto-badge frontier" data-pareto-status="frontier" title="Pareto frontier${_mycelialEsc(benchSuffix)}">\u2605 Frontier</span>`;
    }
    if (rawStatus === 'dent') {
        return `<span class="mycelial-pareto-badge dent" data-pareto-status="dent" title="Pareto dent (near-frontier value)${_mycelialEsc(benchSuffix)}">\u25c7 Dent</span>`;
    }
    if (rawStatus === 'dominated') {
        return `<span class="mycelial-pareto-badge dominated" data-pareto-status="dominated" title="Measured on Pareto leaderboard (off-frontier)${_mycelialEsc(benchSuffix)}">Scored</span>`;
    }
    if (rawStatus === 'local') {
        return '<span class="mycelial-pareto-badge local" data-pareto-status="local" title="Local hardware route (unranked on remote leaderboard)">Local</span>';
    }
    if (rawStatus === 'curated') {
        return `<span class="mycelial-pareto-badge curated" data-pareto-status="curated" title="Curated Pareto pick${_mycelialEsc(benchSuffix)}">\u2726 Curated</span>`;
    }
    if (rawStatus === 'standard') {
        if (m?.benchmarked || m?.aa_score != null) {
            return `<span class="mycelial-pareto-badge dominated" data-pareto-status="dominated" title="Measured on Pareto leaderboard${_mycelialEsc(benchSuffix)}">Scored</span>`;
        }
        return '<span class="mycelial-pareto-badge standard" data-pareto-status="standard">Standard</span>';
    }
    if (rawStatus !== 'unranked' && (m?.benchmarked || m?.aa_score != null)) {
        return `<span class="mycelial-pareto-badge dominated" data-pareto-status="dominated" title="Measured on Pareto leaderboard${_mycelialEsc(benchSuffix)}">Scored</span>`;
    }
    return '<span class="mycelial-pareto-badge unranked" data-pareto-status="unranked" title="No matching row on live Pareto leaderboard">Unranked</span>';
}

function _mycelialFiniteNum(val) {
    if (val === null || val === undefined || val === '') return null;
    const num = Number(val);
    return Number.isFinite(num) ? num : null;
}

function _mycelialFormatMetrics(m, opts = {}) {
    const parts = [];
    const aaNum = _mycelialFiniteNum(m?.aa_score);
    const costNum = _mycelialFiniteNum(m?.cost_per_m);
    if (opts.includeEffort && m?.effort && (aaNum !== null || costNum !== null)) {
        parts.push(String(m.effort));
    }
    if (aaNum !== null) {
        parts.push(`AA ${Number.isInteger(aaNum) ? aaNum : aaNum.toFixed(1)}`);
    }
    if (costNum !== null) {
        parts.push(`$${costNum.toFixed(2)}/M`);
    }
    if (opts.includeQuota && m?.quota?.summary) {
        parts.push(m.quota.summary);
    }
    if (parts.length) return parts.join(' \u00b7 ');
    return opts.emptyFallback ?? '';
}

function _renderMycelialModels(host) {
    if (!_mycelialModelsData) {
        if (_mycelialModelsError) {
            host.innerHTML = `
                <div class="mycelial-empty-state">
                    <p class="mycelial-muted">${_mycelialEsc(_mycelialModelsError)}</p>
                    <button type="button" class="btn-secondary btn-small" id="mycelial-models-retry">Retry</button>
                </div>
            `;
            host.querySelector('#mycelial-models-retry')?.addEventListener('click', () => loadMycelialModels(_mycelialModelsAll));
            return;
        }
        host.innerHTML = '<p class="mycelial-muted">Loading Pareto Frontier + Live Quota catalog\u2026</p>';
        return;
    }
    const models = _mycelialModelsData.models || [];
    const recs = _mycelialModelsData.tier_recommendations || {};
    const modelsById = new Map(models.map(m => [m.model, m]));

    const recMetaHtml = (selector) => {
        const entry = selector ? modelsById.get(selector) : null;
        const text = entry ? _mycelialFormatMetrics(entry, { includeQuota: true }) : '';
        return text ? `<span class="mycelial-rec-meta">${_mycelialEsc(text)}</span>` : '';
    };

    const rowsHtml = models.map(m => {
        const pBadge = _mycelialParetoBadge(m);
        const qStatus = _mycelialSafeToken(m.quota?.status || 'ok', 'ok');
        const qBadge = `<span class="mycelial-quota-badge quota-${qStatus}">${_mycelialEsc(m.quota?.summary || qStatus)}</span>`;
        const metricsText = _mycelialFormatMetrics(m, {
            includeEffort: true,
            emptyFallback: String(m?.pareto_status || '').toLowerCase() === 'local' ? 'Local hardware' : '\u2014',
        });
        const rowDim = qStatus === 'exhausted' || qStatus === 'unavailable' || qStatus === 'restricted';
        const tierHtml = m.is_grinder
            ? `<span class="mycelial-pareto-badge grinder">Grinder</span> <code>${_mycelialEsc(m.tier)}</code>`
            : `<code>${_mycelialEsc(m.tier)}</code>`;
        const cautionHtml = [
            m.caution ? `<div class="mycelial-model-caution">\u26a0 ${_mycelialEsc(m.caution)}</div>` : '',
            m.note ? `<div class="mycelial-model-note">${_mycelialEsc(m.note)}</div>` : '',
        ].join('');
        return `
            <tr class="${rowDim ? 'quota-exhausted-row' : ''}">
                <td><code>${_mycelialEsc(m.model)}</code><div class="mycelial-model-sub">${_mycelialEsc(m.label)}</div>${cautionHtml}</td>
                <td><code>${_mycelialEsc(m.harness)}</code></td>
                <td>${pBadge}</td>
                <td>${_mycelialEsc(metricsText)}</td>
                <td>${qBadge}</td>
                <td>${tierHtml}</td>
            </tr>
        `;
    }).join('');

    const totalAvail = _mycelialModelsData.total_available ?? models.length;
    const totalCatalog = _mycelialModelsData.total_catalog ?? Math.max(models.length, totalAvail);
    const countSummary = _mycelialModelsAll
        ? `Showing ${models.length} of ${totalCatalog} catalog models (${totalAvail} launchable)`
        : `Showing ${models.length} of ${totalAvail} launchable models`;
    host.innerHTML = `
        <div class="mycelial-models-wrap">
            <div class="mycelial-tier-recs">
                <div class="mycelial-rec-card">
                    <span>Heavy Hitters (Author / Coord)</span>
                    <code>${_mycelialEsc(recs.heavy_author || 'auto')}</code>
                    ${recMetaHtml(recs.heavy_author)}
                </div>
                <div class="mycelial-rec-card">
                    <span>Mid-Tier Workhorses (Author / Verifier)</span>
                    <code>${_mycelialEsc(recs.bounded_author_or_verifier || 'auto')}</code>
                    ${recMetaHtml(recs.bounded_author_or_verifier)}
                </div>
                <div class="mycelial-rec-card">
                    <span>Grinders (Usage-Balanced)</span>
                    <code>${_mycelialEsc(recs.grinder || recs.monitor_or_narrator || 'auto')}</code>
                    ${recMetaHtml(recs.grinder || recs.monitor_or_narrator)}
                </div>
                <div class="mycelial-rec-card">
                    <span>Monitor &amp; Narrator (Fast/Low-Cost)</span>
                    <code>${_mycelialEsc(recs.monitor_or_narrator || 'auto')}</code>
                    ${recMetaHtml(recs.monitor_or_narrator)}
                </div>
            </div>
            <div class="mycelial-models-toolbar">
                <span>${countSummary}</span>
                <label class="mycelial-models-toggle">
                    <input type="checkbox" id="mycelial-models-all-toggle" ${_mycelialModelsAll ? 'checked' : ''}>
                    Show all catalog models
                </label>
            </div>
            <div class="mycelial-models-table-scroll">
                <table class="mycelial-models-table">
                    <thead>
                        <tr>
                            <th>Model</th>
                            <th>Harness</th>
                            <th>Pareto</th>
                            <th>Intelligence / Cost</th>
                            <th>Live Quota</th>
                            <th>Role Tier</th>
                        </tr>
                    </thead>
                    <tbody>${rowsHtml}</tbody>
                </table>
            </div>
        </div>
    `;

    host.querySelector('#mycelial-models-all-toggle')?.addEventListener('change', ev => {
        loadMycelialModels(ev.target.checked);
    });
}

async function submitMycelialPost(event) {
    event.preventDefault();
    if (!State.currentConvId) return;
    const input = document.getElementById('mycelial-post-input');
    const channelSel = document.getElementById('mycelial-post-channel');
    const sendBtn = document.getElementById('mycelial-post-send');
    if (!input || !input.value.trim()) return;
    const text = input.value.trim();
    const channel = channelSel?.value || 'main';
    if (sendBtn) sendBtn.disabled = true;
    try {
        await API.post('/api/swarms/post', {
            conv_id: State.currentConvId,
            text,
            channel,
            sender: 'user',
            kind: 'feedback',
        });
        const liveInput = document.getElementById('mycelial-post-input');
        if (liveInput && liveInput.value.trim() === text) liveInput.value = '';
        await refreshMycelialSwarm({ force: true });
        if (typeof showToast === 'function') showToast(`Posted to #${channel}`);
    } catch (err) {
        if (typeof showToast === 'function') showToast(_mycelialErrText(err, 'Failed to post to board'), 'error');
    } finally {
        const liveBtn = document.getElementById('mycelial-post-send');
        if (liveBtn) liveBtn.disabled = false;
    }
}

async function createOrTitleMycelialSwarm() {
    if (!State.currentConvId || _mycelialActionBusy) return;
    const currentTitle = _mycelialData?.title || State.currentConv?.title || 'Workspace Swarm';
    const nextTitle = window.prompt('Name this workspace Mycelium Swarm:', currentTitle);
    if (!nextTitle || !nextTitle.trim()) return;
    _mycelialActionBusy = true;
    try {
        await API.post('/api/swarms/action', {
            action: 'title',
            conv_id: State.currentConvId,
            title: nextTitle.trim(),
            caller: 'user',
        });
        await refreshMycelialSwarm({ force: true });
    } catch (err) {
        if (typeof showToast === 'function') showToast(_mycelialErrText(err, 'Could not update swarm title'), 'error');
    } finally {
        _mycelialActionBusy = false;
    }
}

// Archive/reset refuse while worker workspaces hold unlanded work. Show the
// server's explanation and retry with force only after explicit confirmation.
async function _mycelialTeardownAction(body) {
    try {
        return await API.post('/api/swarms/action', body);
    } catch (err) {
        const text = _mycelialErrText(err, '');
        if (!/unlanded|uncommitted/i.test(text)) throw err;
        if (!window.confirm(`${text}\n\nDiscard that work and continue?`)) throw err;
        return await API.post('/api/swarms/action', { ...body, force: true });
    }
}

async function resetMycelialSwarm() {
    if (!State.currentConvId || _mycelialActionBusy) return;
    _mycelialActionBusy = true;
    try {
        await _mycelialTeardownAction({
            action: 'reset',
            conv_id: State.currentConvId,
            title: '',
            caller: 'user',
        });
        _mycelialSelectedNode = null;
        _mycelialSelectedSwarmId = null;
        _mycelialChannelFilter = '*';
        await refreshMycelialSwarm({ force: true });
        if (typeof showToast === 'function') showToast('Started a fresh workspace swarm');
    } catch (err) {
        if (typeof showToast === 'function') showToast(_mycelialErrText(err, 'Could not reset swarm'), 'error');
    } finally {
        _mycelialActionBusy = false;
    }
}

async function clearMycelialSwarm() {
    if (!State.currentConvId || _mycelialActionBusy) return;
    _mycelialActionBusy = true;
    try {
        await _mycelialTeardownAction({
            action: 'archive',
            conv_id: State.currentConvId,
            swarm_id: _mycelialData?.swarm_id || undefined,
            caller: 'user',
        });
        _mycelialSelectedNode = null;
        _mycelialSelectedSwarmId = null;
        _mycelialChannelFilter = '*';
        await refreshMycelialSwarm({ force: true });
        if (typeof showToast === 'function') showToast('Archived workspace swarm');
    } catch (err) {
        if (typeof showToast === 'function') showToast(_mycelialErrText(err, 'Could not archive swarm'), 'error');
    } finally {
        _mycelialActionBusy = false;
    }
}

async function selectMycelialSwarm(swarmId) {
    _mycelialSelectedSwarmId = swarmId ? String(swarmId) : null;
    _mycelialSelectedNode = null;
    _mycelialChannelFilter = '*';
    await refreshMycelialSwarm({ force: true });
}

async function reopenMycelialSwarm(swarmId) {
    const targetId = swarmId || _mycelialData?.swarm_id;
    if (!targetId || !State.currentConvId || _mycelialActionBusy) return;
    _mycelialActionBusy = true;
    try {
        const res = await API.post('/api/swarms/action', {
            action: 'reopen',
            conv_id: State.currentConvId,
            swarm_id: targetId,
            caller: 'user',
        });
        _mycelialSelectedSwarmId = res?.swarm_id || targetId;
        _mycelialSelectedNode = null;
        await refreshMycelialSwarm({ force: true });
        if (typeof showToast === 'function') showToast('Reopened archived swarm');
    } catch (err) {
        if (typeof showToast === 'function') showToast(_mycelialErrText(err, 'Could not reopen swarm'), 'error');
    } finally {
        _mycelialActionBusy = false;
    }
}

async function forkMycelialSwarm(swarmId) {
    const targetId = swarmId || _mycelialData?.swarm_id;
    if (!targetId || !State.currentConvId || _mycelialActionBusy) return;
    _mycelialActionBusy = true;
    try {
        const res = await API.post('/api/swarms/action', {
            action: 'fork',
            conv_id: State.currentConvId,
            swarm_id: targetId,
            caller: 'user',
        });
        _mycelialSelectedSwarmId = res?.swarm_id || null;
        _mycelialSelectedNode = null;
        _mycelialChannelFilter = '*';
        await refreshMycelialSwarm({ force: true });
        if (typeof showToast === 'function') showToast('Started new swarm from archive');
    } catch (err) {
        if (typeof showToast === 'function') showToast(_mycelialErrText(err, 'Could not fork swarm'), 'error');
    } finally {
        _mycelialActionBusy = false;
    }
}

async function deleteMycelialSwarm(swarmId) {
    const targetId = swarmId || _mycelialData?.swarm_id;
    if (!targetId || !State.currentConvId || _mycelialActionBusy) return;
    if (!window.confirm('Permanently delete this archived swarm and its board history? This cannot be undone.')) {
        return;
    }
    _mycelialActionBusy = true;
    try {
        await API.post('/api/swarms/action', {
            action: 'delete',
            conv_id: State.currentConvId,
            swarm_id: targetId,
            caller: 'user',
        });
        if (_mycelialSelectedSwarmId === targetId) {
            _mycelialSelectedSwarmId = null;
        }
        _mycelialSelectedNode = null;
        await refreshMycelialSwarm({ force: true });
        if (typeof showToast === 'function') showToast('Deleted archived swarm permanently');
    } catch (err) {
        if (typeof showToast === 'function') showToast(_mycelialErrText(err, 'Could not delete swarm'), 'error');
    } finally {
        _mycelialActionBusy = false;
    }
}

async function killMycelialMember(memberName) {
    if (!memberName || !State.currentConvId || _mycelialActionBusy) return;
    _mycelialActionBusy = true;
    try {
        await API.post('/api/swarms/action', {
            action: 'kill',
            conv_id: State.currentConvId,
            name: memberName,
            caller: 'user',
        });
        await refreshMycelialSwarm({ force: true });
        if (typeof showToast === 'function') showToast(`Killed worker @${memberName}`);
    } catch (err) {
        if (typeof showToast === 'function') showToast(_mycelialErrText(err, 'Could not kill worker'), 'error');
    } finally {
        _mycelialActionBusy = false;
    }
}

function initMycelialUI() {
    document.getElementById('workspace-mycelial')?.addEventListener('click', () => toggleMycelialPane());
    document.getElementById('agent-open-mycelial')?.addEventListener('click', () => toggleMycelialPane(true));
    document.getElementById('mycelial-close')?.addEventListener('click', () => toggleMycelialPane(false));
    document.getElementById('mycelial-refresh')?.addEventListener('click', () => refreshMycelialSwarm({ force: true, includeModels: _mycelialTab === 'models' }));
    document.getElementById('mycelial-expand')?.addEventListener('click', () => {
        _mycelialExpanded = !_mycelialExpanded;
        const expBtn = document.getElementById('mycelial-expand');
        if (expBtn) expBtn.setAttribute('aria-pressed', String(_mycelialExpanded));
        renderMycelialPane();
        if (typeof syncWorkspaceLayout === 'function') syncWorkspaceLayout();
    });
    document.getElementById('mycelial-edit-title')?.addEventListener('click', createOrTitleMycelialSwarm);
    document.getElementById('mycelial-new-swarm')?.addEventListener('click', resetMycelialSwarm);
    document.getElementById('mycelial-clear-swarm')?.addEventListener('click', clearMycelialSwarm);
    document.getElementById('mycelial-swarm-select')?.addEventListener('change', ev => {
        selectMycelialSwarm(ev.target.value);
    });
    document.getElementById('mycelial-reopen-swarm')?.addEventListener('click', () => reopenMycelialSwarm());
    document.getElementById('mycelial-fork-swarm')?.addEventListener('click', () => forkMycelialSwarm());
    document.getElementById('mycelial-delete-swarm')?.addEventListener('click', () => deleteMycelialSwarm());
    document.getElementById('mycelial-back-active')?.addEventListener('click', () => selectMycelialSwarm(null));
    document.querySelectorAll('.mycelial-tab-btn').forEach(btn => {
        btn.addEventListener('click', () => setMycelialTab(btn.dataset.tab));
    });
}

document.addEventListener('DOMContentLoaded', initMycelialUI);
