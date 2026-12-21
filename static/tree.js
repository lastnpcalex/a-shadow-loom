/**
 * Loom — Interactive canvas tree visualization
 * ComfyUI-inspired: pan, zoom, compact branch-run collapsing, frosted-glass HUD,
 * Loomian tree-root origin, click-to-inspect, quick-jump pins/threads, and minimap.
 * Branch naming: alpha/beta/gamma (forks), 1/2/3 (position).
 */

const GREEK = ['\u03b1','\u03b2','\u03b3','\u03b4','\u03b5','\u03b6','\u03b7','\u03b8','\u03b9','\u03ba','\u03bb','\u03bc','\u03bd','\u03be','\u03bf','\u03c0','\u03c1','\u03c3','\u03c4','\u03c5','\u03c6','\u03c7','\u03c8','\u03c9'];

const TREE = {
    nodeWidth: 276,
    nodeMinHeight: 56,
    rootNodeWidth: 304,
    runPillWidth: 146,
    runPillHeight: 34,
    capsuleWidth: 236,
    capsuleHeight: 62,
    archiveCapsuleWidth: 224,
    archiveCapsuleHeight: 46,
    branchStubWidth: 212,
    branchStubHeight: 36,
    gapX: 48,
    gapY: 54,
    layoutMode: 'radial', // 'radial' | 'wrapped' | 'horizontal' | 'vertical'
    scopeMode: 'auto',    // legacy compatibility
    grainMode: 'auto',    // 'auto' | 'skeleton' | 'compact' | 'fine'
    vertical: false,      // kept synced with layoutMode === 'vertical'
    compact: true,    // true = collapse uninterrupted linear runs (2+ msgs) into pills
    showMinimap: true,
    connectorColor: 'rgba(168, 184, 224, 0.42)',
    connectorActiveColor: '#00f5d4',
    connectorSelectedColor: '#c4b5fd',
    // Canvas state
    panX: 0,
    panY: 0,
    zoom: 1,
    isPanning: false,
    panStartX: 0,
    panStartY: 0,
    isDragging: false,
    dragNodeId: null,
    dragOffsetX: 0,
    dragOffsetY: 0,
    manualPositions: {},
    expandedRuns: new Set(),
    expandedThreads: new Set(),
    expandedBranches: new Set(),
    collapsedBranches: new Set(),
    selectedId: null,
    // Semantic-zoom galaxy state
    _galaxy: null,
    _bloomedRoots: new Set(),
    _activeLod: 'compact',
    _hoveredStarRootId: null,
    _galaxyRaf: 0,
    _bloomRaf: 0,
    _threadLayoutCache: new Map(),
    _cacheVersion: 0,
    // Search state
    searchMatches: [],
    searchIndex: -1,
    searchQuery: '',
    searchRequestSeq: 0,
    treeDataConvId: null,
    treeDataFetchedAt: 0,
    treeFetchPromise: null,
    treeFetchConvId: null,
    _lastConvId: null,
    _panAnimFrame: 0,
    _minimapBounds: null,
};

function _treeSafeStorageGet(key) {
    try { return typeof localStorage !== 'undefined' ? localStorage.getItem(key) : null; }
    catch (_) { return null; }
}

function _treeSafeStorageSet(key, value) {
    try { if (typeof localStorage !== 'undefined') localStorage.setItem(key, String(value)); }
    catch (_) {}
}

function _treeThemePalette() {
    const isStudio = typeof document !== 'undefined' && document.documentElement?.dataset?.loomTheme === 'studio';
    let accent = '#00f5d4';
    let selected = '#c4b5fd';
    let warning = '#fbbf24';
    let inactive = 'rgba(168, 184, 224, 0.42)';
    let origin = 'rgba(155, 126, 222, 0.34)';
    let userNode = 'rgba(80, 215, 245, 0.45)';
    let assistantNode = 'rgba(175, 130, 245, 0.45)';
    let runNode = 'rgba(180, 190, 220, 0.38)';
    let viewportFill = 'rgba(0, 245, 212, 0.08)';
    if (typeof window !== 'undefined' && typeof getComputedStyle === 'function' && document?.documentElement) {
        const cs = getComputedStyle(document.documentElement);
        const cssAccent = (cs.getPropertyValue('--accent') || cs.getPropertyValue('--cyan') || '').trim();
        const cssWarn = (cs.getPropertyValue('--warning') || '').trim();
        const cssBorder = (cs.getPropertyValue('--border-light') || cs.getPropertyValue('--border') || '').trim();
        const cssText = (cs.getPropertyValue('--text-primary') || '').trim();
        const cssMuted = (cs.getPropertyValue('--text-muted') || cs.getPropertyValue('--text-secondary') || '').trim();
        const neonRgb = (cs.getPropertyValue('--loom-neon-rgb') || '').trim();
        if (isStudio) {
            accent = cssAccent || '#94a3b8';
            selected = cssText || '#f0f3f6';
            warning = cssWarn || '#fbbf24';
            inactive = 'rgba(148, 163, 184, 0.36)';
            origin = 'rgba(148, 163, 184, 0.30)';
            userNode = cssMuted || cssBorder || 'rgba(148, 163, 184, 0.55)';
            assistantNode = cssBorder || 'rgba(100, 116, 139, 0.48)';
            runNode = cssBorder || 'rgba(148, 163, 184, 0.32)';
            viewportFill = neonRgb ? `rgba(${neonRgb}, 0.12)` : 'rgba(148, 163, 184, 0.12)';
        } else {
            if (cssWarn) warning = cssWarn;
        }
    }
    return {
        isStudio,
        accent,
        selected,
        warning,
        inactive,
        origin,
        userNode,
        assistantNode,
        runNode,
        viewportFill,
    };
}

function _formatTreeExcerpt(raw) {
    const clean = String(raw || '').trim();
    if (!clean) return '';
    // Server tree summaries cap at 180 chars without an ellipsis; avoid raw mid-word cutoffs.
    if (clean.length >= 178 && !/[.!?\u2026)"'\]]$/.test(clean)) {
        const trimmed = clean.replace(/\s+\S*$/, '').trim();
        return (trimmed.length >= 120 ? trimmed : clean) + '\u2026';
    }
    return clean;
}

function markTreeDataFresh(convId = State.currentConvId) {
    TREE.treeDataConvId = convId || null;
    TREE.treeDataFetchedAt = Date.now();
}

function invalidateTreeData() {
    TREE.treeDataFetchedAt = 0;
    TREE.treeDataConvId = null;
}

async function refreshTreeData({ force = false, maxAgeMs = 15000 } = {}) {
    const convId = State.currentConvId;
    if (!convId) return State.treeData || [];

    const now = Date.now();
    const hasData = Array.isArray(State.treeData) && State.treeData.length > 0;
    const sameConv = TREE.treeDataConvId === convId;
    const fresh = sameConv && (now - TREE.treeDataFetchedAt) < maxAgeMs;
    if (!force && hasData && fresh) return State.treeData;

    // A loadConversation() render and several WebSocket notifications can all
    // request the tree in the same tick. The old guard compared against the
    // *completed* fetch's conversation id, so every caller started another
    // request while the first fetch was pending.
    if (TREE.treeFetchPromise && TREE.treeFetchConvId === convId) {
        return TREE.treeFetchPromise;
    }

    const fetchPromise = API.get(`/api/conversations/${convId}/tree`);
    TREE.treeFetchPromise = fetchPromise;
    TREE.treeFetchConvId = convId;
    try {
        const data = await fetchPromise;
        if (State.currentConvId === convId) {
            State.treeData = data;
            markTreeDataFresh(convId);
        }
        return data;
    } finally {
        if (TREE.treeFetchPromise === fetchPromise) {
            TREE.treeFetchPromise = null;
            TREE.treeFetchConvId = null;
        }
    }
}

// ── Active leaf, lineage, and compact graph projection ──

function _treeActiveLeafId(nodeMap) {
    const cursorLeaf = State.loomCursor?.leaf_message_id;
    if (cursorLeaf != null && nodeMap[cursorLeaf]) return Number(cursorLeaf);
    const lastMsg = Array.isArray(State.messages) && State.messages.length
        ? State.messages[State.messages.length - 1]
        : null;
    if (lastMsg?.id != null && nodeMap[lastMsg.id]) return Number(lastMsg.id);
    // Fallback to newest is_active node in treeData
    let fallback = null;
    for (const node of Object.values(nodeMap)) {
        if (node.is_active) {
            if (!fallback || (Number(node.created_at || 0) >= Number(fallback.created_at || 0))) {
                fallback = node;
            }
        }
    }
    return fallback ? Number(fallback.id) : null;
}

function _treeAncestors(id, nodeMap) {
    const set = new Set();
    let cur = id;
    while (cur != null && nodeMap[cur] && !set.has(cur)) {
        set.add(cur);
        cur = nodeMap[cur].parent_id;
    }
    return set;
}

function _treeSubtreeStats(roots, nodeMap, childrenMap) {
    const order = [];
    const seen = new Set();
    const stack = [...roots];
    while (stack.length) {
        const id = stack.pop();
        if (seen.has(id)) continue;
        seen.add(id);
        order.push(id);
        for (const child of childrenMap[id] || []) stack.push(child);
    }
    const stats = {};
    for (let i = order.length - 1; i >= 0; i--) {
        const id = order[i];
        let size = 1;
        let tips = 0;
        let latestTip = id;
        let latestAt = Number(nodeMap[id]?.created_at || 0);
        for (const child of childrenMap[id] || []) {
            const sub = stats[child];
            if (!sub) continue;
            size += sub.size;
            tips += sub.tips;
            if (sub.latestAt >= latestAt) {
                latestAt = sub.latestAt;
                latestTip = sub.latestTip;
            }
        }
        stats[id] = { size, tips: tips || 1, latestTip, latestAt };
    }
    return stats;
}

function _isGhostOrErrorNode(data) {
    if (!data || data.role !== 'assistant') return false;
    const preview = data.preview || '';
    return preview.startsWith('[Error:') || !preview.trim();
}

/**
 * Pure compact projection: preserves milestones (roots, forks, first child after
 * each fork, leaves, active leaf, pins, bookmarks, search matches, ghosts/errors)
 * and collapses uninterrupted linear runs of 2+ non-milestone nodes into expandable
 * synthetic run pills unless explicitly expanded.
 */
function computeCompactTreeGraph(roots, nodeMap, childrenMap, options = {}) {
    const compact = options.compact !== false;
    const activeLeafId = options.activeLeafId ?? null;
    const pinIds = options.pinIds instanceof Set ? options.pinIds : new Set(options.pinIds || []);
    const bookmarkIds = options.bookmarkIds instanceof Set ? options.bookmarkIds : new Set(options.bookmarkIds || []);
    const searchMatchIds = options.searchMatchIds instanceof Set ? options.searchMatchIds : new Set(options.searchMatchIds || []);
    const expandedRuns = options.expandedRuns instanceof Set ? options.expandedRuns : new Set(options.expandedRuns || []);
    const activeAncestors = options.activeAncestors instanceof Set
        ? options.activeAncestors
        : _treeAncestors(activeLeafId, nodeMap);

    if (!compact) {
        return {
            roots: [...roots],
            nodeMap: { ...nodeMap },
            childrenMap: Object.fromEntries(Object.entries(childrenMap).map(([k, v]) => [k, [...v]])),
            runById: {},
        };
    }

    const milestones = new Set();
    for (const r of roots) milestones.add(r);
    for (const [rawId, node] of Object.entries(nodeMap)) {
        const id = node.id;
        const kids = childrenMap[id] || [];
        if (kids.length !== 1) milestones.add(id);
        if (kids.length > 1) {
            for (const c of kids) milestones.add(c);
        }
        if (id === activeLeafId || pinIds.has(id) || bookmarkIds.has(id) || searchMatchIds.has(id) || searchMatchIds.has(String(id)) || _isGhostOrErrorNode(node)) {
            milestones.add(id);
        }
    }

    const cNodeMap = {};
    const cChildren = {};
    const cRoots = [];
    const runById = {};
    const visited = new Set();

    function addCompactNode(id, parentId) {
        if (!cNodeMap[id]) {
            cNodeMap[id] = { ...nodeMap[id], parent_id: parentId };
            cChildren[id] = [];
        }
    }

    function walkMilestone(mId, parentId) {
        if (visited.has(mId)) return;
        visited.add(mId);
        addCompactNode(mId, parentId);
        if (parentId != null && cChildren[parentId] && !cChildren[parentId].includes(mId)) {
            cChildren[parentId].push(mId);
        }

        for (const childId of childrenMap[mId] || []) {
            const chain = [];
            let cur = childId;
            while (cur != null && !milestones.has(cur) && (childrenMap[cur] || []).length === 1 && !visited.has(cur)) {
                chain.push(cur);
                cur = childrenMap[cur][0];
            }
            if (chain.length >= 2 && !expandedRuns.has(`run:${chain[0]}`)) {
                const runKey = `run:${chain[0]}`;
                const onActive = chain.some(mid => activeAncestors.has(mid) || !!nodeMap[mid]?.is_active);
                const runNode = {
                    id: runKey,
                    parent_id: mId,
                    role: 'run',
                    isRun: true,
                    runKey,
                    hiddenIds: chain,
                    count: chain.length,
                    firstId: chain[0],
                    lastId: chain[chain.length - 1],
                    is_active: onActive,
                    preview: `${chain.length} messages`,
                };
                cNodeMap[runKey] = runNode;
                cChildren[runKey] = [];
                runById[runKey] = runNode;
                cChildren[mId].push(runKey);
                if (cur != null && nodeMap[cur]) {
                    walkMilestone(cur, runKey);
                }
            } else {
                let prev = mId;
                for (const mid of chain) {
                    visited.add(mid);
                    addCompactNode(mid, prev);
                    if (cChildren[prev] && !cChildren[prev].includes(mid)) cChildren[prev].push(mid);
                    prev = mid;
                }
                if (cur != null && nodeMap[cur]) {
                    walkMilestone(cur, prev);
                }
            }
        }
    }

    for (const rootId of roots) {
        cRoots.push(rootId);
        walkMilestone(rootId, null);
    }

    return { roots: cRoots, nodeMap: cNodeMap, childrenMap: cChildren, runById };
}

function _treeFindRootId(msgId, nodeMap) {
    let cur = msgId;
    const seen = new Set();
    while (cur != null && nodeMap[cur] && !seen.has(cur)) {
        seen.add(cur);
        const parentId = nodeMap[cur].parent_id;
        if (!parentId || !nodeMap[parentId]) return cur;
        cur = parentId;
    }
    return null;
}

function _treeCollectSubtreeIds(startId, childrenMap) {
    const out = [];
    const seen = new Set();
    const stack = [startId];
    while (stack.length) {
        const cur = stack.pop();
        if (seen.has(cur)) continue;
        seen.add(cur);
        out.push(cur);
        const kids = childrenMap[cur] || [];
        for (let i = kids.length - 1; i >= 0; i--) stack.push(kids[i]);
    }
    return out;
}

/**
 * Pure scoped projection for workspaces of any size (from 5 messages to 10,000+ messages
 * across hundreds of threads).
 * - Small workspaces automatically expand all threads.
 * - Large workspaces default to 'focus': active thread expanded + up to 8 pinned & 6 recent
 *   orbiting Thread Capsules + 1 Archive Cluster pill (all expandable on click).
 * - Giant single threads (> 28 compact nodes) fold inactive off-path branches into clickable
 *   Branch Stub pills when compact mode is active.
 */
function computeScopedTreeGraph(rawRoots, rawNodeMap, rawChildrenMap, options = {}) {
    const compact = options.compact !== false;
    const scopeMode = options.scopeMode || 'auto';
    const activeLeafId = options.activeLeafId ?? null;
    const activeAncestors = options.activeAncestors instanceof Set
        ? options.activeAncestors
        : _treeAncestors(activeLeafId, rawNodeMap);
    const pinByMsgId = options.pinByMsgId instanceof Map ? options.pinByMsgId : new Map();
    const pinIds = options.pinIds instanceof Set ? options.pinIds : new Set(pinByMsgId.keys());
    const bookmarkIds = options.bookmarkIds instanceof Set ? options.bookmarkIds : new Set(options.bookmarkIds || []);
    const searchMatchIds = options.searchMatchIds instanceof Set ? options.searchMatchIds : new Set(options.searchMatchIds || []);
    const expandedRuns = options.expandedRuns instanceof Set ? options.expandedRuns : new Set(options.expandedRuns || []);
    const expandedThreads = options.expandedThreads instanceof Set ? options.expandedThreads : new Set(options.expandedThreads || []);
    const expandedBranches = options.expandedBranches instanceof Set ? options.expandedBranches : new Set(options.expandedBranches || []);
    const stats = options.stats || _treeSubtreeStats(rawRoots, rawNodeMap, rawChildrenMap);

    const totalRawMsgs = Object.keys(rawNodeMap).length;
    const isLargeWorkspace = rawRoots.length > 8 || totalRawMsgs > 160;
    const effectiveScope = scopeMode === 'auto'
        ? (isLargeWorkspace ? 'focus' : 'all')
        : scopeMode;

    // Identify the active root (or fall back to the most recent root)
    let activeRootId = activeLeafId != null ? _treeFindRootId(activeLeafId, rawNodeMap) : null;
    if (activeRootId == null && rawRoots.length > 0) {
        activeRootId = [...rawRoots].sort((a, b) => (stats[b]?.latestAt || 0) - (stats[a]?.latestAt || 0))[0];
    }

    // Annotate which roots contain pins, bookmarks, or search matches
    const rootPins = new Map();
    const rootHasBookmark = new Set();
    const rootHasSearch = new Set();
    for (const pid of pinIds) {
        const rid = _treeFindRootId(pid, rawNodeMap);
        if (rid != null) {
            if (!rootPins.has(rid)) rootPins.set(rid, []);
            rootPins.get(rid).push(pid);
        }
    }
    for (const bid of bookmarkIds) {
        const rid = _treeFindRootId(bid, rawNodeMap);
        if (rid != null) rootHasBookmark.add(rid);
    }
    for (const sid of searchMatchIds) {
        const rid = _treeFindRootId(Number(sid), rawNodeMap);
        if (rid != null) rootHasSearch.add(rid);
    }

    // Decide which roots expand vs become capsules vs archive
    const expandedRootSet = new Set();
    if (activeRootId != null) expandedRootSet.add(activeRootId);
    if (effectiveScope !== 'thread') {
        for (const rid of expandedThreads) {
            if (rawNodeMap[rid]) expandedRootSet.add(rid);
        }
        for (const rid of rootHasSearch) expandedRootSet.add(rid);
    }

    const useAllCapsules = effectiveScope === 'all' && (rawRoots.length > 24 || totalRawMsgs > 400);
    if (effectiveScope === 'all' && !useAllCapsules) {
        for (const rid of rawRoots) expandedRootSet.add(rid);
    }

    const orderedExpanded = [];
    if (activeRootId != null && expandedRootSet.has(activeRootId)) orderedExpanded.push(activeRootId);
    for (const rid of rawRoots) {
        if (expandedRootSet.has(rid) && rid !== activeRootId) orderedExpanded.push(rid);
    }

    const capsuleRootIds = [];
    const archivedRootIds = [];
    if (effectiveScope === 'focus') {
        const otherRoots = rawRoots
            .filter(rid => !expandedRootSet.has(rid))
            .sort((a, b) => (stats[b]?.latestAt || 0) - (stats[a]?.latestAt || 0));
        const pinnedOthers = otherRoots.filter(rid => (rootPins.get(rid)?.length || 0) > 0);
        const unpinnedOthers = otherRoots.filter(rid => (rootPins.get(rid)?.length || 0) === 0);
        const MAX_PINNED_CAPS = 8;
        const MAX_RECENT_CAPS = 6;
        const keptPinned = pinnedOthers.slice(0, MAX_PINNED_CAPS);
        const keptRecent = unpinnedOthers.slice(0, MAX_RECENT_CAPS);
        capsuleRootIds.push(...keptPinned, ...keptRecent);
        const keptSet = new Set(capsuleRootIds);
        for (const rid of otherRoots) {
            if (!keptSet.has(rid)) archivedRootIds.push(rid);
        }
    } else if (useAllCapsules) {
        const otherRoots = rawRoots
            .filter(rid => !expandedRootSet.has(rid))
            .sort((a, b) => {
                const pa = (rootPins.get(a)?.length || 0) > 0 ? 1 : 0;
                const pb = (rootPins.get(b)?.length || 0) > 0 ? 1 : 0;
                if (pb !== pa) return pb - pa;
                return (stats[b]?.latestAt || 0) - (stats[a]?.latestAt || 0);
            });
        capsuleRootIds.push(...otherRoots);
    }

    const outRoots = [];
    const outNodeMap = {};
    const outChildren = {};
    const outRunById = {};
    const branchStubById = {};
    const capsuleById = {};

    // Precompute which subtrees contain pins/bookmarks/search matches for giant-thread pruning
    const protectedAncestors = new Set(activeAncestors);
    const addAncestors = (id) => {
        let cur = id;
        const seen = new Set();
        while (cur != null && rawNodeMap[cur] && !seen.has(cur)) {
            seen.add(cur);
            protectedAncestors.add(cur);
            cur = rawNodeMap[cur].parent_id;
        }
    };
    for (const pid of pinIds) addAncestors(pid);
    for (const bid of bookmarkIds) addAncestors(bid);
    for (const sid of searchMatchIds) addAncestors(Number(sid));

    // Expand each chosen root (with linear run collapsing + giant-thread off-path branch stubs)
    for (const rid of orderedExpanded) {
        const subIds = _treeCollectSubtreeIds(rid, rawChildrenMap);
        const subNodeMap = {};
        const subChildren = {};
        for (const id of subIds) {
            subNodeMap[id] = rawNodeMap[id];
            subChildren[id] = rawChildrenMap[id] || [];
        }
        const projected = computeCompactTreeGraph([rid], subNodeMap, subChildren, {
            compact,
            activeLeafId,
            activeAncestors,
            pinIds,
            bookmarkIds,
            searchMatchIds,
            expandedRuns,
        });

        const compactCount = Object.keys(projected.nodeMap).length;
        const shouldFoldBranches = compact && compactCount > 28;

        if (!shouldFoldBranches) {
            outRoots.push(rid);
            Object.assign(outNodeMap, projected.nodeMap);
            Object.assign(outChildren, projected.childrenMap);
            Object.assign(outRunById, projected.runById);
        } else {
            outRoots.push(rid);
            const keptVisited = new Set();
            const walkPruned = (id, parentId) => {
                if (keptVisited.has(id)) return;
                const node = projected.nodeMap[id];
                if (!node) return;
                keptVisited.add(id);
                outNodeMap[id] = { ...node, parent_id: parentId };
                outChildren[id] = [];
                if (node.isRun && projected.runById[id]) outRunById[id] = projected.runById[id];
                if (parentId != null && outChildren[parentId]) outChildren[parentId].push(id);

                const kids = projected.childrenMap[id] || [];
                for (const cid of kids) {
                    const childNode = projected.nodeMap[cid];
                    if (!childNode) continue;
                    const rawBranchStart = childNode.isRun ? childNode.firstId : cid;
                    const st = stats[rawBranchStart] || { size: 1, tips: 1, latestTip: rawBranchStart };
                    const isProtected = protectedAncestors.has(rawBranchStart);
                    const isExpanded = expandedBranches.has(Number(rawBranchStart)) || expandedBranches.has(String(rawBranchStart));
                    if (kids.length > 1 && !isProtected && !isExpanded && st.size >= 3) {
                        const stubId = `branch:${rawBranchStart}`;
                        const hiddenIds = _treeCollectSubtreeIds(rawBranchStart, rawChildrenMap);
                        const stubNode = {
                            id: stubId,
                            parent_id: id,
                            role: 'branch-stub',
                            isBranchStub: true,
                            branchRootId: rawBranchStart,
                            hiddenIds,
                            count: st.size,
                            tips: st.tips,
                            latestTip: st.latestTip,
                            is_active: false,
                            preview: rawNodeMap[rawBranchStart]?.preview || '',
                        };
                        outNodeMap[stubId] = stubNode;
                        outChildren[stubId] = [];
                        outChildren[id].push(stubId);
                        branchStubById[stubId] = stubNode;
                    } else {
                        walkPruned(cid, id);
                    }
                }
            };
            walkPruned(rid, null);
        }
    }

    // Add Thread Capsules for non-expanded visible threads
    for (const rid of capsuleRootIds) {
        const rootNode = rawNodeMap[rid];
        if (!rootNode) continue;
        const st = stats[rid] || { size: 1, tips: 1, latestTip: rid, latestAt: 0 };
        const pinsHere = rootPins.get(rid) || [];
        const primaryPin = pinsHere.length ? pinByMsgId.get(Number(pinsHere[0])) : null;
        const capId = `thread:${rid}`;
        const capNode = {
            id: capId,
            parent_id: null,
            role: 'thread-capsule',
            isThreadCapsule: true,
            rootId: rid,
            latestTip: st.latestTip,
            size: st.size,
            tips: st.tips,
            latestAt: st.latestAt,
            isPinned: pinsHere.length > 0,
            pinCount: pinsHere.length,
            pinLabel: primaryPin?.label || '',
            pinMsgId: pinsHere.length ? pinsHere[0] : null,
            is_active: false,
            preview: rootNode.preview || rootNode.summary || '',
        };
        outRoots.push(capId);
        outNodeMap[capId] = capNode;
        outChildren[capId] = [];
        capsuleById[capId] = capNode;
    }

    // Add one Archive Cluster capsule if older threads were folded in Focus mode
    if (archivedRootIds.length > 0) {
        const archId = 'archive:threads';
        let totalMsgs = 0;
        for (const rid of archivedRootIds) totalMsgs += (stats[rid]?.size || 1);
        const archNode = {
            id: archId,
            parent_id: null,
            role: 'archive-capsule',
            isArchiveCluster: true,
            hiddenRootIds: archivedRootIds,
            count: archivedRootIds.length,
            totalMsgs,
            is_active: false,
            preview: `${archivedRootIds.length} older threads`,
        };
        outRoots.push(archId);
        outNodeMap[archId] = archNode;
        outChildren[archId] = [];
    }

    return {
        roots: outRoots,
        nodeMap: outNodeMap,
        childrenMap: outChildren,
        runById: outRunById,
        branchStubById,
        capsuleById,
        activeRootId,
        effectiveScope,
        isLargeWorkspace,
        expandedCount: orderedExpanded.length,
        capsuleCount: capsuleRootIds.length,
        archivedCount: archivedRootIds.length,
    };
}

