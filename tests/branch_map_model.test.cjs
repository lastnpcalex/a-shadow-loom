// Tree View branch-map model: compressed rows for large trees, fork collapsing,
// mapped-path preview and escaping. Loads tree.js + chat/branch-map.js only.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const STATIC = path.join(__dirname, '..', 'static');

function load(state) {
  const ctx = vm.createContext({
    console,
    document: {addEventListener() {}, getElementById() { return null; }},
    window: {innerWidth: 1600},
    escapeHtml: s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'),
    formatTimeAgo: () => '1d ago',
    getCharacterName: () => 'Assistant',
    State: state,
  });
  for (const file of ['tree.js', 'chat/branch-map.js']) {
    vm.runInContext(fs.readFileSync(path.join(STATIC, file), 'utf8'), ctx, {filename: file});
  }
  return ctx;
}

// Builds messages with increasing timestamps; parent ids reference earlier ids.
function tree(specs) {
  return specs.map(([id, parent, role, text], index) => ({
    id, parent_id: parent, role, preview: text, created_at: 1000 + index, summary: null,
  }));
}

function model(ctx) {
  return vm.runInContext('(() => { const graph = _branchMapGraph(); return _branchMapModel(graph); })()', ctx);
}

test('a large ExoHome-like tree opens to a short readable map', () => {
  const specs = [];
  let id = 1;
  for (let root = 0; root < 172; root++) {
    const rootId = id++;
    specs.push([rootId, null, 'user', `Thread ${root} question`]);
    let parent = rootId;
    for (let step = 0; step < 6; step++) { specs.push([id, parent, step % 2 ? 'user' : 'assistant', `Reply ${root}.${step}`]); parent = id++; }
  }
  const nodes = tree(specs);
  const leaf = nodes.at(-1).id;
  const ctx = load({treeData: nodes, messages: [], loomCursor: {leaf_message_id: leaf}, currentConvId: 1,
    currentConv: {title: 'ExoHome'}, branchPins: []});
  const result = model(ctx);
  assert.equal(result.leaf, leaf);
  assert.ok(result.rows.length <= 14, `rows=${result.rows.length}`);
  const more = result.rows.find(row => row.kind === 'more');
  assert.equal(more.count, 171 - 6);
  assert.equal(result.rows.filter(row => row.kind === 'branch').length, 6);
  // Recent threads are listed first under the tree node.
  assert.match(result.rows.find(row => row.kind === 'branch').title, /Thread 170 question/);
  assert.equal(result.rows.at(-1).key, `node:${leaf}`);
  assert.deepEqual([...result.rows.at(-1).tags], ['you are here']);
  // Fixed-height rows never overlap.
  for (let index = 1; index < result.rows.length; index++) {
    assert.equal(result.rows[index].y, result.rows[index - 1].y + result.rows[index - 1].h);
  }
});

test('distant forks collapse until requested, and siblings are capped per fork', () => {
  // One root path of 16 messages with forks at 2, 5, 8, 11 and 14.
  const specs = [[1, null, 'user', 'Start']];
  for (let id = 2; id <= 16; id++) specs.push([id, id - 1, id % 2 ? 'user' : 'assistant', `Main ${id}`]);
  let next = 100;
  for (const fork of [2, 5, 8, 11, 14]) {
    const count = fork === 14 ? 6 : 1;
    for (let n = 0; n < count; n++) specs.push([next++, fork, 'assistant', `Sibling of ${fork}`]);
  }
  const ctx = load({treeData: tree(specs), messages: [], loomCursor: {leaf_message_id: 16}, currentConvId: 1,
    currentConv: {title: 'Forks'}, branchPins: []});
  let result = model(ctx);
  // Arrays built inside the vm realm are copied before strict deep comparison.
  const forkKeys = rows => [...rows.filter(row => row.shape === 'fork').map(row => row.key)];
  assert.deepEqual(forkKeys(result.rows), ['node:8', 'node:11', 'node:14']);
  const earlier = result.rows.find(row => row.kind === 'earlier');
  assert.equal(earlier.forks, 2);
  assert.equal(result.rows[1], earlier);
  assert.equal(result.rows.find(row => row.kind === 'more').count, 2);
  assert.ok(result.spine.some(entry => entry.collapsed));

  vm.runInContext('_branchMapShowEarlier = true; _branchMapOpenForks.add("fork:14")', ctx);
  result = model(ctx);
  assert.deepEqual(forkKeys(result.rows), ['node:2', 'node:5', 'node:8', 'node:11', 'node:14']);
  assert.equal(result.rows.find(row => row.kind === 'earlier'), undefined);
  assert.equal(result.rows.find(row => row.kind === 'more'), undefined);
  assert.equal(result.rows.filter(row => row.kind === 'branch' && row.forkId === 14).length, 6);
});

