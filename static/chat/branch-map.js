/**
 * Loom - Tree View branch map (docked beside the transcript)
 *
 * Classic script loaded after chat.js; globals preserved.
 * Responsibilities: Tree View pane open/close/expand, the compressed branch map of one
 *   path (thread start, forks, sibling paths summarized as single nodes, collapsed runs),
 *   the selection inspector (Open in chat / Show in chat / Map this path), and the
 *   Full tree hand-off to the canvas view. Previewing a branch never moves the chat cursor.
 * Depends on: State, escapeHtml, formatTimeAgo, isMobileDevice (app.js); switchToBranch,
 *   getCharacterName (chat.js); refreshTreeData, computeBranchNames, summarize (tree.js);
 *   workspaceSetOpen, syncWorkspaceLayout (chat-workspace.js);
 *   toggleMycelialPane (chat/mycelial.js). All are resolved at call time.
 */

const BRANCH_MAP = {
    rowHeight: 50,
    smallHeight: 28,
    top: 8,
    spineX: 16,
    railX: 27,
    branchX: 44,
    spineText: 34,
    branchText: 58,
    nearForks: 3,
    siblings: 4,
    threads: 6,
    expandedSiblings: 12,
};

let _branchMapOpen = false;
let _branchMapExpanded = false;
let _branchMapFocusLeaf = null;
let _branchMapSelected = null;
let _branchMapShowEarlier = false;
let _branchMapOpenForks = new Set();
let _branchMapConvId = null;
let _branchMapSignature = '';
let _branchMapRefreshSeq = 0;
let _branchMapRows = [];
let _branchMapLastChatLeaf = null;

function _branchMapPhone() {
    return (typeof isMobileDevice === 'function' && isMobileDevice()) || window.innerWidth <= 900;
}

function _branchMapChatLeaf() {
    const last = (State.messages || []).at(-1);
    const raw = last?.id ?? State.loomCursor?.leaf_message_id;
    if (raw == null) return null;
    const id = Number(raw);
    return Number.isFinite(id) ? id : null;
}

// Tree data and the loaded branch are merged so a just-sent message is mapped
// before the next tree fetch. Child order follows creation order, matching the
// branch labels computed everywhere else.
function _branchMapGraph() {
    const nodes = new Map();
    const add = raw => {
        if (raw?.id == null) return;
        const id = Number(raw.id);
        if (!Number.isFinite(id) || nodes.has(id)) return;
        const parent = raw.parent_id == null ? null : Number(raw.parent_id);
        nodes.set(id, {
            id,
            parent_id: Number.isFinite(parent) ? parent : null,
            role: raw.role || 'assistant',
            preview: String(raw.preview ?? raw.content ?? '').slice(0, 200),
            summary: raw.summary || '',
            created_at: Number(raw.created_at) || 0,
        });
    };
    for (const node of State.treeData || []) add(node);
    for (const message of State.messages || []) add(message);

    const children = new Map();
    const roots = [];
    for (const node of nodes.values()) {
        if (node.parent_id != null && nodes.has(node.parent_id) && node.parent_id !== node.id) {
            const list = children.get(node.parent_id);
            if (list) list.push(node.id);
            else children.set(node.parent_id, [node.id]);
        } else {
            roots.push(node.id);
        }
    }

    const newer = (a, b) => (nodes.get(a).created_at - nodes.get(b).created_at) || (a - b);
    const order = [];
    const seen = new Set();
    const stack = [...roots];
    while (stack.length) {
        const id = stack.pop();
        if (seen.has(id)) continue;
        seen.add(id);
        order.push(id);
        for (const child of children.get(id) || []) stack.push(child);
    }
    // Reversed pre-order visits every child before its parent.
    const stats = new Map();
    for (let index = order.length - 1; index >= 0; index--) {
        const id = order[index];
        let size = 1;
        let tips = 0;
        let tip = null;
        for (const child of children.get(id) || []) {
            const sub = stats.get(child);
            if (!sub) continue;
            size += sub.size;
            tips += sub.tips;
            if (tip == null || newer(sub.tip, tip) > 0) tip = sub.tip;
        }
        stats.set(id, { size, tips: tips || 1, tip: tip ?? id });
    }

    const childrenMap = {};
    for (const [id, list] of children) childrenMap[id] = list;
    const names = typeof computeBranchNames === 'function' ? computeBranchNames(roots, {}, childrenMap) : {};
    return { nodes, children, roots, stats, names, newer };
}