/**
 * Pure multi-scale branch coarse-graining for a single thread root.
 * Supports 3 granularities:
 *   - 'skeleton': aggressive coarse-graining (roots, major fork hubs, pins, bookmarks, active path, tips;
 *                 all off-path side branches >= 2 msgs fold into clickable Branch Stub pills).
 *   - 'compact':  linear chains (2+ msgs) fold into run pills; giant threads (> 28 compact nodes) fold
 *                 distant non-pinned side branches (>= 3 msgs) into Branch Stub pills.
 *   - 'fine':     every message shown unless explicitly folded by the user in collapsedBranches.
 * Any fork node ID in options.collapsedBranches explicitly folds its entire downstream subtree into
 * ONE coarse Branch Stub pill regardless of granularity.
 */
function computeCoarseGrainedThread(rootId, rawNodeMap, rawChildrenMap, options = {}) {
    const grain = options.grain || 'compact';
    const activeLeafId = options.activeLeafId ?? null;
    const activeAncestors = options.activeAncestors instanceof Set
        ? options.activeAncestors
        : _treeAncestors(activeLeafId, rawNodeMap);
    const pinIds = options.pinIds instanceof Set ? options.pinIds : new Set(options.pinIds || []);
    const bookmarkIds = options.bookmarkIds instanceof Set ? options.bookmarkIds : new Set(options.bookmarkIds || []);
    const searchMatchIds = options.searchMatchIds instanceof Set ? options.searchMatchIds : new Set(options.searchMatchIds || []);
    const expandedRuns = options.expandedRuns instanceof Set ? options.expandedRuns : new Set(options.expandedRuns || []);
    const expandedBranches = options.expandedBranches instanceof Set ? options.expandedBranches : new Set(options.expandedBranches || []);
    const collapsedBranches = options.collapsedBranches instanceof Set ? options.collapsedBranches : new Set(options.collapsedBranches || []);
    const stats = options.stats || _treeSubtreeStats([rootId], rawNodeMap, rawChildrenMap);

    const subIds = _treeCollectSubtreeIds(rootId, rawChildrenMap);
    const subNodeMap = {};
    const subChildren = {};
    for (const id of subIds) {
        if (!rawNodeMap[id]) continue;
        subNodeMap[id] = rawNodeMap[id];
        subChildren[id] = rawChildrenMap[id] || [];
    }

    const projected = computeCompactTreeGraph([rootId], subNodeMap, subChildren, {
        compact: grain !== 'fine',
        activeLeafId,
        activeAncestors,
        pinIds,
        bookmarkIds,
        searchMatchIds,
        expandedRuns,
    });

    // Protected lineage (active branch, pins, bookmarks, search matches)
    const protectedAncestors = new Set(activeAncestors);
    const markAncestors = (id) => {
        let cur = id;
        const seen = new Set();
        while (cur != null && subNodeMap[cur] && !seen.has(cur)) {
            seen.add(cur);
            protectedAncestors.add(cur);
            cur = subNodeMap[cur].parent_id;
        }
    };
    for (const pid of pinIds) if (subNodeMap[pid]) markAncestors(pid);
    for (const bid of bookmarkIds) if (subNodeMap[bid]) markAncestors(bid);
    for (const sid of searchMatchIds) if (subNodeMap[Number(sid)]) markAncestors(Number(sid));

    const compactCount = Object.keys(projected.nodeMap).length;
    const autoFoldOffPath = grain === 'skeleton' || (grain === 'compact' && compactCount > 28);
    const minFoldSize = grain === 'skeleton' ? 2 : 3;

    const outNodeMap = {};
    const outChildren = {};
    const outRunById = {};
    const branchStubById = {};
    const visited = new Set();

    function walk(id, parentId) {
        if (visited.has(id)) return;
        const node = projected.nodeMap[id];
        if (!node) return;
        visited.add(id);
        outNodeMap[id] = { ...node, parent_id: parentId };
        outChildren[id] = [];
        if (node.isRun && projected.runById[id]) outRunById[id] = projected.runById[id];
        if (parentId != null && outChildren[parentId]) outChildren[parentId].push(id);

        // User explicitly coarse-grained this fork node's entire downstream subtree
        const rawKids = subChildren[id] || [];
        if (!node.isRun && rawKids.length > 1 && (collapsedBranches.has(id) || collapsedBranches.has(Number(id)))) {
            const hiddenIds = _treeCollectSubtreeIds(id, subChildren).filter(x => x !== id);
            const st = stats[id] || { size: hiddenIds.length + 1, tips: rawKids.length, latestTip: id };
            const stubId = `coarse:${id}`;
            const stubNode = {
                id: stubId,
                parent_id: id,
                role: 'branch-stub',
                isBranchStub: true,
                isManualCoarse: true,
                coarseParentId: id,
                branchRootId: id,
                hiddenIds,
                count: Math.max(1, st.size - 1),
                tips: st.tips,
                forks: rawKids.length,
                latestTip: st.latestTip,
                is_active: activeAncestors.has(id) && id !== activeLeafId,
                preview: `${rawKids.length} branches folded`,
            };
            outNodeMap[stubId] = stubNode;
            outChildren[stubId] = [];
            outChildren[id].push(stubId);
            branchStubById[stubId] = stubNode;
            return;
        }

        const kids = projected.childrenMap[id] || [];
        for (const cid of kids) {
            const childNode = projected.nodeMap[cid];
            if (!childNode) continue;
            const rawBranchStart = childNode.isRun ? childNode.firstId : cid;
            const st = stats[rawBranchStart] || { size: 1, tips: 1, latestTip: rawBranchStart };
            const isProtected = protectedAncestors.has(rawBranchStart);
            const isExpanded = expandedBranches.has(Number(rawBranchStart)) || expandedBranches.has(String(rawBranchStart));
            if (autoFoldOffPath && kids.length > 1 && !isProtected && !isExpanded && st.size >= minFoldSize) {
                const stubId = `branch:${rawBranchStart}`;
                const hiddenIds = _treeCollectSubtreeIds(rawBranchStart, subChildren);
                const stubNode = {
                    id: stubId,
                    parent_id: id,
                    role: 'branch-stub',
                    isBranchStub: true,
                    branchRootId: rawBranchStart,
                    hiddenIds,
                    count: st.size,
                    tips: st.tips,
                    latestTip: st.latestTip,
                    is_active: false,
                    preview: subNodeMap[rawBranchStart]?.preview || '',
                };
                outNodeMap[stubId] = stubNode;
                outChildren[stubId] = [];
                outChildren[id].push(stubId);
                branchStubById[stubId] = stubNode;
            } else {
                walk(cid, id);
            }
        }
    }

    walk(rootId, null);
    return {
        roots: [rootId],
        nodeMap: outNodeMap,
        childrenMap: outChildren,
        runById: outRunById,
        branchStubById,
        grain,
    };
}

/**
 * Pure O(N) spatial-heuristic galaxy layout for multi-thread workspaces.
 * - Radius = Recency / Activity (concentric Time Rings: Today -> This Week -> This Month -> Earlier).
 * - Active thread anchors cleanly in the inner primary sector beside the Tree Root core (0, 0).
 * - Pinned threads shine as golden anchor landmarks on the inner orbital ring.
 * - Star mass scales logarithmically with message count + precomputes a lightweight mini-constellation
 *   branch silhouette (<= 10 arms) so big forked threads visibly display their shape at galaxy scale.
 */
function computeGalaxyLayout(rawRoots, rawNodeMap, rawChildrenMap, options = {}) {
    const activeLeafId = options.activeLeafId ?? null;
    const pinByMsgId = options.pinByMsgId instanceof Map ? options.pinByMsgId : new Map();
    const pinIds = options.pinIds instanceof Set ? options.pinIds : new Set(pinByMsgId.keys());
    const stats = options.stats || _treeSubtreeStats(rawRoots, rawNodeMap, rawChildrenMap);
    const totalRawMsgs = Object.keys(rawNodeMap).length;
    const isGalaxy = rawRoots.length > 8 || totalRawMsgs > 160;

    let activeRootId = activeLeafId != null ? _treeFindRootId(activeLeafId, rawNodeMap) : null;
    if (activeRootId == null && rawRoots.length > 0) {
        activeRootId = [...rawRoots].sort((a, b) => (stats[b]?.latestAt || 0) - (stats[a]?.latestAt || 0))[0];
    }

    // Map pins to roots
    const rootPins = new Map();
    for (const pid of pinIds) {
        const rid = _treeFindRootId(pid, rawNodeMap);
        if (rid != null) {
            if (!rootPins.has(rid)) rootPins.set(rid, []);
            rootPins.get(rid).push(pid);
        }
    }

    let maxTs = 0;
    for (const rid of rawRoots) {
        const ts = Number(stats[rid]?.latestAt || rawNodeMap[rid]?.created_at || 0);
        if (ts > maxTs) maxTs = ts;
    }

    // Build thread metadata & mini-constellation branch silhouettes (bounded O(1) per thread)
    const buildMiniArms = (rid, starR) => {
        const arms = [];
        const queue = [{ id: rid, depth: 0, angle: -Math.PI * 0.35, span: Math.PI * 1.6 }];
        let budget = 18;
        while (queue.length && arms.length < 10 && budget-- > 0) {
            const cur = queue.shift();
            const kids = rawChildrenMap[cur.id] || [];
            if (!kids.length) continue;
            const n = Math.min(kids.length, 4);
            for (let i = 0; i < n; i++) {
                const cid = kids[i];
                const t = n === 1 ? 0.5 : i / (n - 1);
                const ang = cur.angle + (t - 0.5) * cur.span;
                const dist = starR * (1.25 + cur.depth * 0.58);
                const px = Math.cos(ang) * dist;
                const py = Math.sin(ang) * dist;
                arms.push([
                    Math.round(px),
                    Math.round(py),
                    pinIds.has(cid) ? 1 : 0,
                ]);
                if (cur.depth < 3 && arms.length < 10) {
                    queue.push({ id: cid, depth: cur.depth + 1, angle: ang, span: Math.max(0.45, cur.span * 0.58) });
                }
            }
        }
        return arms;
    };

    const metaList = rawRoots.map(rid => {
        const node = rawNodeMap[rid] || {};
        const st = stats[rid] || { size: 1, tips: 1, latestTip: rid, latestAt: 0 };
        const pinsHere = rootPins.get(rid) || [];
        const primaryPin = pinsHere.length ? pinByMsgId.get(Number(pinsHere[0])) : null;
        const size = st.size || 1;
        const tips = st.tips || 1;
        const starR = Math.round(10 + Math.log2(1 + size) * 4.8);
        const title = primaryPin?.label || summarize(node.preview || node.summary || '', 8) || `Thread ${rid}`;
        return {
            rootId: rid,
            size,
            tips,
            forks: Math.max(0, tips - 1),
            latestAt: Number(st.latestAt || node.created_at || 0),
            latestTip: st.latestTip || rid,
            isActive: Number(rid) === Number(activeRootId),
            isPinned: pinsHere.length > 0,
            pinCount: pinsHere.length,
            pinLabel: primaryPin?.label || '',
            pinMsgId: pinsHere.length ? pinsHere[0] : null,
            title,
            starR,
            miniArms: size > 2 ? buildMiniArms(rid, starR) : [],
        };
    });

    // Separate active thread and classify others into meaningful recency/importance bands
    const activeMeta = metaList.find(m => m.isActive) || null;
    const others = metaList
        .filter(m => !m.isActive)
        .sort((a, b) => b.latestAt - a.latestAt || b.size - a.size);

    const DAY = 86400;
    const hasSpreadTimestamps = others.length > 4
        && ((maxTs - (others[others.length - 1]?.latestAt || 0)) > DAY * 2);

    const bandInner = [];
    const bandWeek = [];
    const bandMonth = [];
    const bandEarlier = [];

    for (let idx = 0; idx < others.length; idx++) {
        const m = others[idx];
        const age = Math.max(0, maxTs - m.latestAt);
        if (m.isPinned && bandInner.length < 14) {
            bandInner.push(m);
        } else if (hasSpreadTimestamps) {
            if (age <= DAY && bandInner.length < 16) bandInner.push(m);
            else if (age <= DAY * 7 && bandWeek.length < 34) bandWeek.push(m);
            else if (age <= DAY * 30 && bandMonth.length < 64) bandMonth.push(m);
            else bandEarlier.push(m);
        } else {
            // Rank-based concentric temporal rings when timestamps are clustered
            if (bandInner.length < 14) bandInner.push(m);
            else if (bandWeek.length < 28) bandWeek.push(m);
            else if (bandMonth.length < 52) bandMonth.push(m);
            else bandEarlier.push(m);
        }
    }

    const stars = [];
    const starByRoot = new Map();
    const rings = [];

    // Active thread anchors right beside Origin Core (0, 0) on the prime right-hand sector
    if (activeMeta) {
        const s = {
            ...activeMeta,
            gx: isGalaxy ? 290 : 250,
            gy: 0,
            angle: 0,
            ring: 1,
            band: 'Active',
        };
        stars.push(s);
        starByRoot.set(s.rootId, s);
    }

    // Place a band of threads cleanly across 1 or more non-overlapping concentric elliptical shells
    const placeBand = (items, startRx, startRy, stepRx, stepRy, bandLabel, ringStart, reserveRightSector) => {
        if (!items.length) return { endRx: startRx, endRy: startRy, nextRing: ringStart };
        let idx = 0;
        let shell = 0;
        let lastRx = startRx;
        let lastRy = startRy;
        while (idx < items.length) {
            const rx = startRx + shell * stepRx;
            const ry = startRy + shell * stepRy;
            lastRx = rx;
            lastRy = ry;
            const goldenPhase = (shell * 2.39996) % (Math.PI * 2);
            const arcStart = reserveRightSector && shell === 0 ? 0.54 : -Math.PI + goldenPhase;
            const arcEnd = reserveRightSector && shell === 0 ? (Math.PI * 2 - 0.54) : arcStart + Math.PI * 2;
            const arcSpan = Math.max(1.2, arcEnd - arcStart);
            const approxArcLen = ((rx + ry) * 0.5) * arcSpan;
            const pitch = Math.max(195, 245 - shell * 8);
            const cap = Math.max(6, Math.floor(approxArcLen / pitch));
            const count = Math.min(cap, items.length - idx);
            if (shell === 0) {
                rings.push({ rx, ry, label: bandLabel, count: items.length });
            }
            for (let k = 0; k < count; k++) {
                const m = items[idx++];
                const t = count === 1 ? 0.5 : (k + 0.5) / count;
                const angle = arcStart + t * arcSpan;
                // Subtle organic radial & angular variation avoids rigid grid spokes while guaranteeing clearance
                const hash = ((Number(m.rootId) * 2654435761) >>> 0) / 4294967296;
                const radialJitter = (hash - 0.5) * Math.min(54, stepRy * 0.24);
                const angJitter = ((((Number(m.rootId) * 2246822519) >>> 0) / 4294967296) - 0.5) * Math.min(0.08, (arcSpan / Math.max(4, count)) * 0.24);
                const a = angle + angJitter;
                const gx = Math.round(Math.cos(a) * (rx + radialJitter));
                const gy = Math.round(Math.sin(a) * (ry + radialJitter * 0.72));
                const star = {
                    ...m,
                    gx,
                    gy,
                    angle: a,
                    ring: ringStart + shell,
                    band: bandLabel,
                };
                stars.push(star);
                starByRoot.set(star.rootId, star);
            }
            shell++;
        }
        return { endRx: lastRx, endRy: lastRy, nextRing: ringStart + shell };
    };

    let curRx = isGalaxy ? 1050 : 420;
    let curRy = isGalaxy ? 720 : 300;
    let nextRing = 1;

    if (bandInner.length) {
        const res = placeBand(bandInner, curRx, curRy, 330, 235, 'Today & Pinned', nextRing, true);
        curRx = res.endRx + 450;
        curRy = res.endRy + 320;
        nextRing = res.nextRing;
    }
    if (bandWeek.length) {
        const res = placeBand(bandWeek, curRx, curRy, 340, 245, 'This Week', nextRing, false);
        curRx = res.endRx + 470;
        curRy = res.endRy + 335;
        nextRing = res.nextRing;
    }
    if (bandMonth.length) {
        const res = placeBand(bandMonth, curRx, curRy, 350, 250, 'This Month', nextRing, false);
        curRx = res.endRx + 490;
        curRy = res.endRy + 350;
        nextRing = res.nextRing;
    }
    if (bandEarlier.length) {
        placeBand(bandEarlier, curRx, curRy, 355, 255, 'Earlier', nextRing, false);
    }

    let minX = -320, minY = -240, maxX = 480, maxY = 240;
    for (const s of stars) {
        const pad = s.starR + 120;
        minX = Math.min(minX, s.gx - pad);
        minY = Math.min(minY, s.gy - pad);
        maxX = Math.max(maxX, s.gx + pad);
        maxY = Math.max(maxY, s.gy + pad);
    }

    return {
        isGalaxy,
        activeRootId,
        stars,
        starByRoot,
        rings,
        bounds: { minX, minY, maxX, maxY },
    };
}

// ── Canvas Pan/Zoom ──

const TREE_LAYOUT_LABELS = {
    radial: 'Orbital',
    wrapped: 'Flow',
    horizontal: 'Row',
    vertical: 'Column',
};

const TREE_GRAIN_LABELS = {
    auto: 'Auto',
    skeleton: 'Skeleton',
    compact: 'Compact',
    fine: 'Fine',
};

function _clampTreePopover(menu) {
    if (!menu || typeof window === 'undefined') return;
    menu.style.left = '';
    menu.style.right = '';
    menu.style.transform = '';
    const margin = 8;
    const vw = window.innerWidth || document.documentElement.clientWidth || 800;
    const rect = menu.getBoundingClientRect();
    let shiftX = 0;
    if (rect.right > vw - margin) {
        shiftX -= (rect.right - (vw - margin));
    }
    if (rect.left + shiftX < margin) {
        shiftX += (margin - (rect.left + shiftX));
    }
    if (Math.abs(shiftX) > 0.5) {
        menu.style.transform = `translateX(${Math.round(shiftX)}px)`;
    }
}

function _closeTreeLayoutMenu() {
    const menu = document.getElementById('tree-layout-menu');
    const btn = document.getElementById('tree-layout-toggle');
    if (menu) {
        menu.classList.add('hidden');
        menu.style.transform = '';
    }
    if (btn) btn.setAttribute('aria-expanded', 'false');
}

function _closeTreeGrainMenu() {
    const menu = document.getElementById('tree-grain-menu');
    const btn = document.getElementById('tree-grain-toggle');
    if (menu) {
        menu.classList.add('hidden');
        menu.style.transform = '';
    }
    if (btn) btn.setAttribute('aria-expanded', 'false');
}

function _closeTreeScopeMenu() {
    _closeTreeGrainMenu();
}

function _effectiveSemanticLod(zoom = TREE.zoom) {
    const g = TREE._galaxy;
    const isGalaxy = !!g?.isGalaxy;
    const z = Number.isFinite(zoom) ? zoom : 1;
    // Galaxy LOD kicks in automatically when zoomed out far
    const galaxyCutoff = isGalaxy ? 0.32 : 0.22;
    if (z < galaxyCutoff) return 'galaxy';
    if (TREE.grainMode === 'skeleton') return 'skeleton';
    if (TREE.grainMode === 'compact') return 'compact';
    if (TREE.grainMode === 'fine') return 'fine';
    if (!TREE.compact) return 'fine';
    // Auto semantic zoom: medium zoom = coarse Skeleton; close zoom = Compact Canopy
    if (isGalaxy && z < 0.56) return 'skeleton';
    return 'compact';
}

function _updateGrainToggleUI() {
    const btn = document.getElementById('tree-grain-toggle');
    const galaxyBtn = document.getElementById('tree-galaxy-btn');
    const lodBadge = document.getElementById('tree-lod-badge');
    const g = TREE._galaxy;
    const lod = TREE._activeLod || _effectiveSemanticLod();

    if (galaxyBtn) {
        const showGalaxy = !!g && g.stars.length > 1;
        galaxyBtn.classList.toggle('hidden', !showGalaxy);
        galaxyBtn.classList.toggle('active', lod === 'galaxy');
    }
    if (btn) {
        const modeLabel = TREE_GRAIN_LABELS[TREE.grainMode] || 'Auto';
        const suffix = TREE.grainMode === 'auto' && lod !== 'compact'
            ? ` (${lod === 'galaxy' ? 'Galaxy' : lod === 'skeleton' ? 'Coarse' : 'Fine'})`
            : '';
        btn.textContent = `Grain: ${modeLabel}${suffix} \u25be`;
        btn.classList.toggle('active', TREE.grainMode !== 'auto');
        btn.title = 'Branch coarse-graining level (Auto adapts seamlessly as you zoom)';
    }
    document.querySelectorAll('#tree-grain-menu [data-tree-grain]').forEach(item => {
        const active = item.dataset.treeGrain === TREE.grainMode;
        item.classList.toggle('is-current', active);
        item.setAttribute('aria-checked', String(active));
    });
    if (lodBadge) {
        if (State.currentView !== 'tree' || !g) {
            lodBadge.classList.add('hidden');
        } else if (lod === 'galaxy') {
            lodBadge.textContent = `Galaxy \u00b7 ${g.stars.length} threads \u00b7 Click or scroll-zoom any star to bloom`;
            lodBadge.classList.remove('hidden');
        } else if (lod === 'skeleton' && g.isGalaxy) {
            lodBadge.textContent = `Coarse Skeleton \u00b7 Zoom in for details or click \u229f on forks to fold`;
            lodBadge.classList.remove('hidden');
        } else {
            lodBadge.classList.add('hidden');
        }
    }
}

function setTreeGrainMode(mode, { rerender = true } = {}) {
    const valid = ['auto', 'skeleton', 'compact', 'fine'].includes(mode) ? mode : 'auto';
    TREE.grainMode = valid;
    if (valid === 'fine') {
        TREE.compact = false;
        _updateCompactToggleUI();
    } else if (valid === 'skeleton' || valid === 'compact') {
        TREE.compact = true;
        _updateCompactToggleUI();
    }
    TREE._threadLayoutCache.clear();
    TREE._cacheVersion++;
    _updateGrainToggleUI();
    if (rerender && State.currentView === 'tree') {
        if (TREE._galaxy?.isGalaxy) {
            _rebuildBloomedCanopy({ force: true });
        } else {
            TREE._skipCenter = true;
            renderTree();
        }
    }
}

function initGrainToggle() {
    const btn = document.getElementById('tree-grain-toggle');
    const menu = document.getElementById('tree-grain-menu');
    if (!btn) return;
    _updateGrainToggleUI();
    btn.addEventListener('click', (e) => {
        e.stopPropagation();
        if (!menu) return;
        const opening = menu.classList.contains('hidden');
        _closeTreeLayoutMenu();
        _closeTreeJumpMenu();
        if (opening) {
            menu.classList.remove('hidden');
            btn.setAttribute('aria-expanded', 'true');
            _clampTreePopover(menu);
        } else {
            _closeTreeGrainMenu();
        }
    });
    if (menu) {
        menu.querySelectorAll('[data-tree-grain]').forEach(item => {
            item.addEventListener('click', () => {
                _closeTreeGrainMenu();
                setTreeGrainMode(item.dataset.treeGrain);
            });
        });
        document.addEventListener('click', (e) => {
            if (!menu.classList.contains('hidden') && !e.target.closest('#tree-grain-wrap')) {
                _closeTreeGrainMenu();
            }
        });
    }
    const galaxyBtn = document.getElementById('tree-galaxy-btn');
    if (galaxyBtn) {
        galaxyBtn.addEventListener('click', () => flyToGalaxyOverview());
    }
}

function initScopeToggle() {
    initGrainToggle();
}

function _updateScopeToggleUI() {
    _updateGrainToggleUI();
}

function setTreeScopeMode(mode, { rerender = true } = {}) {
    if (mode === 'all') {
        flyToGalaxyOverview();
        return;
    }
    if (mode === 'thread' || mode === 'focus' || mode === 'auto') {
        TREE.scopeMode = mode;
        if (rerender && State.currentView === 'tree') renderTree();
    }
}

