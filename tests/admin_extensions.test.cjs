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