function _branchMapPath(graph, leafId) {
    const path = [];
    const seen = new Set();
    let id = leafId;
    while (id != null && graph.nodes.has(id) && !seen.has(id)) {
        seen.add(id);
        path.unshift(id);
        id = graph.nodes.get(id).parent_id;
    }
    return path;
}

function _branchMapStats(graph, id) {
    return graph.stats.get(id) || { size: 1, tips: 1, tip: id };
}

function _branchMapRootOf(graph, id) {
    const seen = new Set();
    let node = graph.nodes.get(id);
    while (node && node.parent_id != null && graph.nodes.has(node.parent_id) && !seen.has(node.id)) {
        seen.add(node.id);
        node = graph.nodes.get(node.parent_id);
    }
    return node ? node.id : null;
}

function _branchMapText(node, words = 12) {
    if (!node) return '';
    if (node.summary) return node.summary;
    const text = String(node.preview || '').trim();
    if (!text) return node.role === 'assistant' ? 'Reply in progress' : 'Empty message';
    return typeof summarize === 'function' ? summarize(text, words) : text.slice(0, 90);
}

function _branchMapRole(node) {
    if (!node) return '';
    if (node.role === 'user') return 'You';
    if (node.role === 'assistant') return typeof getCharacterName === 'function' ? getCharacterName() : 'Assistant';
    return 'System';
}

function _branchMapLabel(graph, id, max = 18) {
    const label = String(graph.names[id] || '');
    if (label.length <= max) return label;
    return label.slice(0, Math.ceil(max / 2) - 1) + '…' + label.slice(-Math.floor(max / 2));
}

function _branchMapAgo(node) {
    return node?.created_at && typeof formatTimeAgo === 'function' ? formatTimeAgo(node.created_at) : '';
}

function _branchMapPlural(count, word) {
    return `${count} ${word}${count === 1 ? '' : 's'}`;
}