function setTreeLayoutMode(mode, { persist = true, rerender = true } = {}) {
    const next = Object.prototype.hasOwnProperty.call(TREE_LAYOUT_LABELS, mode) ? mode : 'radial';
    TREE.layoutMode = next;
    TREE.vertical = next === 'vertical';
    TREE.manualPositions = {};
    TREE._threadLayoutCache.clear();
    TREE._cacheVersion++;
    if (persist) {
        _treeSafeStorageSet('loom-tree-layout-mode', next);
        _treeSafeStorageSet('loom-tree-vertical', TREE.vertical);
    }
    const btn = document.getElementById('tree-layout-toggle');
    if (btn) {
        btn.textContent = `${TREE_LAYOUT_LABELS[next]} \u25be`;
        btn.title = `Branch geometry: ${TREE_LAYOUT_LABELS[next]} (click to change)`;
    }
    document.querySelectorAll('#tree-layout-menu [data-tree-layout]').forEach(item => {
        const active = item.dataset.treeLayout === next;
        item.classList.toggle('is-current', active);
        item.setAttribute('aria-checked', String(active));
    });
    if (rerender && State.currentView === 'tree') {
        TREE._skipCenter = false;
        TREE._forceFitOnRender = true;
        renderTree();
    }
}

function initLayoutToggle() {
    const btn = document.getElementById('tree-layout-toggle');
    const menu = document.getElementById('tree-layout-menu');
    if (!btn) return;
    const savedMode = _treeSafeStorageGet('loom-tree-layout-mode');
    if (savedMode && Object.prototype.hasOwnProperty.call(TREE_LAYOUT_LABELS, savedMode)) {
        TREE.layoutMode = savedMode;
        TREE.vertical = savedMode === 'vertical';
    } else {
        const legacyVertical = _treeSafeStorageGet('loom-tree-vertical');
        if (legacyVertical === 'true') {
            TREE.layoutMode = 'vertical';
            TREE.vertical = true;
        }
    }
    setTreeLayoutMode(TREE.layoutMode, { persist: false, rerender: false });
    btn.addEventListener('click', (e) => {
        e.stopPropagation();
        if (!menu) {
            const order = ['radial', 'wrapped', 'horizontal', 'vertical'];
            setTreeLayoutMode(order[(order.indexOf(TREE.layoutMode) + 1) % order.length]);
            return;
        }
        const opening = menu.classList.contains('hidden');
        _closeTreeJumpMenu();
        _closeTreeScopeMenu();
        if (opening) {
            menu.classList.remove('hidden');
            btn.setAttribute('aria-expanded', 'true');
            _clampTreePopover(menu);
        } else {
            _closeTreeLayoutMenu();
        }
    });
    if (menu) {
        menu.querySelectorAll('[data-tree-layout]').forEach(item => {
            item.addEventListener('click', () => {
                _closeTreeLayoutMenu();
                setTreeLayoutMode(item.dataset.treeLayout);
            });
        });
        document.addEventListener('click', (e) => {
            if (!menu.classList.contains('hidden') && !e.target.closest('#tree-layout-wrap')) {
                _closeTreeLayoutMenu();
            }
        });
    }
}

function _updateZoomReadout() {
    const el = document.getElementById('tree-zoom-readout');
    if (el) el.textContent = `${Math.round((TREE.zoom || 1) * 100)}%`;
}

function zoomTreeBy(factor) {
    const canvas = document.getElementById('tree-canvas');
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    const mx = rect.width / 2;
    const my = rect.height / 2;
    const newZoom = Math.max(0.05, Math.min(3.5, TREE.zoom * factor));
    TREE.panX = mx - (mx - TREE.panX) * (newZoom / TREE.zoom);
    TREE.panY = my - (my - TREE.panY) * (newZoom / TREE.zoom);
    TREE.zoom = newZoom;
    applyTransform();
}

function initCanvas() {
    const canvas = document.getElementById('tree-canvas');
    if (!canvas) return;

    canvas.addEventListener('mousedown', (e) => {
        if (e.button === 1 || e.button === 2) {
            e.preventDefault();
            cancelAnimationFrame(TREE._panAnimFrame);
            TREE.isPanning = true;
            TREE.panStartX = e.clientX - TREE.panX;
            TREE.panStartY = e.clientY - TREE.panY;
            canvas.style.cursor = 'grabbing';
            return;
        }
        if (e.target === canvas || e.target.id === 'tree-nodes') {
            e.preventDefault();
            cancelAnimationFrame(TREE._panAnimFrame);
            TREE.isPanning = true;
            TREE._panMovedDist = 0;
            TREE._panDownX = e.clientX;
            TREE._panDownY = e.clientY;
            TREE.panStartX = e.clientX - TREE.panX;
            TREE.panStartY = e.clientY - TREE.panY;
            canvas.style.cursor = 'grabbing';
            _closeTreeJumpMenu();
            _closeTreeLayoutMenu();
            _closeTreeScopeMenu();
        }
    });

    canvas.addEventListener('mousemove', (e) => {
        if (TREE.isPanning) {
            TREE._panMovedDist = Math.max(
                TREE._panMovedDist || 0,
                Math.hypot(e.clientX - (TREE._panDownX || e.clientX), e.clientY - (TREE._panDownY || e.clientY))
            );
            TREE.panX = e.clientX - TREE.panStartX;
            TREE.panY = e.clientY - TREE.panStartY;
            _hideGalaxyTooltip();
            applyTransform();
            return;
        }
        // Interactive Galaxy star hover hit-testing (only when pointer isn't over a DOM card)
        if (TREE._galaxy && !e.target.closest('.tree-node-card, #tree-toolbar, #tree-minimap, #tree-inspector')) {
            const rect = canvas.getBoundingClientRect();
            const mx = e.clientX - rect.left;
            const my = e.clientY - rect.top;
            const hit = _hitTestGalaxyStar(mx, my);
            const hitId = hit ? hit.rootId : null;
            if (hitId !== TREE._hoveredStarRootId) {
                TREE._hoveredStarRootId = hitId;
                scheduleGalaxyRender();
            }
            if (hit) {
                canvas.style.cursor = 'pointer';
                _showGalaxyTooltip(hit, mx, my, rect.width, rect.height);
            } else {
                canvas.style.cursor = '';
                _hideGalaxyTooltip();
            }
        } else if (TREE._hoveredStarRootId != null) {
            TREE._hoveredStarRootId = null;
            _hideGalaxyTooltip();
            scheduleGalaxyRender();
        }
    });

    const stopPan = (e) => {
        if (TREE.isPanning) {
            const moved = TREE._panMovedDist || 0;
            TREE.isPanning = false;
            canvas.style.cursor = '';
            // Click (not drag) on a galaxy star flies smoothly into that thread and auto-blooms it!
            if (moved < 5 && e && e.type === 'mouseup' && TREE._galaxy
                && !e.target?.closest?.('.tree-node-card, #tree-toolbar, #tree-minimap, #tree-inspector')) {
                const rect = canvas.getBoundingClientRect();
                const hit = _hitTestGalaxyStar(e.clientX - rect.left, e.clientY - rect.top);
                if (hit) {
                    _hideGalaxyTooltip();
                    flyToGalaxyStar(hit.rootId);
                }
            }
        }
    };
    canvas.addEventListener('mouseup', stopPan);
    window.addEventListener('mouseup', stopPan);
    canvas.addEventListener('mouseleave', () => {
        if (TREE.isPanning) {
            TREE.isPanning = false;
            canvas.style.cursor = '';
        }
        if (TREE._hoveredStarRootId != null) {
            TREE._hoveredStarRootId = null;
            _hideGalaxyTooltip();
            scheduleGalaxyRender();
        }
    });
    canvas.addEventListener('dblclick', async (e) => {
        if (!TREE._galaxy || e.target?.closest?.('.tree-node-card, #tree-toolbar, #tree-minimap, #tree-inspector')) return;
        const rect = canvas.getBoundingClientRect();
        const hit = _hitTestGalaxyStar(e.clientX - rect.left, e.clientY - rect.top);
        if (hit) {
            _hideGalaxyTooltip();
            await openTreeNodeInChat(hit.pinMsgId || hit.latestTip || hit.rootId);
        }
    });

    let _zoomHideTimer = null;
    canvas.addEventListener('wheel', (e) => {
        e.preventDefault();
        cancelAnimationFrame(TREE._panAnimFrame);
        const delta = e.deltaY > 0 ? 0.9 : 1.1;
        const newZoom = Math.max(0.04, Math.min(3.5, TREE.zoom * delta));

        const rect = canvas.getBoundingClientRect();
        const mx = e.clientX - rect.left;
        const my = e.clientY - rect.top;

        TREE.panX = mx - (mx - TREE.panX) * (newZoom / TREE.zoom);
        TREE.panY = my - (my - TREE.panY) * (newZoom / TREE.zoom);
        TREE.zoom = newZoom;
        applyTransform();
    }, { passive: false });

    canvas.addEventListener('contextmenu', (e) => e.preventDefault());

    // ── Touch: pan (1 finger) + pinch zoom (2 fingers) ──
    let _lastPinchDist = 0;
    TREE._touchMoved = false;

    canvas.addEventListener('touchstart', (e) => {
        if (e.touches.length === 1) {
            const t = e.touches[0];
            TREE._touchMoved = false;
            if (e.target === canvas || e.target.id === 'tree-nodes') {
                cancelAnimationFrame(TREE._panAnimFrame);
                TREE.isPanning = true;
                TREE.panStartX = t.clientX - TREE.panX;
                TREE.panStartY = t.clientY - TREE.panY;
            }
        } else if (e.touches.length === 2) {
            e.preventDefault();
            cancelAnimationFrame(TREE._panAnimFrame);
            TREE.isPanning = false;
            const dx = e.touches[0].clientX - e.touches[1].clientX;
            const dy = e.touches[0].clientY - e.touches[1].clientY;
            _lastPinchDist = Math.hypot(dx, dy);
        }
    }, { passive: false });

    canvas.addEventListener('touchmove', (e) => {
        if (e.touches.length === 1 && TREE.isPanning) {
            e.preventDefault();
            TREE._touchMoved = true;
            const t = e.touches[0];
            TREE.panX = t.clientX - TREE.panStartX;
            TREE.panY = t.clientY - TREE.panStartY;
            applyTransform();
        } else if (e.touches.length === 2) {
            e.preventDefault();
            TREE._touchMoved = true;
            const dx = e.touches[0].clientX - e.touches[1].clientX;
            const dy = e.touches[0].clientY - e.touches[1].clientY;
            const dist = Math.hypot(dx, dy);
            if (_lastPinchDist > 0) {
                const scale = dist / _lastPinchDist;
                const newZoom = Math.max(0.04, Math.min(3.5, TREE.zoom * scale));
                const cx = (e.touches[0].clientX + e.touches[1].clientX) / 2;
                const cy = (e.touches[0].clientY + e.touches[1].clientY) / 2;
                const rect = canvas.getBoundingClientRect();
                const mx = cx - rect.left;
                const my = cy - rect.top;
                TREE.panX = mx - (mx - TREE.panX) * (newZoom / TREE.zoom);
                TREE.panY = my - (my - TREE.panY) * (newZoom / TREE.zoom);
                TREE.zoom = newZoom;
                applyTransform();
            }
            _lastPinchDist = dist;
        }
    }, { passive: false });

    canvas.addEventListener('touchend', (e) => {
        if (e.touches.length < 2) _lastPinchDist = 0;
        if (e.touches.length === 0) TREE.isPanning = false;
    });

    window.addEventListener('loom-appearance-change', () => {
        if (State.currentView !== 'tree' || !TREE._vicinity) return;
        if (TREE._vicinity.svg) drawConnectors(TREE._vicinity.svg, TREE._vicinity.layout.nodes, TREE._vicinity.positions);
        scheduleGalaxyRender();
        renderTreeMinimap();
    });
    window.addEventListener('resize', () => {
        if (State.currentView !== 'tree' || !TREE._vicinity) return;
        scheduleGalaxyRender();
        renderTreeMinimap();
    });
}

// Nodes are built only inside the viewport plus this margin (tree pixels).
const VICINITY_MARGIN = 450;
const VICINITY_BATCH = 50;
const VICINITY_SPLASH_AT = 8;

function treeVisibleRect(margin = VICINITY_MARGIN) {
    const canvas = document.getElementById('tree-canvas');
    const w = canvas && canvas.clientWidth ? canvas.clientWidth : (window.innerWidth || 800);
    const h = canvas && canvas.clientHeight ? canvas.clientHeight : (window.innerHeight || 600);
    const zoom = Math.max(0.01, TREE.zoom || 1);
    const panX = Number.isFinite(TREE.panX) ? TREE.panX : 0;
    const panY = Number.isFinite(TREE.panY) ? TREE.panY : 0;
    return {
        x0: -panX / zoom - margin,
        y0: -panY / zoom - margin,
        x1: (w - panX) / zoom + margin,
        y1: (h - panY) / zoom + margin,
    };
}

function treeBoxInRect(box, rect) {
    if (!box) return false;
    return box.x + box.width >= rect.x0 && box.x <= rect.x1
        && box.y + box.height >= rect.y0 && box.y <= rect.y1;
}

function buildTreeNodeEl(v, node) {
    const el = createNode(node, v.branchNames, v);
    el.style.position = 'absolute';
    el.style.left = node.x + 'px';
    el.style.top = node.y + 'px';
    el.style.width = node.width + 'px';
    v.pillEls[String(node.data.id)] = el;
    return el;
}

let _treePillShownAt = 0;
let _treePillHideTimer = null;

function showTreeLoading(text) {
    const pill = document.getElementById('tree-loading-pill');
    if (!pill) return;
    clearTimeout(_treePillHideTimer);
    const label = pill.querySelector('.tree-loading-text');
    if (label) label.textContent = text || 'Drawing tree...';
    pill.classList.remove('hidden');
    _treePillShownAt = performance.now();
}

function hideTreeLoading(minDuration = 350) {
    const pill = document.getElementById('tree-loading-pill');
    if (!pill) return;
    clearTimeout(_treePillHideTimer);
    const elapsed = performance.now() - _treePillShownAt;
    const remaining = Math.max(0, minDuration - elapsed);
    _treePillHideTimer = setTimeout(() => {
        pill.classList.add('hidden');
    }, remaining);
}

async function materializeVicinity({ splash = false } = {}) {
    const v = TREE._vicinity;
    if (!v || TREE._activeLod === 'galaxy') return;
    if (v.busy) {
        v.queued = { splash: splash || Boolean(v.queued && v.queued.splash) };
        return;
    }
    v.busy = true;
    let modalShown = false;
    let pillShown = false;
    try {
        if (TREE._activeLod === 'galaxy') return;
        const rect = treeVisibleRect();
        const keep = treeVisibleRect(VICINITY_MARGIN * 2);
        const cullOffscreen = v.layout.nodes.length > 48;
        if (cullOffscreen) {
            for (const id of Object.keys(v.pillEls)) {
                if (!treeBoxInRect(v.positions[id], keep)) {
                    v.pillEls[id].remove();
                    delete v.pillEls[id];
                }
            }
        }
        let pending = v.layout.nodes.filter(n =>
            !v.pillEls[String(n.data.id)] && (!cullOffscreen || treeBoxInRect(v.positions[String(n.data.id)], rect)));
        if (pending.length === 0) {
            if (Object.keys(v.pillEls).length === 0 && v.layout.nodes.length > 0) {
                pending = v.layout.nodes.slice(0, Math.min(VICINITY_BATCH, v.layout.nodes.length));
            } else {
                return;
            }
        }
        if (splash && pending.length > VICINITY_SPLASH_AT) {
            showLoading(`Drawing tree... 0 of ${pending.length} nodes in view`);
            modalShown = true;
            await new Promise(r => requestAnimationFrame(() => r()));
        } else if (!splash && pending.length > VICINITY_SPLASH_AT) {
            showTreeLoading(`Drawing tree... 0 of ${pending.length} nodes in view`);
            pillShown = true;
            await new Promise(r => requestAnimationFrame(() => r()));
        }
        if (TREE._vicinity !== v || TREE._activeLod === 'galaxy') return;
        for (let start = 0; start < pending.length; start += VICINITY_BATCH) {
            if (TREE._vicinity !== v || TREE._activeLod === 'galaxy') return;
            const end = Math.min(start + VICINITY_BATCH, pending.length);
            const frag = document.createDocumentFragment();
            for (let i = start; i < end; i++) frag.appendChild(buildTreeNodeEl(v, pending[i]));
            v.container.appendChild(frag);
            if (modalShown) {
                const label = document.querySelector('#loading-overlay .loading-splash-text');
                if (label) label.textContent = `Drawing tree... ${end} of ${pending.length} nodes in view`;
            } else if (pillShown) {
                const label = document.querySelector('#tree-loading-pill .tree-loading-text');
                if (label) label.textContent = `Drawing tree... ${end} of ${pending.length} nodes in view`;
            }
            if (end < pending.length) await new Promise(r => requestAnimationFrame(() => setTimeout(r, 0)));
        }
        if (TREE.searchMatches.length > 0) applyTreeSearchHighlight();
        _applyTreeSelectionStyles();
    } finally {
        if (modalShown) hideLoading();
        if (pillShown) hideTreeLoading();
        v.busy = false;
        if (v.queued && TREE._vicinity === v) {
            const next = v.queued;
            v.queued = null;
            materializeVicinity(next);
        }
    }
}

function scheduleVicinity() {
    const v = TREE._vicinity;
    if (!v) return;
    if (v.raf) return;
    v.raf = requestAnimationFrame(() => {
        v.raf = 0;
        materializeVicinity({ splash: false });
    });
}

function applyTransform() {
    const inner = document.getElementById('tree-nodes');
    if (inner) {
        inner.style.transform = `translate(${TREE.panX}px, ${TREE.panY}px) scale(${TREE.zoom})`;
        inner.style.transformOrigin = '0 0';
        inner.classList.toggle('lod-mid', TREE.zoom < 0.36);
        inner.classList.toggle('lod-mini', TREE.zoom < 0.22);
        inner.classList.toggle('lod-micro', TREE.zoom < 0.10);
    }
    _updateZoomReadout();
    if (TREE._vicinity) {
        scheduleGalaxyRender();
        syncSemanticZoom();
        if (_effectiveSemanticLod(TREE.zoom) !== 'galaxy' && TREE._activeLod !== 'galaxy') {
            scheduleVicinity();
        }
        renderTreeMinimap();
    }
}

// ── Semantic-Zoom Galaxy Canvas, Hit-Testing, Flight Camera & Auto-Bloom ──

function _hitTestGalaxyStar(mx, my) {
    const g = TREE._galaxy;
    if (!g || !g.stars.length) return null;
    const zoom = TREE.zoom || 1;
    const panX = TREE.panX || 0;
    const panY = TREE.panY || 0;
    const lod = TREE._activeLod || _effectiveSemanticLod(zoom);
    let best = null;
    let bestDist = Infinity;
    for (const star of g.stars) {
        // Don't intercept clicks on stars already bloomed as interactive DOM cards
        if (lod !== 'galaxy' && TREE._bloomedRoots.has(star.rootId)) continue;
        const sx = star.gx * zoom + panX;
        const sy = star.gy * zoom + panY;
        const hitR = Math.max(14, Math.min(38, star.starR * Math.max(0.42, zoom * 1.15) + 8));
        const d = Math.hypot(mx - sx, my - sy);
        if (d <= hitR && d < bestDist) {
            bestDist = d;
            best = star;
        }
    }
    return best;
}

function _hideGalaxyTooltip() {
    const tip = document.getElementById('tree-galaxy-tooltip');
    if (tip) tip.classList.add('hidden');
}

function _showGalaxyTooltip(star, mx, my, vw, vh) {
    const tip = document.getElementById('tree-galaxy-tooltip');
    if (!tip || !star) return;
    const ago = star.latestAt && typeof formatTimeAgo === 'function' ? formatTimeAgo(star.latestAt) : '';
    const meta = [
        star.band,
        `${star.size} msg${star.size === 1 ? '' : 's'}`,
        star.forks > 0 ? `${star.forks} fork${star.forks === 1 ? '' : 's'}` : '',
        ago,
    ].filter(Boolean).join(' \u00b7 ');
    tip.innerHTML = `
        <div class="tree-galaxy-tooltip-title">${star.isPinned ? '<span class="tree-capsule-star">\u2605</span> ' : ''}${escapeHtml(star.title)}</div>
        <div class="tree-galaxy-tooltip-meta">${escapeHtml(meta)}</div>
        <div class="tree-galaxy-tooltip-hint">Click to fly in &amp; bloom \u00b7 Double-click for chat</div>
    `;
    tip.classList.remove('hidden');
    const tw = tip.offsetWidth || 240;
    const th = tip.offsetHeight || 72;
    const left = Math.max(10, Math.min(vw - tw - 12, mx + 16));
    const top = Math.max(64, Math.min(vh - th - 12, my - th / 2));
    tip.style.left = `${Math.round(left)}px`;
    tip.style.top = `${Math.round(top)}px`;
}

function scheduleGalaxyRender() {
    if (typeof requestAnimationFrame !== 'function') return;
    if (TREE._galaxyRaf) return;
    TREE._galaxyRaf = requestAnimationFrame(() => {
        TREE._galaxyRaf = 0;
        renderGalaxyCanvas();
    });
}

