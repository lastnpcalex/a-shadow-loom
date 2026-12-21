// Backups page: Admin-managed Backrest. Backrest's dashboard owns restores.
let backupsLoading = false;
let backupsSnapshot = null;
// Checkbox edits not yet saved: folder path -> 'on' | 'off'.
const backupsPendingDecisions = new Map();

function _bkSet(id, text, isError) {
    const node = document.getElementById(id);
    if (!node) return;
    node.textContent = text || '';
    node.classList.toggle('error', !!isError);
}

function _bkBytes(n) {
    if (typeof n !== 'number') return 'unknown';
    const gib = n / 1024 ** 3;
    return gib >= 1 ? `${gib.toFixed(1)} GiB` : `${(n / 1024 ** 2).toFixed(0)} MiB`;
}

function _bkWhen(seconds) {
    return seconds ? new Date(seconds * 1000).toLocaleString() : 'never';
}

const _BK_RESULT = {
    ok: 'Backed up', skipped: 'Skipped', error: 'Failed', not_backed_up: 'NOT BACKED UP',
};

const _BK_STATE = {
    backed_up: 'Backed up', covered: 'Covered by parent', excluded: 'Left out of parent',
    off: 'Not backed up', new: 'New: choose',
};

async function _bkFetch(path, options = {}) {
    const response = await fetch(path, { cache: 'no-store', ...options });
    let body = {};
    try { body = await response.json(); } catch {}
    if (!response.ok) throw new Error(body.error || `HTTP ${response.status}`);
    return body;
}

function _bkBadge(count) {
    const badge = document.getElementById('backups-new-count');
    if (badge) badge.textContent = count ? String(count) : '';
}

function _bkChecked(row) {
    const pending = backupsPendingDecisions.get(row.path);
    if (pending) return pending === 'on';
    return row.decision === 'on';
}

function _bkSize(row, measuring) {
    if (row.size) return `${_bkBytes(row.size.bytes)}${row.size.complete ? '' : '+'}`;
    // OneDrive and unchecked folders are not measured unless switched on.
    return measuring && row.exists && !row.onedrive && row.decision !== 'off' ? 'measuring…' : '—';
}

let backupsShowAll = false;

// Unchecked OneDrive or missing folders rarely need attention; fold them away.
function _bkQuiet(row) {
    return row.state === 'off' && (row.onedrive || !row.exists) && !backupsPendingDecisions.has(row.path);
}

function renderBackupFolders(s) {
    const all = s.folders || [];
    const hidden = all.filter(_bkQuiet).length;
    const rows = backupsShowAll ? all : all.filter(row => !_bkQuiet(row));
    const depth = row => {
        let d = 0;
        for (const other of rows) if (other.path !== row.path && row.path.toLowerCase().startsWith(other.path.toLowerCase().replace(/[\\/]+$/, '') + '\\')) d++;
        return d;
    };
    const html = rows.map(row => {
        const checked = _bkChecked(row);
        const disabled = !row.valid || !row.exists;
        const raw = row.state === 'new' ? 'New since setup'
            : row.reason || (row.onedrive ? 'Synced by OneDrive' : '');
        const note = raw === _BK_STATE[row.state] ? '' : raw;
        const sources = (row.sources || []).join(', ');
        return `<tr class="bk-state-${esc(row.state)}">
            <td style="padding-left:${8 + depth(row) * 18}px"><label><input type="checkbox" data-backup-folder="${esc(row.path)}" ${checked ? 'checked' : ''} ${disabled ? 'disabled' : ''}> <code class="bk-folder-path">${esc(row.path)}</code></label></td>
            <td>${esc(_BK_STATE[row.state] || row.state)}${note ? `<br><span class="empty-note">${esc(note)}</span>` : ''}</td>
            <td>${esc(sources)}<br><span class="empty-note">${row.messages || 0} msgs · ${row.conversations || 0} convs</span></td>
            <td>${esc(_bkSize(row, s.measuring))}</td>
        </tr>`;
    }).join('');
    const toggle = hidden
        ? `<button class="btn btn-ghost" id="btn-backups-show-all">${backupsShowAll
            ? 'Hide' : 'Show'} ${hidden} unchecked OneDrive or missing folders</button>` : '';
    document.getElementById('backups-folders').innerHTML = (html
        ? `<table class="data-table"><thead><tr><th>Folder</th><th>Status</th><th>From</th><th>Size</th></tr></thead><tbody>${html}</tbody></table>`
        : `<p class="empty-note">${s.defaults_applied ? 'No folders yet.' : 'Looking for your Looms’ folders and measuring them…'}</p>`) + toggle;
}

