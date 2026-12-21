let extensionsLoading = false;
let extensionsReloadQueued = false;

function setExtensionStatus(message, isError = false) {
    const status = document.getElementById('extensions-status');
    if (!status) return;
    status.textContent = message;
    status.classList.toggle('permission-warning', !!isError);
}

async function loadExtensions() {
    const list = document.getElementById('extensions-list');
    if (!list) return;
    if (extensionsLoading) {
        extensionsReloadQueued = true;
        return;
    }
    extensionsLoading = true;
    extensionsReloadQueued = false;
    setExtensionStatus('Reading external extension registry…', false);
    try {
        const response = await fetch('/api/extensions', { cache: 'no-store' });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        const rows = data.extensions || [];
        const examples = data.examples || [];
        list.innerHTML = rows.map(extensionCard).join('');
        const examplesCard = document.getElementById('bundled-examples-card');
        const examplesList = document.getElementById('example-extensions-list');
        if (examplesCard && examplesList) {
            examplesCard.hidden = examples.length === 0;
            examplesList.innerHTML = examples.map(exampleExtensionCard).join('');
        }
        setExtensionStatus(rows.length ? `${rows.length} registered extension${rows.length === 1 ? '' : 's'}` : 'No extensions registered.', false);
        bindExtensionActions();
        bindExampleToggles();
    } catch (error) {
        setExtensionStatus(`Extension registry unavailable: ${error.message || error}`, true);
    } finally {
        extensionsLoading = false;
        if (extensionsReloadQueued) {
            extensionsReloadQueued = false;
            await loadExtensions();
        }
    }
}

function extensionDashboardHref(rawUrl) {
    if (!rawUrl) return '';
    try {
        const parsed = new URL(rawUrl);
        if (['localhost', '127.0.0.1', '::1', '[::1]'].includes(parsed.hostname) && location.hostname) {
            parsed.hostname = location.hostname;
        }
        return parsed.toString();
    } catch {
        return String(rawUrl);
    }
}