function renderGalaxyCanvas() {
    const gCanvas = document.getElementById('tree-galaxy-canvas');
    const host = document.getElementById('tree-canvas');
    const g = TREE._galaxy;
    if (!gCanvas || !host || !g || State.currentView !== 'tree') return;

    const rect = host.getBoundingClientRect();
    const W = Math.max(1, Math.round(rect.width || host.clientWidth || 800));
    const H = Math.max(1, Math.round(rect.height || host.clientHeight || 600));
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const pw = Math.round(W * dpr);
    const ph = Math.round(H * dpr);
    if (gCanvas.width !== pw || gCanvas.height !== ph) {
        gCanvas.width = pw;
        gCanvas.height = ph;
    }
    const ctx = gCanvas.getContext('2d');
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);

    const zoom = TREE.zoom || 1;
    const panX = TREE.panX || 0;
    const panY = TREE.panY || 0;
    const lod = TREE._activeLod || _effectiveSemanticLod(zoom);
    const palette = _treeThemePalette();
    const isGalaxyLod = lod === 'galaxy';
    const ox = panX;
    const oy = panY;

    const placedBoxes = [];
    // Reserve toolbar, origin core badge, minimap & bloomed DOM cards so canvas labels NEVER overlap cards or HUD
    placedBoxes.push({ x0: 0, y0: 0, x1: W, y1: 68 });
    if (isGalaxyLod) placedBoxes.push({ x0: ox - 92, y0: oy - 16, x1: ox + 92, y1: oy + 36 });
    if (TREE.showMinimap && W > 768) placedBoxes.push({ x0: 0, y0: H - 168, x1: 245, y1: H });
    const bloomedCardBoxes = [];
    if (!isGalaxyLod && TREE._vicinity) {
        const v = TREE._vicinity;
        for (const n of v.layout.nodes || []) {
            const p = v.positions?.[String(n.data.id)] || n;
            const bx0 = p.x * zoom + panX - 24;
            const by0 = p.y * zoom + panY - 18;
            const bx1 = (p.x + p.width) * zoom + panX + 24;
            const by1 = (p.y + (p.measuredHeight || p.height || 90)) * zoom + panY + 18;
            if (bx1 < 0 || bx0 > W || by1 < 0 || by0 > H) continue;
            const box = { x0: bx0, y0: by0, x1: bx1, y1: by1 };
            bloomedCardBoxes.push(box);
            placedBoxes.push(box);
        }
        for (const special of [TREE._originNodePos]) {
            if (!special) continue;
            const box = {
                x0: special.x * zoom + panX - 20,
                y0: special.y * zoom + panY - 16,
                x1: (special.x + special.width) * zoom + panX + 20,
                y1: (special.y + special.height) * zoom + panY + 16,
            };
            bloomedCardBoxes.push(box);
            placedBoxes.push(box);
        }
    }

    // 1. Subtle concentric Time-Ring orbital guides (only on large galaxy workspaces or zoomed-out Galaxy LOD)
    const ringAlpha = isGalaxyLod ? 0.34 : Math.max(0.06, Math.min(0.20, 0.26 - (zoom - 0.32) * 0.45));
    const pendingRingLabels = [];
    if ((g.isGalaxy || isGalaxyLod) && g.rings.length && ringAlpha > 0.05) {
        ctx.save();
        ctx.strokeStyle = palette.isStudio ? palette.inactive : 'rgba(130, 175, 225, 0.42)';
        ctx.lineWidth = 1;
        ctx.setLineDash([4, 6]);
        ctx.font = '600 11px "Space Grotesk", sans-serif';
        let lastLabelY = Infinity;
        for (const ring of g.rings) {
            const rx = ring.rx * zoom;
            const ry = ring.ry * zoom;
            if (rx < 18 || rx > Math.max(W, H) * 4) continue;
            ctx.globalAlpha = ringAlpha;
            ctx.beginPath();
            ctx.ellipse(ox, oy, rx, ry, 0, 0, Math.PI * 2);
            ctx.stroke();
            if (isGalaxyLod) {
                const lx = ox;
                const ly = oy - ry - 14;
                const rText = `${ring.label} (${ring.count})`;
                const rw = ctx.measureText(rText).width + 14;
                if (lx > 70 && lx < W - 70 && ly > 74 && ly < H - 44 && Math.abs(ly - lastLabelY) >= 22) {
                    lastLabelY = ly;
                    placedBoxes.push({ x0: lx - rw / 2 - 4, y0: ly - 10, x1: lx + rw / 2 + 4, y1: ly + 10 });
                    pendingRingLabels.push({ lx, ly, rw, rText });
                }
            }
        }
        ctx.restore();
    }

    // 2. Origin Core beacon at galaxy zoom (when DOM origin card is hidden)
    if (isGalaxyLod) {
        ctx.save();
        const grad = ctx.createRadialGradient(ox, oy, 2, ox, oy, Math.max(24, 54 * Math.max(0.35, zoom)));
        grad.addColorStop(0, palette.accent);
        grad.addColorStop(0.45, palette.viewportFill);
        grad.addColorStop(1, 'transparent');
        ctx.fillStyle = grad;
        ctx.beginPath();
        ctx.arc(ox, oy, Math.max(24, 54 * Math.max(0.35, zoom)), 0, Math.PI * 2);
        ctx.fill();

        ctx.fillStyle = palette.accent;
        ctx.beginPath();
        ctx.arc(ox, oy, 6, 0, Math.PI * 2);
        ctx.fill();

        const coreTitle = State.currentConv?.title || 'Origin';
        const shortCore = coreTitle.length > 22 ? coreTitle.slice(0, 21) + '\u2026' : coreTitle;
        ctx.font = '600 11.5px "Space Grotesk", sans-serif';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        const cw = ctx.measureText(shortCore).width + 14;
        const cy = oy + 20;
        if (ox > 40 && ox < W - 40 && cy > 70 && cy < H - 44) {
            ctx.fillStyle = palette.isStudio ? 'rgba(20, 19, 18, 0.90)' : 'rgba(8, 11, 24, 0.88)';
            ctx.strokeStyle = palette.accent;
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.roundRect(ox - cw / 2, cy - 10, cw, 20, 6);
            ctx.fill();
            ctx.globalAlpha = 0.65;
            ctx.stroke();
            ctx.globalAlpha = 1;
            ctx.fillStyle = palette.accent;
            ctx.fillText(shortCore, ox, cy + 0.5);
        }
        ctx.restore();
    }

    // 3. Render galaxy thread stars + mini-constellation silhouettes
    const labelCandidates = [];
    const hoveredId = TREE._hoveredStarRootId;

    for (const star of g.stars) {
        const sx = star.gx * zoom + panX;
        const sy = star.gy * zoom + panY;
        const isBloomed = !isGalaxyLod && TREE._bloomedRoots.has(star.rootId);
        if (sx < -120 || sx > W + 120 || sy < -120 || sy > H + 120) continue;

        if (isBloomed) {
            // Subtle pocket aura behind bloomed DOM canopy on large galaxy workspaces
            if (g.isGalaxy) {
                ctx.save();
                ctx.globalAlpha = 0.08;
                ctx.strokeStyle = star.isActive ? palette.accent : (star.isPinned ? palette.warning : palette.inactive);
                ctx.lineWidth = 1.5;
                ctx.beginPath();
                ctx.arc(sx, sy, Math.max(36, 95 * zoom), 0, Math.PI * 2);
                ctx.stroke();
                ctx.restore();
            }
            continue;
        }

        const isHover = hoveredId != null && Number(hoveredId) === Number(star.rootId);
        const behindCard = !isGalaxyLod && bloomedCardBoxes.some(b => sx >= b.x0 && sx <= b.x1 && sy >= b.y0 && sy <= b.y1);
        const dimFactor = isHover ? 1 : (behindCard ? 0.14 : (isGalaxyLod ? 1 : 0.42));
        const r = Math.max(3.2, Math.min(22, star.starR * Math.max(0.26, Math.min(0.82, zoom * 1.05))));
        const color = star.isActive
            ? palette.accent
            : star.isPinned
                ? palette.warning
                : (star.size >= 25 ? palette.userNode : palette.assistantNode);

        ctx.save();
        // Faint radial tether to core for Ring 1 landmarks & active star (zero 360-line spiderweb!)
        if (star.ring <= 1 || star.isActive || isHover) {
            ctx.globalAlpha = (isHover ? 0.55 : (star.isActive ? 0.42 : 0.16)) * dimFactor;
            ctx.strokeStyle = star.isActive ? palette.accent : (star.isPinned ? palette.warning : palette.origin);
            ctx.lineWidth = isHover || star.isActive ? 1.5 : 1;
            ctx.setLineDash(star.isActive ? [] : [3, 5]);
            ctx.beginPath();
            ctx.moveTo(ox, oy);
            ctx.lineTo(sx, sy);
            ctx.stroke();
            ctx.setLineDash([]);
        }

        // Mini-constellation branch arms for heavier forked threads
        if (star.miniArms.length && (r >= 5 || isHover || star.isPinned || star.isActive)) {
            const armScale = Math.max(0.28, Math.min(0.95, zoom * 1.15));
            ctx.strokeStyle = color;
            ctx.lineWidth = 1;
            ctx.globalAlpha = (isHover ? 0.65 : 0.36) * dimFactor;
            for (const [adx, ady, isPinArm] of star.miniArms) {
                const ax = sx + adx * armScale;
                const ay = sy + ady * armScale;
                ctx.beginPath();
                ctx.moveTo(sx, sy);
                ctx.lineTo(ax, ay);
                ctx.stroke();
                ctx.fillStyle = isPinArm ? palette.warning : color;
                ctx.beginPath();
                ctx.arc(ax, ay, Math.max(1.6, r * 0.22), 0, Math.PI * 2);
                ctx.fill();
            }
        }

        // Soft star nebula halo for pinned, active, hovered, or heavy threads
        if (star.isActive || star.isPinned || isHover || star.size >= 20) {
            const haloR = r * (isHover ? 2.8 : star.isActive ? 2.5 : 2.0);
            const grad = ctx.createRadialGradient(sx, sy, r * 0.2, sx, sy, haloR);
            grad.addColorStop(0, color);
            grad.addColorStop(1, 'transparent');
            ctx.globalAlpha = (isHover ? 0.52 : (star.isActive ? 0.42 : 0.24)) * dimFactor;
            ctx.fillStyle = grad;
            ctx.beginPath();
            ctx.arc(sx, sy, haloR, 0, Math.PI * 2);
            ctx.fill();
        }

        // Crisp star core
        ctx.globalAlpha = (isHover || star.isActive || star.isPinned ? 0.96 : 0.78) * dimFactor;
        ctx.fillStyle = color;
        ctx.beginPath();
        ctx.arc(sx, sy, isHover ? r * 1.25 : r, 0, Math.PI * 2);
        ctx.fill();

        if (star.isActive || star.isPinned || isHover) {
            ctx.strokeStyle = isHover ? palette.selected : color;
            ctx.lineWidth = isHover ? 2 : 1.4;
            ctx.globalAlpha = 0.92 * dimFactor;
            ctx.beginPath();
            ctx.arc(sx, sy, r + (isHover ? 5 : 3.5), 0, Math.PI * 2);
            ctx.stroke();
        }
        ctx.restore();

        if (behindCard && !isHover) continue;
        const prio = (isHover ? 100000 : 0) + (star.isActive ? 50000 : 0) + (star.isPinned ? 10000 : 0) + star.size;
        if (isHover || star.isActive || star.isPinned || (isGalaxyLod && star.size >= 14)) {
            labelCandidates.push({ star, sx, sy, r, prio, isHover });
        }
    }

    // 4. Collision-free screen-space landmark labels fanning radially outward (left half -> left, right half -> right)
    labelCandidates.sort((a, b) => b.prio - a.prio);
    const maxLabels = isGalaxyLod ? 14 : 5;

    ctx.save();
    ctx.font = '500 11.5px "Space Grotesk", sans-serif';
    ctx.textBaseline = 'middle';
    let drawnLabels = 0;
    for (const item of labelCandidates) {
        if (drawnLabels >= maxLabels) break;
        const { star, sx, sy, r, isHover } = item;
        const prefix = star.isPinned ? '\u2605 ' : star.isActive ? '\u25ce ' : '';
        const text = prefix + (star.title.length > 26 ? star.title.slice(0, 25) + '\u2026' : star.title);
        const tw = ctx.measureText(text).width + 12;
        const th = 20;
        const placeLeft = sx < ox - 12;
        const lx = placeLeft ? (sx - r - 8 - tw) : (sx + r + 8);
        const ly = sy;
        const box = { x0: lx - 4, y0: ly - th / 2 - 3, x1: lx + tw + 4, y1: ly + th / 2 + 3 };
        if (box.x0 < 8 || box.x1 > W - 8 || box.y0 < 68 || box.y1 > H - 44) continue;
        if (!isHover && placedBoxes.some(b => box.x0 < b.x1 && box.x1 > b.x0 && box.y0 < b.y1 && box.y1 > b.y0)) {
            continue;
        }
        placedBoxes.push(box);
        drawnLabels++;

        ctx.globalAlpha = isGalaxyLod || isHover ? 1 : 0.72;
        ctx.fillStyle = palette.isStudio ? 'rgba(20, 19, 18, 0.88)' : 'rgba(8, 11, 24, 0.84)';
        ctx.strokeStyle = star.isActive ? palette.accent : star.isPinned ? palette.warning : palette.inactive;
        ctx.lineWidth = 0.75;
        ctx.beginPath();
        ctx.roundRect(lx - 2, ly - th / 2, tw, th, 5);
        ctx.fill();
        ctx.globalAlpha = (isHover || star.isActive || star.isPinned ? 0.68 : 0.34) * (isGalaxyLod || isHover ? 1 : 0.72);
        ctx.stroke();
        ctx.globalAlpha = isGalaxyLod || isHover ? 1 : 0.78;
        ctx.fillStyle = star.isActive ? palette.accent : star.isPinned ? palette.warning : '#e2e8f0';
        ctx.fillText(text, lx + 4, ly + 0.5);
    }
    if (pendingRingLabels.length) {
        ctx.font = '600 11px "Space Grotesk", sans-serif';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        for (const rl of pendingRingLabels) {
            ctx.globalAlpha = 0.90;
            ctx.fillStyle = palette.isStudio ? 'rgba(20, 19, 18, 0.90)' : 'rgba(8, 11, 24, 0.86)';
            ctx.beginPath();
            ctx.roundRect(rl.lx - rl.rw / 2, rl.ly - 8.5, rl.rw, 17, 5);
            ctx.fill();
            ctx.globalAlpha = 0.92;
            ctx.fillStyle = palette.isStudio ? palette.selected : 'rgba(218, 234, 255, 0.96)';
            ctx.fillText(rl.rText, rl.lx, rl.ly + 0.5);
        }
    }
    ctx.restore();
}

function flyToWorldPoint(wx, wy, targetZoom = 0.80, { immediate = false, onArrive = null } = {}) {
    const canvas = document.getElementById('tree-canvas');
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    const w = rect.width || canvas.clientWidth || window.innerWidth || 800;
    const h = rect.height || canvas.clientHeight || window.innerHeight || 600;
    const targetPanX = w / 2 - wx * targetZoom;
    const targetPanY = h * 0.48 - wy * targetZoom;

    cancelAnimationFrame(TREE._panAnimFrame);
    if (immediate) {
        TREE.zoom = targetZoom;
        TREE.panX = targetPanX;
        TREE.panY = targetPanY;
        applyTransform();
        if (typeof onArrive === 'function') onArrive();
        return;
    }

    function step() {
        const dx = targetPanX - TREE.panX;
        const dy = targetPanY - TREE.panY;
        const dz = targetZoom - TREE.zoom;
        if (Math.abs(dx) < 1 && Math.abs(dy) < 1 && Math.abs(dz) < 0.006) {
            TREE.zoom = targetZoom;
            TREE.panX = targetPanX;
            TREE.panY = targetPanY;
            applyTransform();
            if (typeof onArrive === 'function') onArrive();
            return;
        }
        TREE.panX += dx * 0.22;
        TREE.panY += dy * 0.22;
        TREE.zoom += dz * 0.22;
        applyTransform();
        TREE._panAnimFrame = requestAnimationFrame(step);
    }
    step();
}

function flyToGalaxyOverview({ immediate = false } = {}) {
    const g = TREE._galaxy;
    const canvas = document.getElementById('tree-canvas');
    if (!g || !canvas) {
        centerLoom();
        return;
    }
    const rect = canvas.getBoundingClientRect();
    const vw = rect.width || canvas.clientWidth || window.innerWidth || 800;
    const vh = rect.height || canvas.clientHeight || window.innerHeight || 600;
    const { minX, minY, maxX, maxY } = g.bounds;
    const contentW = Math.max(400, maxX - minX);
    const contentH = Math.max(300, maxY - minY);
    const padX = 40;
    const padTop = 74;
    const padBottom = 64;
    const availW = Math.max(200, vw - padX * 2);
    const availH = Math.max(160, vh - padTop - padBottom);
    const targetZoom = Math.min(0.28, Math.max(0.05, Math.min(availW / contentW, availH / contentH)));
    const cx = (minX + maxX) / 2;
    const cy = (minY + maxY) / 2;
    closeTreeInspector();
    flyToWorldPoint(cx, cy, targetZoom, { immediate });
}

function flyToGalaxyStar(rootId, { targetZoom = null, immediate = false, selectMsgId = null } = {}) {
    const g = TREE._galaxy;
    const star = g?.starByRoot?.get(rootId) || g?.starByRoot?.get(Number(rootId));
    if (!star) return;
    TREE._pinnedBloomRoot = star.rootId;
    const desiredZoom = targetZoom != null
        ? targetZoom
        : (selectMsgId == null && (star.forks >= 4 || star.size >= 40) ? 0.52 : 0.82);
    if (selectMsgId != null) TREE.selectedId = selectMsgId;
    else TREE.selectedId = star.pinMsgId || star.rootId;
    flyToWorldPoint(star.gx, star.gy, desiredZoom, {
        immediate,
        onArrive: async () => {
            await _rebuildBloomedCanopy({ force: true });
            const v = TREE._vicinity;
            const focusId = selectMsgId != null ? selectMsgId : (star.pinMsgId || star.rootId);
            if (v && focusId != null && !v.positions[String(focusId)]) {
                let unfolded = false;
                for (const stub of Object.values(v.branchStubById || {})) {
                    if (stub.hiddenIds.includes(focusId)) {
                        if (stub.isManualCoarse) TREE.collapsedBranches.delete(stub.coarseParentId);
                        else TREE.expandedBranches.add(stub.branchRootId);
                        unfolded = true;
                        break;
                    }
                }
                for (const run of Object.values(v.runById || {})) {
                    if (run.hiddenIds.includes(focusId)) {
                        TREE.expandedRuns.add(run.runKey);
                        unfolded = true;
                        break;
                    }
                }
                if (unfolded) {
                    TREE._threadLayoutCache.clear();
                    TREE._cacheVersion++;
                    await _rebuildBloomedCanopy({ force: true });
                }
            }
            if (selectMsgId != null && TREE._vicinity?.positions?.[String(selectMsgId)]) {
                selectTreeNode(selectMsgId);
                panToNode(selectMsgId, { immediate: true, targetZoom: Math.max(0.84, desiredZoom) });
            } else if (TREE.selectedId != null) {
                _applyTreeSelectionStyles();
                renderTreeInspector();
            }
        },
    });
}

function _getCachedThreadLayout(rootId, grain, layoutMode) {
    const v = TREE._vicinity;
    if (!v) return null;
    const key = `${rootId}:${grain}:${layoutMode}:${TREE._cacheVersion}`;
    if (TREE._threadLayoutCache.has(key)) return TREE._threadLayoutCache.get(key);

    const projected = computeCoarseGrainedThread(rootId, v.rawNodeMap, v.rawChildrenMap, {
        grain,
        activeLeafId: v.activeLeafId,
        activeAncestors: v.activeAncestors,
        pinIds: v.pinIds,
        bookmarkIds: v.bookmarkIds,
        searchMatchIds: new Set((TREE.searchMatches || []).map(Number)),
        expandedRuns: TREE.expandedRuns,
        expandedBranches: TREE.expandedBranches,
        collapsedBranches: TREE.collapsedBranches,
        stats: v.stats,
    });
    const layout = computeLayout(projected.roots, projected.nodeMap, projected.childrenMap, v.branchNames, layoutMode);
    const entry = { projected, layout };
    // Keep cache bounded (LRU-style cap at 24 threads so RAM stays tiny)
    if (TREE._threadLayoutCache.size >= 24) {
        const oldest = TREE._threadLayoutCache.keys().next().value;
        TREE._threadLayoutCache.delete(oldest);
    }
    TREE._threadLayoutCache.set(key, entry);
    return entry;
}

function _selectViewportBloomRoots() {
    const g = TREE._galaxy;
    if (!g || !g.isGalaxy) return new Set(g ? g.stars.map(s => s.rootId) : []);
    const canvas = document.getElementById('tree-canvas');
    const rect = canvas?.getBoundingClientRect();
    const vw = rect?.width || canvas?.clientWidth || window.innerWidth || 800;
    const vh = rect?.height || canvas?.clientHeight || window.innerHeight || 600;
    const zoom = Math.max(0.01, TREE.zoom || 1);
    const viewCx = (vw / 2 - (TREE.panX || 0)) / zoom;
    const viewCy = (vh / 2 - (TREE.panY || 0)) / zoom;
    const viewRadius = Math.hypot(vw, vh) / (2 * zoom) + 280;

    const candidates = [];
    for (const star of g.stars) {
        const dist = Math.hypot(star.gx - viewCx, star.gy - viewCy);
        if (dist <= viewRadius || star.rootId === TREE._pinnedBloomRoot) {
            candidates.push({ star, dist });
        }
    }
    candidates.sort((a, b) => a.dist - b.dist);

    const chosen = new Set();
    // Keep explicitly flown-to / focused star while it remains near the viewport
    if (TREE._pinnedBloomRoot != null && g.starByRoot.has(TREE._pinnedBloomRoot)) {
        const pinnedStar = g.starByRoot.get(TREE._pinnedBloomRoot);
        if (Math.hypot(pinnedStar.gx - viewCx, pinnedStar.gy - viewCy) <= viewRadius * 1.15) {
            chosen.add(TREE._pinnedBloomRoot);
            return chosen;
        }
        TREE._pinnedBloomRoot = null;
    }
    // Bloom the single thread star nearest the viewport center so adjacent constellations never collide
    if (candidates.length > 0) {
        chosen.add(candidates[0].star.rootId);
        return chosen;
    }
    if (g.activeRootId != null) {
        const actStar = g.starByRoot.get(g.activeRootId);
        if (actStar && Math.hypot(actStar.gx - viewCx, actStar.gy - viewCy) <= viewRadius * 1.5) {
            chosen.add(g.activeRootId);
        }
    }
    return chosen;
}

function _rebuildBloomedCanopy({ force = false } = {}) {
    const v = TREE._vicinity;
    const g = TREE._galaxy;
    if (!v || !g || State.currentView !== 'tree') return;

    const nextLod = _effectiveSemanticLod(TREE.zoom);
    const nextRoots = nextLod === 'galaxy' ? new Set() : _selectViewportBloomRoots();

    const sameRoots = nextRoots.size === TREE._bloomedRoots.size
        && [...nextRoots].every(id => TREE._bloomedRoots.has(id));
    if (!force && nextLod === TREE._activeLod && sameRoots) {
        _updateGrainToggleUI();
        return;
    }

    TREE._activeLod = nextLod;
    TREE._bloomedRoots = nextRoots;
    _updateGrainToggleUI();

    const container = v.container;
    if (!container) return;

    // Galaxy LOD: zero message DOM cards! Everything renders at 60fps on #tree-galaxy-canvas.
    if (nextLod === 'galaxy') {
        if (v.raf) {
            cancelAnimationFrame(v.raf);
            v.raf = 0;
        }
        v.queued = null;
        for (const el of Object.values(v.pillEls)) el.remove();
        v.pillEls = {};
        v.layout = { nodes: [], totalWidth: 1, totalHeight: 1 };
        v.positions = {};
        if (v.svg) v.svg.innerHTML = '';
        container.querySelector('.tree-origin-root')?.classList.add('hidden');
        scheduleGalaxyRender();
        renderTreeMinimap();
        return;
    }

    container.querySelector('.tree-origin-root')?.classList.remove('hidden');

    const grain = nextLod === 'skeleton' ? 'skeleton' : nextLod === 'fine' ? 'fine' : 'compact';
    const activeLayoutMode = TREE.layoutMode || (TREE.vertical ? 'vertical' : 'horizontal');

    // Non-galaxy small workspace: re-project all roots if grain changed
    if (!g.isGalaxy) {
        if (!force && v._lastSmallGrain === grain) {
            scheduleGalaxyRender();
            return;
        }
        v._lastSmallGrain = grain;
        const combinedNodes = [];
        const combinedNodeMap = {};
        const combinedChildren = {};
        const combinedRoots = [];
        const combinedRunById = {};
        const combinedStubs = {};
        for (const rid of v.rawRoots) {
            const p = computeCoarseGrainedThread(rid, v.rawNodeMap, v.rawChildrenMap, {
                grain,
                activeLeafId: v.activeLeafId,
                activeAncestors: v.activeAncestors,
                pinIds: v.pinIds,
                bookmarkIds: v.bookmarkIds,
                searchMatchIds: new Set((TREE.searchMatches || []).map(Number)),
                expandedRuns: TREE.expandedRuns,
                expandedBranches: TREE.expandedBranches,
                collapsedBranches: TREE.collapsedBranches,
                stats: v.stats,
            });
            combinedRoots.push(...p.roots);
            Object.assign(combinedNodeMap, p.nodeMap);
            Object.assign(combinedChildren, p.childrenMap);
            Object.assign(combinedRunById, p.runById);
            Object.assign(combinedStubs, p.branchStubById);
        }
        const layout = computeLayout(combinedRoots, combinedNodeMap, combinedChildren, v.branchNames, activeLayoutMode);
        const positions = {};
        for (const n of layout.nodes) positions[String(n.data.id)] = { x: n.x, y: n.y, width: n.width, height: n.height };
        for (const el of Object.values(v.pillEls)) el.remove();
        v.pillEls = {};
        v.layout = layout;
        v.positions = positions;
        v.compactNodeMap = combinedNodeMap;
        v.compactRoots = combinedRoots;
        v.runById = combinedRunById;
        v.branchStubById = combinedStubs;
        return materializeVicinity({ splash: false }).then(() => {
            if (TREE._vicinity !== v) return;
            for (const n of v.layout.nodes) {
                const el = v.pillEls[String(n.data.id)];
                if (el) {
                    v.positions[String(n.data.id)].height = el.offsetHeight;
                    v.positions[String(n.data.id)].measuredHeight = el.offsetHeight;
                }
            }
            drawConnectors(v.svg, v.layout.nodes, v.positions);
            scheduleGalaxyRender();
            renderTreeMinimap();
        });
    }

    // Large Galaxy workspace: bloom ONLY the 1–2 viewport-selected threads anchored at their galaxy coordinates!
    const bloomNodes = [];
    const bloomPositions = {};
    const bloomNodeMap = {};
    const bloomRoots = [];
    const bloomRunById = {};
    const bloomStubs = {};

    for (const rid of nextRoots) {
        const star = g.starByRoot.get(rid);
        if (!star) continue;
        const cached = _getCachedThreadLayout(rid, grain, activeLayoutMode);
        if (!cached) continue;
        const { projected, layout } = cached;

        // Anchor the active thread right beside Origin Core (0, 0), and every other thread right at its galaxy star (gx, gy)!
        let offX = 0;
        let offY = 0;
        if (!star.isActive && layout.nodes.length) {
            let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
            for (const n of layout.nodes) {
                minX = Math.min(minX, n.x);
                maxX = Math.max(maxX, n.x + n.width);
                minY = Math.min(minY, n.y);
                maxY = Math.max(maxY, n.y + (n.visualH || n.height));
            }
            offX = Math.round(star.gx - (minX + maxX) / 2);
            offY = Math.round(star.gy - (minY + maxY) / 2);
        }

        bloomRoots.push(...projected.roots);
        Object.assign(bloomNodeMap, projected.nodeMap);
        Object.assign(bloomRunById, projected.runById);
        Object.assign(bloomStubs, projected.branchStubById);
        for (const n of layout.nodes) {
            const shifted = { ...n, x: n.x + offX, y: n.y + offY };
            bloomNodes.push(shifted);
            bloomPositions[String(n.data.id)] = {
                x: shifted.x,
                y: shifted.y,
                width: shifted.width,
                height: shifted.height,
            };
        }
    }

    for (const el of Object.values(v.pillEls)) el.remove();
    v.pillEls = {};
    v.layout = { nodes: bloomNodes, totalWidth: 1, totalHeight: 1 };
    v.positions = bloomPositions;
    v.compactNodeMap = bloomNodeMap;
    v.compactRoots = bloomRoots;
    v.runById = bloomRunById;
    v.branchStubById = bloomStubs;

    return materializeVicinity({ splash: false }).then(() => {
        if (TREE._vicinity !== v || TREE._activeLod === 'galaxy') return;
        for (const n of v.layout.nodes) {
            const el = v.pillEls[String(n.data.id)];
            if (el) {
                v.positions[String(n.data.id)].height = el.offsetHeight;
                v.positions[String(n.data.id)].measuredHeight = el.offsetHeight;
            }
        }
        drawConnectors(v.svg, v.layout.nodes, v.positions);
        scheduleGalaxyRender();
        renderTreeMinimap();
    });
}

function syncSemanticZoom() {
    if (!TREE._galaxy || !TREE._vicinity || State.currentView !== 'tree') return;
    if (TREE._bloomRaf) return;
    TREE._bloomRaf = requestAnimationFrame(() => {
        TREE._bloomRaf = 0;
        _rebuildBloomedCanopy();
    });
}

function resetCanvasView() {
    TREE.panX = 40;
    TREE.panY = 40;
    TREE.zoom = 1;
    applyTransform();
}