// Builds the rows of the map: fixed-height rows at known offsets so connectors
// can be drawn without measuring the DOM.
function _branchMapModel(graph) {
    const chatLeaf = _branchMapChatLeaf();
    if (_branchMapFocusLeaf != null && !graph.nodes.has(_branchMapFocusLeaf)) _branchMapFocusLeaf = null;
    const leaf = _branchMapFocusLeaf ?? (graph.nodes.has(chatLeaf) ? chatLeaf : null);
    const path = _branchMapPath(graph, leaf);
    const chatPath = new Set(leaf === chatLeaf ? path : _branchMapPath(graph, chatLeaf));
    const mapping = _branchMapFocusLeaf != null && _branchMapFocusLeaf !== chatLeaf;
    const pinnedRoots = new Set((State.branchPins || [])
        .map(pin => _branchMapRootOf(graph, Number(pin.message_id)))
        .filter(id => id != null));

    const events = [];
    if (graph.roots.length > 1 || !path.length) {
        const others = graph.roots.filter(id => id !== path[0]);
        others.sort((a, b) => (pinnedRoots.has(b) - pinnedRoots.has(a))
            || graph.newer(_branchMapStats(graph, b).tip, _branchMapStats(graph, a).tip));
        if (others.length || !path.length) events.push({ key: 'top', index: -1, branches: others });
    }
    path.forEach((id, index) => {
        const next = path[index + 1];
        const branches = (graph.children.get(id) || []).filter(child => child !== next);
        if (branches.length) events.push({ key: `fork:${id}`, index, branches });
    });
    const showAll = _branchMapExpanded || _branchMapShowEarlier;
    const visible = showAll ? events : events.slice(-BRANCH_MAP.nearForks);
    const hidden = events.slice(0, events.length - visible.length);
    const visibleByIndex = new Map(visible.map(event => [event.index, event]));

    const rows = [];
    const spine = [];
    const connectors = [];
    let y = BRANCH_MAP.top;
    let pendingCollapsed = false;
    const push = (row, height) => {
        row.y = y;
        row.h = height;
        rows.push(row);
        y += height;
        return row;
    };
    const pushSpine = row => {
        push(row, BRANCH_MAP.rowHeight);
        spine.push({ row, collapsed: pendingCollapsed });
        pendingCollapsed = false;
        return row;
    };
    const pushBranches = (event, forkRow) => {
        const limit = _branchMapOpenForks.has(event.key) ? Infinity
            : _branchMapExpanded ? BRANCH_MAP.expandedSiblings
                : event.key === 'top' ? BRANCH_MAP.threads : BRANCH_MAP.siblings;
        for (const id of event.branches.slice(0, limit)) {
            const node = graph.nodes.get(id);
            const stats = _branchMapStats(graph, id);
            const tip = graph.nodes.get(stats.tip);
            const tags = [];
            if (chatPath.has(id)) tags.push('current chat');
            if (event.key === 'top' && pinnedRoots.has(id)) tags.push('pinned');
            const sub = [_branchMapLabel(graph, id), _branchMapPlural(stats.size, 'message')];
            if (stats.tips > 1) sub.push(_branchMapPlural(stats.tips, 'tip'));
            if (_branchMapAgo(tip)) sub.push(_branchMapAgo(tip));
            const row = push({
                key: `branch:${id}`, kind: 'branch', lane: 1, id, tip: stats.tip,
                fork: forkRow.key, forkId: event.index >= 0 ? path[event.index] : null,
                spineOrder: spine.length - 1, onChat: chatPath.has(id),
                title: _branchMapText(node), sub: sub.filter(Boolean).join(' · '), tags,
            }, BRANCH_MAP.rowHeight);
            connectors.push({ from: forkRow, to: row });
        }
        if (event.branches.length > limit) {
            push({
                key: `more:${event.key}`, kind: 'more', lane: 1, event: event.key,
                count: event.branches.length - limit,
                noun: event.key === 'top' ? 'thread' : 'path',
            }, BRANCH_MAP.smallHeight);
        }
    };

    const top = visibleByIndex.get(-1);
    if (top || !path.length) {
        const treeRow = pushSpine({
            key: 'tree', kind: 'tree', lane: 0,
            title: State.currentConv?.title || 'This tree',
            sub: `${_branchMapPlural(graph.roots.length, 'thread')} · ${_branchMapPlural(graph.nodes.size, 'message')}`,
            tags: [],
        });
        if (top) pushBranches(top, treeRow);
    }

    if (path.length) {
        const keep = new Set([0, path.length - 1, ...visible.filter(event => event.index >= 0).map(event => event.index)]);
        const hiddenForks = hidden.length;
        let skipped = 0;
        let earlierShown = false;
        path.forEach((id, index) => {
            if (!keep.has(index)) { skipped++; return; }
            if (index > 0 && hiddenForks && !earlierShown) {
                push({ key: 'earlier', kind: 'earlier', lane: 0, count: skipped, forks: hiddenForks }, BRANCH_MAP.smallHeight);
                earlierShown = true;
                pendingCollapsed = true;
            } else if (skipped) {
                push({ key: `gap:${id}`, kind: 'gap', lane: 0, count: skipped }, BRANCH_MAP.smallHeight);
                pendingCollapsed = true;
            }
            skipped = 0;
            const node = graph.nodes.get(id);
            const event = visibleByIndex.get(index);
            const isLeaf = index === path.length - 1;
            const kids = (graph.children.get(id) || []).length;
            const tags = [];
            let shape = 'node';
            if (isLeaf) {
                tags.push(mapping ? 'mapped tip' : 'you are here');
                shape = mapping ? 'mapped' : 'here';
            } else if (event) {
                shape = 'fork';
            } else if (index === 0) {
                shape = 'root';
            }
            if (index === 0) tags.push('thread start');
            if (mapping && chatPath.has(id) && !isLeaf) tags.push('in chat');
            const sub = [_branchMapRole(node), _branchMapLabel(graph, id)];
            if (event && kids > 1) sub.push(`${kids} paths`);
            else if (event && isLeaf) sub.push(`continues in ${_branchMapPlural(kids, 'path')}`);
            const row = pushSpine({
                key: `node:${id}`, kind: 'node', lane: 0, id, index, shape, isLeaf,
                onChat: chatPath.has(id), title: _branchMapText(node),
                sub: sub.filter(Boolean).join(' · '), tags,
            });
            if (event) pushBranches(event, row);
        });
    } else if (State.currentConvId) {
        pushSpine({
            key: 'blank', kind: 'blank', lane: 0,
            title: 'New thread', sub: 'Ready for your first message', tags: ['you are here'],
        });
    }

    spine.forEach((entry, order) => { entry.row.spineOrder = order; });
    const forks = events.filter(event => event.index >= 0).length;
    return {
        rows, spine, connectors, height: y + BRANCH_MAP.top, path, leaf, chatLeaf, mapping,
        summary: path.length
            ? `${_branchMapPlural(path.length, 'message')} · ${_branchMapPlural(forks, 'fork')} on this path · ${_branchMapPlural(graph.roots.length, 'thread')}`
            : `${_branchMapPlural(graph.roots.length, 'thread')} · ${_branchMapPlural(graph.nodes.size, 'message')}`,
    };
}

