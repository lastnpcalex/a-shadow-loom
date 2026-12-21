const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

function loadWorkspaceExtensionHelpers(hostname = 'loom.tailnet.ts.net') {
    const src = fs.readFileSync(
        path.join(__dirname, '..', 'static', 'chat-workspace.js'),
        'utf8',
    );
    const start = src.indexOf('function workspaceExtensionHref(');
    const end = src.indexOf('async function refreshWorkspaceExtensions(');
    assert.ok(start !== -1 && end > start, 'workspace extension helpers not found');
    const slice = src.slice(start, end);

    function makeNode(tag) {
        return {
            tagName: tag.toUpperCase(),
            className: '',
            textContent: '',
            title: '',
            href: '',
            target: '',
            rel: '',
            type: '',
            disabled: false,
            children: [],
            listeners: {},
            append(...nodes) {
                for (const n of nodes) this.children.push(n);
            },
            appendChild(n) {
                this.children.push(n);
                return n;
            },
            get childNodes() {
                return this.children;
            },
            addEventListener(ev, fn) {
                this.listeners[ev] = fn;
            },
            querySelectorAll(sel) {
                const out = [];
                const walk = node => {
                    for (const child of node.children || []) {
                        if (sel === 'button' && child.tagName === 'BUTTON') out.push(child);
                        walk(child);
                    }
                };
                walk(this);
                return out;
            },
        };
    }

    const context = {
        URL,
        location: { hostname },
        State: { currentConvId: '7' },
        document: {
            createElement: makeNode,
            createTextNode: text => ({ textContent: String(text), children: [] }),
        },
        fetch: async () => ({ ok: true, json: async () => ({}) }),
        showToast: () => {},
        refreshWorkspaceExtensions: async () => {},
    };
    vm.createContext(context);
    vm.runInContext(slice, context);
    return context;
}

test('workspaceExtensionHref rewrites loopback hosts to browser hostname', () => {
    const ctx = loadWorkspaceExtensionHelpers('host.tailnet.ts.net');
    assert.equal(ctx.workspaceExtensionHref('http://127.0.0.1:8123/ui'), 'http://host.tailnet.ts.net:8123/ui');
    assert.equal(ctx.workspaceExtensionHref('http://localhost:8124/'), 'http://host.tailnet.ts.net:8124/');
    assert.equal(ctx.workspaceExtensionHref('http://[::1]:8125/'), 'http://host.tailnet.ts.net:8125/');
});

test('renderWorkspaceExtensionCard shows dashboard links and gentle lifecycle buttons', () => {
    const ctx = loadWorkspaceExtensionHelpers('localhost');
    const card = ctx.renderWorkspaceExtensionCard('7', {
        id: 'pareto.portal',
        name: 'Pareto',
        kind: 'service',
        pid: 4321,
        health: { state: 'healthy' },
        health_url: 'http://127.0.0.1:8120/health',
        can_update: true,
        dashboard: {
            url: 'http://127.0.0.1:8120/',
            label: 'Pareto Dashboard',
            has_process: true,
            pid: null,
            health: { state: 'stopped' },
        },
    });

    const links = [];
    const buttons = [];
    const walk = node => {
        for (const child of node.children || []) {
            if (child.tagName === 'A') links.push(child);
            if (child.tagName === 'BUTTON') buttons.push(child);
            walk(child);
        }
    };
    walk(card);

    assert.equal(links.length, 2);
    assert.equal(links[0].href, 'http://localhost:8120/');
    assert.equal(links[0].textContent, 'Pareto Dashboard ↗');
    assert.equal(links[1].href, 'http://localhost:8120/health');

    const labels = buttons.map(b => b.textContent);
    assert.deepEqual(labels, ['Restart', 'Stop', 'Start Dashboard', 'Update']);
    const updateBtn = buttons.find(b => b.textContent === 'Update');
    assert.equal(updateBtn.disabled, true);
});