function _computeFitTransform(subsetIds = null) {
    const canvas = document.getElementById('tree-canvas');
    const nodesContainer = document.getElementById('tree-nodes');
    if (!canvas || !nodesContainer) return null;

    const filterSet = subsetIds instanceof Set ? subsetIds : null;
    const boxes = TREE._vicinity
        ? TREE._vicinity.layout.nodes
            .filter(n => !filterSet || filterSet.has(String(n.data.id)))
            .map(n => {
                const pos = TREE._vicinity.positions[String(n.data.id)];
                const measuredH = pos?.measuredHeight || pos?.height || n.height || 56;
                const estH = (n.data?.isRun || n.data?.isBranchStub || n.data?.isArchiveCluster)
                    ? Math.max(measuredH, n.height || TREE.runPillHeight)
                    : n.data?.isThreadCapsule
                        ? Math.max(measuredH, TREE.capsuleHeight)
                        : Math.max(measuredH, 98);
                return { x: n.x, y: n.y, w: n.width, h: estH };
            })
        : [...nodesContainer.querySelectorAll('.tree-node-card')].map(el => ({
            x: parseFloat(el.style.left), y: parseFloat(el.style.top),
            w: el.offsetWidth, h: el.offsetHeight,
        }));
    if (TREE._originNodePos && (!filterSet || filterSet.has('origin'))) {
        boxes.push({
            x: TREE._originNodePos.x, y: TREE._originNodePos.y,
            w: TREE._originNodePos.width, h: TREE._originNodePos.height,
        });
    }
    if (boxes.length === 0) return null;

    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    for (const b of boxes) {
        minX = Math.min(minX, b.x);
        minY = Math.min(minY, b.y);
        maxX = Math.max(maxX, b.x + b.w);
        maxY = Math.max(maxY, b.y + b.h);
    }

    const contentW = Math.max(1, maxX - minX);
    const contentH = Math.max(1, maxY - minY);
    const canvasRect = canvas.getBoundingClientRect();
    const toolbarEl = document.getElementById('tree-toolbar');
    const toolbarH = toolbarEl && toolbarEl.offsetHeight ? toolbarEl.offsetHeight : 48;
    const vw = canvasRect.width || canvas.clientWidth || window.innerWidth || 800;
    const vh = canvasRect.height || canvas.clientHeight || window.innerHeight || 600;
    const padX = vw <= 480 ? 20 : 56;
    const padTop = Math.max(76, toolbarH + 26);
    const minimapClear = TREE.showMinimap && vh > 520 && vw > 768 ? 148 : 72;
    const padBottom = vh <= 480 ? 24 : minimapClear;
    const availW = Math.max(180, vw - padX * 2);
    const availH = Math.max(140, vh - padTop - padBottom);

    const zoom = Math.min(1.05, Math.max(0.08, Math.min(availW / contentW, availH / contentH)));
    const panX = padX + (availW - contentW * zoom) / 2 - minX * zoom;
    const panY = padTop + (availH - contentH * zoom) / 2 - minY * zoom;
    return { zoom, panX, panY, minX, minY, maxX, maxY };
}

function centerLoom() {
    cancelAnimationFrame(TREE._panAnimFrame);
    const fit = _computeFitTransform();
    if (!fit) return;
    TREE.zoom = fit.zoom;
    TREE.panX = fit.panX;
    TREE.panY = fit.panY;
    applyTransform();
}

function panToNode(msgId, { immediate = false, targetZoom = null } = {}) {
    const key = String(msgId);
    const canvas = document.getElementById('tree-canvas');
    if (!canvas) return;

    let box = TREE._vicinity?.positions?.[key];
    let el = document.querySelector(`.tree-node-card[data-msg-id="${CSS.escape(key)}"]`);
    if (!el && TREE._vicinity) {
        const ln = TREE._vicinity.layout.nodes.find(n => String(n.data.id) === key);
        if (ln) {
            el = buildTreeNodeEl(TREE._vicinity, ln);
            TREE._vicinity.container.appendChild(el);
            box = TREE._vicinity.positions[key];
        }
    }
    if (!box && el) {
        box = {
            x: parseFloat(el.style.left),
            y: parseFloat(el.style.top),
            width: el.offsetWidth,
            height: el.offsetHeight,
        };
    }
    if (!box || isNaN(box.x) || isNaN(box.y)) return;

    const canvasRect = canvas.getBoundingClientRect();
    const w = canvasRect.width || canvas.clientWidth || window.innerWidth || 800;
    const h = canvasRect.height || canvas.clientHeight || window.innerHeight || 600;
    const desiredZoom = targetZoom != null ? targetZoom : Math.max(0.85, Math.min(TREE.zoom, 1.15));
    const targetPanX = w / 2 - (box.x + (box.width || TREE.nodeWidth) / 2) * desiredZoom;
    const verticalCenterRatio = w <= 768 ? 0.36 : 0.5;
    const targetPanY = h * verticalCenterRatio - (box.y + (box.height || TREE.nodeMinHeight) / 2) * desiredZoom;

    cancelAnimationFrame(TREE._panAnimFrame);
    if (immediate) {
        TREE.zoom = desiredZoom;
        TREE.panX = targetPanX;
        TREE.panY = targetPanY;
        applyTransform();
        return;
    }

    function animate() {
        const dx = targetPanX - TREE.panX;
        const dy = targetPanY - TREE.panY;
        const dz = desiredZoom - TREE.zoom;
        if (isNaN(dx) || isNaN(dy) || isNaN(dz) || (Math.abs(dx) < 0.6 && Math.abs(dy) < 0.6 && Math.abs(dz) < 0.005)) {
            if (!isNaN(targetPanX)) TREE.panX = targetPanX;
            if (!isNaN(targetPanY)) TREE.panY = targetPanY;
            if (!isNaN(desiredZoom)) TREE.zoom = desiredZoom;
            applyTransform();
            return;
        }
        TREE.panX += dx * 0.18;
        TREE.panY += dy * 0.18;
        TREE.zoom += dz * 0.18;
        applyTransform();
        TREE._panAnimFrame = requestAnimationFrame(animate);
    }
    animate();
}

function renderBookmarksPanel(targetListId) {
    const listIds = targetListId ? [targetListId] : ['bookmarks-list-global'];
    for (const listId of listIds) {
        const list = document.getElementById(listId);
        if (!list) continue;

        if (!State.bookmarks || State.bookmarks.length === 0) {
            list.innerHTML = '<div class="bookmarks-empty">No bookmarks yet. Click \u2b21 on a node to bookmark it.</div>';
            continue;
        }

        const grouped = {};
        for (const b of State.bookmarks) {
            const key = b.conversation_id;
            if (!grouped[key]) grouped[key] = { title: b.conversation_title || 'Untitled', mode: b.conversation_mode || 'weave', items: [] };
            grouped[key].items.push(b);
        }

        let html = '';
        for (const [convId, group] of Object.entries(grouped)) {
            html += `<div class="bookmark-conv-group">
                <div class="bookmark-conv-header">
                    <span class="bookmark-conv-name">${escapeHtml(group.title)}</span>
                    <span class="bookmark-mode-badge ${group.mode}">${({claude:'loom {claude}',local:'braid {local}',weave:'weave'})[group.mode]||group.mode}</span>
                </div>`;
            for (const b of group.items) {
                html += `<div class="bookmark-item" data-bookmark-id="${b.id}" data-msg-id="${b.message_id}" data-conv-id="${b.conversation_id}">
                    <div class="bookmark-item-header">
                        <span class="bookmark-icon">\u23e3</span>
                        <span class="bookmark-branch">${escapeHtml(b.branch_name || '?')}</span>
                        <button class="bookmark-delete-btn" title="Remove">&#x2715;</button>
                    </div>
                    <div class="bookmark-desc">
                        <span class="bookmark-desc-value" contenteditable="true"
                              data-bookmark-id="${b.id}"
                              data-original="${escapeHtml(b.description || '')}">${escapeHtml(b.description || 'Add description...')}</span>
                    </div>
                </div>`;
            }
            html += '</div>';
        }
        list.innerHTML = html;

        for (const item of list.querySelectorAll('.bookmark-item')) {
            item.addEventListener('click', async (e) => {
                if (e.target.closest('.bookmark-delete-btn') || e.target.closest('.bookmark-desc')) return;
                const msgId = parseInt(item.dataset.msgId);
                const convId = parseInt(item.dataset.convId);
                if (convId !== State.currentConvId) {
                    await loadConversation(convId);
                }
                State._skipLoadOnChat = true;
                switchView('chat');
                await switchToBranch(msgId, msgId);
                document.getElementById('bookmarks-panel-global')?.classList.add('hidden');
            });

            const delBtn = item.querySelector('.bookmark-delete-btn');
            if (delBtn) {
                delBtn.addEventListener('click', async (e) => {
                    e.stopPropagation();
                    const bmId = parseInt(item.dataset.bookmarkId);
                    await API.del(`/api/bookmarks/${bmId}`);
                    State.bookmarks = State.bookmarks.filter(b => b.id !== bmId);
                    renderBookmarksPanel();
                    if (typeof renderTree === 'function') renderTree();
                    showToast('Bookmark removed');
                });
            }
        }

        for (const el of list.querySelectorAll('.bookmark-desc-value')) {
            el.addEventListener('focus', () => {
                if (el.textContent === 'Add description...') el.textContent = '';
            });
            el.addEventListener('blur', async () => {
                const newVal = el.textContent.trim();
                const original = el.dataset.original;
                if (newVal === original || (!newVal && !original)) {
                    if (!newVal) el.textContent = 'Add description...';
                    return;
                }
                const bmId = parseInt(el.dataset.bookmarkId);
                await API.put(`/api/bookmarks/${bmId}`, { description: newVal });
                const bm = State.bookmarks.find(b => b.id === bmId);
                if (bm) bm.description = newVal;
                el.dataset.original = newVal;
                if (!newVal) el.textContent = 'Add description...';
            });
            el.addEventListener('click', (e) => e.stopPropagation());
        }
    }
}

// ── Quick-Jump Menu, Minimap, and Floating Inspector HUD ──

function _closeTreeJumpMenu() {
    const menu = document.getElementById('tree-jump-menu');
    const btn = document.getElementById('tree-jump-btn');
    if (menu) {
        menu.classList.add('hidden');
        menu.style.transform = '';
    }
    if (btn) btn.setAttribute('aria-expanded', 'false');
}

function _openTreeJumpMenu({ focusFilter = false } = {}) {
    const jumpBtn = document.getElementById('tree-jump-btn');
    const jumpMenu = document.getElementById('tree-jump-menu');
    if (!jumpBtn || !jumpMenu) return;
    _closeTreeLayoutMenu();
    _closeTreeScopeMenu();
    _renderTreeJumpMenu();
    jumpMenu.classList.remove('hidden');
    jumpBtn.setAttribute('aria-expanded', 'true');
    _clampTreePopover(jumpMenu);
    if (focusFilter) {
        const input = jumpMenu.querySelector('.tree-jump-filter');
        if (input) requestAnimationFrame(() => input.focus());
    }
}

function _renderTreeJumpMenu(filterQuery = '') {
    const menu = document.getElementById('tree-jump-menu');
    const v = TREE._vicinity;
    if (!menu || !v) return;

    const q = String(filterQuery || '').trim().toLowerCase();
    const pins = (State.branchPins || [])
        .filter(p => v.rawNodeMap[p.message_id])
        .filter(p => !q || (p.label || '').toLowerCase().includes(q) || (v.branchNames[p.message_id] || '').toLowerCase().includes(q));
    const threads = (v.rawRoots || []).map(rid => {
        const node = v.rawNodeMap[rid];
        const st = v.stats[rid] || { size: 1, tips: 1, latestTip: rid, latestAt: 0 };
        const preview = getNodeSummary(node);
        return { rid, node, st, preview, isCurrent: v.activeAncestors.has(rid) };
    }).filter(t => !q || t.preview.toLowerCase().includes(q) || (v.branchNames[t.rid] || '').toLowerCase().includes(q))
        .sort((a, b) => Number(b.isCurrent) - Number(a.isCurrent) || (b.st.latestAt - a.st.latestAt));

    const totalRawThreads = (v.rawRoots || []).length;
    const renderBody = () => {
        let html = '';
        if (pins.length) {
            html += '<div class="tree-jump-section"><h4>Pinned branches</h4>';
            for (const pin of pins) {
                const label = v.branchNames[pin.message_id] || `msg ${pin.message_id}`;
                html += `<button type="button" class="tree-jump-item" role="menuitem" data-jump-id="${pin.message_id}">
                    <span class="tree-jump-title"><span class="tree-jump-star">\u2605</span> ${escapeHtml(pin.label || 'Pinned branch')}</span>
                    <span class="tree-jump-sub">${escapeHtml(label)}</span>
                </button>`;
            }
            html += '</div>';
        }
        html += `<div class="tree-jump-section"><h4>Threads (${threads.length}${q ? ` / ${totalRawThreads}` : ''})</h4>`;
        const limit = q ? 80 : 40;
        for (const t of threads.slice(0, limit)) {
            const label = v.branchNames[t.rid] || '';
            const meta = [label, `${t.st.size} msg${t.st.size === 1 ? '' : 's'}`, t.st.tips > 1 ? `${t.st.tips} tips` : ''].filter(Boolean).join(' \u00b7 ');
            html += `<button type="button" class="tree-jump-item${t.isCurrent ? ' is-current' : ''}" role="menuitem" data-jump-id="${t.st.latestTip}">
                <span class="tree-jump-title">${escapeHtml(t.preview)}</span>
                <span class="tree-jump-sub">${t.isCurrent ? '<span class="tree-hud-tag tag-here">current</span>' : ''}${escapeHtml(meta)}</span>
            </button>`;
        }
        if (threads.length > limit) {
            html += `<div class="tree-jump-more">+${threads.length - limit} more — type above to filter</div>`;
        } else if (!threads.length && !pins.length) {
            html += '<div class="tree-jump-more">No matching threads</div>';
        }
        html += '</div>';
        return html;
    };

    const existingFilter = menu.querySelector('.tree-jump-filter');
    if (existingFilter && filterQuery !== undefined && menu.querySelector('.tree-jump-body')) {
        menu.querySelector('.tree-jump-body').innerHTML = renderBody();
    } else {
        const filterHtml = totalRawThreads > 10
            ? `<div class="tree-jump-filter-wrap"><input type="search" class="tree-jump-filter" placeholder="Filter ${totalRawThreads} threads..." value="${escapeHtml(filterQuery)}" autocomplete="off" spellcheck="false"></div>`
            : '';
        menu.innerHTML = `${filterHtml}<div class="tree-jump-body">${renderBody()}</div>`;
        const filterEl = menu.querySelector('.tree-jump-filter');
        if (filterEl) {
            filterEl.addEventListener('click', (e) => e.stopPropagation());
            filterEl.addEventListener('input', () => _renderTreeJumpMenu(filterEl.value));
        }
    }

    menu.querySelectorAll('[data-jump-id]').forEach(btn => {
        btn.addEventListener('click', () => {
            const targetId = Number(btn.dataset.jumpId);
            _closeTreeJumpMenu();
            _focusAndSelectTreeNode(targetId);
        });
    });
}

function _focusAndSelectTreeNode(targetId) {
    const v = TREE._vicinity;
    if (!v) return;
    const g = TREE._galaxy;
    let changed = false;

    // Unfold any manually coarse-grained ancestor blocking targetId
    let anc = v.rawNodeMap?.[targetId]?.parent_id;
    const seenAnc = new Set();
    while (anc != null && v.rawNodeMap?.[anc] && !seenAnc.has(anc)) {
        seenAnc.add(anc);
        if (TREE.collapsedBranches.has(anc) || TREE.collapsedBranches.has(Number(anc))) {
            TREE.collapsedBranches.delete(anc);
            TREE.collapsedBranches.delete(Number(anc));
            changed = true;
        }
        anc = v.rawNodeMap[anc].parent_id;
    }

    if (!v.positions[String(targetId)]) {
        for (const stub of Object.values(v.branchStubById || {})) {
            if (stub.hiddenIds.includes(targetId)) {
                if (stub.isManualCoarse) {
                    TREE.collapsedBranches.delete(stub.coarseParentId);
                    TREE.collapsedBranches.delete(Number(stub.coarseParentId));
                } else {
                    TREE.expandedBranches.add(stub.branchRootId);
                }
                changed = true;
                break;
            }
        }
        for (const run of Object.values(v.runById || {})) {
            if (run.hiddenIds.includes(targetId)) {
                TREE.expandedRuns.add(run.runKey);
                changed = true;
                break;
            }
        }
    }

    if (changed) {
        TREE._threadLayoutCache.clear();
        TREE._cacheVersion++;
    }

    if (g?.isGalaxy) {
        const rootId = _treeFindRootId(targetId, v.rawNodeMap || {});
        if (rootId != null && (TREE._activeLod === 'galaxy' || !TREE._bloomedRoots.has(rootId))) {
            flyToGalaxyStar(rootId, { targetZoom: 0.88, selectMsgId: targetId });
            return;
        }
        if (changed || !v.positions[String(targetId)]) {
            Promise.resolve(_rebuildBloomedCanopy({ force: true })).then(() => {
                selectTreeNode(targetId);
                panToNode(targetId, { targetZoom: 0.92 });
            });
            return;
        }
    } else if (changed || TREE._activeLod === 'galaxy') {
        if (TREE._activeLod === 'galaxy') {
            TREE.zoom = 0.85;
            applyTransform();
        }
        Promise.resolve(_rebuildBloomedCanopy({ force: true })).then(() => {
            selectTreeNode(targetId);
            panToNode(targetId, { targetZoom: 0.95 });
        });
        return;
    }

    selectTreeNode(targetId);
    panToNode(targetId, { targetZoom: 0.95 });
}

function _updateCompactToggleUI() {
    const btn = document.getElementById('tree-compact-toggle');
    if (!btn) return;
    btn.classList.toggle('active', TREE.compact);
    btn.setAttribute('aria-pressed', String(TREE.compact));
    btn.textContent = TREE.compact ? 'Compact' : 'All msgs';
    btn.title = TREE.compact
        ? 'Compact view: linear chains collapsed into pills (click for all messages)'
        : 'Showing every message (click to collapse long linear chains)';
}

function _updateMinimapToggleUI() {
    const btn = document.getElementById('tree-minimap-toggle');
    const wrap = document.getElementById('tree-minimap');
    if (btn) {
        btn.classList.toggle('active', TREE.showMinimap);
        btn.setAttribute('aria-pressed', String(TREE.showMinimap));
    }
    if (wrap) {
        wrap.classList.toggle('hidden', !TREE.showMinimap || State.currentView !== 'tree' || !TREE._vicinity);
    }
    if (TREE.showMinimap) renderTreeMinimap();
}

function renderTreeMinimap() {
    const wrap = document.getElementById('tree-minimap');
    const miniCanvas = document.getElementById('tree-minimap-canvas');
    const mainCanvas = document.getElementById('tree-canvas');
    const v = TREE._vicinity;
    if (!wrap || !miniCanvas || !mainCanvas || !v || !TREE.showMinimap || State.currentView !== 'tree') {
        if (wrap) wrap.classList.add('hidden');
        return;
    }
    wrap.classList.remove('hidden');

    const W = 204;
    const H = 128;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    if (miniCanvas.width !== Math.round(W * dpr) || miniCanvas.height !== Math.round(H * dpr)) {
        miniCanvas.width = Math.round(W * dpr);
        miniCanvas.height = Math.round(H * dpr);
        miniCanvas.style.width = `${W}px`;
        miniCanvas.style.height = `${H}px`;
    }
    const ctx = miniCanvas.getContext('2d');
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);

    const g = TREE._galaxy;
    const isGalaxyMap = !!g?.isGalaxy;
    const nodes = v.layout.nodes;
    if (!isGalaxyMap && !nodes.length) return;
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    if (isGalaxyMap && g.bounds) {
        minX = g.bounds.minX;
        minY = g.bounds.minY;
        maxX = g.bounds.maxX;
        maxY = g.bounds.maxY;
    }
    for (const n of nodes) {
        const p = v.positions[String(n.data.id)] || n;
        minX = Math.min(minX, p.x);
        minY = Math.min(minY, p.y);
        maxX = Math.max(maxX, p.x + p.width);
        maxY = Math.max(maxY, p.y + (p.height || n.height || 48));
    }
    if (TREE._originNodePos) {
        minX = Math.min(minX, TREE._originNodePos.x);
        minY = Math.min(minY, TREE._originNodePos.y);
        maxX = Math.max(maxX, TREE._originNodePos.x + TREE._originNodePos.width);
        maxY = Math.max(maxY, TREE._originNodePos.y + TREE._originNodePos.height);
    }
    if (!Number.isFinite(minX)) return;

    const pad = 10;
    const spanX = Math.max(1, maxX - minX);
    const spanY = Math.max(1, maxY - minY);
    const scale = Math.min((W - pad * 2) / spanX, (H - pad * 2) / spanY);
    const offX = (W - spanX * scale) / 2 - minX * scale;
    const offY = (H - spanY * scale) / 2 - minY * scale;
    TREE._minimapBounds = { scale, offX, offY, W, H };

    const palette = _treeThemePalette();
    const pinSet = v.pinIds || new Set();
    const activeSet = v.activeAncestors || new Set();
    const activeLeaf = v.activeLeafId;

    if (isGalaxyMap) {
        // Faint concentric time rings on minimap
        ctx.save();
        ctx.strokeStyle = palette.inactive;
        ctx.lineWidth = 0.75;
        ctx.globalAlpha = 0.28;
        for (const ring of g.rings || []) {
            ctx.beginPath();
            ctx.ellipse(offX, offY, ring.rx * scale, ring.ry * scale, 0, 0, Math.PI * 2);
            ctx.stroke();
        }
        ctx.restore();

        // All galaxy thread stars
        for (const star of g.stars || []) {
            const sx = star.gx * scale + offX;
            const sy = star.gy * scale + offY;
            const r = star.isActive ? 3.2 : star.isPinned ? 2.6 : Math.max(1.4, Math.min(2.8, 1.1 + Math.log2(1 + star.size) * 0.25));
            ctx.fillStyle = star.isActive
                ? palette.accent
                : star.isPinned
                    ? palette.warning
                    : (star.size >= 20 ? palette.userNode : palette.assistantNode);
            ctx.globalAlpha = star.isActive || star.isPinned ? 0.96 : 0.65;
            ctx.beginPath();
            ctx.arc(sx, sy, r, 0, Math.PI * 2);
            ctx.fill();
        }
        ctx.globalAlpha = 1;
    }

    // Edges (only when not zoomed all the way out to Galaxy LOD)
    const drawAllEdges = !isGalaxyMap && nodes.length <= 400;
    if (TREE._activeLod !== 'galaxy') {
        ctx.lineWidth = 1;
        for (const n of nodes) {
            if (n.parentId == null) continue;
            const p = v.positions[String(n.parentId)];
            const c = v.positions[String(n.data.id)];
            if (!p || !c) continue;
            const isAct = (activeSet.has(n.data.id) || n.data.is_active) && (activeSet.has(n.parentId) || v.compactNodeMap[n.parentId]?.is_active);
            if (!drawAllEdges && !isAct) continue;
            ctx.strokeStyle = isAct ? palette.accent : palette.inactive;
            ctx.globalAlpha = isAct ? 0.8 : 0.65;
            ctx.beginPath();
            ctx.moveTo((p.x + p.width / 2) * scale + offX, (p.y + (p.height || 44) / 2) * scale + offY);
            ctx.lineTo((c.x + c.width / 2) * scale + offX, (c.y + (c.height || 44) / 2) * scale + offY);
            ctx.stroke();
        }
        ctx.globalAlpha = 1;
    }

    // Origin root dot
    if (TREE._originNodePos) {
        const ox = (TREE._originNodePos.x + TREE._originNodePos.width / 2) * scale + offX;
        const oy = (TREE._originNodePos.y + TREE._originNodePos.height / 2) * scale + offY;
        ctx.fillStyle = palette.accent;
        ctx.beginPath();
        ctx.arc(ox, oy, 3.0, 0, Math.PI * 2);
        ctx.fill();
    }

    // Bloomed DOM nodes
    if (TREE._activeLod !== 'galaxy') {
        for (const n of nodes) {
            const p = v.positions[String(n.data.id)] || n;
            const rx = p.x * scale + offX;
            const ry = p.y * scale + offY;
            const rw = Math.max(2.5, p.width * scale);
            const rh = Math.max(2, (p.height || n.height || 44) * scale);
            if (n.data.id === activeLeaf) {
                ctx.fillStyle = palette.accent;
                ctx.globalAlpha = 1;
            } else if (pinSet.has(n.data.id) || n.data.isPinned) {
                ctx.fillStyle = palette.warning;
                ctx.globalAlpha = 1;
            } else if (activeSet.has(n.data.id) || n.data.is_active) {
                ctx.fillStyle = palette.accent;
                ctx.globalAlpha = 0.72;
            } else if (n.data.isRun || n.data.isBranchStub || n.data.isArchiveCluster) {
                ctx.fillStyle = palette.runNode;
                ctx.globalAlpha = 1;
            } else if (n.data.isThreadCapsule) {
                ctx.fillStyle = palette.origin;
                ctx.globalAlpha = 0.9;
            } else {
                ctx.fillStyle = n.data.role === 'user' ? palette.userNode : palette.assistantNode;
                ctx.globalAlpha = 1;
            }
            ctx.fillRect(rx, ry, rw, rh);
        }
        ctx.globalAlpha = 1;
    }

    // Active beacon ring
    if (activeLeaf != null && v.positions[String(activeLeaf)] && TREE._activeLod !== 'galaxy') {
        const p = v.positions[String(activeLeaf)];
        const bx = (p.x + p.width / 2) * scale + offX;
        const by = (p.y + (p.height || 48) / 2) * scale + offY;
        ctx.strokeStyle = palette.accent;
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.arc(bx, by, 5, 0, Math.PI * 2);
        ctx.stroke();
    } else if (isGalaxyMap && g.activeRootId != null && g.starByRoot.has(g.activeRootId)) {
        const actStar = g.starByRoot.get(g.activeRootId);
        ctx.strokeStyle = palette.accent;
        ctx.lineWidth = 1.4;
        ctx.beginPath();
        ctx.arc(actStar.gx * scale + offX, actStar.gy * scale + offY, 5.2, 0, Math.PI * 2);
        ctx.stroke();
    }

    // Live viewport rectangle (keep minimum 6x5 marker so deeply zoomed cameras stay visible)
    const rect = mainCanvas.getBoundingClientRect();
    const mw = rect.width || mainCanvas.clientWidth || 800;
    const mh = rect.height || mainCanvas.clientHeight || 600;
    const rawVx = (-TREE.panX / TREE.zoom) * scale + offX;
    const rawVy = (-TREE.panY / TREE.zoom) * scale + offY;
    const rawVw = (mw / TREE.zoom) * scale;
    const rawVh = (mh / TREE.zoom) * scale;
    const vw = Math.max(6, rawVw);
    const vh = Math.max(5, rawVh);
    const vx0 = rawVx - (vw - rawVw) / 2;
    const vy0 = rawVy - (vh - rawVh) / 2;
    ctx.strokeStyle = palette.accent;
    ctx.fillStyle = palette.viewportFill;
    ctx.lineWidth = 1.25;
    ctx.fillRect(vx0, vy0, vw, vh);
    ctx.strokeRect(vx0, vy0, vw, vh);
}

