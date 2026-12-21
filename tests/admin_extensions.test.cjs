const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function client(extra = {}) {
  const ctx = vm.createContext({URL, location: {hostname: 'fixture'},
    esc: value => String(value ?? '').replace(/[&<>"']/g, ch =>
      ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch])), ...extra});
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../static/admin/admin-extensions.js'), 'utf8'), ctx);
  return ctx;
}
function card(overrides = {}) {
  return {id: 'fixture.mcp', kind: 'mcp', name: 'Fixture', command: [],
    manifest_path: 'C:/extension/exo-extension.json', health: {state: 'stopped'},
    mcp: {transport: 'stdio', attach: true, cwd: 'C:/extension', command: ['python', 'fixture.py']},
    approval: 'approved', ...overrides};
}

test('per-session MCPs show attachment status and have no service Start/Stop buttons', () => {
  const ctx = client();
  const html = ctx.extensionCard(card());
  assert.match(html, /launches with agent sessions/);
  assert.match(html, /Approved for new agent sessions/);
  assert.match(html, /fixture\.py/);
  assert.doesNotMatch(html, /data-extension-action="(?:start|stop)"/);
  const service = ctx.extensionCard(card({kind: 'service', command: ['service'], mcp: null}));
  assert.match(service, /data-extension-action="start"/);
  assert.match(service, /data-extension-action="stop"/);
});

test('changed and legacy unapproved MCPs expose review; disabled attachments do not', () => {
  const ctx = client();
  for (const approval of ['changed', 'unapproved']) {
    const html = ctx.extensionCard(card({approval, manifest_path: 'C:/<unsafe>"/manifest.json'}));
    assert.match(html, /Paused until registration is reviewed/);
    assert.match(html, /data-extension-action="review-registration"/);
    assert.match(html, /&lt;unsafe&gt;&quot;/);
    assert.doesNotMatch(html, /<unsafe>/);
  }
  const disabled = card({approval: 'changed'});
  disabled.mcp.attach = false;
  assert.doesNotMatch(ctx.extensionCard(disabled), /review-registration/);
});

test('review copies the path into the existing registration form without approving or fetching', async () => {
  let callback, focused = false;
  const input = {value: '', focus() {focused = true;}};
  const button = {dataset: {extensionAction: 'review-registration', manifestPath: 'C:/fixture/manifest.json'},
    closest() {return {dataset: {extensionId: 'fixture.mcp'}};},
    addEventListener(_event, fn) {callback = fn;}};
  const ctx = client({document: {
    querySelectorAll() {return [button];}, getElementById() {return input;},
  }, fetch() {assert.fail('review must not send an approval');}});
  ctx.bindExtensionActions();
  await callback();
  assert.equal(input.value, button.dataset.manifestPath);
  assert.equal(focused, true);
});

test('registerExtension surfaces inline errors and strips surrounding quotes', async () => {
  const classes = new Set();
  const status = {textContent: '', classList: {toggle(name, on) {if (on) classes.add(name); else classes.delete(name);}}};
  const input = {value: '"C:/fixture/exo-extension.json"', focus() {}};
  const button = {disabled: false};
  const toasts = [];
  let postedBody = null;
  const ctx = client({
    showToast(msg) {toasts.push(msg);},
    document: {
      getElementById(id) {
        if (id === 'extension-manifest-path') return input;
        if (id === 'btn-extension-register') return button;
        if (id === 'extensions-status') return status;
        return null;
      },
    },
    async fetch(_url, opts) {
      postedBody = JSON.parse(opts.body);
      return {ok: false, status: 400, async text() {return JSON.stringify({error: 'Bad manifest'});}};
    },
  });
  await ctx.registerExtension();
  assert.equal(postedBody.manifest_path, 'C:/fixture/exo-extension.json');
  assert.match(status.textContent, /Bad manifest/);
  assert.equal(classes.has('permission-warning'), true);
  assert.equal(button.disabled, false);
  assert.match(toasts[0], /Bad manifest/);
});

test('exampleExtensionCard renders generic toggle and bindExampleToggles posts enable or disable', async () => {
  const calls = [];
  let changeHandler = null;
  let reloaded = false;
  const toggle = {
    checked: true,
    disabled: false,
    dataset: {exampleToggle: 'fixture.example'},
    addEventListener(evt, fn) { if (evt === 'change') changeHandler = fn; },
  };
  const ctx = client({
    document: {
      querySelectorAll(sel) { return sel === '[data-example-toggle]' ? [toggle] : []; },
      getElementById() { return {textContent: '', classList: {toggle() {}}}; },
    },
    showToast() {},
    async fetch(url, opts) {
      calls.push({url, method: opts.method});
      return {ok: true, async json() { return {result: {enabled: true}}; }};
    },
  });
  ctx.loadExtensions = async () => { reloaded = true; };

  const html = ctx.exampleExtensionCard({
    id: 'fixture.example',
    name: 'Fixture Example',
    version: '1.0.0',
    description: 'Generic bundled example.',
    kind: 'service',
    enabled: false,
    running: false,
    ports: [8775],
    manifest_path: 'C:/extensions/fixture/exo-extension.json',
    dashboard_url: 'http://127.0.0.1:8775/',
    dashboard_label: 'Dashboard',
    health: {state: 'off'},
  });
  assert.match(html, /data-example-toggle="fixture\.example"/);
  assert.match(html, /Fixture Example/);
  assert.doesNotMatch(html, /pareto|comfy|nrol/i);

  ctx.bindExampleToggles();
  assert.equal(typeof changeHandler, 'function');
  await changeHandler();
  assert.deepEqual(calls, [{url: '/api/extensions/fixture.example/enable', method: 'POST'}]);
  assert.equal(reloaded, true);

  toggle.checked = false;
  await changeHandler();
  assert.deepEqual(calls[1], {url: '/api/extensions/fixture.example/disable', method: 'POST'});
});