test('mapping a sibling keeps the chat branch marked and unsent messages extend the path', () => {
  const nodes = tree([
    [1, null, 'user', 'Question'],
    [2, 1, 'assistant', 'First answer'],
    [3, 1, 'assistant', 'Second answer'],
  ]);
  const state = {treeData: nodes, loomCursor: {leaf_message_id: 2}, currentConvId: 1, currentConv: {title: 'T'}, branchPins: [],
    messages: [{id: 1, parent_id: null, role: 'user', content: 'Question'}, {id: 2, parent_id: 1, role: 'assistant', content: 'First answer'},
      {id: 4, parent_id: 2, role: 'user', content: 'Just sent <b>bold</b>', created_at: 2000}]};
  const ctx = load(state);
  let result = model(ctx);
  assert.equal(result.leaf, 4);
  assert.deepEqual([...result.path], [1, 2, 4]);
  assert.equal(result.rows.find(row => row.key === 'branch:3').onChat, false);

  vm.runInContext('_branchMapFocusLeaf = 3', ctx);
  result = model(ctx);
  assert.equal(result.mapping, true);
  assert.deepEqual([...result.path], [1, 3]);
  const chatBranch = result.rows.find(row => row.key === 'branch:2');
  assert.equal(chatBranch.onChat, true);
  assert.ok(chatBranch.tags.includes('current chat'));
  assert.ok(result.rows.find(row => row.key === 'node:3').tags.includes('mapped tip'));

  vm.runInContext('_branchMapFocusLeaf = null', ctx);
  const html = vm.runInContext('(() => { const g = _branchMapGraph(); const m = _branchMapModel(g); return _branchMapStageHtml(m, "node:4") + _branchMapInspectorHtml(g, m, m.rows.find(r => r.key === "node:4")); })()', ctx);
  assert.ok(!html.includes('<b>bold</b>'));
  assert.ok(html.includes('&lt;b&gt;bold&lt;/b&gt;'));
  assert.ok(html.includes('data-action="show"'));
});

test('a blank thread lists pinned threads first, then recent ones', () => {
  const nodes = tree([
    [1, null, 'user', 'Oldest thread'],
    [2, 1, 'assistant', 'Old reply'],
    [3, null, 'user', 'Middle thread'],
    [4, null, 'user', 'Newest thread'],
  ]);
  const ctx = load({treeData: nodes, messages: [], loomCursor: {leaf_message_id: null}, currentConvId: 1,
    currentConv: {title: 'T'}, branchPins: [{id: 9, message_id: 2, label: 'Keep'}]});
  const result = model(ctx);
  assert.equal(result.leaf, null);
  assert.deepEqual([...result.rows.map(row => row.key)], ['tree', 'branch:1', 'branch:4', 'branch:3', 'blank']);
  assert.ok(result.rows[1].tags.includes('pinned'));
  const svgHtml = vm.runInContext('(() => { const g = _branchMapGraph(); const m = _branchMapModel(g); return _branchMapStageHtml(m, "tree"); })()', ctx);
  assert.ok(svgHtml.includes('/static/exoloom/tree-root.svg'), 'tree root node should render tree-root.svg');
});