function _branchMapDefaultKey(model) {
    if (model.leaf != null && model.rows.some(row => row.key === `node:${model.leaf}`)) return `node:${model.leaf}`;
    return model.rows.find(row => row.kind === 'blank' || row.kind === 'tree')?.key || null;
}

function _branchMapResolveSelection(model) {
    const keys = new Set(model.rows.map(row => row.key));
    if (_branchMapSelected && keys.has(_branchMapSelected)) return _branchMapSelected;
    const id = String(_branchMapSelected || '').split(':')[1];
    if (id && keys.has(`node:${id}`)) return `node:${id}`;
    if (id && keys.has(`branch:${id}`)) return `branch:${id}`;
    return _branchMapDefaultKey(model);
}

function _branchMapShapeSvg(row, cx, cy, selected) {
    const cls = `branch-map-dot shape-${row.kind === 'node' ? row.shape : row.kind}${selected ? ' selected' : ''}${row.onChat ? ' on-chat' : ''}`;
    if (row.kind === 'tree') {
        return `<circle class="${cls}" cx="${cx}" cy="${cy}" r="11"></circle><image class="branch-map-root-icon" href="/static/exoloom/tree-root.svg" x="${cx - 10}" y="${cy - 10}" width="20" height="20" aria-hidden="true"></image><g class="branch-map-root-glyph" transform="translate(${cx - 10},${cy - 10}) scale(0.3125)" aria-hidden="true"><path d="M32 24V10m0 9c-4.2-2.6-8.6-5.2-13-7.6M32 19c4.2-2.6 8.6-5.2 13-7.6M32 38V56m0-18c-2.4 5.6-6.8 9.6-14 13.4M32 38c2.4 5.6 6.8 9.6 14 13.4" fill="none" stroke="currentColor" stroke-width="3.2" stroke-linecap="round"/><ellipse cx="32" cy="30" rx="6" ry="8" fill="none" stroke="currentColor" stroke-width="3.2"/><circle cx="32" cy="9" r="2.6" fill="currentColor"/><circle cx="18.5" cy="11.5" r="2.1" fill="currentColor"/><circle cx="45.5" cy="11.5" r="2.1" fill="currentColor"/></g>`;
    }
    if (row.kind === 'branch') return `<circle class="${cls}" cx="${cx}" cy="${cy}" r="5"></circle>`;
    if (row.shape === 'fork') return `<path class="${cls}" d="M ${cx} ${cy - 7} L ${cx + 7} ${cy} L ${cx} ${cy + 7} L ${cx - 7} ${cy} Z"></path>`;
    if (row.shape === 'here' || row.kind === 'blank') {
        return `<circle class="branch-map-halo" cx="${cx}" cy="${cy}" r="10"></circle><circle class="${cls}" cx="${cx}" cy="${cy}" r="6"></circle>`;
    }
    return `<circle class="${cls}" cx="${cx}" cy="${cy}" r="6"></circle>`;
}