function renderBackups(s) {
    backupsSnapshot = s;
    const cap = s.cap_gb * 1024 ** 3;
    const over = typeof s.used_bytes === 'number' && s.used_bytes >= cap;
    const state = !s.supported ? `Unsupported here: ${s.unsupported_reason}`
        : !s.installed ? (s.installing ? 'Installing Backrest…' : 'Backrest is not installed.')
        : s.running ? (s.active_plan ? `Running · backing up ${s.active_plan}` : 'Running')
        : s.enabled ? 'Stopped · Admin restarts it within a few minutes' : 'Stopped · backups disabled';
    document.getElementById('backups-summary').textContent =
        `${state} · Backrest ${s.backrest_version} / restic ${s.restic_version} · ` +
        `storage ${_bkBytes(s.used_bytes)} of ${s.cap_gb} GiB` +
        ` · selected folders ≈ ${_bkBytes(s.selected_bytes)}` +
        `${over ? ' — CAP REACHED, older backups are removed before the next one' : ''}` +
        `${s.maintenance ? ` · last cleanup ${_bkWhen(s.maintenance.at)}: ${s.maintenance.message}` : ''}` +
        `${s.measuring ? ' · measuring folder sizes…' : ''}`;
    document.getElementById('btn-backups-install').hidden = !s.supported || s.installed;
    document.getElementById('btn-backups-start').hidden = !s.installed || s.running;
    document.getElementById('btn-backups-stop').hidden = !s.running;
    const link = document.getElementById('backups-dashboard');
    const loopback = ['127.0.0.1', '::1'].includes(s.host);
    link.hidden = !s.running;
    link.href = s.dashboard_url;
    link.title = loopback && !['localhost', '127.0.0.1'].includes(location.hostname)
        ? 'Backrest listens on this machine only. Set the listen address to this machine\'s Tailscale IP to open it remotely.'
        : `Log in as ${s.login_user}`;
    _bkBadge(s.new_count);

    const protectedRows = (s.folders || []).filter(row => row.state === 'backed_up');
    const rows = protectedRows.map(w => {
        const r = w.result;
        const ok = (w.backrest || {}).last_success;
        return `<tr>
            <td><code>${esc(w.path)}</code></td>
            <td>${r ? `${esc(_BK_RESULT[r.status] || r.status)} · ${esc(_bkWhen(r.at))}<br><span class="empty-note">${esc(r.message || '')}</span>` : 'No backup yet'}</td>
            <td>${ok ? esc(new Date(ok.started_ms).toLocaleString()) : (w.backrest_error ? `<span class="empty-note">${esc(w.backrest_error)}</span>` : '—')}</td>
            <td><button class="btn btn-ghost" data-backup-now="${esc(w.path)}" ${s.running ? '' : 'disabled'}>Back up now</button></td>
        </tr>`;
    }).join('');
    document.getElementById('backups-workspaces').innerHTML = rows
        ? `<table class="data-table"><thead><tr><th>Folder</th><th>Last attempt</th><th>Last success (Backrest)</th><th></th></tr></thead><tbody>${rows}</tbody></table>`
        : '<p class="empty-note">No folders are being backed up yet. Choose them under Folders below.</p>';

    const set = (id, value) => { const el = document.getElementById(id); if (el && document.activeElement !== el) el.value = value; };
    set('backups-interval', s.interval_minutes);
    set('backups-cap', s.cap_gb);
    set('backups-host', s.host);
    set('backups-port', s.port);
    set('backups-repository', s.repository);
    document.getElementById('backups-enabled').checked = !!s.enabled;
    renderBackupFolders(s);
}

async function loadBackups() {
    if (backupsLoading) return;
    backupsLoading = true;
    try {
        renderBackups(await _bkFetch('/api/backups/status'));
        _bkSet('backups-status', '');
    } catch (err) {
        _bkSet('backups-status', `Could not load backups: ${err.message}`, true);
    } finally {
        backupsLoading = false;
    }
}
window.loadBackups = loadBackups;