function _initTreeMinimapDrag() {
    const miniCanvas = document.getElementById('tree-minimap-canvas');
    if (!miniCanvas || miniCanvas.dataset.bound) return;
    miniCanvas.dataset.bound = '1';
    let dragging = false;
    const panFromEvent = (e) => {
        const b = TREE._minimapBounds;
        const mainCanvas = document.getElementById('tree-canvas');
        if (!b || !mainCanvas) return;
        const mRect = miniCanvas.getBoundingClientRect();
        const mx = e.clientX - mRect.left;
        const my = e.clientY - mRect.top;
        const worldX = (mx - b.offX) / b.scale;
        const worldY = (my - b.offY) / b.scale;
        const cRect = mainCanvas.getBoundingClientRect();
        cancelAnimationFrame(TREE._panAnimFrame);
        TREE.panX = cRect.width / 2 - worldX * TREE.zoom;
        TREE.panY = cRect.height / 2 - worldY * TREE.zoom;
        applyTransform();
    };
    miniCanvas.addEventListener('pointerdown', e => {
        dragging = true;
        miniCanvas.setPointerCapture?.(e.pointerId);
        panFromEvent(e);
    });
    miniCanvas.addEventListener('pointermove', e => { if (dragging) panFromEvent(e); });
    const end = () => { dragging = false; };
    miniCanvas.addEventListener('pointerup', end);
    miniCanvas.addEventListener('pointercancel', end);
}

function _selectedLineageSet() {
    const v = TREE._vicinity;
    if (!v || TREE.selectedId == null || TREE.selectedId === 'origin') return new Set();
    const raw = _treeAncestors(TREE.selectedId, v.rawNodeMap);
    // Include compact run pills that bridge ancestors
    const result = new Set(raw);
    for (const run of Object.values(v.runById || {})) {
        if (run.hiddenIds.some(id => raw.has(id))) result.add(run.id);
    }
    return result;
}

function _applyTreeSelectionStyles() {
    const v = TREE._vicinity;
    if (!v) return;
    const selKey = TREE.selectedId != null ? String(TREE.selectedId) : null;
    for (const [id, el] of Object.entries(v.pillEls)) {
        el.classList.toggle('selected', id === selKey);
    }
    const originEl = v.container?.querySelector('.tree-origin-root');
    if (originEl) originEl.classList.toggle('selected', selKey === 'origin');
    if (v.svg) {
        drawConnectors(v.svg, v.layout.nodes, v.positions);
    }
}

function selectTreeNode(id) {
    TREE.selectedId = id;
    _applyTreeSelectionStyles();
    renderTreeInspector();
}

function closeTreeInspector() {
    TREE.selectedId = null;
    const panel = document.getElementById('tree-inspector');
    if (panel) {
        panel.classList.add('hidden');
        panel.innerHTML = '';
    }
    _applyTreeSelectionStyles();
}

async function openTreeNodeInChat(msgId) {
    const id = Number(msgId);
    if (!Number.isFinite(id)) return;
    await switchToBranch(id, id, { exact: true });
    State._skipLoadOnChat = true;
    switchView('chat');
}

function renderTreeInspector() {
    const panel = document.getElementById('tree-inspector');
    const v = TREE._vicinity;
    if (!panel || !v || TREE.selectedId == null || State.currentView !== 'tree') {
        if (panel) panel.classList.add('hidden');
        return;
    }

    if (TREE.selectedId === 'origin') {
        const convTitle = State.currentConv?.title || 'This tree';
        const threadCount = (v.rawRoots || []).length;
        const msgCount = Object.keys(v.rawNodeMap || {}).length;
        const pinCount = (State.branchPins || []).length;
        panel.innerHTML = `
            <div class="tree-inspector-head">
                <div class="tree-inspector-title-row">
                    <img class="tree-inspector-root-icon" src="/static/exoloom/tree-root.svg" alt="" aria-hidden="true">
                    <strong>${escapeHtml(convTitle)}</strong>
                </div>
                <button type="button" class="tree-inspector-close" data-inspector-action="close" title="Close inspector" aria-label="Close inspector">&times;</button>
            </div>
            <div class="tree-inspector-meta">${threadCount} thread${threadCount === 1 ? '' : 's'} \u00b7 ${msgCount} message${msgCount === 1 ? '' : 's'}${pinCount ? ` \u00b7 ${pinCount} pinned` : ''}</div>
            <p class="tree-inspector-note">Click any card to inspect it, double-click to jump into chat, or click a collapsed pill to expand its messages.</p>
            <div class="tree-inspector-actions">
                <button type="button" class="btn-primary btn-small" data-inspector-action="here">\u25ce Current branch</button>
                <button type="button" class="btn-secondary btn-small" data-inspector-action="fit">\u26f6 Fit all</button>
            </div>
        `;
        panel.classList.remove('hidden');
        panel.querySelector('[data-inspector-action="close"]')?.addEventListener('click', closeTreeInspector);
        panel.querySelector('[data-inspector-action="here"]')?.addEventListener('click', () => {
            if (v.activeLeafId != null) _focusAndSelectTreeNode(v.activeLeafId);
        });
        panel.querySelector('[data-inspector-action="fit"]')?.addEventListener('click', centerLoom);
        return;
    }

    const data = v.rawNodeMap[TREE.selectedId];
    if (!data) {
        panel.classList.add('hidden');
        return;
    }
    const roleLabel = data.role === 'user' ? 'You' : data.role === 'assistant' ? getCharacterName() : 'System';
    const fullLabel = v.branchNames[data.id] || '';
    const st = v.stats[data.id] || { size: 1, tips: 1 };
    const childCount = (v.rawChildrenMap[data.id] || []).length;
    const pin = (State.branchPins || []).find(p => Number(p.message_id) === Number(data.id));
    const isBookmarked = (State.bookmarks || []).some(b => Number(b.message_id) === Number(data.id));
    const isHere = Number(data.id) === Number(v.activeLeafId);
    const ago = data.created_at && typeof formatTimeAgo === 'function' ? formatTimeAgo(data.created_at) : '';
    const tags = [];
    if (isHere) tags.push('<span class="tree-hud-tag tag-here">you are here</span>');
    if (pin) tags.push(`<span class="tree-hud-tag tag-pinned">\u2605 ${escapeHtml(pin.label || 'pinned')}</span>`);
    if (!data.parent_id) tags.push('<span class="tree-hud-tag">thread start</span>');
    if (childCount > 1) tags.push(`<span class="tree-hud-tag tag-fork">fork \u00b7 ${childCount} paths</span>`);

    const shortLabel = _truncTreeLabel(fullLabel, 22);
    const metaParts = [shortLabel, `msg ${data.id}`, ago, st.size > 1 ? `${st.size} msgs in branch` : ''].filter(Boolean);
    const excerpt = _formatTreeExcerpt(data.preview || data.summary) || (data.role === 'assistant' ? 'Generating...' : 'Empty message');

    panel.innerHTML = `
        <div class="tree-inspector-head">
            <div class="tree-inspector-title-row">
                <strong class="tree-inspector-role role-${escapeHtml(data.role)}">${escapeHtml(roleLabel)}</strong>
                <div class="tree-inspector-tags">${tags.join('')}</div>
            </div>
            <button type="button" class="tree-inspector-close" data-inspector-action="close" title="Close inspector" aria-label="Close inspector">&times;</button>
        </div>
        <div class="tree-inspector-meta" title="${escapeHtml(fullLabel)}">${escapeHtml(metaParts.join(' \u00b7 '))}</div>
        <div class="tree-inspector-excerpt">${escapeHtml(excerpt)}</div>
        <div class="tree-inspector-actions">
            <button type="button" class="btn-primary btn-small" data-inspector-action="open">Open in chat</button>
            ${data.role === 'user' ? '<button type="button" class="btn-secondary btn-small" data-inspector-action="run">Run</button>' : ''}
            <button type="button" class="btn-secondary btn-small" data-inspector-action="pin">${pin ? 'Unpin branch' : 'Pin branch'}</button>
            <button type="button" class="btn-secondary btn-small" data-inspector-action="bookmark">${isBookmarked ? '\u23e3 In Leaves' : '\u2b21 Save Leaf'}</button>
            <button type="button" class="btn-secondary btn-small tree-inspector-delete" data-inspector-action="delete">Delete</button>
        </div>
    `;
    panel.classList.remove('hidden');

    panel.querySelector('[data-inspector-action="close"]')?.addEventListener('click', closeTreeInspector);
    panel.querySelector('[data-inspector-action="open"]')?.addEventListener('click', () => openTreeNodeInChat(data.id));
    panel.querySelector('[data-inspector-action="run"]')?.addEventListener('click', () => runTreeUserMessage(data));
    panel.querySelector('[data-inspector-action="pin"]')?.addEventListener('click', async () => {
        try {
            if (pin) {
                if (!await showLoomConfirm({ title: 'Remove pin?', message: `Remove "${pin.label || 'Pinned branch'}" from Pins? The conversation and messages remain.`, confirmLabel: 'Remove' })) return;
                await API.del(`/api/branch-pins/${pin.id}`);
                State.branchPins = (State.branchPins || []).filter(item => item.id !== pin.id);
                showToast('Branch pin removed');
            } else {
                const label = getNodeSummary(data).slice(0, 120) || fullLabel || 'Pinned branch';
                const saved = await API.post(`/api/conversations/${State.currentConvId}/branch-pins`, { message_id: data.id, label });
                State.branchPins = [saved, ...(State.branchPins || []).filter(item => item.message_id !== saved.message_id)];
                showToast('Branch pinned');
            }
            if (typeof updateBranchNavigation === 'function') updateBranchNavigation();
            if (typeof scheduleWorkspaceRender === 'function') scheduleWorkspaceRender();
            TREE._skipCenter = true;
            await renderTree();
        } catch (err) {
            showToast(err.detail || 'Failed to update branch pin', 'error');
        }
    });
    panel.querySelector('[data-inspector-action="bookmark"]')?.addEventListener('click', async () => {
        await _toggleTreeNodeBookmark(data);
    });
    panel.querySelector('[data-inspector-action="delete"]')?.addEventListener('click', async () => {
        await _deleteTreeNode(data, childCount);
    });
}

async function _toggleTreeNodeBookmark(data) {
    const existing = (State.bookmarks || []).find(b => b.message_id === data.id);
    if (existing) {
        await API.del(`/api/bookmarks/${existing.id}`);
        State.bookmarks = State.bookmarks.filter(b => b.id !== existing.id);
        showToast('Bookmark removed');
    } else {
        const branchName = State.branchNames?.[data.id] || '';
        const bm = await API.post(`/api/conversations/${State.currentConvId}/bookmarks`, {
            message_id: data.id,
            branch_name: branchName,
            description: '',
        });
        bm.conversation_title = State.currentConv?.title;
        bm.conversation_mode = State.currentConv?.mode;
        State.bookmarks.push(bm);
        showToast('Saved to Leaves');
    }
    TREE._skipCenter = true;
    await renderTree();
    refreshOpenBookmarksPanels();
}

async function _deleteTreeNode(data, childCount) {
    const childInfo = childCount > 0 ? ` and ${childCount} child branch${childCount > 1 ? 'es' : ''}` : '';
    if (!await showLoomConfirm({
        title: 'Delete branch?',
        message: `Delete this message${childInfo}? This cannot be undone.`,
        confirmLabel: 'Delete',
    })) return;
    try {
        await API.del(`/api/conversations/${State.currentConvId}/messages/${data.id}`);
        if (TREE.selectedId === data.id) TREE.selectedId = null;
        showToast('Branch deleted');
        invalidateTreeData();
        TREE._skipCenter = true;
        await renderTree();
    } catch (err) {
        showToast('Failed to delete branch', 'error');
    }
}

function initTreeToolbar() {
    const savedCompact = _treeSafeStorageGet('loom-tree-compact');
    if (savedCompact !== null) TREE.compact = savedCompact !== 'false';
    const savedMini = _treeSafeStorageGet('loom-tree-minimap');
    TREE.showMinimap = savedMini !== null ? savedMini !== 'false' : (typeof window !== 'undefined' ? window.innerWidth > 768 : true);
    _updateCompactToggleUI();
    _updateMinimapToggleUI();

    const compactBtn = document.getElementById('tree-compact-toggle');
    if (compactBtn) {
        compactBtn.addEventListener('click', () => {
            TREE.compact = !TREE.compact;
            TREE.grainMode = TREE.compact ? 'auto' : 'fine';
            _treeSafeStorageSet('loom-tree-compact', TREE.compact);
            _updateCompactToggleUI();
            _updateGrainToggleUI();
            TREE._threadLayoutCache.clear();
            TREE._cacheVersion++;
            if (TREE._vicinity && TREE._galaxy?.isGalaxy) {
                _rebuildBloomedCanopy({ force: true });
            } else {
                TREE._forceFitOnRender = true;
                renderTree();
            }
        });
    }

    const hereBtn = document.getElementById('tree-here-btn');
    if (hereBtn) {
        hereBtn.addEventListener('click', () => {
            const activeLeaf = TREE._vicinity?.activeLeafId;
            if (activeLeaf != null) _focusAndSelectTreeNode(activeLeaf);
            else centerLoom();
        });
    }

    const centerBtn = document.getElementById('tree-center-btn');
    if (centerBtn) {
        centerBtn.addEventListener('click', () => {
            if (TREE._galaxy?.isGalaxy && (TREE._activeLod === 'galaxy' || !TREE._vicinity?.layout?.nodes?.length)) {
                flyToGalaxyOverview();
            } else {
                centerLoom();
            }
        });
    }

    document.getElementById('tree-zoom-in')?.addEventListener('click', () => zoomTreeBy(1.25));
    document.getElementById('tree-zoom-out')?.addEventListener('click', () => zoomTreeBy(0.8));

    const minimapBtn = document.getElementById('tree-minimap-toggle');
    if (minimapBtn) {
        minimapBtn.addEventListener('click', () => {
            TREE.showMinimap = !TREE.showMinimap;
            _treeSafeStorageSet('loom-tree-minimap', TREE.showMinimap);
            _updateMinimapToggleUI();
        });
    }

    const jumpBtn = document.getElementById('tree-jump-btn');
    const jumpMenu = document.getElementById('tree-jump-menu');
    if (jumpBtn && jumpMenu) {
        jumpBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            const opening = jumpMenu.classList.contains('hidden');
            if (opening) _openTreeJumpMenu({ focusFilter: true });
            else _closeTreeJumpMenu();
        });
        document.addEventListener('click', (e) => {
            if (!jumpMenu.classList.contains('hidden') && !e.target.closest('#tree-jump-wrap')) {
                _closeTreeJumpMenu();
            }
        });
    }

    document.addEventListener('keydown', (e) => {
        if (State.currentView !== 'tree') return;
        if (e.key === 'Escape') {
            _closeTreeJumpMenu();
            _closeTreeLayoutMenu();
            _closeTreeScopeMenu();
            closeTreeInspector();
        }
    });

    _initTreeMinimapDrag();
    initTreeSearch();
}

function initTreeSearch() {
    const btn = document.getElementById('tree-search-btn');
    const input = document.getElementById('tree-search-input');
    const nav = document.getElementById('tree-search-nav');
    const sep = document.getElementById('tree-search-separator');
    if (!btn || !input) return;

    let timeout = null;

    btn.addEventListener('click', () => {
        const isOpen = !input.classList.contains('hidden');
        if (isOpen) {
            clearTreeSearch();
            input.value = '';
            input.classList.add('hidden');
            if (nav) nav.classList.add('hidden');
            if (sep) sep.classList.add('hidden');
        } else {
            input.classList.remove('hidden');
            if (sep) sep.classList.remove('hidden');
            input.focus();
        }
    });

    input.addEventListener('input', () => {
        TREE.searchRequestSeq += 1;
        clearTimeout(timeout);
        timeout = setTimeout(() => performTreeSearch(), 250);
    });

    input.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
            clearTreeSearch();
            input.value = '';
            input.classList.add('hidden');
            if (nav) nav.classList.add('hidden');
            if (sep) sep.classList.add('hidden');
        } else if (e.key === 'Enter') {
            e.preventDefault();
            cycleTreeMatch(e.shiftKey ? -1 : 1);
        }
    });

    const prevBtn = document.getElementById('tree-search-prev');
    const nextBtn = document.getElementById('tree-search-next');
    if (prevBtn) prevBtn.addEventListener('click', () => cycleTreeMatch(-1));
    if (nextBtn) nextBtn.addEventListener('click', () => cycleTreeMatch(1));
}

async function performTreeSearch() {
    const input = document.getElementById('tree-search-input');
    const query = input.value.trim();
    const requestSeq = ++TREE.searchRequestSeq;
    if (query.length < 2) {
        clearTreeSearch();
        return;
    }
    if (!State.currentConvId) return;
    const convId = State.currentConvId;
    try {
        const results = await API.get(`/api/conversations/${convId}/search?q=${encodeURIComponent(query)}`);
        if (requestSeq !== TREE.searchRequestSeq
            || State.currentConvId !== convId
            || input.value.trim() !== query) return;
        TREE.searchMatches = results.map(r => r.id);
        TREE.searchQuery = query;
        TREE.searchIndex = TREE.searchMatches.length > 0 ? 0 : -1;
        TREE._threadLayoutCache.clear();
        TREE._cacheVersion++;
        updateTreeSearchNav();
        applyTreeSearchHighlight();
        if (TREE.searchMatches.length > 0) {
            _focusAndSelectTreeNode(TREE.searchMatches[0]);
        }
    } catch (e) {
        console.error('Tree search error:', e);
    }
}

function applyTreeSearchHighlight() {
    const allNodes = document.querySelectorAll('.tree-node-card');
    const matchSet = new Set(TREE.searchMatches.map(String));
    const currentId = TREE.searchIndex >= 0 ? String(TREE.searchMatches[TREE.searchIndex]) : null;

    for (const node of allNodes) {
        const id = node.dataset.msgId;
        if (!id) continue;
        node.classList.remove('search-match', 'search-current', 'search-dimmed');
        if (matchSet.size === 0) continue;
        if (id === currentId) {
            node.classList.add('search-current');
        } else if (matchSet.has(id)) {
            node.classList.add('search-match');
        } else {
            node.classList.add('search-dimmed');
        }
    }
}

function clearTreeSearch() {
    TREE.searchRequestSeq += 1;
    TREE.searchMatches = [];
    TREE.searchIndex = -1;
    TREE.searchQuery = '';
    const nav = document.getElementById('tree-search-nav');
    if (nav) nav.classList.add('hidden');
    const allNodes = document.querySelectorAll('.tree-node-card');
    for (const node of allNodes) {
        node.classList.remove('search-match', 'search-current', 'search-dimmed');
    }
}

function cycleTreeMatch(direction) {
    if (TREE.searchMatches.length === 0) return;
    TREE.searchIndex = (TREE.searchIndex + direction + TREE.searchMatches.length) % TREE.searchMatches.length;
    updateTreeSearchNav();
    applyTreeSearchHighlight();
    const targetId = TREE.searchMatches[TREE.searchIndex];
    _focusAndSelectTreeNode(targetId);
}

function updateTreeSearchNav() {
    const nav = document.getElementById('tree-search-nav');
    const countEl = document.getElementById('tree-search-count');
    if (!nav || !countEl) return;
    if (TREE.searchMatches.length === 0) {
        nav.classList.remove('hidden');
        countEl.textContent = '0 matches';
    } else {
        nav.classList.remove('hidden');
        countEl.textContent = `${TREE.searchIndex + 1}/${TREE.searchMatches.length}`;
    }
}

function refreshOpenBookmarksPanels() {
    const globalPanel = document.getElementById('bookmarks-panel-global');
    if (globalPanel && !globalPanel.classList.contains('hidden')) renderBookmarksPanel('bookmarks-list-global');
}

// ── Branch Naming ──

function getBranchLabel(depth) {
    if (depth < GREEK.length) return GREEK[depth];
    let label = '';
    let n = depth;
    while (n >= 0) {
        label = GREEK[n % GREEK.length] + label;
        n = Math.floor(n / GREEK.length) - 1;
    }
    return label;
}

function computeBranchNames(roots, nodeMap, childrenMap) {
    const names = {};

    function walk(nodeId, pathPrefix, position, forkDepth) {
        const label = pathPrefix ? `${pathPrefix}${position}` : `${position}`;
        names[nodeId] = label;

        const children = childrenMap[nodeId] || [];
        if (children.length === 1) {
            walk(children[0], pathPrefix, position + 1, forkDepth);
        } else if (children.length > 1) {
            for (let i = 0; i < children.length; i++) {
                const forkLetter = getBranchLabel(i);
                const newPrefix = pathPrefix
                    ? `${pathPrefix}${position}.${forkLetter}`
                    : `${position}.${forkLetter}`;
                walk(children[i], newPrefix, 1, forkDepth + 1);
            }
        }
    }

    for (let i = 0; i < roots.length; i++) {
        const rootLabel = roots.length > 1 ? `${getBranchLabel(i)}` : '';
        walk(roots[i], rootLabel, 1, 0);
    }

    return names;
}

// ── Summary ──

function summarize(text, wordCount = 6) {
    if (!text) return '...';
    const words = text.replace(/\n/g, ' ').replace(/\s+/g, ' ').trim().split(' ');
    if (words.length <= wordCount) return words.join(' ');
    return words.slice(0, wordCount).join(' ') + '...';
}

function getNodeSummary(data) {
    if (data.summary) return data.summary;
    return summarize(data.preview, 12);
}

// ── Render ──