function _branchMapStageHtml(model, selectedKey) {
    // Selecting a row highlights the spine from the top down to it (or to its fork).
    const lineageTo = model.rows.find(row => row.key === selectedKey)?.spineOrder ?? -1;
    const center = row => row.y + row.h / 2;
    const svg = [];
    for (let index = 1; index < model.spine.length; index++) {
        const from = model.spine[index - 1].row;
        const to = model.spine[index].row;
        const lineage = index <= lineageTo ? ' lineage' : '';
        svg.push(`<line class="branch-map-spine${model.spine[index].collapsed ? ' collapsed' : ''}${lineage}" x1="${BRANCH_MAP.spineX}" y1="${center(from)}" x2="${BRANCH_MAP.spineX}" y2="${center(to)}"></line>`);
    }
    const branchEdges = [];
    for (const edge of model.connectors) {
        const x0 = BRANCH_MAP.spineX;
        const xr = BRANCH_MAP.railX;
        const x1 = BRANCH_MAP.branchX;
        const yf = center(edge.from);
        const yb = center(edge.to);
        const active = edge.to.key === selectedKey;
        const path = `<path class="branch-map-edge${active ? ' lineage' : ''}${edge.to.onChat ? ' on-chat' : ''}" d="M ${x0 + 6} ${yf} Q ${xr} ${yf} ${xr} ${yf + 12} L ${xr} ${yb - 10} Q ${xr} ${yb} ${x1 - 6} ${yb}"></path>`;
        if (active) branchEdges.push(path);
        else branchEdges.unshift(path);
    }
    const dots = model.rows
        .filter(row => ['tree', 'node', 'branch', 'blank'].includes(row.kind))
        .map(row => _branchMapShapeSvg(row, row.lane ? BRANCH_MAP.branchX : BRANCH_MAP.spineX, center(row), row.key === selectedKey));

    const rowsHtml = model.rows.map(row => {
        const left = row.lane ? BRANCH_MAP.branchText : BRANCH_MAP.spineText;
        const style = `top:${row.y + 3}px;height:${row.h - 6}px;left:${left}px`;
        if (row.kind === 'gap') {
            return `<div class="branch-map-gap" style="${style}">${_branchMapPlural(row.count, 'message')}</div>`;
        }
        if (row.kind === 'earlier') {
            return `<button type="button" class="branch-map-more" data-action="earlier" style="${style}">Show ${_branchMapPlural(row.forks, 'earlier fork')} · ${_branchMapPlural(row.count, 'message')}</button>`;
        }
        if (row.kind === 'more') {
            return `<button type="button" class="branch-map-more" data-action="more" data-fork="${escapeHtml(row.event)}" style="${style}">+${row.count} more ${row.noun}${row.count === 1 ? '' : 's'}</button>`;
        }
        const isSelected = row.key === selectedKey;
        const tags = (row.tags || []).map(tag => `<span class="branch-map-tag tag-${escapeHtml(tag.replace(/\s+/g, '-'))}">${escapeHtml(tag)}</span>`).join('');
        return `<button type="button" class="branch-map-row kind-${row.kind}${row.shape ? ` shape-${row.shape}` : ''}${isSelected ? ' selected' : ''}${row.onChat ? ' on-chat' : ''}"
            data-map-key="${escapeHtml(row.key)}" aria-pressed="${isSelected}" style="${style}">
            <span class="branch-map-row-title">${escapeHtml(row.title)}</span>
            <span class="branch-map-row-sub">${tags}<span>${escapeHtml(row.sub)}</span></span>
        </button>`;
    }).join('');

    return `<div class="branch-map-stage" style="height:${model.height}px" role="group" aria-label="Branch map">
        <svg class="branch-map-svg" width="${BRANCH_MAP.branchText}" height="${model.height}" aria-hidden="true">
            <g>${svg.join('')}</g><g>${branchEdges.join('')}</g><g>${dots.join('')}</g>
        </svg>
        ${rowsHtml}
    </div>`;
}

function _branchMapExcerpt(label, node) {
    if (!node) return '';
    const text = String(node.preview || '').trim() || _branchMapText(node);
    return `<div class="branch-map-excerpt"><span>${escapeHtml(label)}</span><p>${escapeHtml(text)}${String(node.preview || '').length >= 200 ? '…' : ''}</p></div>`;
}

