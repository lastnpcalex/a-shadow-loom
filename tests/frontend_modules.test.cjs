// Load-order and ownership checks for the split chat.js / app.js classic scripts.
// Loads the scripts in index.html order into one vm context with permissive DOM stubs,
// so TDZ / ReferenceError regressions at load time and duplicate globals are caught.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const STATIC = path.join(__dirname, '..', 'static');
const html = fs.readFileSync(path.join(STATIC, 'index.html'), 'utf8');
const ORDER = [...html.matchAll(/<script src="\/static\/((?:app|chat|ui\/[\w-]+|chat\/[\w-]+)\.js)(?:\?v=\d+)?"/g)].map(m => m[1]);
const read = f => fs.readFileSync(path.join(STATIC, f), 'utf8');

function stub() {
  const fn = function () {};
  const p = new Proxy(fn, {
    get(_, k) {
      if (k === Symbol.toPrimitive) return () => '';
      if (k === 'then') return undefined;
      if (k === 'length') return 0;
      if (k === Symbol.iterator) return function* () {};
      return p;
    },
    set() { return true; },
    apply() { return p; },
    construct() { return p; },
  });
  return p;
}
function makeContext() {
  const store = () => { const m = new Map(); return {getItem: k => m.has(k) ? m.get(k) : null, setItem: (k, v) => m.set(k, String(v)), removeItem: k => m.delete(k)}; };
  const sandbox = {
    document: stub(), localStorage: store(), sessionStorage: store(), navigator: {userAgent: '', maxTouchPoints: 0},
    location: {pathname: '/', search: '', hash: '', href: 'http://x/', origin: 'http://x', hostname: 'x', protocol: 'http:', host: 'x'},
    history: stub(), console, Date, Math, JSON, Map, Set, WeakMap, Promise, URL, URLSearchParams,
    setTimeout() { return 1; }, clearTimeout() {}, setInterval() { return 1; }, clearInterval() {},
    requestAnimationFrame() { return 1; }, cancelAnimationFrame() {}, fetch: () => new Promise(() => {}),
    WebSocket: Object.assign(function () {}, {CONNECTING: 0, OPEN: 1, CLOSING: 2, CLOSED: 3}),
    matchMedia: () => ({matches: false, addEventListener() {}, addListener() {}}),
    addEventListener() {}, removeEventListener() {}, getComputedStyle: () => stub(),
    ResizeObserver: function () { return {observe() {}, disconnect() {}}; },
    IntersectionObserver: function () { return {observe() {}, disconnect() {}}; },
    MutationObserver: function () { return {observe() {}, disconnect() {}}; },
    AbortController, TextEncoder, TextDecoder, Intl, innerWidth: 1200, innerHeight: 800,
    marked: stub(), DOMPurify: stub(), katex: stub(), ModelRegistry: stub(), LoomCoordination: stub(),
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  return vm.createContext(sandbox);
}
function topLevelNames(src) {
  const names = [];
  for (const m of src.matchAll(/^(?:async\s+)?function\s+(\w+)\s*\(/gm)) names.push(m[1]);
  for (const m of src.matchAll(/^(?:const|let|var)\s+(\w+)/gm)) names.push(m[1]);
  return names;
}

test('index.html loads every split module, each exactly once, after its parent script', () => {
  assert.equal(new Set(ORDER).size, ORDER.length);
  const uiFiles = fs.readdirSync(path.join(STATIC, 'ui')).filter(f => f.endsWith('.js')).map(f => 'ui/' + f);
  const chatFiles = fs.readdirSync(path.join(STATIC, 'chat')).filter(f => f.endsWith('.js')).map(f => 'chat/' + f);
  for (const f of [...uiFiles, ...chatFiles]) assert.ok(ORDER.includes(f), `${f} missing from index.html`);
  const app = ORDER.indexOf('app.js'), chat = ORDER.indexOf('chat.js');
  assert.ok(app >= 0 && chat > app);
  for (const f of uiFiles) assert.ok(ORDER.indexOf(f) > app && ORDER.indexOf(f) < chat, f);
  for (const f of chatFiles) assert.ok(ORDER.indexOf(f) > chat, f);
});

test('every module parses and starts with a responsibilities header', () => {
  for (const f of ORDER) {
    new vm.Script(read(f), {filename: f});
    if (f.includes('/')) assert.match(read(f).slice(0, 700), /Responsibilities:[\s\S]*Depends on:/, f);
  }
});

test('every top-level global has exactly one owning source file', () => {
  const owners = new Map();
  for (const f of ORDER) for (const n of topLevelNames(read(f))) owners.set(n, [...(owners.get(n) || []), f]);
  const dupes = [...owners].filter(([, v]) => v.length > 1).map(([k, v]) => `${k}: ${v.join(', ')}`);
  assert.deepEqual(dupes, []);
  assert.deepEqual(owners.get('_modelsMatch'), ['ui/model-controls.js']);
});

test('all scripts execute in order without load-time ReferenceError/TDZ failures', () => {
  const ctx = makeContext();
  for (const f of ORDER) {
    try { vm.runInContext(read(f), ctx, {filename: f}); }
    catch (e) { assert.fail(`${f} threw at load: ${e && e.stack || e}`); }
  }
  // moved functions remain reachable as globals
  const probe = names => JSON.parse(vm.runInContext(`JSON.stringify([${names.map(n => `typeof ${n}`).join(',')}])`, ctx));
  const expected = ['switchToBranch', 'showPermissionPrompt', 'refreshAgentRuns', 'toggleCanvas', 'formatContent',
    'appendStreamChunk', 'editMessage', 'renderAgentActivity', 'addNotification', 'renderConversationList',
    'createConversation', 'initInlineCCControls', 'renderStateCards', 'attachImage', 'saveCharacter',
    'runSearchSpaceQuery', 'copyMessageBranchPath', 'saveComposerDraft', '_parseModelAttestation', 'renderToolBody'];
  assert.deepEqual(probe(expected), expected.map(() => 'function'));
});

test('representative behavior of moved pure helpers is unchanged', () => {
  const ctx = makeContext();
  for (const f of ORDER) vm.runInContext(read(f), ctx, {filename: f});
  const run = code => vm.runInContext(code, ctx);
  assert.deepEqual(JSON.parse(JSON.stringify(run("parseImagePaths('[\"a.png\",\"b.png\"]')"))), ['a.png', 'b.png']);
  assert.equal(run("_formatElapsed(75)"), '01:15');
  assert.equal(run("_formatElapsed(3725)"), '01:02:05');
  assert.equal(run("_formatElapsed(90061)"), '1d 01:01:01');
  assert.equal(run("_formatLiveTimer(30)"), '0:30');
  assert.equal(run("_formatLiveTimer(4247)"), '1:10:47');
  assert.equal(run("_formatLiveTimer(90061)"), '1d 01:01:01');
  assert.equal(run("_modelsMatch('fixture-model.Q4.gguf', 'Fixture_Model_Q4')"), true);
  assert.equal(run("_modelsMatch('fixture', 'different')"), false);
  assert.equal(run("_modelsMatch('', 'fixture')"), false);
  assert.equal(run("typeof _renderModelAttestation"), 'function');
  assert.deepEqual(JSON.parse(JSON.stringify(run("parseMessageBranchPath('tree:4/α/msg:9')"))), {conversationId: 4, messageId: 9});
  assert.equal(run("parseMessageBranchPath('garbage')"), null);
  assert.equal(run("sessionStorage.setItem(_tabBranchKey(7), NEW_THREAD_CURSOR), isNewConversationThread(7)"), true);
});

test('benchmark labels name measured effort and put the frontier star before the model', () => {
  const ctx = makeContext();
  for (const f of ORDER) vm.runInContext(read(f), ctx, {filename: f});
  const label = (model, row) => ctx._benchmarkOptionText(model, row);
  const model = {label: 'Example model', effort: 'low', note: 'My note'};
  assert.equal(label(model, {effort: 'high', aa: 58, cost: 5.68, status: 'frontier'}),
    '★ Example model — My note — high · 58 · $5.68/M');
  assert.equal(label(model, {effort: 'low', aa: 40, cost: 1.2, status: 'dominated'}),
    'Example model — My note — low · 40 · $1.20/M');
  assert.equal(label({label: 'No effort model'}, {aa: 40, cost: 1.2}),
    'No effort model — 40 · $1.20/M');
  assert.equal(label({label: 'No metrics'}, {status: 'frontier', aa: 'unknown', cost: 'unknown'}),
    '★ No metrics');
});

test('benchmark mode prepends all measured efforts and can hide the regular list', () => {
  const ctx = makeContext();
  for (const f of ORDER) vm.runInContext(read(f), ctx, {filename: f});
  ctx._supportsEffortValue = () => true;
  ctx._allowsMaxEffortValue = () => true;
  ctx._allowsXhighEffortValue = () => true;
  const groups = [
    {group: 'Pareto', models: [{value: 'codex-gpt-6.1-sol', label: 'Sol medium', effort: 'medium'}]},
    {group: 'Codex', models: [{value: 'codex-gpt-6.1-sol', label: 'Sol', effort: 'low'},
      {value: 'codex-unmeasured', label: 'Other'}]},
    {group: 'Antigravity', models: [{value: 'gemini:gemini-4-argon-high', label: 'Argon'}]},
  ];
  ctx.fixtureGroups = groups;
  vm.runInContext(`_benchmarkCache = {available: true, rows: [
    {id:'gpt-6.1-sol-high', base:'gpt-6.1-sol', effort:'high', aa:50, status:'dominated'},
    {id:'gpt-6.1-sol-max', base:'gpt-6.1-sol', effort:'max', aa:55, status:'frontier'},
    {id:'gemini-4-argon-high', base:'gemini-4-argon', effort:'high', aa:51},
    {id:'gemini-4-argon-low', base:'gemini-4-argon', effort:'low', aa:40},
    {id:'missing-max', base:'missing', effort:'max', aa:99}
  ]}`, ctx);
  const project = () => JSON.parse(JSON.stringify(vm.runInContext(
    '_benchmarkPickerGroups(fixtureGroups, _benchmarkIndex())', ctx)));
  const result = project();
  assert.deepEqual(result.map(g => g.group), ['Benchmark', 'Codex', 'Antigravity']);
  assert.deepEqual(result[0].models.map(m => [m.value, m.effort]), [
    ['codex-gpt-6.1-sol', 'max'], ['gemini:gemini-4-argon-high', 'high'],
    ['codex-gpt-6.1-sol', 'high'],
  ]);
  assert.equal(result[0].models[0].label, 'Sol');
  assert.deepEqual(result.slice(1), groups.slice(1));
  vm.runInContext('_ccModelsCache = []; _ccPickerGroups = {catalog: _ccModelsCache, preferences: {benchmark_providers: false}}', ctx);
  assert.deepEqual(project().map(g => g.group), ['Benchmark']);
  assert.deepEqual(JSON.parse(JSON.stringify(ctx._benchmarkPickerGroups(groups, null))), groups);
  assert.deepEqual(JSON.parse(JSON.stringify(ctx._benchmarkPickerGroups([groups[1]],
    {byId: new Map()}))), [groups[1]]);
});

test('compaction labels normalize and child replay keeps each boundary once', () => {
  const ctx = makeContext();
  for (const f of ORDER) vm.runInContext(read(f), ctx, {filename: f});
  const result = JSON.parse(vm.runInContext(`JSON.stringify((() => {
    const labels = ['[context compacted (goose)]', '[CC context compactified (auto)]',
      '[Context compactified — 9 messages summarized, 3 sent verbatim]'].map(normalizeCompactHeader);
    const run = {run_id: 'child'};
    _applyAgentEventToRun(run, {sequence: 1, type: 'compact_boundary', text: labels[0]});
    _applyAgentEventToRun(run, {sequence: 1, type: 'compact_boundary', text: labels[0]});
    _applyAgentEventToRun(run, {sequence: 3, type: 'text_delta', text: 'Reply retained'});
    _applyAgentEventToRun(run, {sequence: 2, type: 'compact_boundary', text: labels[1]});
    return {labels, markers: run._compactions, output: run.last_output};
  })())`, ctx));
  assert.deepEqual(result.labels, Array(3).fill('[context compacted]'));
  assert.deepEqual(result.markers, Array(2).fill('[context compacted]'));
  assert.equal(result.output, 'Reply retained');
});

test('gemini xhigh variants stay enabled and synced across inline, settings, new-conv and casual effort selects', () => {
  const ctx = makeContext();
  vm.runInContext(read('model-registry.js'), ctx, {filename: 'model-registry.js'});
  for (const f of ORDER) vm.runInContext(read(f), ctx, {filename: f});
  const makeSelect = (options, value = '') => {
    const opts = options.map(o => ({...o, hidden: false, disabled: false, dataset: o.dataset || {}}));
    const sel = {
      options: opts,
      _value: value || (opts[0] ? opts[0].value : ''),
      get value() { return this._value; },
      set value(v) { if (opts.some(o => o.value === v)) this._value = v; },
      get selectedOptions() { return opts.filter(o => o.value === this._value); },
      querySelector(q) {
        const m = q.match(/^option\[value="(.+)"\]$/);
        return m ? (opts.find(o => o.value === m[1]) || null) : null;
      },
    };
    return sel;
  };
  const hydrogenOptions = ['low', 'medium', 'high', 'xhigh'].map(e => ({value: `gemini:gemini-4-hydrogen-${e}`, label: e}));
  const effortChoices = ['low', 'medium', 'high', 'xhigh', 'max'].map(v => ({value: v}));
  const pairs = [
    ['cc-model-inline', 'cc-effort-inline'],
    ['cc-model', 'cc-effort'],
    ['cfg-cc-model', 'cfg-cc-effort'],
    ['workspace-new-model', 'workspace-new-effort'],
  ];
  const elements = new Map();
  for (const [mId, eId] of pairs) {
    elements.set(mId, makeSelect(hydrogenOptions, 'gemini:gemini-4-hydrogen-xhigh'));
    elements.set(eId, makeSelect(effortChoices, 'high'));
  }
  ctx.document = {getElementById: id => elements.get(id) || null};
  for (const [mId, eId] of pairs) {
    const modelSel = elements.get(mId);
    const effortSel = elements.get(eId);
    assert.equal(ctx._modelHasEffortControl('gemini:gemini-4-hydrogen-xhigh', modelSel), true, mId);
    assert.equal(ctx._presetEffortForModel(modelSel), 'xhigh', mId);
    effortSel.value = 'xhigh';
    ctx._syncEffortOptionsForModel(eId, 'gemini:gemini-4-hydrogen-xhigh');
    assert.equal(effortSel.value, 'xhigh', eId);
    assert.equal(effortSel.querySelector('option[value="xhigh"]').disabled, false, eId);
    assert.equal(effortSel.querySelector('option[value="max"]').disabled, true, eId);
  }
  // Even when only the -xhigh variant is listed (pruned/benchmark list), xhigh must not downgrade to high.
  const singleModel = makeSelect([{value: 'gemini:gemini-4-hydrogen-xhigh'}], 'gemini:gemini-4-hydrogen-xhigh');
  const singleEffort = makeSelect(effortChoices, 'xhigh');
  elements.set('cfg-cc-model', singleModel);
  elements.set('cfg-cc-effort', singleEffort);
  ctx._syncEffortOptionsForModel('cfg-cc-effort', 'gemini:gemini-4-hydrogen-xhigh');
  assert.equal(singleEffort.value, 'xhigh');
  assert.equal(singleEffort.querySelector('option[value="xhigh"]').disabled, false);
});

test('pareto and benchmark effort selection stays enabled and switches matching option or chart model', () => {
  const ctx = makeContext();
  vm.runInContext(read('model-registry.js'), ctx, {filename: 'model-registry.js'});
  for (const f of ORDER) vm.runInContext(read(f), ctx, {filename: f});
  const makeGroupedSelect = (groups, initialIndex = 0) => {
    const flatOpts = [];
    const optgroups = [];
    for (const g of groups) {
      const og = {tagName: 'OPTGROUP', label: g.label};
      optgroups.push(og);
      for (const item of g.options) {
        flatOpts.push({
          ...item,
          hidden: false,
          disabled: false,
          dataset: item.dataset || {},
          parentElement: og,
          index: flatOpts.length,
        });
      }
    }
    const sel = {
      options: flatOpts,
      _selectedIndex: initialIndex,
      get selectedIndex() { return this._selectedIndex; },
      set selectedIndex(idx) {
        if (idx >= 0 && idx < flatOpts.length) this._selectedIndex = idx;
      },
      get value() { return flatOpts[this._selectedIndex]?.value || ''; },
      set value(v) {
        const idx = flatOpts.findIndex(o => o.value === v && !o.disabled);
        if (idx >= 0) this._selectedIndex = idx;
      },
      get selectedOptions() {
        return flatOpts[this._selectedIndex] ? [flatOpts[this._selectedIndex]] : [];
      },
      querySelector(q) {
        const m = q.match(/^option\[value="(.+)"\]$/);
        return m ? (flatOpts.find(o => o.value === m[1]) || null) : null;
      },
    };
    return sel;
  };
  const makeEffortSelect = (initial = 'xhigh') => {
    const opts = ['low', 'medium', 'high', 'xhigh', 'max'].map((v, i) => ({
      value: v, hidden: false, disabled: false, dataset: {}, index: i,
    }));
    return {
      options: opts,
      _value: initial,
      get value() { return this._value; },
      set value(v) { if (opts.some(o => o.value === v)) this._value = v; },
      querySelector(q) {
        const m = q.match(/^option\[value="(.+)"\]$/);
        return m ? (opts.find(o => o.value === m[1]) || null) : null;
      },
    };
  };

  // Case 1: Pareto Gemini 4 Hydrogen (xhigh) with NO sibling Hydrogen variants still keeps effort enabled and switches to Pareto max model.
  const paretoOnlySelect = makeGroupedSelect([
    {
      label: 'Pareto',
      options: [
        {value: 'claude-fable-5-2', label: 'Claude Fable 5.2 (Max in CC)', dataset: {effort: 'max'}},
        {value: 'gemini:gemini-4-hydrogen-xhigh', label: 'Gemini 4 Hydrogen (Extra High)', dataset: {effort: 'xhigh'}},
      ],
    },
    {
      label: 'Anthropic',
      options: [
        {value: 'claude-fable-5-2', label: 'Claude Fable 5.2'},
      ],
    },
  ], 1);
  const effortSel = makeEffortSelect('xhigh');
  const elements = new Map([
    ['cc-model-inline', paretoOnlySelect],
    ['cc-effort-inline', effortSel],
  ]);
  ctx.document = {getElementById: id => elements.get(id) || null};

  assert.equal(ctx._modelHasEffortControl(paretoOnlySelect.value, paretoOnlySelect), true);
  ctx._syncEffortOptionsForModel('cc-effort-inline', paretoOnlySelect.value);
  assert.equal(effortSel.querySelector('option[value="xhigh"]').disabled, false);
  assert.equal(effortSel.querySelector('option[value="max"]').disabled, false);
  assert.equal(effortSel.querySelector('option[value="high"]').disabled, true);

  effortSel.value = 'max';
  ctx._syncMatchingModelOption(paretoOnlySelect, 'max');
  assert.equal(paretoOnlySelect.value, 'claude-fable-5-2');
  assert.equal(paretoOnlySelect.selectedIndex, 0);

  // Changing effort on Claude Fable 5.2 (Max in CC) to high moves off Pareto to the Anthropic entry.
  ctx._syncEffortOptionsForModel('cc-effort-inline', paretoOnlySelect.value);
  assert.equal(effortSel.querySelector('option[value="high"]').disabled, false);
  effortSel.value = 'high';
  ctx._syncMatchingModelOption(paretoOnlySelect, 'high');
  assert.equal(paretoOnlySelect.value, 'claude-fable-5-2');
  assert.equal(paretoOnlySelect.selectedIndex, 2);

  // Case 2: Benchmark-only list with single Hydrogen (xhigh) and GPT-6.1 Sol (high) switches to GPT-6.1 Sol on high.
  const benchOnlySelect = makeGroupedSelect([
    {
      label: 'Benchmark',
      options: [
        {value: 'gemini:gemini-4-hydrogen-xhigh', label: '★ Gemini 4 Hydrogen — xhigh · 54', dataset: {effort: 'xhigh'}},
        {value: 'codex-gpt-6.1-sol', label: 'GPT-6.1 Sol — high · 50', dataset: {effort: 'high'}},
      ],
    },
  ], 0);
  const benchEffort = makeEffortSelect('xhigh');
  elements.set('cfg-cc-model', benchOnlySelect);
  elements.set('cfg-cc-effort', benchEffort);
  assert.equal(ctx._modelHasEffortControl(benchOnlySelect.value, benchOnlySelect), true);
  ctx._syncEffortOptionsForModel('cfg-cc-effort', benchOnlySelect.value);
  assert.equal(benchEffort.querySelector('option[value="high"]').disabled, false);
  benchEffort.value = 'high';
  ctx._syncMatchingModelOption(benchOnlySelect, 'high');
  assert.equal(benchOnlySelect.value, 'codex-gpt-6.1-sol');

  // ExoHome New Chat HTML includes the max option alongside low/medium/high/xhigh.
  const wsEffortMatch = html.match(/<select id="workspace-new-effort">([\s\S]*?)<\/select>/);
  assert.ok(wsEffortMatch && wsEffortMatch[1].includes('value="max"'), 'workspace-new-effort must expose max option');
});

test('model-cascade collapses AGY effort variants, [1m] twins, and Goose Smart duplicates', () => {
  const ctx = makeContext();
  vm.runInContext(read('model-registry.js'), ctx, {filename: 'model-registry.js'});
  for (const f of ORDER) vm.runInContext(read(f), ctx, {filename: f});

  assert.equal(ctx._logicalModelKey('gemini:gemini-4-hydrogen-xhigh'), 'gemini-4-hydrogen');
  assert.equal(ctx._logicalModelKey('goose:auto:openrouter:google/gemini-4-hydrogen'), 'gemini-4-hydrogen');
  assert.equal(ctx._logicalModelKey('openrouter:google/gemini-4-hydrogen'), 'gemini-4-hydrogen');
  assert.equal(ctx._logicalModelsCompatible('opus', 'gemini:claude-opus-5-5-high'), true);
  assert.equal(ctx._logicalModelsCompatible('claude-opus-4-6', 'gemini:claude-opus-5-5-high'), false);

  const buckets = ctx._buildCascadeBuckets([
    {group: 'Pareto', models: [
      {value: 'claude-fable-5-2', label: 'Claude Fable 5.2 (Max in CC)', effort: 'max'},
      {value: 'gemini:gemini-4-hydrogen-xhigh', label: 'Gemini 4 Hydrogen (Extra High)', effort: 'xhigh'},
    ]},
    {group: 'Anthropic — Auto', models: [
      {value: 'sonnet', label: 'Sonnet'},
      {value: 'sonnet[1m]', label: 'Sonnet 1M'},
      {value: 'haiku', label: 'Haiku'},
    ]},
    {group: 'Antigravity (agy)', models: [
      {value: 'gemini:gemini-4-hydrogen-low', label: 'Gemini 4 Hydrogen (Low)'},
      {value: 'gemini:gemini-4-hydrogen-medium', label: 'Gemini 4 Hydrogen (Medium)'},
      {value: 'gemini:gemini-4-hydrogen-high', label: 'Gemini 4 Hydrogen (High)'},
      {value: 'gemini:gemini-4-hydrogen-xhigh', label: 'Gemini 4 Hydrogen (XHigh)'},
    ]},
    {group: 'Goose ACP (goose)', models: [
      {value: 'goose:openrouter:google/gemini-4-hydrogen', label: 'Goose OpenRouter Gemini 4 Hydrogen'},
    ]},
    {group: 'Goose ACP - Smart/Subagents (goose)', models: [
      {value: 'goose:auto:openrouter:google/gemini-4-hydrogen', label: 'Goose Smart Gemini 4 Hydrogen'},
    ]},
  ]);

  const byId = Object.fromEntries(buckets.map(b => [b.id, b]));
  assert.equal(byId.pareto.isShowcase, true);
  assert.equal(byId.pareto.models.length, 2);
  assert.equal(byId.claude.models.length, 2);
  assert.equal(byId.claude.models[0].kind, '1m');
  assert.equal(byId.claude.models[0].oneMValue, 'sonnet[1m]');
  assert.equal(byId.claude.models[1].kind, 'single');
  assert.equal(byId.gemini.models.length, 1);
  assert.equal(byId.gemini.models[0].kind, 'variants');
  assert.deepEqual(Object.keys(byId.gemini.models[0].variants).sort(), ['high', 'low', 'medium', 'xhigh']);
  assert.equal(byId.goose.models.length, 1);
  assert.equal(byId.goose.models[0].kind, 'smart');
  assert.equal(byId.goose.models[0].standardValue, 'goose:openrouter:google/gemini-4-hydrogen');
  assert.equal(byId.goose.models[0].smartValue, 'goose:auto:openrouter:google/gemini-4-hydrogen');

  const withLlama = ctx._buildCascadeBuckets([
    {group: 'Anthropic — Auto', models: [{value: 'sonnet', label: 'Sonnet'}]},
  ], ['Qwen4-35B.gguf']);
  const withLlamaById = Object.fromEntries(withLlama.map(b => [b.id, b]));
  assert.equal(withLlamaById.local, undefined);
  assert.ok(withLlamaById.claude.models.some(m => m.value === 'Qwen4-35B.gguf' && m.subgroup === 'Local'));
});