test('full tree compact projection collapses linear chains of 2+ nodes and preserves milestones', () => {
  // Root 1 -> 2 -> 3 -> 4 -> 5 (fork) -> (6 -> 7 -> 8 -> 9 leaf) and (10 -> 11 pinned -> 12 -> 13 leaf)
  const nodes = tree([
    [1, null, 'user', 'Start'],
    [2, 1, 'assistant', 'Mid A'],
    [3, 2, 'user', 'Mid B'],
    [4, 3, 'assistant', 'Mid C'],
    [5, 4, 'user', 'Fork point'],
    [6, 5, 'assistant', 'Branch A opening'],
    [7, 6, 'user', 'Branch A mid 1'],
    [8, 7, 'assistant', 'Branch A mid 2'],
    [9, 8, 'user', 'Branch A leaf'],
    [10, 5, 'assistant', 'Branch B opening'],
    [11, 10, 'user', 'Branch B pinned'],
    [12, 11, 'assistant', 'Branch B single mid'],
    [13, 12, 'user', 'Branch B leaf'],
  ]);
  const ctx = load({treeData: nodes, messages: [], loomCursor: {leaf_message_id: 9}, currentConvId: 1,
    currentConv: {title: 'Compact test'}, branchPins: [{id: 1, message_id: 11, label: 'Important'}]});

  const projected = vm.runInContext(`(() => {
    const nodeMap = {}, childrenMap = {}, roots = [];
    for (const n of State.treeData) { nodeMap[n.id] = n; childrenMap[n.id] = []; }
    for (const n of State.treeData) {
      if (n.parent_id && nodeMap[n.parent_id]) childrenMap[n.parent_id].push(n.id);
      else roots.push(n.id);
    }
    const compact = computeCompactTreeGraph(roots, nodeMap, childrenMap, {
      compact: true, activeLeafId: 9, pinIds: new Set([11]), bookmarkIds: new Set(), expandedRuns: new Set(),
    });
    const expanded = computeCompactTreeGraph(roots, nodeMap, childrenMap, {
      compact: true, activeLeafId: 9, pinIds: new Set([11]), bookmarkIds: new Set(), expandedRuns: new Set(['run:2']),
    });
    return {
      compactKeys: Object.keys(compact.nodeMap),
      run2Count: compact.runById['run:2']?.count,
      run7Count: compact.runById['run:7']?.count,
      expandedKeys: Object.keys(expanded.nodeMap),
    };
  })()`, ctx);

  assert.equal(projected.run2Count, 3);
  assert.equal(projected.run7Count, 2);
  // Milestones preserved: root 1, fork 5, first fork children 6 & 10, pinned 11, single intermediate 12, leaves 9 & 13
  for (const id of ['1', '5', '6', '9', '10', '11', '12', '13', 'run:2', 'run:7']) {
    assert.ok(projected.compactKeys.includes(id), `expected ${id} in compact keys`);
  }
  assert.ok(!projected.compactKeys.includes('2'));
  assert.ok(!projected.compactKeys.includes('7'));
  // Expanding run:2 restores 2, 3, 4 while keeping run:7 collapsed
  assert.ok(projected.expandedKeys.includes('2') && projected.expandedKeys.includes('3') && projected.expandedKeys.includes('4'));
  assert.ok(projected.expandedKeys.includes('run:7'));
});