function _branchMapInspectorHtml(graph, model, row) {
    if (!row) return '';
    if (row.kind === 'tree') {
        return `<div class="branch-map-card">
            <div class="branch-map-card-head"><strong>${escapeHtml(row.title)}</strong></div>
            <div class="branch-map-card-meta">${escapeHtml(row.sub)}</div>
            <p class="branch-map-card-note">Other threads in this tree are listed pinned first, then by latest activity.</p>
            <div class="branch-map-card-actions"><button type="button" class="btn-secondary btn-small" data-action="full">Full tree</button></div>
        </div>`;
    }
    if (row.kind === 'blank') {
        return `<div class="branch-map-card">
            <div class="branch-map-card-head"><strong>New thread</strong><span class="branch-map-tag tag-you-are-here">you are here</span></div>
            <p class="branch-map-card-note">Send a message to start this thread, or open an existing thread from the map.</p>
        </div>`;
    }
    if (row.kind === 'branch') {
        const node = graph.nodes.get(row.id);
        const stats = _branchMapStats(graph, row.id);
        const tip = graph.nodes.get(stats.tip);
        const fork = row.forkId != null ? graph.nodes.get(row.forkId) : null;
        const label = graph.names[row.id] || `Message ${row.id}`;
        const meta = [_branchMapPlural(stats.size, 'message'), stats.tips > 1 ? _branchMapPlural(stats.tips, 'tip') : '', _branchMapAgo(tip) ? `active ${_branchMapAgo(tip)}` : '']
            .filter(Boolean).join(' · ');
        // A sibling holding the chat's own branch appears only while previewing elsewhere.
        const actions = row.onChat
            ? '<button type="button" class="btn-primary btn-small" data-action="return">Back to current branch</button>'
            : `<button type="button" class="btn-primary btn-small" data-action="open" data-leaf="${stats.tip}" data-scroll="${row.id}" title="Switch the transcript to this path's newest message and scroll to where it begins">Open in chat</button>
                <button type="button" class="btn-secondary btn-small" data-action="map" data-leaf="${stats.tip}" title="Show this path in the map without changing the chat">Map this path</button>`;
        return `<div class="branch-map-card" data-kind="branch">
            <div class="branch-map-card-head"><strong>${escapeHtml(fork ? `Branch ${label}` : `Thread ${label}`)}</strong>${row.onChat ? '<span class="branch-map-tag tag-current-chat">current chat</span>' : ''}</div>
            <div class="branch-map-card-meta">${escapeHtml(fork ? `Splits after “${_branchMapText(fork, 8)}” · ${meta}` : meta)}</div>
            ${_branchMapExcerpt(fork ? 'Opens with' : 'Starts with', node)}
            ${tip && tip.id !== row.id ? _branchMapExcerpt('Latest', tip) : ''}
            <div class="branch-map-card-actions">${actions}</div>
        </div>`;
    }
    const node = graph.nodes.get(row.id);
    const kids = (graph.children.get(row.id) || []).length;
    const kind = row.isLeaf ? (model.mapping ? 'Mapped tip' : 'Current message')
        : row.shape === 'fork' ? `Fork · ${kids} paths` : row.index === 0 ? 'Thread start' : 'Message';
    const meta = [graph.names[row.id], `msg ${row.id}`, _branchMapAgo(node)].filter(Boolean).join(' · ');
    const action = row.onChat
        ? `<button type="button" class="btn-primary btn-small" data-action="show" data-id="${row.id}">Show in chat</button>`
        : `<button type="button" class="btn-primary btn-small" data-action="open" data-leaf="${model.leaf}" data-scroll="${row.id}" title="Switch the transcript to the mapped path at this message">Open in chat</button>`;
    return `<div class="branch-map-card" data-kind="node">
        <div class="branch-map-card-head"><strong>${escapeHtml(_branchMapRole(node))}</strong><span class="branch-map-tag">${escapeHtml(kind)}</span></div>
        <div class="branch-map-card-meta">${escapeHtml(meta)}</div>
        ${_branchMapExcerpt('Excerpt', node)}
        <div class="branch-map-card-actions">${action}</div>
    </div>`;
}

function _branchMapSignatureFor() {
    const tree = State.treeData || [];
    const messages = State.messages || [];
    const last = messages.at(-1);
    return [
        State.currentConvId, State.currentConv?.title, tree.length, tree.at(-1)?.id, messages.length, last?.id,
        String(last?.content || '').length, State.loomCursor?.leaf_message_id, (State.branchPins || []).length,
        _branchMapFocusLeaf, _branchMapSelected, _branchMapExpanded, _branchMapShowEarlier,
        [..._branchMapOpenForks].join(','),
    ].join('|');
}

function _branchMapResetForConversation() {
    _branchMapConvId = State.currentConvId;
    _branchMapFocusLeaf = null;
    _branchMapSelected = null;
    _branchMapShowEarlier = false;
    _branchMapOpenForks = new Set();
    _branchMapLastChatLeaf = null;
}

// When the chat moves to another branch (sidebar, full tree, Open in chat) the
// map recenters on it; a reply extending the same branch keeps the selection.
function _branchMapFollowChat(graph) {
    const chatLeaf = _branchMapChatLeaf();
    if (chatLeaf == null || chatLeaf === _branchMapLastChatLeaf) return false;
    const previous = _branchMapLastChatLeaf;
    _branchMapLastChatLeaf = chatLeaf;
    if (previous == null || _branchMapPath(graph, chatLeaf).includes(previous)) return false;
    _branchMapFocusLeaf = null;
    _branchMapSelected = null;
    _branchMapShowEarlier = false;
    return true;
}