function extensionCard(item) {
    if (item.state === 'invalid') {
        return `<article class="extension-card extension-invalid"><h3>${esc(item.id)}</h3><div class="permission-warning">${esc(item.error)}</div></article>`;
    }
    const health = item.health || {};
    const active = !!item.pid;
    const sessionMcp = item.kind === 'mcp' && item.mcp?.transport === 'stdio' && !item.command?.length;
    const healthLabel = sessionMcp ? 'launches with agent sessions' : (health.state || 'unknown');
    const needsReview = !!item.mcp?.attach && item.approval !== 'approved';
    const attachmentLabel = !item.mcp?.attach ? 'Disabled' : needsReview
        ? 'Paused until registration is reviewed' : 'Approved for new agent sessions';
    const attachmentBlock = item.mcp ? `
        <div class="extension-meta">MCP attachment: ${esc(attachmentLabel)}</div>
        ${needsReview ? '<div class="permission-warning">The MCP configuration needs approval. Review the manifest and register it again.</div>' : ''}` : '';
    const dash = item.dashboard || (item.dashboard_url ? {
        url: item.dashboard_url,
        label: item.dashboard_label || 'Dashboard',
        has_process: !!item.has_dashboard_process,
        command: item.dashboard_command,
        cwd: item.dashboard_cwd,
        pid: null,
        health: {},
    } : null);
    const dashHealth = dash?.health || {};
    const dashActive = !!dash?.pid;
    const dashState = dashHealth.state || (dash ? (dash.has_process ? (dashActive ? 'running' : 'stopped') : healthLabel) : '');
    const dashReady = dashState === 'healthy' || dashState === 'running';
    const anyActive = active || dashActive;
    const portVerification = item.port_verification;
    const portConflicts = (portVerification?.conflicts || []).map(row => {
        const detail = row.other_claims?.length
            ? row.other_claims.map(claim => `${claim.extension_id} (${claim.component})`).join(', ')
            : row.internal_conflict ? 'main/dashboard overlap' : row.state;
        return `${row.port}: ${detail}`;
    }).join('; ');
    const portWarning = portVerification && !portVerification.ok
        ? `<div class="permission-warning">Port conflict: ${esc(portConflicts || 'Registry could not be fully checked')}</div>`
        : '';
    const disabled = item.enabled === false;
    const toggleAction = disabled ? 'enable' : 'disable';
    const toggleLabel = disabled ? 'Enable' : 'Disable';
    const dashHref = dash ? extensionDashboardHref(dash.url) : '';
    const dashboardBlock = dash ? `
        <div class="extension-dashboard">
            <div class="extension-meta">
                <span class="dot ${dashReady ? 'on' : ''}"></span>
                <b>${esc(dash.label || 'Dashboard')}</b> · ${esc(dashState)}${dash.pid ? ` · PID ${esc(dash.pid)}` : ''}
            </div>
            <div class="action-row extension-dashboard-actions">
                <a class="btn btn-cyan" data-extension-dashboard-link href="${esc(dashHref)}" target="_blank" rel="noopener">${esc(dash.label || 'Dashboard')} ↗</a>
                ${dash.has_process ? `
                    <button class="btn btn-green" data-extension-action="start-dashboard" ${dashActive ? 'disabled' : ''}>Start Dashboard</button>
                    <button class="btn btn-warn" data-extension-action="stop-dashboard" ${dashActive ? '' : 'disabled'}>Stop Dashboard</button>
                ` : ''}
            </div>
        </div>` : '';
    return `<article class="extension-card${disabled ? ' extension-disabled' : ''}" data-extension-id="${esc(item.id)}">
        <div class="card-head"><h3><span class="dot ${healthLabel === 'healthy' || healthLabel === 'running' ? 'on' : ''}"></span>${esc(item.name)}</h3><div class="extension-tags">${disabled ? '<span class="port-tag disabled-tag">disabled</span>' : ''}<span class="port-tag">${esc(item.kind)}</span></div></div>
        <div class="extension-meta"><b>${esc(item.id)}</b> · ${esc(healthLabel)}${item.pid ? ` · PID ${esc(item.pid)}` : ''}</div>
        <div class="extension-path" title="${esc(item.workspace_root)}">${esc(item.workspace_root)}</div>
        <div class="extension-path" title="${esc(item.manifest_path)}">Manifest: ${esc(item.manifest_path)}</div>
        ${dashboardBlock}
        ${portWarning}
        ${attachmentBlock}
        <details class="extension-diagnostics"><summary>Launch and health details</summary>
            <dl>
                <dt>Working directory</dt><dd>${esc(item.cwd || 'Unavailable')}</dd>
                <dt>Launch arguments</dt><dd><code>${esc(JSON.stringify(item.command || []))}</code></dd>
                ${item.mcp?.transport === 'stdio' ? `<dt>MCP directory</dt><dd>${esc(item.mcp.cwd)}</dd><dt>MCP arguments</dt><dd><code>${esc(JSON.stringify(item.mcp.command || []))}</code></dd>` : ''}
                <dt>Health check</dt><dd>${esc(item.health_url || 'Process identity')}</dd>
                ${health.http_status != null ? `<dt>HTTP status</dt><dd>${esc(health.http_status)}</dd>` : ''}
                ${health.detail ? `<dt>Health detail</dt><dd>${esc(health.detail)}</dd>` : ''}
                ${dash ? `<dt>Dashboard URL</dt><dd>${esc(dash.url)}</dd>` : ''}
                ${dash?.has_process ? `<dt>Dashboard cwd</dt><dd>${esc(dash.cwd || item.cwd || 'Unavailable')}</dd>` : ''}
                ${dash?.has_process ? `<dt>Dashboard arguments</dt><dd><code>${esc(JSON.stringify(dash.command || []))}</code></dd>` : ''}
                ${dashHealth.http_status != null ? `<dt>Dashboard HTTP</dt><dd>${esc(dashHealth.http_status)}</dd>` : ''}
                ${dashHealth.detail ? `<dt>Dashboard detail</dt><dd>${esc(dashHealth.detail)}</dd>` : ''}
            </dl>
        </details>
        <div class="action-row">
            ${sessionMcp ? '' : `<button class="btn btn-green" data-extension-action="start" ${active ? 'disabled' : ''}>Start</button>
            <button class="btn btn-warn" data-extension-action="stop" ${active ? '' : 'disabled'}>Stop</button>`}
            <button class="btn btn-ghost" data-extension-action="${toggleAction}">${toggleLabel}</button>
            ${needsReview ? `<button class="btn btn-cyan" data-extension-action="review-registration" data-manifest-path="${esc(item.manifest_path)}">Review registration</button>` : ''}
            ${item.can_update ? `<button class="btn btn-ghost" data-extension-action="update" ${anyActive ? 'disabled' : ''}>Update</button>` : ''}
            <span class="action-spacer"></span>
            <button class="btn btn-ghost" data-extension-action="unregister" ${anyActive ? 'disabled' : ''}>Unregister</button>
        </div>
    </article>`;
}