test('full tree wrapped (Flow) and radial (Orbital) geometries avoid ultra-long single lines and preserve non-overlapping layout', () => {
  // 12-message linear chain + a fork at 6
  const spec = [[1, null, 'user', 'Start']];
  for (let i = 2; i <= 12; i++) spec.push([i, i - 1, i % 2 ? 'user' : 'assistant', `Step ${i}`]);
  spec.push([13, 6, 'assistant', 'Fork B 1'], [14, 13, 'user', 'Fork B 2'], [15, 14, 'assistant', 'Fork B 3']);
  const nodes = tree(spec);
  const ctx = load({treeData: nodes, messages: [], loomCursor: {leaf_message_id: 12}, currentConvId: 1,
    currentConv: {title: 'Geometry test'}, branchPins: []});

  const layouts = vm.runInContext(`(() => {
    const nodeMap = {}, childrenMap = {}, roots = [];
    for (const n of State.treeData) { nodeMap[n.id] = n; childrenMap[n.id] = []; }
    for (const n of State.treeData) {
      if (n.parent_id && nodeMap[n.parent_id]) childrenMap[n.parent_id].push(n.id);
      else roots.push(n.id);
    }
    const horiz = computeLayout(roots, nodeMap, childrenMap, {}, 'horizontal');
    const wrapped = computeLayout(roots, nodeMap, childrenMap, {}, 'wrapped');
    const radial = computeLayout(roots, nodeMap, childrenMap, {}, 'radial');
    const span = (l) => {
      const xs = l.nodes.map(n => n.x);
      const x2s = l.nodes.map(n => n.x + n.width);
      const ys = l.nodes.map(n => n.y);
      const y2s = l.nodes.map(n => n.y + n.height);
      return {
        count: l.nodes.length,
        w: Math.max(...x2s) - Math.min(...xs),
        h: Math.max(...y2s) - Math.min(...ys),
        minY: Math.min(...ys),
        maxY: Math.max(...y2s),
      };
    };
    const overlaps = (l) => {
      let count = 0;
      for (let i = 0; i < l.nodes.length; i++) {
        for (let j = i + 1; j < l.nodes.length; j++) {
          const a = l.nodes[i], b = l.nodes[j];
          if (a.x < b.x + b.width && a.x + a.width > b.x && a.y < b.y + b.height && a.y + a.height > b.y) count++;
        }
      }
      return count;
    };
    return {
      horiz: span(horiz),
      wrapped: span(wrapped),
      radial: span(radial),
      wrappedOverlaps: overlaps(wrapped),
      radialOverlaps: overlaps(radial),
    };
  })()`, ctx);

  assert.equal(layouts.wrapped.count, 15);
  assert.equal(layouts.radial.count, 15);
  // Flow (wrapped) is dramatically narrower than horizontal (doesn't stretch into one giant line!)
  assert.ok(layouts.wrapped.w < layouts.horiz.w * 0.65, `expected wrapped width (${layouts.wrapped.w}) << horiz (${layouts.horiz.w})`);
  assert.equal(layouts.wrappedOverlaps, 0, 'wrapped layout must have zero overlapping cards');
  assert.equal(layouts.radialOverlaps, 0, 'radial layout must have zero overlapping cards');
});