async function renderTree() {
    if (State.currentView !== 'tree') return;
    const container = document.getElementById('tree-nodes');
    if (!container) return;

    if (TREE._activeRenderPromise) {
        TREE._renderToken = (TREE._renderToken || 0) + 1;
        if (!TREE._queuedRenderPromise) {
            const runQueued = () => {
                TREE._queuedRenderPromise = null;
                return State.currentView === 'tree' ? renderTree() : undefined;
            };
            TREE._queuedRenderPromise = TREE._activeRenderPromise.then(runQueued, runQueued);
        }
        return TREE._queuedRenderPromise;
    }
    const promise = (async () => {
    const myToken = (TREE._renderToken = (TREE._renderToken || 0) + 1);
    const isStale = () => TREE._renderToken !== myToken || State.currentView !== 'tree';

    if (String(TREE._lastConvId) !== String(State.currentConvId)) {
        TREE._lastConvId = State.currentConvId;
        TREE.expandedRuns = new Set();
        TREE.expandedThreads = new Set();
        TREE.expandedBranches = new Set();
        TREE.collapsedBranches = new Set();
        TREE.scopeMode = 'auto';
        TREE.grainMode = 'auto';
        TREE._bloomedRoots = new Set();
        TREE._pinnedBloomRoot = null;
        TREE._hoveredStarRootId = null;
        TREE._threadLayoutCache.clear();
        TREE._cacheVersion++;
        TREE.selectedId = null;
        TREE._hasFramed = false;
    }

    const savedVertical = _treeSafeStorageGet('loom-tree-vertical');
    if (savedVertical !== null) TREE.vertical = savedVertical === 'true';
    const savedCompact = _treeSafeStorageGet('loom-tree-compact');
    if (savedCompact !== null) TREE.compact = savedCompact !== 'false';

    if (State.currentConvId) {
        try {
            await refreshTreeData();
        } catch (e) {
            console.error('Failed to refresh tree data:', e);
        }
    }
    if (isStale()) return;

    if (!State.treeData || State.treeData.length === 0) {
        if (typeof switchView === 'function') switchView('chat');
        return;
    }

    // Build raw adjacency
    const rawNodeMap = {};
    const rawChildrenMap = {};
    const rawRoots = [];

    for (const n of State.treeData) {
        rawNodeMap[n.id] = n;
        rawChildrenMap[n.id] = [];
    }
    for (const n of State.treeData) {
        if (n.parent_id && rawNodeMap[n.parent_id]) {
            rawChildrenMap[n.parent_id].push(n.id);
        } else {
            rawRoots.push(n.id);
        }
    }

    const branchNames = computeBranchNames(rawRoots, rawNodeMap, rawChildrenMap);
    const stats = _treeSubtreeStats(rawRoots, rawNodeMap, rawChildrenMap);
    const activeLeafId = _treeActiveLeafId(rawNodeMap);
    const activeAncestors = _treeAncestors(activeLeafId, rawNodeMap);
    const pinByMsgId = new Map((State.branchPins || []).map(p => [Number(p.message_id), p]));
    const pinIds = new Set(pinByMsgId.keys());
    const bookmarkIds = new Set((State.bookmarks || []).map(b => Number(b.message_id)));
    const searchMatchIds = new Set((TREE.searchMatches || []).map(Number));

    // Compute O(N) spatial-heuristic galaxy layout across all workspace threads
    TREE._threadLayoutCache.clear();
    TREE._cacheVersion++;
    const galaxy = computeGalaxyLayout(rawRoots, rawNodeMap, rawChildrenMap, {
        activeLeafId,
        pinByMsgId,
        pinIds,
        stats,
    });
    TREE._galaxy = galaxy;

    const activeLayoutMode = TREE.layoutMode || (TREE.vertical ? 'vertical' : 'horizontal');
    const initGrain = TREE.grainMode === 'skeleton'
        ? 'skeleton'
        : (!TREE.compact || TREE.grainMode === 'fine')
            ? 'fine'
            : 'compact';

    let projectedRoots = [];
    let projectedNodeMap = {};
    let projectedChildren = {};
    let projectedRunById = {};
    let projectedBranchStubs = {};
    let layout;

    if (galaxy.isGalaxy) {
        const initRootId = (TREE._pinnedBloomRoot != null && rawNodeMap[TREE._pinnedBloomRoot])
            ? TREE._pinnedBloomRoot
            : galaxy.activeRootId;
        TREE._pinnedBloomRoot = initRootId;
        TREE._bloomedRoots = new Set(initRootId != null ? [initRootId] : []);
        TREE._activeLod = initGrain;
        if (initRootId != null) {
            const p = computeCoarseGrainedThread(initRootId, rawNodeMap, rawChildrenMap, {
                grain: initGrain,
                activeLeafId,
                activeAncestors,
                pinIds,
                bookmarkIds,
                searchMatchIds,
                expandedRuns: TREE.expandedRuns,
                expandedBranches: TREE.expandedBranches,
                collapsedBranches: TREE.collapsedBranches,
                stats,
            });
            projectedRoots = p.roots;
            projectedNodeMap = p.nodeMap;
            projectedChildren = p.childrenMap;
            projectedRunById = p.runById;
            projectedBranchStubs = p.branchStubById;
            layout = computeLayout(projectedRoots, projectedNodeMap, projectedChildren, branchNames, activeLayoutMode);
            const star = galaxy.starByRoot.get(initRootId);
            if (star && !star.isActive && layout.nodes.length) {
                let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
                for (const n of layout.nodes) {
                    minX = Math.min(minX, n.x);
                    maxX = Math.max(maxX, n.x + n.width);
                    minY = Math.min(minY, n.y);
                    maxY = Math.max(maxY, n.y + (n.visualH || n.height));
                }
                const offX = Math.round(star.gx - (minX + maxX) / 2);
                const offY = Math.round(star.gy - (minY + maxY) / 2);
                for (const n of layout.nodes) { n.x += offX; n.y += offY; }
            }
        } else {
            layout = { nodes: [], totalWidth: 1, totalHeight: 1 };
        }
    } else {
        TREE._bloomedRoots = new Set(rawRoots);
        TREE._activeLod = initGrain;
        for (const rid of rawRoots) {
            const p = computeCoarseGrainedThread(rid, rawNodeMap, rawChildrenMap, {
                grain: initGrain,
                activeLeafId,
                activeAncestors,
                pinIds,
                bookmarkIds,
                searchMatchIds,
                expandedRuns: TREE.expandedRuns,
                expandedBranches: TREE.expandedBranches,
                collapsedBranches: TREE.collapsedBranches,
                stats,
            });
            projectedRoots.push(...p.roots);
            Object.assign(projectedNodeMap, p.nodeMap);
            Object.assign(projectedChildren, p.childrenMap);
            Object.assign(projectedRunById, p.runById);
            Object.assign(projectedBranchStubs, p.branchStubById);
        }
        layout = computeLayout(projectedRoots, projectedNodeMap, projectedChildren, branchNames, activeLayoutMode);
    }

    const projected = {
        roots: projectedRoots,
        nodeMap: projectedNodeMap,
        childrenMap: projectedChildren,
        runById: projectedRunById,
        branchStubById: projectedBranchStubs,
        capsuleById: {},
        activeRootId: galaxy.activeRootId ?? null,
        effectiveScope: galaxy.isGalaxy ? 'galaxy' : 'all',
        isLargeWorkspace: galaxy.isGalaxy,
        expandedCount: TREE._bloomedRoots.size,
        capsuleCount: 0,
        archivedCount: 0,
    };

    container.innerHTML = '';
    container.style.position = 'relative';

    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.classList.add('tree-connectors-svg');
    svg.style.position = 'absolute';
    svg.style.top = '0';
    svg.style.left = '0';
    svg.style.width = '1px';
    svg.style.height = '1px';
    svg.style.pointerEvents = 'none';
    svg.style.overflow = 'visible';

    const positions = {};
    for (const node of layout.nodes) {
        positions[String(node.data.id)] = {
            x: node.x, y: node.y,
            width: node.width,
            height: node.height,
        };
    }

    // Loomian Tree Root origin node anchoring thread roots
    let originNodePos = null;
    TREE._originNodePos = null;
    if (projected.roots.length > 0) {
        const ORIGIN_W = 236;
        const ORIGIN_H = 74;
        const GAP = activeLayoutMode === 'vertical' ? TREE.gapY + 26 : TREE.gapX + 34;
        const rootPositions = projected.roots.map(rid => positions[String(rid)]).filter(Boolean);
        let ox, oy;
        if (activeLayoutMode === 'radial' || (galaxy.isGalaxy && Number(TREE._pinnedBloomRoot) !== Number(galaxy.activeRootId))) {
            ox = -ORIGIN_W / 2;
            oy = -ORIGIN_H / 2;
        } else if (activeLayoutMode === 'vertical') {
            const minX = Math.min(...rootPositions.map(p => p.x));
            const maxX = Math.max(...rootPositions.map(p => p.x + p.width));
            ox = (minX + maxX) / 2 - ORIGIN_W / 2;
            const minY = Math.min(...rootPositions.map(p => p.y));
            oy = minY - ORIGIN_H - GAP;
        } else {
            const minY = Math.min(...rootPositions.map(p => p.y));
            const maxY = Math.max(...rootPositions.map(p => p.y + p.height));
            oy = (minY + maxY) / 2 - ORIGIN_H / 2;
            const minX = Math.min(...rootPositions.map(p => p.x));
            ox = minX - ORIGIN_W - GAP;
        }
        originNodePos = { x: ox, y: oy, width: ORIGIN_W, height: ORIGIN_H };
        TREE._originNodePos = originNodePos;
    }

    TREE._vicinity = {
        layout,
        branchNames,
        container,
        svg,
        positions,
        pillEls: {},
        token: myToken,
        busy: false,
        queued: null,
        raf: 0,
        rawNodeMap,
        rawChildrenMap,
        rawRoots,
        compactNodeMap: projected.nodeMap,
        compactRoots: projected.roots,
        runById: projected.runById,
        branchStubById: projected.branchStubById || {},
        capsuleById: projected.capsuleById || {},
        activeRootId: projected.activeRootId ?? null,
        effectiveScope: projected.effectiveScope || 'all',
        isLargeWorkspace: !!projected.isLargeWorkspace,
        expandedCount: projected.expandedCount || 0,
        capsuleCount: projected.capsuleCount || 0,
        archivedCount: projected.archivedCount || 0,
        stats,
        activeLeafId,
        activeAncestors,
        pinByMsgId,
        pinIds,
        bookmarkIds,
        _lastSmallGrain: initGrain,
    };

    const isFirstRender = !TREE._initialized;
    if (isFirstRender) {
        initCanvas();
        initLayoutToggle();
        initGrainToggle();
        initTreeToolbar();
        TREE._initialized = true;
    }
    _updateGrainToggleUI();

    // Collect IDs belonging to the active thread so giant All/All-msgs views frame readably
    const activeThreadIds = new Set(['origin']);
    if (projected.activeRootId != null && projected.nodeMap[projected.activeRootId]) {
        const st = [projected.activeRootId];
        while (st.length) {
            const cur = st.pop();
            if (activeThreadIds.has(String(cur))) continue;
            activeThreadIds.add(String(cur));
            for (const c of projected.childrenMap[cur] || []) st.push(c);
        }
    }

    // Smart initial framing: frame entire visible canopy when readable (>= 44%), else frame active thread or leaf!
    const forceFit = !!TREE._forceFitOnRender || !TREE._hasFramed;
    TREE._forceFitOnRender = false;
    const skipCenter = !forceFit && !!TREE._skipCenter;
    if (forceFit) TREE._skipCenter = false;
    let framedWithFit = false;
    let framedSubset = null;
    const applySmartFraming = ({ isReframe = false } = {}) => {
        if (TREE.searchMatches.length > 0 && TREE.searchIndex >= 0) {
            if (!isReframe) panToNode(TREE.searchMatches[TREE.searchIndex], { immediate: true });
        } else if (TREE._pendingPanToMsgId) {
            if (!isReframe) {
                const msgId = TREE._pendingPanToMsgId;
                TREE._pendingPanToMsgId = null;
                panToNode(msgId, { immediate: true, targetZoom: 0.92 });
            }
        } else if (skipCenter) {
            if (!isReframe) {
                TREE._skipCenter = false;
                applyTransform();
            }
        } else {
            const fitAll = _computeFitTransform(isReframe ? framedSubset : null);
            if (isReframe && framedSubset && fitAll) {
                TREE.zoom = fitAll.zoom;
                TREE.panX = fitAll.panX;
                TREE.panY = fitAll.panY;
                applyTransform();
                return;
            }
            if (fitAll && fitAll.zoom >= 0.44) {
                framedWithFit = true;
                framedSubset = null;
                TREE._hasFramed = true;
                TREE.zoom = fitAll.zoom;
                TREE.panX = fitAll.panX;
                TREE.panY = fitAll.panY;
                applyTransform();
            } else {
                const fitActive = activeThreadIds.size > 1 ? _computeFitTransform(activeThreadIds) : null;
                if (fitActive && fitActive.zoom >= 0.44) {
                    framedWithFit = true;
                    framedSubset = activeThreadIds;
                    TREE._hasFramed = true;
                    TREE.zoom = fitActive.zoom;
                    TREE.panX = fitActive.panX;
                    TREE.panY = fitActive.panY;
                    applyTransform();
                } else if (!isReframe && activeLeafId != null && positions[String(activeLeafId)]) {
                    TREE._hasFramed = true;
                    panToNode(activeLeafId, { immediate: true, targetZoom: 0.85 });
                } else if (fitAll && !isReframe) {
                    framedWithFit = true;
                    framedSubset = null;
                    TREE._hasFramed = true;
                    TREE.zoom = fitAll.zoom;
                    TREE.panX = fitAll.panX;
                    TREE.panY = fitAll.panY;
                    applyTransform();
                }
            }
        }
    };

    applySmartFraming();
    await materializeVicinity({ splash: true });
    if (isStale()) return;

    // Render Loomian Tree Root origin node
    if (originNodePos) {
        const originEl = document.createElement('div');
        originEl.className = 'tree-node-card tree-origin-root';
        const convTitle = State.currentConv?.title || 'This tree';
        const pinCount = (State.branchPins || []).length;
        originEl.innerHTML = `
            <img class="tree-origin-icon" src="/static/exoloom/tree-root.svg" alt="" aria-hidden="true">
            <div class="tree-origin-body">
                <div class="tree-origin-title">${escapeHtml(convTitle)}</div>
                <div class="tree-origin-meta">${rawRoots.length} thread${rawRoots.length === 1 ? '' : 's'} \u00b7 ${State.treeData.length} msgs${pinCount ? ` \u00b7 \u2605 ${pinCount}` : ''}</div>
            </div>
        `;
        originEl.style.position = 'absolute';
        originEl.style.left = originNodePos.x + 'px';
        originEl.style.top = originNodePos.y + 'px';
        originEl.style.width = originNodePos.width + 'px';
        originEl.addEventListener('click', (e) => {
            if (TREE.isPanning || TREE._touchMoved) return;
            e.stopPropagation();
            selectTreeNode('origin');
        });
        container.appendChild(originEl);
    }

    container.insertBefore(svg, container.firstChild);

    requestAnimationFrame(() => {
        if (isStale() || TREE._vicinity?.token !== myToken) return;
        for (const node of layout.nodes) {
            const el = TREE._vicinity.pillEls[String(node.data.id)];
            if (el) {
                positions[String(node.data.id)].height = el.offsetHeight;
                positions[String(node.data.id)].measuredHeight = el.offsetHeight;
            }
        }
        if (framedWithFit) {
            applySmartFraming({ isReframe: true });
        }
        drawConnectors(svg, layout.nodes, positions);
        if (TREE.searchMatches.length > 0) applyTreeSearchHighlight();
        _applyTreeSelectionStyles();
        _updateGrainToggleUI();
        _updateMinimapToggleUI();
        scheduleGalaxyRender();
        renderTreeMinimap();
        if (TREE.selectedId != null) renderTreeInspector();
    });
    })().finally(() => {
        if (TREE._activeRenderPromise === promise) TREE._activeRenderPromise = null;
    });
    TREE._activeRenderPromise = promise;
    return promise;
}

function _truncTreeLabel(s, max = 14) {
    if (!s || s.length <= max) return s;
    const head = s.slice(0, Math.ceil(max / 2) - 1);
    const tail = s.slice(-Math.floor(max / 2));
    return head + '\u2026' + tail;
}

async function runTreeUserMessage(data) {
    if (data.role !== 'user') return;
    await switchToBranch(data.id, data.id, { exact: true });
    rememberConversationLeaf(State.currentConvId, data.id);
    State._skipLoadOnChat = true;
    switchView('chat');
    const count = State.branchCount || 1;
    _triggerParallelGenerate(count, data.id);
}

function createNode(node, branchNames, vicinity = TREE._vicinity) {
    const data = node.data;

    // Collapsed linear run pill
    if (data.isRun) {
        const el = document.createElement('button');
        el.type = 'button';
        el.className = `tree-node-card tree-run-pill${data.is_active ? ' active' : ''}`;
        el.dataset.runKey = data.runKey;
        el.title = `Expand ${data.count} collapsed messages`;
        el.innerHTML = `<span class="tree-run-dots" aria-hidden="true">\u00b7\u00b7\u00b7</span><span class="tree-run-label">${data.count} messages</span><span class="tree-run-plus" aria-hidden="true">+</span>`;
        el.addEventListener('click', (e) => {
            if (TREE.isPanning || TREE._touchMoved) return;
            e.stopPropagation();
            TREE.expandedRuns.add(data.runKey);
            TREE._threadLayoutCache.clear();
            TREE._cacheVersion++;
            if (TREE._galaxy) {
                _rebuildBloomedCanopy({ force: true });
            } else {
                TREE._skipCenter = true;
                renderTree();
            }
        });
        return el;
    }

    // Collapsed off-path or manually coarse-grained branch stub
    if (data.isBranchStub) {
        const el = document.createElement('button');
        el.type = 'button';
        el.className = `tree-node-card tree-branch-stub${data.isManualCoarse ? ' is-manual-coarse' : ''}`;
        el.dataset.branchRootId = String(data.branchRootId);
        const tipsLabel = data.tips > 1 ? ` \u00b7 ${data.tips} tips` : '';
        if (data.isManualCoarse) {
            el.title = `Expand ${data.forks || 2} coarse-grained branches (${data.count} msgs${tipsLabel})`;
            el.innerHTML = `<span aria-hidden="true">\u229e</span><span>${data.forks || 2} branches \u00b7 ${data.count} msgs</span><span class="tree-run-plus" aria-hidden="true">+</span>`;
        } else {
            el.title = `Expand branch (${data.count} msgs${tipsLabel}): ${summarize(data.preview, 10)}`;
            el.innerHTML = `<span aria-hidden="true">\u2442</span><span>${data.count} msgs${tipsLabel}</span><span class="tree-run-plus" aria-hidden="true">+</span>`;
        }
        el.addEventListener('click', (e) => {
            if (TREE.isPanning || TREE._touchMoved) return;
            e.stopPropagation();
            if (data.isManualCoarse) {
                TREE.collapsedBranches.delete(data.coarseParentId);
                TREE.collapsedBranches.delete(Number(data.coarseParentId));
            } else {
                TREE.expandedBranches.add(data.branchRootId);
            }
            TREE._threadLayoutCache.clear();
            TREE._cacheVersion++;
            if (TREE._galaxy) {
                _rebuildBloomedCanopy({ force: true });
            } else {
                TREE._skipCenter = true;
                renderTree();
            }
        });
        return el;
    }

    // Collapsed Thread Capsule (Focus / Large-Workspace orbiting thread satellite)
    if (data.isThreadCapsule) {
        const el = document.createElement('div');
        el.className = `tree-node-card tree-thread-capsule${data.isPinned ? ' is-pinned' : ''}`;
        el.dataset.threadRootId = String(data.rootId);
        const titleText = data.pinLabel || summarize(data.preview, 8) || `Thread ${data.rootId}`;
        const ago = data.latestAt && typeof formatTimeAgo === 'function' ? formatTimeAgo(data.latestAt) : '';
        const metaParts = [
            `${data.size} msg${data.size === 1 ? '' : 's'}`,
            data.tips > 1 ? `${data.tips} tips` : '',
            ago,
        ].filter(Boolean);
        el.title = `${titleText} (${metaParts.join(' \u00b7 ')}) — click + to expand on canvas, double-click to open in chat`;
        el.innerHTML = `
            <div class="tree-capsule-body">
                <div class="tree-capsule-title">${data.isPinned ? '<span class="tree-capsule-star" aria-hidden="true">\u2605</span>' : ''}<span>${escapeHtml(titleText)}</span></div>
                <div class="tree-capsule-meta">${escapeHtml(metaParts.join(' \u00b7 '))}</div>
            </div>
            <button type="button" class="tree-capsule-expand" title="Expand thread on canvas" aria-label="Expand thread on canvas">+</button>
        `;
        const expandThread = () => {
            TREE.expandedThreads.add(data.rootId);
            TREE.selectedId = data.pinMsgId || data.rootId;
            TREE._pendingPanToMsgId = data.rootId;
            renderTree();
        };
        el.querySelector('.tree-capsule-expand')?.addEventListener('click', (e) => {
            if (TREE.isPanning || TREE._touchMoved) return;
            e.stopPropagation();
            expandThread();
        });
        el.addEventListener('click', (e) => {
            if (TREE.isPanning || TREE._touchMoved) return;
            if (e.target.closest('.tree-capsule-expand')) return;
            e.stopPropagation();
            expandThread();
        });
        el.addEventListener('dblclick', async (e) => {
            e.stopPropagation();
            await openTreeNodeInChat(data.pinMsgId || data.latestTip || data.rootId);
        });
        return el;
    }

    // Archive Cluster capsule for remaining older threads in Focus mode
    if (data.isArchiveCluster) {
        const el = document.createElement('button');
        el.type = 'button';
        el.className = 'tree-node-card tree-archive-capsule';
        el.title = `Browse ${data.count} older threads (${data.totalMsgs} messages)`;
        el.innerHTML = `<span>\u22ef ${data.count} older threads</span><span>Browse \u25be</span>`;
        el.addEventListener('click', (e) => {
            if (TREE.isPanning || TREE._touchMoved) return;
            e.stopPropagation();
            _openTreeJumpMenu({ focusFilter: true });
        });
        return el;
    }

    const activeAncestors = vicinity?.activeAncestors || new Set();
    const isHere = vicinity?.activeLeafId != null && Number(data.id) === Number(vicinity.activeLeafId);
    const isActive = activeAncestors.size > 0 ? activeAncestors.has(data.id) : !!node.isActive;
    const isRoot = !data.parent_id;
    const rawChildCount = vicinity?.rawChildrenMap?.[data.id]?.length ?? node.childCount;
    const isForkPoint = rawChildCount > 1;
    const fullLabel = branchNames[data.id] || '';
    const label = _truncTreeLabel(fullLabel);
    const pin = vicinity?.pinByMsgId?.get(Number(data.id))
        || (State.branchPins || []).find(p => Number(p.message_id) === Number(data.id));

    const isError = data.role === 'assistant' && data.preview?.startsWith('[Error:');
    const isGhost = data.role === 'assistant' && !data.preview?.trim() && !isError;
    const el = document.createElement('div');
    el.className = `tree-node-card ${data.role}${isActive ? ' active' : ''}${isHere ? ' is-here' : ''}${isRoot ? ' root' : ''}${pin ? ' has-pin' : ''}${isForkPoint ? ' is-fork' : ''}${isGhost ? ' tree-node-ghost' : ''}${isError ? ' tree-node-error' : ''}`;
    el.dataset.msgId = data.id;

    if (isGhost) {
        el.innerHTML = `
            <div class="tree-node-header">
                <span class="tree-node-role">${escapeHtml(getCharacterName())}</span>
                <span class="tree-node-label">generating</span>
            </div>
            <div class="tree-node-summary"><span class="thinking-dots"></span> Generating...</div>
        `;
        return el;
    }

    if (isError) {
        const errorText = data.preview.replace(/^\[Error:\s*/, '').replace(/\]$/, '');
        el.innerHTML = `
            <div class="tree-node-header">
                <span class="tree-node-role">${escapeHtml(getCharacterName())}</span>
                <span class="tree-node-label">error</span>
            </div>
            <div class="tree-node-summary">${escapeHtml(errorText)}</div>
        `;
        return el;
    }

    const roleLabel = data.role === 'user' ? 'You' : data.role === 'assistant' ? getCharacterName() : 'Sys';
    const preview = data.preview || '';
    const summary = getNodeSummary(data);
    const hasImage = !!data.image_path;
    const isBookmarked = State.bookmarks?.some(b => b.message_id === data.id);

    const pinRibbon = pin
        ? `<div class="tree-node-pin-ribbon" title="${escapeHtml(pin.label || 'Pinned branch')}">\u2605 ${escapeHtml(pin.label || 'Pinned')}</div>`
        : '';

    const isBranchCoarsened = isForkPoint
        && (TREE.collapsedBranches.has(data.id) || TREE.collapsedBranches.has(Number(data.id)));

    const headerHtml = `
        ${pinRibbon}
        <div class="tree-node-header">
            <span class="tree-node-role">${escapeHtml(roleLabel)}</span>
            ${hasImage ? '<span class="tree-node-img-badge" title="Has image">img</span>' : ''}
            <span class="tree-node-label" title="${escapeHtml(fullLabel)}">${escapeHtml(label)}</span>
            ${isHere ? '<span class="tree-node-here-badge">here</span>' : ''}
            ${isForkPoint ? `<span class="tree-node-fork">${rawChildCount} paths</span>` : ''}
            ${isForkPoint ? `<button type="button" class="tree-node-grain-btn${isBranchCoarsened ? ' active' : ''}" title="${isBranchCoarsened ? 'Expand coarse-grained downstream branches' : 'Coarse-grain downstream branches into one stub'}" aria-label="Coarse-grain branches">${isBranchCoarsened ? '\u229e' : '\u229f'}</button>` : ''}
            ${data.role === 'user' ? '<button class="tree-node-run-btn" title="Run this user message on its exact branch">Run</button>' : ''}
            <button class="tree-node-bookmark-btn${isBookmarked ? ' active' : ''}" title="${isBookmarked ? 'Remove bookmark' : 'Bookmark this node'}">${isBookmarked ? '\u23e3' : '\u2b21'}</button>
            <button class="tree-node-delete-btn" title="Delete branch">&#x2715;</button>
        </div>
    `;

    if (isRoot) {
        el.innerHTML = `${headerHtml}<div class="tree-node-text">${escapeHtml(preview)}</div>`;
    } else {
        el.innerHTML = `${headerHtml}<div class="tree-node-summary">${escapeHtml(summary)}</div>`;
    }

    el.querySelector('.tree-node-grain-btn')?.addEventListener('click', (e) => {
        e.stopPropagation();
        if (TREE.collapsedBranches.has(data.id) || TREE.collapsedBranches.has(Number(data.id))) {
            TREE.collapsedBranches.delete(data.id);
            TREE.collapsedBranches.delete(Number(data.id));
        } else {
            TREE.collapsedBranches.add(data.id);
        }
        TREE._threadLayoutCache.clear();
        TREE._cacheVersion++;
        if (TREE._galaxy) {
            _rebuildBloomedCanopy({ force: true });
        } else {
            TREE._skipCenter = true;
            renderTree();
        }
    });

    el.querySelector('.tree-node-run-btn')?.addEventListener('click', async (e) => {
        e.stopPropagation();
        await runTreeUserMessage(data);
    });

    el.querySelector('.tree-node-delete-btn')?.addEventListener('click', async (e) => {
        e.stopPropagation();
        await _deleteTreeNode(data, rawChildCount);
    });

    el.querySelector('.tree-node-bookmark-btn')?.addEventListener('click', async (e) => {
        e.stopPropagation();
        await _toggleTreeNodeBookmark(data);
    });

    // Single-click inspects without leaving Full Tree; double-click jumps straight into chat.
    el.addEventListener('click', (e) => {
        if (TREE.isPanning || TREE._touchMoved) return;
        if (e.target.closest('.tree-node-delete-btn')) return;
        if (e.target.closest('.tree-node-bookmark-btn')) return;
        if (e.target.closest('.tree-node-run-btn')) return;
        if (e.target.closest('.tree-node-grain-btn')) return;
        if (e.target.closest('.tree-node-collapse-btn')) return;
        e.stopPropagation();
        selectTreeNode(data.id);
    });

    el.addEventListener('dblclick', async (e) => {
        if (e.target.closest('button')) return;
        e.stopPropagation();
        await openTreeNodeInChat(data.id);
    });

    return el;
}