function exampleExtensionCard(item) {
    const health = item.health || {};
    const state = health.state || (item.disabled ? 'disabled' : (item.enabled ? 'enabled' : 'off'));
    const on = !!item.enabled;
    const ready = state === 'healthy' || state === 'running' || !!item.running;
    const dashHref = item.dashboard_url && item.running ? extensionDashboardHref(item.dashboard_url) : '';
    const ports = Array.isArray(item.ports) && item.ports.length ? ` · port ${item.ports.join(', ')}` : '';
    return `<article class="extension-card example-extension-card${on ? '' : ' extension-disabled'}" data-example-id="${esc(item.id)}">
        <div class="card-head">
            <h3><span class="dot ${ready ? 'on' : ''}"></span>${esc(item.name)}</h3>
            <div class="extension-tags">
                <span class="port-tag example-tag">example</span>
                <span class="port-tag">${esc(item.kind || 'service')}</span>
            </div>
        </div>
        <div class="extension-meta"><b>${esc(item.id)}</b>${item.version ? ` · v${esc(item.version)}` : ''} · ${esc(state)}${ports}</div>
        ${item.description ? `<p class="extension-description">${esc(item.description)}</p>` : ''}
        ${item.custom_override ? '<div class="extension-meta">Using registered custom path override.</div>' : ''}
        <div class="action-row example-extension-actions">
            <label class="ext-toggle">
                <input type="checkbox" data-example-toggle="${esc(item.id)}" ${on ? 'checked' : ''} aria-label="Toggle ${esc(item.name)}">
                <span class="ext-toggle-track" aria-hidden="true"></span>
                <span class="ext-toggle-label">${on ? 'On' : 'Off'}</span>
            </label>
            ${dashHref ? `<a class="btn btn-cyan" data-extension-dashboard-link href="${esc(dashHref)}" target="_blank" rel="noopener">${esc(item.dashboard_label || 'Open Dashboard')} ↗</a>` : ''}
        </div>
    </article>`;
}

function bindExampleToggles() {
    document.querySelectorAll('[data-example-toggle]').forEach(input => {
        const id = input.dataset?.exampleToggle;
        if (!id) return;
        input.addEventListener('change', async () => {
            const action = input.checked ? 'enable' : 'disable';
            input.disabled = true;
            try {
                const response = await fetch(`/api/extensions/${encodeURIComponent(id)}/${action}`, {
                    method: 'POST',
                });
                const data = await response.json();
                if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
                if (data.result?.start_error) {
                    showToast(`${id}: enabled, but failed to start — ${data.result.start_error}`);
                } else {
                    showToast(`${id}: ${action}d`);
                }
            } catch (error) {
                input.checked = !input.checked;
                showToast(`${id}: ${action} failed — ${error.message || error}`);
            }
            await loadExtensions();
        });
    });
}

function bindExtensionActions() {
    const confirmPrompts = {
        'stop': id => [`Stop ${id}?`, 'stop extension'],
        'stop-dashboard': id => [`Stop dashboard for ${id}?`, 'stop dashboard'],
        'update': id => [`Update ${id}?`, 'update extension'],
        'unregister': id => [`Unregister ${id}?`, 'unregister extension'],
    };
    document.querySelectorAll('[data-extension-action]').forEach(button => {
        button.addEventListener('click', async () => {
            const card = button.closest('[data-extension-id]');
            const id = card?.dataset.extensionId;
            const action = button.dataset.extensionAction;
            if (!id) return;
            if (action === 'review-registration') {
                const input = document.getElementById('extension-manifest-path');
                if (input) {
                    input.value = button.dataset.manifestPath;
                    input.focus();
                }
                return;
            }
            if (confirmPrompts[action]) {
                const [msg, title] = confirmPrompts[action](id);
                if (!await confirmDialog(msg, title)) return;
            }
            button.disabled = true;
            try {
                const response = await fetch(action === 'unregister'
                    ? `/api/extensions/${encodeURIComponent(id)}`
                    : `/api/extensions/${encodeURIComponent(id)}/${action}`, {
                    method: action === 'unregister' ? 'DELETE' : 'POST',
                });
                const data = await response.json();
                if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
                showToast(`${id}: ${action} complete`);
            } catch (error) {
                showToast(`${id}: ${action} failed — ${error.message || error}`);
            }
            await loadExtensions();
        });
    });
}

async function registerExtension() {
    const input = document.getElementById('extension-manifest-path');
    const button = document.getElementById('btn-extension-register');
    let path = input?.value.trim() || '';
    if (path.length >= 2 && path[0] === path[path.length - 1] && (path[0] === '"' || path[0] === "'")) {
        path = path.slice(1, -1).trim();
    }
    if (!path) {
        setExtensionStatus('Enter an exo-extension.json path to register.', true);
        input?.focus();
        return;
    }
    if (button) button.disabled = true;
    setExtensionStatus('Registering extension…', false);
    try {
        const response = await fetch('/api/extensions/register', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ manifest_path: path }),
        });
        const raw = await response.text();
        let data = null;
        try {
            data = raw ? JSON.parse(raw) : null;
        } catch {
            data = null;
        }
        if (!response.ok) throw new Error(data?.error || raw || `HTTP ${response.status}`);
        if (!data?.extension?.id) throw new Error('Invalid registration response from server');
        input.value = '';
        showToast(`registered ${data.extension.id}`);
        await loadExtensions();
    } catch (error) {
        const msg = `registration failed — ${error.message || error}`;
        setExtensionStatus(msg, true);
        showToast(msg);
    } finally {
        if (button) button.disabled = false;
    }
}