test('orbital default and scoped tree projection scale cleanly to a 362-thread workspace with a giant forked thread', () => {
  const specs = [];
  let id = 1;
  const pins = [];
  // Build 361 background threads (mix of small & medium, 12 pinned)
  for (let t = 0; t < 361; t++) {
    const rid = id++;
    specs.push([rid, null, 'user', `Workspace thread ${t} prompt`]);
    let prev = rid;
    const len = t < 20 ? 10 : 4;
    for (let s = 0; s < len; s++) {
      const mid = id++;
      specs.push([mid, prev, s % 2 ? 'user' : 'assistant', `Thread ${t} step ${s}`]);
      prev = mid;
    }
    if (t < 12) pins.push({ id: t + 1, message_id: prev, label: `Pinned Thread ${t}` });
  }
  // Active thread #362: 12-msg clean thread
  const activeRoot = id++;
  specs.push([activeRoot, null, 'user', 'Active workspace thread']);
  let activePrev = activeRoot;
  for (let s = 0; s < 11; s++) {
    const mid = id++;
    specs.push([mid, activePrev, s % 2 ? 'user' : 'assistant', `Active turn ${s}`]);
    activePrev = mid;
  }
  const activeLeaf = activePrev;

  // Also test a giant 200-msg, 22-fork single thread
  const giantRoot = id++;
  specs.push([giantRoot, null, 'user', 'Giant forked thread root']);
  let gPrev = giantRoot;
  for (let f = 0; f < 22; f++) {
    const u = id++; specs.push([u, gPrev, 'user', `Mainline step ${f}`]);
    const a = id++; specs.push([a, u, 'assistant', `Mainline reply ${f}`]);
    // Off-path 4-msg side branch at every fork
    let bPrev = u;
    for (let b = 0; b < 4; b++) {
      const bm = id++;
      specs.push([bm, bPrev, b % 2 ? 'user' : 'assistant', `Side branch ${f}.${b}`]);
      bPrev = bm;
    }
    gPrev = a;
  }
  const giantLeaf = gPrev;

  const nodes = tree(specs);
  const ctx = load({
    treeData: nodes,
    messages: [],
    loomCursor: { leaf_message_id: activeLeaf },
    currentConvId: 161,
    currentConv: { title: 'Massive Workspace' },
    branchPins: pins,
  });

  const metrics = vm.runInContext(`(() => {
    const rawNodeMap = {}, rawChildrenMap = {}, rawRoots = [];
    for (const n of State.treeData) { rawNodeMap[n.id] = n; rawChildrenMap[n.id] = []; }
    for (const n of State.treeData) {
      if (n.parent_id && rawNodeMap[n.parent_id]) rawChildrenMap[n.parent_id].push(n.id);
      else rawRoots.push(n.id);
    }
    const pinByMsgId = new Map(State.branchPins.map(p => [p.message_id, p]));
    const pinIds = new Set(pinByMsgId.keys());
    const stats = _treeSubtreeStats(rawRoots, rawNodeMap, rawChildrenMap);

    const checkOverlaps = (l) => {
      let c = 0;
      for (let i = 0; i < l.nodes.length; i++) {
        const a = l.nodes[i];
        const ah = a.visualH || a.height;
        for (let j = i + 1; j < l.nodes.length; j++) {
          const b = l.nodes[j];
          const bh = b.visualH || b.height;
          if (a.x < b.x + b.width && a.x + a.width > b.x && a.y < b.y + bh && a.y + ah > b.y) c++;
        }
      }
      return c;
    };

    const t0 = Date.now();
    const focusProj = computeScopedTreeGraph(rawRoots, rawNodeMap, rawChildrenMap, {
      compact: true, scopeMode: 'auto', activeLeafId: ${activeLeaf}, pinByMsgId, pinIds, stats,
    });
    const focusLayout = computeLayout(focusProj.roots, focusProj.nodeMap, focusProj.childrenMap, {}, 'radial');
    const focusMs = Date.now() - t0;

    const t1 = Date.now();
    const allProj = computeScopedTreeGraph(rawRoots, rawNodeMap, rawChildrenMap, {
      compact: true, scopeMode: 'all', activeLeafId: ${activeLeaf}, pinByMsgId, pinIds, stats,
    });
    const allLayout = computeLayout(allProj.roots, allProj.nodeMap, allProj.childrenMap, {}, 'radial');
    const allMs = Date.now() - t1;

    const t2 = Date.now();
    const giantProj = computeScopedTreeGraph(rawRoots, rawNodeMap, rawChildrenMap, {
      compact: true, scopeMode: 'thread', activeLeafId: ${giantLeaf}, pinByMsgId, pinIds, stats,
    });
    const giantLayout = computeLayout(giantProj.roots, giantProj.nodeMap, giantProj.childrenMap, {}, 'radial');
    const giantMs = Date.now() - t2;

    return {
      defaultLayoutMode: TREE.layoutMode,
      focusScope: focusProj.effectiveScope,
      focusNodes: focusLayout.nodes.length,
      focusCapsules: focusProj.capsuleCount,
      focusArchived: focusProj.archivedCount,
      focusOverlaps: checkOverlaps(focusLayout),
      focusMs,
      allNodes: allLayout.nodes.length,
      allCapsules: allProj.capsuleCount,
      allMs,
      giantNodes: giantLayout.nodes.length,
      giantStubs: Object.keys(giantProj.branchStubById).length,
      giantOverlaps: checkOverlaps(giantLayout),
      giantMs,
    };
  })()`, ctx);

  assert.equal(metrics.defaultLayoutMode, 'radial', 'Orbital must be the default geometry');
  assert.equal(metrics.focusScope, 'focus');
  assert.ok(metrics.focusNodes <= 25, `Focus should stay crisp & readable, got ${metrics.focusNodes} nodes`);
  assert.equal(metrics.focusCapsules, 14, 'Focus should orbit 8 pinned + 6 recent capsules');
  assert.ok(metrics.focusArchived > 300, `Expected archived count > 300, got ${metrics.focusArchived}`);
  assert.equal(metrics.focusOverlaps, 0, 'Focus orbital layout must have zero overlaps');
  assert.ok(metrics.focusMs < 200, `Focus orbital layout too slow: ${metrics.focusMs}ms`);
  assert.ok(metrics.allCapsules >= 360, 'All scope on 362-thread workspace should render non-active threads as capsules');
  assert.ok(metrics.allMs < 350, `All-threads 362 constellation layout too slow: ${metrics.allMs}ms`);
  assert.ok(metrics.giantStubs >= 20, `Giant forked thread should collapse off-path branches into stubs, got ${metrics.giantStubs}`);
  assert.equal(metrics.giantOverlaps, 0, 'Giant forked thread orbital layout must have zero overlaps');
  assert.ok(metrics.giantMs < 250, `Giant thread layout too slow: ${metrics.giantMs}ms`);
});