async function _bkAction(path, label, body) {
    _bkSet('backups-status', `${label}…`);
    try {
        const result = await _bkFetch(path, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body || {}),
        });
        if (result.installed !== undefined) renderBackups(result);
        const r = result.result;
        _bkSet('backups-status', r ? `${_BK_RESULT[r.status] || r.status}: ${r.message}` : `${label}: done`,
            r && r.status !== 'ok');
    } catch (err) {
        _bkSet('backups-status', `${label} failed: ${err.message}`, true);
    }
}

async function saveBackupSettings(extra = {}) {
    const payload = {
        enabled: document.getElementById('backups-enabled').checked,
        interval_minutes: Number(document.getElementById('backups-interval').value),
        cap_gb: Number(document.getElementById('backups-cap').value),
        host: document.getElementById('backups-host').value.trim(),
        port: Number(document.getElementById('backups-port').value),
        repository: document.getElementById('backups-repository').value.trim(),
        decisions: Object.fromEntries(backupsPendingDecisions),
        ...extra,
    };
    _bkSet('backups-settings-status', 'Saving…');
    try {
        const result = await _bkFetch('/api/backups/settings', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
        });
        backupsPendingDecisions.clear();
        renderBackups(result);
        _bkSet('backups-settings-status', result.note || 'Saved.');
        return true;
    } catch (err) {
        _bkSet('backups-settings-status', `Not saved: ${err.message}`, true);
        return false;
    }
}

async function addBackupFolder() {
    const input = document.getElementById('backups-add-folder');
    const path = input.value.trim();
    if (!path) return;
    if (await saveBackupSettings({ add_folders: [path] })) input.value = '';
}

async function revealBackupSecrets() {
    const box = document.getElementById('backups-secrets');
    if (!box.hidden) { box.hidden = true; box.textContent = ''; return; }
    try {
        const s = await _bkFetch('/api/backups/secrets', { method: 'POST' });
        box.innerHTML = `Backrest login: <code>${esc(s.login_user)}</code> / <code>${esc(s.login_password)}</code><br>`
            + `Repository password: <code>${esc(s.repository_password)}</code> — without it the backups cannot be read. Keep a copy somewhere safe, off this machine.`;
        box.hidden = false;
    } catch (err) {
        _bkSet('backups-status', `Could not read secrets: ${err.message}`, true);
    }
}

async function refreshBackupsBadge() {
    try {
        _bkBadge((await _bkFetch('/api/backups/summary')).new_count);
    } catch {}
}

document.addEventListener('DOMContentLoaded', () => {
    document.getElementById('btn-backups-refresh')?.addEventListener('click', loadBackups);
    document.getElementById('btn-backups-install')?.addEventListener('click',
        () => _bkAction('/api/backups/install', 'Installing Backrest and restic'));
    document.getElementById('btn-backups-start')?.addEventListener('click',
        () => _bkAction('/api/backups/start', 'Starting Backrest'));
    document.getElementById('btn-backups-stop')?.addEventListener('click',
        () => _bkAction('/api/backups/stop', 'Stopping Backrest'));
    document.getElementById('btn-backups-rescan')?.addEventListener('click',
        () => _bkAction('/api/backups/rescan', 'Rescanning Looms'));
    document.getElementById('btn-backups-save')?.addEventListener('click', () => saveBackupSettings());
    document.getElementById('btn-backups-add')?.addEventListener('click', addBackupFolder);
    document.getElementById('btn-backups-secrets')?.addEventListener('click', revealBackupSecrets);
    document.getElementById('backups-folders')?.addEventListener('click', event => {
        if (!event.target.closest('#btn-backups-show-all')) return;
        backupsShowAll = !backupsShowAll;
        if (backupsSnapshot) renderBackupFolders(backupsSnapshot);
    });
    document.getElementById('backups-folders')?.addEventListener('change', event => {
        const box = event.target.closest('[data-backup-folder]');
        if (!box) return;
        backupsPendingDecisions.set(box.dataset.backupFolder, box.checked ? 'on' : 'off');
        _bkSet('backups-settings-status', 'Unsaved folder changes. Save Settings to apply.');
    });
    document.getElementById('backups-workspaces')?.addEventListener('click', event => {
        const button = event.target.closest('[data-backup-now]');
        if (button) _bkAction('/api/backups/run', 'Backing up', { workspace: button.dataset.backupNow });
    });
    refreshBackupsBadge();
    setInterval(refreshBackupsBadge, 5 * 60 * 1000);
});