function _rectBorderAnchor(box, targetX, targetY) {
    const cx = box.x + box.width / 2;
    const cy = box.y + (box.height || 44) / 2;
    const dx = targetX - cx;
    const dy = targetY - cy;
    if (Math.abs(dx) < 0.001 && Math.abs(dy) < 0.001) return { x: cx, y: cy };
    const hw = Math.max(1, box.width / 2);
    const hh = Math.max(1, (box.height || 44) / 2);
    const scale = 1 / Math.max(Math.abs(dx) / hw, Math.abs(dy) / hh);
    return { x: cx + dx * scale, y: cy + dy * scale };
}

function _connectorPath(parent, child, layoutMode) {
    const mode = layoutMode === true ? 'vertical' : layoutMode === false ? 'horizontal' : (layoutMode || 'horizontal');
    const ph = parent.height || 44;
    const ch = child.height || 44;

    if (mode === 'radial') {
        const pcx = parent.x + parent.width / 2;
        const pcy = parent.y + ph / 2;
        const ccx = child.x + child.width / 2;
        const ccy = child.y + ch / 2;
        const start = _rectBorderAnchor(parent, ccx, ccy);
        const end = _rectBorderAnchor(child, pcx, pcy);
        const mx = (start.x + end.x) / 2;
        const my = (start.y + end.y) / 2;
        // Subtle radial curvature pulling slightly outward from origin
        const vx = end.x - start.x;
        const vy = end.y - start.y;
        const c1x = start.x + vx * 0.38;
        const c1y = start.y + vy * 0.38;
        const c2x = start.x + vx * 0.62;
        const c2y = start.y + vy * 0.62;
        return `M${start.x.toFixed(1)},${start.y.toFixed(1)} C${c1x.toFixed(1)},${c1y.toFixed(1)} ${c2x.toFixed(1)},${c2y.toFixed(1)} ${end.x.toFixed(1)},${end.y.toFixed(1)}`;
    }

    if (mode === 'vertical') {
        const x1 = parent.x + parent.width / 2;
        const y1 = parent.y + ph;
        const x2 = child.x + child.width / 2;
        const y2 = child.y;
        const midY = y1 + (y2 - y1) / 2;
        return `M${x1},${y1} C${x1},${midY} ${x2},${midY} ${x2},${y2}`;
    }

    if (mode === 'wrapped') {
        const sameRow = Math.abs((child.y + ch / 2) - (parent.y + ph / 2)) < 44 && child.x >= parent.x + parent.width * 0.5;
        if (sameRow) {
            const x1 = parent.x + parent.width;
            const y1 = parent.y + ph / 2;
            const x2 = child.x;
            const y2 = child.y + ch / 2;
            const midX = x1 + (x2 - x1) / 2;
            return `M${x1},${y1} C${midX},${y1} ${midX},${y2} ${x2},${y2}`;
        }
        // Clean stepped corridor for wrapped row returns and multi-branch forks (avoids diagonal slashes across cards)
        const x1 = parent.x + parent.width / 2;
        const y1 = parent.y + ph;
        const x2 = child.x;
        const y2 = child.y + Math.min(28, ch / 2);
        if (child.x < parent.x + parent.width * 0.65 && (child.y - y1) > 48) {
            const railX = Math.max(child.x - 24, 0);
            const dropY = y1 + 18;
            return `M${x1},${y1} L${x1},${dropY} L${railX},${dropY} L${railX},${y2} L${x2},${y2}`;
        }
        const tx = child.x + Math.min(48, child.width / 2);
        const ty = child.y;
        const dy = Math.max(24, ty - y1);
        const bend = Math.min(52, dy * 0.52);
        return `M${x1},${y1} C${x1},${y1 + bend} ${tx},${ty - bend} ${tx},${ty}`;
    }

    const x1 = parent.x + parent.width;
    const y1 = parent.y + ph / 2;
    const x2 = child.x;
    const y2 = child.y + ch / 2;
    const midX = x1 + (x2 - x1) / 2;
    return `M${x1},${y1} C${midX},${y1} ${midX},${y2} ${x2},${y2}`;
}

function _appendSvgEdge(svg, d, cls, stroke, width, dashed = false) {
    const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    path.setAttribute('d', d);
    path.setAttribute('fill', 'none');
    path.setAttribute('stroke', stroke);
    path.setAttribute('stroke-width', String(width));
    path.setAttribute('stroke-linecap', 'round');
    path.setAttribute('vector-effect', 'non-scaling-stroke');
    if (dashed) path.setAttribute('stroke-dasharray', '5,4');
    if (cls) path.setAttribute('class', cls);
    svg.appendChild(path);
}

function drawConnectors(svg, nodes, positions) {
    svg.innerHTML = '';
    const layoutMode = TREE.layoutMode || (TREE.vertical ? 'vertical' : 'horizontal');
    const v = TREE._vicinity;
    const activeAncestors = v?.activeAncestors || new Set();
    const selectedLineage = _selectedLineageSet();
    const nodeById = new Map();
    for (const n of nodes) nodeById.set(String(n.data.id), n);

    const palette = _treeThemePalette();
    const activeEdges = [];
    const selectedEdges = [];

    // Origin root connectors: connect to all roots on small trees, and ONLY to the active root on
    // large Semantic-Zoom Galaxies (outer bloomed stars float cleanly at their own orbital coordinates).
    const isGalaxyMode = !!TREE._galaxy?.isGalaxy;
    const galaxyActiveRoot = TREE._galaxy?.activeRootId;
    if (TREE._originNodePos && v?.compactRoots?.length) {
        for (const rid of v.compactRoots) {
            if (isGalaxyMode && Number(rid) !== Number(galaxyActiveRoot)) continue;
            const rp = positions[String(rid)];
            if (!rp) continue;
            const d = _connectorPath(TREE._originNodePos, rp, layoutMode);
            const isSel = selectedLineage.has(rid);
            const isAct = activeAncestors.has(rid);
            if (isSel) selectedEdges.push(d);
            else if (isAct) activeEdges.push(d);
            else _appendSvgEdge(svg, d, 'tree-connector-origin', palette.origin, 1.5, true);
        }
    }

    // Message / run edges
    for (const node of nodes) {
        const pKey = node.parentId != null ? String(node.parentId) : null;
        const cKey = String(node.data.id);
        if (pKey && positions[pKey] && positions[cKey]) {
            const parent = positions[pKey];
            const child = positions[cKey];
            const parentNode = nodeById.get(pKey);
            const isSel = selectedLineage.has(node.data.id) && (selectedLineage.has(node.parentId) || parentNode?.data?.isRun);
            const hasLineage = activeAncestors.size > 0;
            const childAct = hasLineage ? (activeAncestors.has(node.data.id) || (node.data.isRun && node.data.is_active)) : !!node.isActive;
            const parentAct = hasLineage ? (activeAncestors.has(node.parentId) || (parentNode?.data?.isRun && parentNode?.data?.is_active)) : !!parentNode?.isActive;
            const isAct = childAct && parentAct;
            const d = _connectorPath(parent, child, layoutMode);
            if (isSel) selectedEdges.push(d);
            else if (isAct) activeEdges.push(d);
            else _appendSvgEdge(svg, d, 'tree-connector-inactive', palette.inactive, 1.6, true);
        }
    }

    for (const d of activeEdges) {
        _appendSvgEdge(svg, d, 'tree-connector-active', palette.accent, 2.8, false);
    }
    for (const d of selectedEdges) {
        _appendSvgEdge(svg, d, 'tree-connector-selected', palette.selected, 3.2, false);
    }
}

// ── Layout Algorithm ──

function computeLayout(roots, nodeMap, childrenMap, branchNames, layoutMode = TREE.layoutMode) {
    const ROOT_W = TREE.rootNodeWidth;
    const NODE_W = TREE.nodeWidth;
    const RUN_W = TREE.runPillWidth;
    const GAP_X = TREE.gapX;
    const GAP_Y = TREE.gapY;
    const NODE_H = TREE.nodeMinHeight;
    const ROOT_H = 74;
    const RUN_H = TREE.runPillHeight;
    const mode = layoutMode || (TREE.vertical ? 'vertical' : 'horizontal');

    const nodes = [];
    let maxX = 0;
    let maxY = 0;

    const dimsFor = (data) => {
        if (data.isRun) return { w: RUN_W, h: RUN_H };
        if (data.isBranchStub) return { w: TREE.branchStubWidth || 172, h: TREE.branchStubHeight || 36 };
        if (data.isThreadCapsule) return { w: TREE.capsuleWidth || 236, h: TREE.capsuleHeight || 62 };
        if (data.isArchiveCluster) return { w: TREE.archiveCapsuleWidth || 224, h: TREE.archiveCapsuleHeight || 46 };
        const isRoot = !data.parent_id;
        return { w: isRoot ? ROOT_W : NODE_W, h: isRoot ? ROOT_H : NODE_H };
    };

    if (mode === 'wrapped') {
        const MAX_COLS = 4;
        const EST_CARD_H = Math.max(ROOT_H, 108);
        const ROW_STEP_Y = EST_CARD_H + GAP_Y;
        const INDENT_STEP_X = Math.round(NODE_W * 0.42);
        const MAX_INDENT = INDENT_STEP_X * 2;

        function layoutWrapped(nodeId, baseX, startY, parentId) {
            let x = baseX;
            let y = startY;
            let col = 0;
            let rowBottom = startY;
            let currentId = nodeId;
            let currentParent = parentId;

            while (currentId != null) {
                const data = nodeMap[currentId];
                if (!data) break;
                const children = childrenMap[currentId] || [];
                const isActive = !!data.is_active;
                const { w, h } = dimsFor(data);
                const visualH = data.isRun ? h : Math.max(h, EST_CARD_H);

                if (col >= MAX_COLS) {
                    col = 0;
                    x = baseX;
                    y = Math.max(rowBottom + GAP_Y, y + ROW_STEP_Y);
                }

                nodes.push({
                    data, x, y, width: w, height: h,
                    isActive, parentId: currentParent, childCount: children.length,
                });

                maxX = Math.max(maxX, x + w);
                rowBottom = Math.max(rowBottom, y + visualH);
                maxY = Math.max(maxY, rowBottom);

                if (children.length === 0) {
                    return rowBottom;
                } else if (children.length === 1) {
                    currentParent = currentId;
                    currentId = children[0];
                    x += w + GAP_X;
                    col += 1;
                } else {
                    const childBaseX = Math.min(baseX + INDENT_STEP_X, MAX_INDENT);
                    let branchY = rowBottom + GAP_Y;
                    for (let i = 0; i < children.length; i++) {
                        const subBottom = layoutWrapped(children[i], childBaseX, branchY, currentId);
                        rowBottom = Math.max(rowBottom, subBottom);
                        branchY = subBottom + GAP_Y;
                    }
                    return rowBottom;
                }
            }
            return Math.max(rowBottom, y + EST_CARD_H);
        }

        let currentY = 0;
        for (const rootId of roots) {
            const bottom = layoutWrapped(rootId, 0, currentY, null);
            currentY = bottom + GAP_Y * 2;
        }
        return { nodes, totalWidth: maxX, totalHeight: maxY };
    }

    if (mode === 'radial') {
        const EST_CARD_H = 124;
        const weights = new Map();

        function measure(id, seen) {
            if (!nodeMap[id] || seen.has(id)) return 1;
            seen.add(id);
            const children = childrenMap[id] || [];
            if (!children.length) {
                weights.set(id, 1);
                return 1;
            }
            let sum = 0;
            for (const c of children) sum += measure(c, seen);
            const w = Math.max(1, sum);
            weights.set(id, w);
            return w;
        }

        const expandedRoots = [];
        const capsuleRoots = [];
        for (const rid of roots) {
            const d = nodeMap[rid];
            if (!d) continue;
            if (d.isThreadCapsule || d.isArchiveCluster) capsuleRoots.push(rid);
            else expandedRoots.push(rid);
        }

        const seenMeasure = new Set();
        let expandedWeight = 0;
        for (const rid of expandedRoots) expandedWeight += measure(rid, seenMeasure);
        expandedWeight = Math.max(1, expandedWeight);

        const isMixedFocus = expandedRoots.length > 0 && capsuleRoots.length > 0;
        const expandedCount = expandedRoots.length;
        const BASE_RX = isMixedFocus
            ? Math.max(255, Math.min(340, 235 + expandedCount * 28))
            : Math.max(250, Math.min(620, 220 + expandedCount * 52));
        const BASE_RY = isMixedFocus
            ? Math.max(175, Math.min(230, 160 + expandedCount * 20))
            : Math.max(165, Math.min(430, 148 + expandedCount * 36));
        const STEP_RX = Object.keys(nodeMap).length > 18 ? 168 : 196;
        const STEP_RY = Object.keys(nodeMap).length > 18 ? 118 : 138;
        const seenPlace = new Set();

        const visualHFor = (data, h) => {
            if (data.isRun || data.isBranchStub || data.isArchiveCluster) return h;
            if (data.isThreadCapsule) return Math.max(h, TREE.capsuleHeight || 62);
            return Math.max(h, EST_CARD_H);
        };

        function placeOrbital(id, ring, angleStart, angleEnd, parentId, chainStep = 0) {
            const data = nodeMap[id];
            if (!data || seenPlace.has(id)) return;
            seenPlace.add(id);
            const children = childrenMap[id] || [];
            const isActive = !!data.is_active;
            const { w, h } = dimsFor(data);
            const span = angleEnd - angleStart;
            const angle = (angleStart + angleEnd) / 2;

            const rx = BASE_RX + Math.max(0, ring - 1) * STEP_RX;
            const ry = BASE_RY + Math.max(0, ring - 1) * STEP_RY;
            const cx = Math.cos(angle) * rx;
            const cy = Math.sin(angle) * ry;
            const x = cx - w / 2;
            const y = cy - h / 2;

            nodes.push({
                data, x, y, width: w, height: h,
                visualH: visualHFor(data, h),
                isActive, parentId, childCount: children.length,
                angle, depth: ring,
            });

            if (children.length === 1) {
                const tangentialStep = span >= 1.2 ? 0.56 : span >= 0.65 ? 0.28 : 0;
                if (tangentialStep > 0) {
                    const nextAngle = angle + tangentialStep;
                    const halfSpan = Math.max(0.4, span * 0.5);
                    const nextRing = chainStep % 2 === 1 ? ring + 0.66 : ring + 0.30;
                    placeOrbital(children[0], nextRing, nextAngle - halfSpan, nextAngle + halfSpan, id, chainStep + 1);
                } else {
                    placeOrbital(children[0], ring + 0.72, angleStart, angleEnd, id, chainStep + 1);
                }
            } else if (children.length > 1) {
                const myWeight = weights.get(id) || 1;
                const maxArc = isMixedFocus ? Math.min(Math.PI * 1.15, Math.max(span, children.length * 0.44)) : Math.min(Math.PI * 1.65, Math.max(span, children.length * 0.50));
                let cursor = angle - maxArc / 2;
                const nextRing = ring + 0.84;
                for (const cid of children) {
                    const cw = weights.get(cid) || 1;
                    const childSpan = maxArc * (cw / myWeight);
                    placeOrbital(cid, nextRing, cursor, cursor + childSpan, id, 0);
                    cursor += childSpan;
                }
            }
        }

        if (isMixedFocus) {
            // Give expanded thread(s) a generous right-hand primary arc, and orbit Thread Capsules
            // around the remaining arc in clean non-overlapping concentric shells.
            const primaryArc = capsuleRoots.length <= 16 ? Math.PI * 0.95 : Math.PI * 0.72;
            let cursorAngle = -primaryArc / 2;
            for (const rid of expandedRoots) {
                const rw = weights.get(rid) || 1;
                const span = primaryArc * (rw / expandedWeight);
                placeOrbital(rid, 1, cursorAngle, cursorAngle + span, null, 0);
                cursorAngle += span;
            }

            const capArcStart = primaryArc / 2 + 0.16;
            const capArcEnd = (Math.PI * 2) - primaryArc / 2 - 0.16;
            const capArcSpan = Math.max(0.8, capArcEnd - capArcStart);
            const CAPSULE_PITCH = 264;
            let capIdx = 0;
            let shell = 0;
            while (capIdx < capsuleRoots.length) {
                const rx = 315 + shell * 270;
                const ry = 215 + shell * 150;
                // Approximate elliptical arc length along the capsule sector
                const approxRadius = (rx + ry) * 0.5;
                const arcLen = approxRadius * capArcSpan;
                const shellCap = Math.max(3, Math.floor(arcLen / CAPSULE_PITCH));
                const remaining = capsuleRoots.length - capIdx;
                const countInShell = Math.min(shellCap, remaining);
                for (let k = 0; k < countInShell; k++) {
                    const rid = capsuleRoots[capIdx++];
                    const data = nodeMap[rid];
                    if (!data || seenPlace.has(rid)) continue;
                    seenPlace.add(rid);
                    const { w, h } = dimsFor(data);
                    const t = countInShell === 1 ? 0.5 : (k + 0.5) / countInShell;
                    const angle = capArcStart + t * capArcSpan;
                    const cx = Math.cos(angle) * rx;
                    const cy = Math.sin(angle) * ry;
                    nodes.push({
                        data,
                        x: cx - w / 2,
                        y: cy - h / 2,
                        width: w,
                        height: h,
                        visualH: visualHFor(data, h),
                        isActive: false,
                        parentId: null,
                        childCount: 0,
                        angle,
                        depth: 1 + shell,
                    });
                }
                shell++;
            }
        } else if (expandedRoots.length > 0) {
            let cursorAngle = -Math.PI * 0.78;
            for (const rid of expandedRoots) {
                const rw = weights.get(rid) || 1;
                const span = (Math.PI * 2) * (rw / expandedWeight);
                placeOrbital(rid, 1, cursorAngle, cursorAngle + span, null, 0);
                cursorAngle += span;
            }
        } else if (capsuleRoots.length > 0) {
            let capIdx = 0;
            let shell = 0;
            while (capIdx < capsuleRoots.length) {
                const rx = 315 + shell * 270;
                const ry = 215 + shell * 150;
                const shellCap = Math.max(6, Math.floor(((rx + ry) * Math.PI) / 264));
                const countInShell = Math.min(shellCap, capsuleRoots.length - capIdx);
                for (let k = 0; k < countInShell; k++) {
                    const rid = capsuleRoots[capIdx++];
                    const data = nodeMap[rid];
                    if (!data) continue;
                    const { w, h } = dimsFor(data);
                    const angle = -Math.PI * 0.5 + (k / countInShell) * Math.PI * 2;
                    nodes.push({
                        data,
                        x: Math.cos(angle) * rx - w / 2,
                        y: Math.sin(angle) * ry - h / 2,
                        width: w,
                        height: h,
                        visualH: visualHFor(data, h),
                        isActive: false,
                        parentId: null,
                        childCount: 0,
                        angle,
                        depth: 1 + shell,
                    });
                }
                shell++;
            }
        }

        // O(N) spatial-hash collision-free AABB relaxation (fast even for 500+ node galaxies)
        const PAD_X = 24;
        const PAD_Y = 24;
        const ORIGIN_HALF_W = 136;
        const ORIGIN_HALF_H = 56;
        const CELL_W = 360;
        const CELL_H = 180;
        const maxIter = nodes.length <= 80 ? 34 : nodes.length <= 260 ? 14 : 6;

        for (let iter = 0; iter < maxIter; iter++) {
            let moved = false;
            // Keep clear of central origin card at (0, 0)
            for (const n of nodes) {
                const nh = n.visualH || EST_CARD_H;
                const ncx = n.x + n.width / 2;
                const ncy = n.y + nh / 2;
                const ox = (n.width / 2 + ORIGIN_HALF_W + PAD_X) - Math.abs(ncx);
                const oy = (nh / 2 + ORIGIN_HALF_H + PAD_Y) - Math.abs(ncy);
                if (ox > 0 && oy > 0) {
                    const ang = Math.atan2(ncy || 1, ncx || 1);
                    const push = Math.min(ox, oy) + 6;
                    n.x += Math.cos(ang) * push;
                    n.y += Math.sin(ang) * push;
                    moved = true;
                }
            }

            // Bin nodes into spatial hash grid
            const grid = new Map();
            for (let i = 0; i < nodes.length; i++) {
                const n = nodes[i];
                const gx = Math.floor((n.x + n.width / 2) / CELL_W);
                const gy = Math.floor((n.y + (n.visualH || EST_CARD_H) / 2) / CELL_H);
                const key = `${gx},${gy}`;
                let bucket = grid.get(key);
                if (!bucket) { bucket = []; grid.set(key, bucket); }
                bucket.push(i);
            }

            for (let i = 0; i < nodes.length; i++) {
                const a = nodes[i];
                const ah = a.visualH || EST_CARD_H;
                const acx = a.x + a.width / 2;
                const acy = a.y + ah / 2;
                const gx = Math.floor(acx / CELL_W);
                const gy = Math.floor(acy / CELL_H);
                for (let dxCell = -1; dxCell <= 1; dxCell++) {
                    for (let dyCell = -1; dyCell <= 1; dyCell++) {
                        const bucket = grid.get(`${gx + dxCell},${gy + dyCell}`);
                        if (!bucket) continue;
                        for (const j of bucket) {
                            if (j <= i) continue;
                            const b = nodes[j];
                            const bh = b.visualH || EST_CARD_H;
                            const bcx = b.x + b.width / 2;
                            const bcy = b.y + bh / 2;
                            const dx = bcx - acx;
                            const dy = bcy - acy;
                            const needX = (a.width + b.width) / 2 + PAD_X;
                            const needY = (ah + bh) / 2 + PAD_Y;
                            const ox = needX - Math.abs(dx);
                            const oy = needY - Math.abs(dy);
                            if (ox > 0 && oy > 0) {
                                if (ox < oy) {
                                    const dir = dx === 0 ? ((i % 2) ? 1 : -1) : Math.sign(dx);
                                    const shift = (ox + 2) * 0.52;
                                    a.x -= dir * shift;
                                    b.x += dir * shift;
                                } else {
                                    const dir = dy === 0 ? ((j % 2) ? 1 : -1) : Math.sign(dy);
                                    const shift = (oy + 2) * 0.52;
                                    a.y -= dir * shift;
                                    b.y += dir * shift;
                                }
                                moved = true;
                            }
                        }
                    }
                }
            }
            if (!moved) break;
        }

        for (const n of nodes) {
            maxX = Math.max(maxX, n.x + n.width);
            maxY = Math.max(maxY, n.y + (n.visualH || n.height));
        }

        return { nodes, totalWidth: maxX, totalHeight: maxY };
    }

    if (mode === 'vertical') {
        function layoutChainV(nodeId, startX, startY, parentId) {
            let x = startX;
            let y = startY;
            let currentId = nodeId;
            let currentParent = parentId;

            while (currentId != null) {
                const data = nodeMap[currentId];
                if (!data) break;
                const children = childrenMap[currentId] || [];
                const isActive = !!data.is_active;
                const { w, h } = dimsFor(data);

                nodes.push({
                    data, x, y, width: w, height: h,
                    isActive, parentId: currentParent, childCount: children.length,
                });

                maxX = Math.max(maxX, x + w);
                maxY = Math.max(maxY, y + h);

                if (children.length === 0) {
                    return x + w;
                } else if (children.length === 1) {
                    currentParent = currentId;
                    currentId = children[0];
                    y += h + GAP_Y;
                } else {
                    const forkY = y + h + GAP_Y;
                    let forkX = x;
                    let maxRight = forkX;

                    for (let i = 0; i < children.length; i++) {
                        const right = layoutChainV(children[i], forkX, forkY, currentId);
                        maxRight = Math.max(maxRight, right);
                        if (i < children.length - 1) {
                            forkX = right + GAP_X;
                        }
                    }
                    return maxRight;
                }
            }
            return x + NODE_W;
        }

        let currentX = 0;
        for (const rootId of roots) {
            const right = layoutChainV(rootId, currentX, 0, null);
            currentX = right + GAP_X * 2;
        }
    } else {
        function layoutChain(nodeId, startX, startY, parentId) {
            let x = startX;
            let y = startY;
            let currentId = nodeId;
            let currentParent = parentId;

            while (currentId != null) {
                const data = nodeMap[currentId];
                if (!data) break;
                const children = childrenMap[currentId] || [];
                const isActive = !!data.is_active;
                const { w, h } = dimsFor(data);

                nodes.push({
                    data, x, y, width: w, height: h,
                    isActive, parentId: currentParent, childCount: children.length,
                });

                maxX = Math.max(maxX, x + w);
                maxY = Math.max(maxY, y + h);

                if (children.length === 0) {
                    return y + h;
                } else if (children.length === 1) {
                    currentParent = currentId;
                    currentId = children[0];
                    x += w + GAP_X;
                } else {
                    const forkX = x + w + GAP_X;
                    let forkY = y;
                    let maxBottom = forkY;

                    for (let i = 0; i < children.length; i++) {
                        const bottom = layoutChain(children[i], forkX, forkY, currentId);
                        maxBottom = Math.max(maxBottom, bottom);
                        if (i < children.length - 1) {
                            forkY = bottom + GAP_Y;
                        }
                    }
                    return maxBottom;
                }
            }
            return y + NODE_H;
        }

        let currentY = 0;
        for (const rootId of roots) {
            const bottom = layoutChain(rootId, 0, currentY, null);
            currentY = bottom + GAP_Y * 2;
        }
    }

    return { nodes, totalWidth: maxX, totalHeight: maxY };
}
