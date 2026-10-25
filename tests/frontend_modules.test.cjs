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
  assert.equal(run("_modelsMatch('fixture-model.Q4.gguf', 'Fixture_Model_Q4')"), true);
  assert.equal(run("_modelsMatch('fixture', 'different')"), false);
  assert.equal(run("_modelsMatch('', 'fixture')"), false);
  assert.equal(run("typeof _renderModelAttestation"), 'function');
  assert.deepEqual(JSON.parse(JSON.stringify(run("parseMessageBranchPath('tree:4/α/msg:9')"))), {conversationId: 4, messageId: 9});
  assert.equal(run("parseMessageBranchPath('garbage')"), null);
  assert.equal(run("sessionStorage.setItem(_tabBranchKey(7), NEW_THREAD_CURSOR), isNewConversationThread(7)"), true);
});