test('semantic-zoom galaxy layout & multi-scale branch coarse-graining handle 362 threads in O(N) with zero bloat', () => {
  const specs = [];
  let id = 1;
  const pins = [];
  const DAY = 86400;
  const baseTs = 1700000000;
  // Build 361 threads spanning Today, This Week, This Month, and Earlier (14 pinned)
  for (let t = 0; t < 361; t++) {
    const rid = id++;
    const ts = t < 16 ? baseTs - t * 1800 : t < 50 ? baseTs - DAY * 3 - t * 600 : t < 120 ? baseTs - DAY * 14 - t * 600 : baseTs - DAY * 60 - t * 600;
    specs.push([rid, null, 'user', `Galaxy thread ${t} prompt`, ts]);
    let prev = rid;
    const len = t < 14 ? 8 : 3;
    for (let s = 0; s < len; s++) {
      const mid = id++;
      specs.push([mid, prev, s % 2 ? 'user' : 'assistant', `Thread ${t} step ${s}`, ts + s * 60]);
      prev = mid;
    }
    if (t < 14) pins.push({ id: t + 1, message_id: prev, label: `Pinned Galaxy ${t}` });
  }
  // Giant forked thread (#362): 16 forks with 3-msg off-path side branches
  const giantRoot = id++;
  specs.push([giantRoot, null, 'user', 'Giant refactor galaxy star', baseTs + 1000]);
  let gPrev = giantRoot;
  const forkIds = [];
  for (let f = 0; f < 16; f++) {
    const u = id++; specs.push([u, gPrev, 'user', `Refactor mainline ${f}`, baseTs + 1000 + f * 10]);
    forkIds.push(u);
    const a = id++; specs.push([a, u, 'assistant', `Refactor reply ${f}`, baseTs + 1005 + f * 10]);
    let bPrev = u;
    for (let b = 0; b < 3; b++) {
      const bm = id++;
      specs.push([bm, bPrev, b % 2 ? 'user' : 'assistant', `Alt branch ${f}.${b}`, baseTs + 1002 + f * 10 + b]);
      bPrev = bm;
    }
    gPrev = a;
  }
  const giantLeaf = gPrev;

  const nodes = specs.map(([nid, parent, role, text, ts]) => ({
    id: nid, parent_id: parent, role, preview: text, created_at: ts, summary: null,
  }));
  const ctx = load({
    treeData: nodes,
    messages: [],
    loomCursor: { leaf_message_id: giantLeaf },
    currentConvId: 161,
    currentConv: { title: 'a-shadow-loom' },
    branchPins: pins,
  });

  const res = vm.runInContext(`(() => {
    const rawNodeMap = {}, rawChildrenMap = {}, rawRoots = [];
    for (const n of State.treeData) { rawNodeMap[n.id] = n; rawChildrenMap[n.id] = []; }
    for (const n of State.treeData) {
      if (n.parent_id && rawNodeMap[n.parent_id]) rawChildrenMap[n.parent_id].push(n.id);
      else rawRoots.push(n.id);
    }
    const pinByMsgId = new Map(State.branchPins.map(p => [p.message_id, p]));
    const pinIds = new Set(pinByMsgId.keys());
    const stats = _treeSubtreeStats(rawRoots, rawNodeMap, rawChildrenMap);

    const t0 = Date.now();
    const galaxy = computeGalaxyLayout(rawRoots, rawNodeMap, rawChildrenMap, {
      activeLeafId: ${giantLeaf}, pinByMsgId, pinIds, stats,
    });
    const galaxyMs = Date.now() - t0;

    const skel = computeCoarseGrainedThread(${giantRoot}, rawNodeMap, rawChildrenMap, {
      grain: 'skeleton', activeLeafId: ${giantLeaf}, pinIds, stats,
    });
    const fine = computeCoarseGrainedThread(${giantRoot}, rawNodeMap, rawChildrenMap, {
      grain: 'fine', activeLeafId: ${giantLeaf}, pinIds, stats,
    });
    const manualFold = computeCoarseGrainedThread(${giantRoot}, rawNodeMap, rawChildrenMap, {
      grain: 'fine', activeLeafId: ${giantLeaf}, pinIds, stats,
      collapsedBranches: new Set([${forkIds[2]}]),
    });

    const giantStar = galaxy.starByRoot.get(${giantRoot});
    const pinnedStars = galaxy.stars.filter(s => s.isPinned);
    return {
      isGalaxy: galaxy.isGalaxy,
      starCount: galaxy.stars.length,
      ringLabels: galaxy.rings.map(r => r.label),
      galaxyMs,
      giantStarR: giantStar.starR,
      giantMiniArms: giantStar.miniArms.length,
      pinnedInInnerRing: pinnedStars.filter(s => s.ring === 1).length,
      skelNodes: Object.keys(skel.nodeMap).length,
      skelStubs: Object.keys(skel.branchStubById).length,
      fineNodes: Object.keys(fine.nodeMap).length,
      manualFoldNodes: Object.keys(manualFold.nodeMap).length,
      manualCoarseStub: Object.values(manualFold.branchStubById).find(s => s.isManualCoarse)?.coarseParentId,
    };
  })()`, ctx);

  assert.equal(res.isGalaxy, true);
  assert.equal(res.starCount, 362);
  assert.ok(res.galaxyMs < 100, `O(N) 362-thread galaxy layout too slow: ${res.galaxyMs}ms`);
  assert.deepEqual([...res.ringLabels], ['Today & Pinned', 'This Week', 'This Month', 'Earlier']);
  assert.ok(res.pinnedInInnerRing >= 10, `Pinned landmarks should anchor on Ring 1, got ${res.pinnedInInnerRing}`);
  assert.ok(res.giantMiniArms >= 4, `Forked giant thread should precompute mini-constellation arms, got ${res.giantMiniArms}`);
  assert.ok(res.skelStubs >= 14, `Skeleton grain must coarse-grain off-path branches, got ${res.skelStubs}`);
  assert.ok(res.skelNodes < res.fineNodes * 0.65, `Skeleton (${res.skelNodes}) must be much coarser than Fine (${res.fineNodes})`);
  assert.equal(res.manualCoarseStub, forkIds[2], 'Manual collapsedBranches must emit a manual coarse-grain stub at the exact fork');
  assert.ok(res.manualFoldNodes < res.fineNodes * 0.30, `Manual fold at fork #2 should fold downstream subtree dramatically (${res.manualFoldNodes} vs ${res.fineNodes})`);
});