function renderBranchMapPane({ force = false, reveal = false } = {}) {
    const pane = document.getElementById('workspace-tree-pane');
    if (!pane) return;
    if (_branchMapOpen && !State.currentConvId) { toggleBranchMapPane(false); return; }
    if (!_branchMapOpen || pane.hidden) return;
    if (String(_branchMapConvId) !== String(State.currentConvId)) {
        _branchMapResetForConversation();
        force = true;
        reveal = true;
        refreshBranchMap();
    }
    const signature = _branchMapSignatureFor();
    if (!force && signature === _branchMapSignature) return;
    _branchMapSignature = signature;
    pane.classList.toggle('branch-map-expanded', _branchMapExpanded);

    const graph = _branchMapGraph();
    if (_branchMapFollowChat(graph)) {
        reveal = true;
        _branchMapSignature = _branchMapSignatureFor();
    }
    const model = _branchMapModel(graph);
    const selectedKey = _branchMapResolveSelection(model);
    _branchMapRows = model.rows;

    document.getElementById('branch-map-title').textContent = State.currentConv?.title || 'Branch map';
    document.getElementById('branch-map-summary').textContent = model.mapping
        ? 'Previewing another path. The chat is unchanged.'
        : model.summary;
    document.getElementById('branch-map-return').hidden = !model.mapping;

    const body = document.getElementById('branch-map-body');
    const focusedKey = pane.contains(document.activeElement) ? document.activeElement?.dataset?.mapKey : null;
    const scrollTop = body.scrollTop;
    body.innerHTML = model.rows.length
        ? _branchMapStageHtml(model, selectedKey)
        : '<p class="branch-map-empty">This tree has no messages yet. Send a message to start it.</p>';
    body.scrollTop = scrollTop;
    document.getElementById('branch-map-inspector').innerHTML =
        _branchMapInspectorHtml(graph, model, model.rows.find(row => row.key === selectedKey));
    if (focusedKey) body.querySelector(`[data-map-key="${CSS.escape(focusedKey)}"]`)?.focus();
    if (reveal) {
        const target = body.querySelector(`[data-map-key="${CSS.escape(selectedKey || '')}"]`);
        target?.scrollIntoView({ block: 'nearest' });
    }
}

async function refreshBranchMap() {
    const convId = State.currentConvId;
    const seq = ++_branchMapRefreshSeq;
    if (!convId || typeof refreshTreeData !== 'function') return;
    try {
        await refreshTreeData({ force: true });
    } catch (error) {
        console.warn('[Tree View] Failed to refresh the branch map:', error);
    }
    if (seq !== _branchMapRefreshSeq || String(State.currentConvId) !== String(convId) || !_branchMapOpen) return;
    renderBranchMapPane({ force: true });
}

function toggleBranchMapPane(forceOpen) {
    const pane = document.getElementById('workspace-tree-pane');
    if (!pane) return;
    const next = typeof forceOpen === 'boolean' ? forceOpen : !_branchMapOpen;
    if (next && !State.currentConvId) return;
    _branchMapOpen = next;
    pane.hidden = !next;
    document.getElementById('workspace-tree')?.setAttribute('aria-expanded', String(next));
    if (next) {
        if (typeof _closeAgentManager === 'function') _closeAgentManager();
        // Mycelium and Tree View are both wide docked graphs; one is shown at a time.
        if (typeof _mycelialOpen !== 'undefined' && _mycelialOpen && typeof toggleMycelialPane === 'function') {
            toggleMycelialPane(false);
        }
        if (typeof isMobileDevice === 'function' && isMobileDevice()) {
            if (typeof window.closeWorkspaceLeaves === 'function') window.closeWorkspaceLeaves();
            if (typeof _workspaceGoalsOpen !== 'undefined') _workspaceGoalsOpen = false;
            if (typeof workspaceSetOpen === 'function') {
                workspaceSetOpen('left', false, false);
                workspaceSetOpen('right', false, false);
            }
        } else {
            if (window.innerWidth <= 1040) {
                if (typeof window.closeWorkspaceLeaves === 'function') window.closeWorkspaceLeaves();
                if (typeof workspaceSetOpen === 'function') workspaceSetOpen('left', false, false);
            }
            if (window.innerWidth < 1750 && typeof workspaceSetOpen === 'function') {
                workspaceSetOpen('right', false, false);
            }
        }
        // Each opening starts around the chat's current branch.
        _branchMapFocusLeaf = null;
        _branchMapSelected = null;
        renderBranchMapPane({ force: true, reveal: true });
        refreshBranchMap();
    }
    if (typeof syncWorkspaceLayout === 'function') syncWorkspaceLayout();
}

async function _branchMapOpenInChat(leafId, scrollId) {
    const leaf = Number(leafId);
    if (!State.currentConvId || !Number.isFinite(leaf)) return;
    const scroll = Number(scrollId);
    _branchMapFocusLeaf = null;
    await switchToBranch(leaf, Number.isFinite(scroll) ? scroll : leaf, { exact: true });
    if (_branchMapPhone()) toggleBranchMapPane(false);
    else renderBranchMapPane({ force: true, reveal: true });
}

function _branchMapShowInChat(messageId) {
    const target = document.querySelector(`#messages .message[data-msg-id="${CSS.escape(String(messageId))}"]`);
    if (!target) {
        _branchMapOpenInChat(_branchMapChatLeaf(), messageId);
        return;
    }
    target.scrollIntoView({ behavior: 'instant', block: 'center' });
    target.classList.add('message-highlight');
    setTimeout(() => target.classList.remove('message-highlight'), 2000);
    if (_branchMapPhone()) toggleBranchMapPane(false);
}

function _branchMapReturnToChat() {
    _branchMapFocusLeaf = null;
    _branchMapSelected = null;
    renderBranchMapPane({ force: true, reveal: true });
}

function _branchMapSelect(key, { focus = false } = {}) {
    _branchMapSelected = key;
    renderBranchMapPane({ force: true });
    if (focus) document.querySelector(`#branch-map-body [data-map-key="${CSS.escape(key)}"]`)?.focus();
}

function _branchMapHandleAction(button) {
    const action = button.dataset.action;
    if (action === 'earlier') {
        _branchMapShowEarlier = true;
        renderBranchMapPane({ force: true });
    } else if (action === 'more') {
        _branchMapOpenForks.add(button.dataset.fork);
        renderBranchMapPane({ force: true });
    } else if (action === 'open') {
        _branchMapOpenInChat(button.dataset.leaf, button.dataset.scroll);
    } else if (action === 'show') {
        _branchMapShowInChat(button.dataset.id);
    } else if (action === 'map') {
        _branchMapFocusLeaf = Number(button.dataset.leaf);
        _branchMapShowEarlier = false;
        renderBranchMapPane({ force: true, reveal: true });
    } else if (action === 'return') {
        _branchMapReturnToChat();
    } else if (action === 'full') {
        document.getElementById('btn-to-tree')?.click();
    }
}

function initBranchMapUI() {
    const pane = document.getElementById('workspace-tree-pane');
    if (!pane) return;
    document.getElementById('workspace-tree')?.addEventListener('click', () => toggleBranchMapPane());
    document.getElementById('branch-map-close')?.addEventListener('click', () => toggleBranchMapPane(false));
    document.getElementById('branch-map-refresh')?.addEventListener('click', () => refreshBranchMap());
    document.getElementById('branch-map-full')?.addEventListener('click', () => document.getElementById('btn-to-tree')?.click());
    document.getElementById('branch-map-expand')?.addEventListener('click', event => {
        _branchMapExpanded = !_branchMapExpanded;
        event.currentTarget.setAttribute('aria-pressed', String(_branchMapExpanded));
        renderBranchMapPane({ force: true, reveal: true });
        if (typeof syncWorkspaceLayout === 'function') syncWorkspaceLayout();
    });
    document.getElementById('branch-map-return')?.addEventListener('click', _branchMapReturnToChat);
    pane.addEventListener('click', event => {
        const action = event.target.closest('[data-action]');
        if (action && pane.contains(action)) { _branchMapHandleAction(action); return; }
        const row = event.target.closest('[data-map-key]');
        if (row && pane.contains(row)) _branchMapSelect(row.dataset.mapKey, { focus: true });
    });
    document.getElementById('branch-map-body')?.addEventListener('keydown', event => {
        if (!['ArrowDown', 'ArrowUp'].includes(event.key)) return;
        const rows = [...pane.querySelectorAll('#branch-map-body [data-map-key], #branch-map-body [data-action]')];
        const index = rows.indexOf(document.activeElement);
        if (index < 0) return;
        event.preventDefault();
        rows[Math.max(0, Math.min(rows.length - 1, index + (event.key === 'ArrowDown' ? 1 : -1)))]?.focus();
    });
    document.addEventListener('keydown', event => {
        if (event.key === 'Escape' && _branchMapOpen && _branchMapPhone()) toggleBranchMapPane(false);
    });
}

document.addEventListener('DOMContentLoaded', initBranchMapUI);
