// Read-only monitor of the API key configured in Main EXO.
let openRouterLoading = false;
let openRouterLastAttempt = 0;
let openRouterLastSnapshot = null;

function openRouterNumber(value) {
    return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function openRouterMoney(value) {
    const n = openRouterNumber(value);
    return n === null ? 'Unavailable' : `$${n.toFixed(2)}`;
}

// Windows reset at 00:00 UTC: daily each day, monthly on the 1st, and EXO's
// weekly window on Monday or the 1st, whichever comes first.
function openRouterNextReset(period, now = new Date()) {
    const y = now.getUTCFullYear(), m = now.getUTCMonth(), d = now.getUTCDate();
    if (period === 'daily') return new Date(Date.UTC(y, m, d + 1));
    const month = new Date(Date.UTC(y, m + 1, 1));
    if (period === 'weekly') return new Date(Math.min(month, Date.UTC(y, m, d + (8 - (now.getUTCDay() || 7)))));
    return month;
}

function openRouterResetText(period) {
    const now = new Date();
    const next = openRouterNextReset(period, now);
    let minutes = Math.max(1, Math.ceil((next - now) / 60000));
    const days = Math.floor(minutes / 1440);
    const hours = Math.floor(minutes % 1440 / 60);
    minutes %= 60;
    const span = days ? `${days}d ${hours}h` : hours ? `${hours}h ${minutes}m` : `${minutes}m`;
    return `Resets in ${span} · ${next.toLocaleString([], { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })}`;
}

function renderOpenRouter(snapshot) {
    const key = snapshot.current_key || {};
    const limits = snapshot.limits || {};
    const labels = { daily: 'Daily', weekly: 'Weekly', monthly: 'Monthly' };
    document.getElementById('openrouter-periods').innerHTML = Object.entries(labels).map(([period, label]) => {
        const used = openRouterNumber(key[`usage_${period}`]);
        const localLimit = openRouterNumber(limits[`${period}_limit_usd`]);
        const keyLimit = openRouterNumber(key.limit);
        const providerCap = key.limit_reset === period && keyLimit !== null;
        const dailyKeyCap = providerCap && !(localLimit > 0);
        const limit = dailyKeyCap ? keyLimit : localLimit > 0 ? localLimit : null;
        // Provider remaining includes its own accounting (including BYOK when selected).
        const remaining = dailyKeyCap ? openRouterNumber(key.limit_remaining)
            : used !== null && limit !== null ? limit - used : null;
        const consumed = dailyKeyCap ? remaining === null ? null : limit - remaining : used;
        const percent = limit !== null && consumed !== null
            ? limit === 0 ? 100 : Math.min(100, Math.max(0, consumed / limit * 100)) : null;
        const capLabel = dailyKeyCap ? 'OpenRouter key cap' : 'EXO budget';
        const budget = limit === null ? `No ${period} budget configured`
            : `${capLabel}: ${openRouterMoney(limit)}${remaining !== null
                ? ` · ${remaining < 0 ? openRouterMoney(-remaining) + ' over' : openRouterMoney(remaining) + ' left'}` : ''}`;
        const byok = openRouterNumber(key[`byok_usage_${period}`]);
        const segmentedClass = period === 'daily' ? '' : ' quota-segmented';
        const scale = period === 'weekly'
            ? ' style="--quota-segments: 7" title="One segment is one day’s share of the weekly budget (about 14.3%)."'
            : period === 'monthly' ? ' style="--quota-segments: 4" title="One segment is a weekly pacing target of 25% of the monthly budget."' : '';
        const periodWin = percent !== null ? window.quotaBurnOverlay?.periodWindow(period, !dailyKeyCap) : null;
        const overlayHtml = percent !== null
            ? (window.quotaBurnOverlay?.html(percent, periodWin?.elapsed, 0, {period, clipToMonth: !dailyKeyCap}) || '')
            : '';
        return `<div class="openrouter-period${percent >= 100 ? ' exhausted' : percent >= 80 ? ' nearing' : ''}" data-period="${period}">
            <h3 title="${period === 'daily' ? 'Resets daily at 00:00 UTC (5:00 PM PDT / 4:00 PM PST)' : period === 'weekly' ? 'Resets Mondays and on the 1st at 00:00 UTC' : 'Resets monthly at 00:00 UTC'}">${label}</h3><div class="openrouter-spend">${openRouterMoney(used)}</div>
            <div class="openrouter-budget">${esc(budget)}</div>
            <div class="empty-note openrouter-reset" data-reset-period="${period}">${esc(openRouterResetText(period))}</div>
            ${providerCap && localLimit > 0 ? `<div class="empty-note">OpenRouter key cap: ${openRouterMoney(keyLimit)} · ${openRouterMoney(key.limit_remaining)} left</div>` : ''}
            ${percent !== null ? `<div class="openrouter-meter${segmentedClass}"${scale} role="progressbar" aria-label="${label} ${capLabel}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${percent.toFixed(1)}"><span style="width:${percent}%"></span>${overlayHtml}</div>` : ''}
            ${byok > 0 ? `<div class="empty-note">BYOK: ${openRouterMoney(byok)} (separate)</div>` : ''}
        </div>`;
    }).join('');

    const keyLimit = openRouterNumber(key.limit);
    const reset = { daily: 'daily', weekly: 'weekly', monthly: 'monthly' }[key.limit_reset]
        || (key.limit_reset === null ? 'no scheduled reset' : 'reset unavailable');
    document.getElementById('openrouter-key-cap').textContent = !snapshot.api_key_configured
        ? 'Set an OpenRouter API key in EXO settings to monitor usage.'
        : !snapshot.current_key ? 'OpenRouter key cap unavailable.'
        : keyLimit === null ? 'OpenRouter key cap: none configured.'
        : `OpenRouter key cap: ${openRouterMoney(keyLimit)} · ${openRouterMoney(key.limit_remaining)} remaining · ${reset}${key.include_byok_in_limit ? ' · includes BYOK' : ''}`;
    const account = snapshot.account || {};
    const credits = openRouterNumber(account.total_credits);
    const spent = openRouterNumber(account.total_usage);
    document.getElementById('openrouter-account').textContent = credits !== null && spent !== null
        ? `Account credits: ${openRouterMoney(credits - spent)} left · ${openRouterMoney(spent)} used across all keys`
        : snapshot.management_key_configured ? 'Account credits unavailable.' : 'Account credits require an optional management key.';
}

async function loadOpenRouterUsage({ force = false } = {}) {
    const card = document.getElementById('openrouter-monitor');
    if (!card || openRouterLoading) return;
    if (!force && (document.hidden || !document.getElementById('view-quotas')?.classList.contains('active')
            || (openRouterLastAttempt && Date.now() - openRouterLastAttempt < 60000))) return;
    openRouterLoading = true;
    openRouterLastAttempt = Date.now();
    const button = document.getElementById('btn-openrouter-refresh');
    const mediaButton = document.getElementById('btn-media-usage-refresh');
    const status = document.getElementById('openrouter-monitor-status');
    button.disabled = mediaButton.disabled = true;
    status.textContent = 'Checking OpenRouter usage…';
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 30000);
    try {
        const response = await fetch('/api/openrouter/usage', { cache: 'no-store', signal: controller.signal });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        if (typeof data.api_key_configured !== 'boolean') throw new Error('Usage monitor response unavailable.');
        window.renderMediaUsage(data);
        const failedKey = data.api_key_configured && !data.current_key;
        if (!failedKey || !openRouterLastSnapshot) {
            renderOpenRouter(data);
            openRouterLastSnapshot = data;
        }
        card.classList.toggle('stale', failedKey);
        const warning = (data.warnings || []).join(' ');
        status.textContent = failedKey
            ? `${warning || 'Key usage unavailable.'} Displayed counters are not current.`
            : `Updated ${new Date(data.fetched_at * 1000).toLocaleTimeString()}${warning ? ' · ' + warning : ''}`;
    } catch (error) {
        window.renderMediaUsage(null);
        card.classList.add('stale');
        status.textContent = `Usage unavailable: ${error.name === 'AbortError' ? 'request timed out' : error.message}. ${openRouterLastSnapshot ? 'Last known counters retained; not current.' : 'No usage confirmed.'}`;
    } finally {
        clearTimeout(timer);
        openRouterLoading = false;
        button.disabled = mediaButton.disabled = false;
    }
}

setInterval(() => {
    if (document.hidden) return;
    document.querySelectorAll('.openrouter-reset[data-reset-period]').forEach(el => {
        el.textContent = openRouterResetText(el.dataset.resetPeriod);
    });
    window.quotaBurnOverlay?.tick();
}, 60000);

document.addEventListener('visibilitychange', () => {
    if (!document.hidden) loadOpenRouterUsage();
});

// ── OpenRouter settings (budgets, base URL, keys) ──────────────────────
// Everything here is proxied to Main EXO by the admin server; the admin
// server itself never stores OpenRouter config or secrets.

function _orSetStatus(id, text, isError) {
    const el = document.getElementById(id);
    if (!el) return;
    el.textContent = text || '';
    el.style.color = isError ? 'var(--red, #ff5a5a)' : '';
}

function _orKeyValue(secret) {
    if (!secret || !secret.configured) return 'missing';
    const base = secret.preview || 'configured';
    return `${base}${secret.source ? ` (${secret.source})` : ''}`;
}

const _OR_INSTANCE_LABELS = {
    openrouter_weekly_limit_usd: 'weekly',
    openrouter_monthly_limit_usd: 'monthly',
    openrouter_media_weekly_limit_usd: 'media weekly',
    openrouter_media_monthly_limit_usd: 'media monthly',
    openrouter_max_prompt_price_per_mtok: 'max prompt $/1M',
    openrouter_max_completion_price_per_mtok: 'max output $/1M',
    openrouter_base_url: 'base URL',
};

function _orValueText(value) {
    return value === null || value === undefined || value === '' ? 'not set' : String(value);
}

function _orInstanceStatus(text, isError = false) {
    const el = document.getElementById('or-instances-status');
    if (!el) return;
    el.textContent = text;
    el.style.color = isError ? 'var(--red, #ff5a5a)' : '';
}

// Drift means a Loom is enforcing a different guardrail than the one Admin shows.
function _orInstanceSyncText(instances) {
    if (!Array.isArray(instances) || !instances.length) return 'No other Looms are registered.';
    const parts = instances.map(instance => {
        if (instance.in_sync) return `${instance.label} ✓`;
        const drift = Object.entries(instance.drift || {}).slice(0, 2)
            .map(([key, value]) => `${_OR_INSTANCE_LABELS[key] || key} ${_orValueText(value)}`);
        return `${instance.label}${drift.length ? ` — ${drift.join(', ')}` : ''}`;
    });
    return `Other Looms: ${parts.join(' · ')}.`;
}

function _orApplyResultText(data) {
    const instances = Array.isArray(data.instances) ? data.instances : [];
    const applied = instances.filter(instance => instance.status === 'applied')
        .map(instance => (instance.via === 'config-file' ? `${instance.label} (starts with it)` : instance.label));
    const failed = instances.filter(instance => instance.status !== 'applied')
        .map(instance => `${instance.label}: ${instance.error || 'not applied'}`);
    const parts = [applied.length ? `Applied to ${applied.join(', ')}` : 'No other Loom received it'];
    if (failed.length) parts.push(`Failed: ${failed.join('; ')}`);
    if (Array.isArray(data.main_missing) && data.main_missing.length) {
        parts.push(`Main did not report ${data.main_missing.join(', ')}`);
    }
    return `Saved. ${parts.join('. ')}.`;
}

function _orRenderKeysStatus(sec) {
    sec = sec || {};
    const statusText = `Inference key: ${_orKeyValue(sec.api_key)} · Media key: ${_orKeyValue(sec.media_api_key)} · Management key: ${_orKeyValue(sec.management_key)}`;
    const envNote = sec.media_api_key?.env_overrides_dotenv
        ? ' (OPENROUTER_MEDIA_API_KEY environment variable overrides .env)'
        : '';
    _orSetStatus('or-keys-status', statusText + envNote);
    const clearBtn = document.getElementById('btn-or-media-key-clear');
    if (clearBtn) {
        clearBtn.hidden = !(sec.media_api_key?.configured && sec.media_api_key?.source === '.env');
    }
}

async function loadOpenRouterSettings({ force = false } = {}) {
    const status = document.getElementById('or-settings-status');
    try {
        const response = await fetch('/api/openrouter/settings', { cache: 'no-store' });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        const s = data.settings || {};
        const set = (id, v) => {
            const el = document.getElementById(id);
            if (el) el.value = v === null || v === undefined ? '' : String(v);
        };
        set('or-weekly-limit', s.openrouter_weekly_limit_usd);
        set('or-monthly-limit', s.openrouter_monthly_limit_usd);
        set('or-media-weekly-limit', s.openrouter_media_weekly_limit_usd);
        set('or-media-monthly-limit', s.openrouter_media_monthly_limit_usd);
        set('or-prompt-price', s.openrouter_max_prompt_price_per_mtok);
        set('or-completion-price', s.openrouter_max_completion_price_per_mtok);
        set('or-base-url', s.openrouter_base_url);
        _orRenderKeysStatus(data.secrets);
        if (status) status.textContent = '';
        const instances = Array.isArray(data.instances) ? data.instances : [];
        _orInstanceStatus(_orInstanceSyncText(instances), instances.some(item => !item.in_sync || item.error));
    } catch (e) {
        _orSetStatus('or-settings-status', `Load failed: ${e.message || e}`, true);
    }
}

async function saveOpenRouterSettings() {
    const status = document.getElementById('or-settings-status');
    const num = (id) => {
        const el = document.getElementById(id);
        const v = el && el.value.trim() !== '' ? Number(el.value) : null;
        return v === null || Number.isNaN(v) ? null : v;
    };
    const payload = {};
    const weekly = num('or-weekly-limit');
    const monthly = num('or-monthly-limit');
    const mediaWeekly = num('or-media-weekly-limit');
    const mediaMonthly = num('or-media-monthly-limit');
    const prompt = num('or-prompt-price');
    const completion = num('or-completion-price');
    if (weekly !== null) payload.openrouter_weekly_limit_usd = weekly;
    if (monthly !== null) payload.openrouter_monthly_limit_usd = monthly;
    if (mediaWeekly !== null) payload.openrouter_media_weekly_limit_usd = mediaWeekly;
    if (mediaMonthly !== null) payload.openrouter_media_monthly_limit_usd = mediaMonthly;
    if (prompt !== null) payload.openrouter_max_prompt_price_per_mtok = prompt;
    if (completion !== null) payload.openrouter_max_completion_price_per_mtok = completion;
    const baseEl = document.getElementById('or-base-url');
    if (baseEl && baseEl.value.trim()) payload.openrouter_base_url = baseEl.value.trim();
    if (status) status.textContent = 'Saving…';
    try {
        const response = await fetch('/api/openrouter/settings', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        if (status) status.textContent = 'Saved.';
        await loadOpenRouterSettings({ force: true });
        _orInstanceStatus(_orApplyResultText(data),
            (data.instances || []).some(item => item.status !== 'applied')
            || (data.main_missing || []).length > 0);
        await loadOpenRouterUsage({ force: true });
    } catch (e) {
        _orSetStatus('or-settings-status', `Save failed: ${e.message || e}`, true);
    }
}

async function saveOpenRouterKeys() {
    const status = document.getElementById('or-keys-status');
    const payload = {};
    const apiEl = document.getElementById('or-api-key');
    const mediaEl = document.getElementById('or-media-api-key');
    const mgmtEl = document.getElementById('or-management-key');
    if (apiEl && apiEl.value.trim()) payload.api_key = apiEl.value.trim();
    if (mediaEl && mediaEl.value.trim()) payload.media_api_key = mediaEl.value.trim();
    if (mgmtEl && mgmtEl.value.trim()) payload.management_key = mgmtEl.value.trim();
    if (!Object.keys(payload).length) {
        _orSetStatus('or-keys-status', 'Paste at least one key to save.', true);
        return;
    }
    if (status) status.textContent = 'Saving keys…';
    try {
        const response = await fetch('/api/openrouter/secrets', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        if (apiEl) apiEl.value = '';
        if (mediaEl) mediaEl.value = '';
        if (mgmtEl) mgmtEl.value = '';
        _orRenderKeysStatus(data.secrets);
        await loadOpenRouterUsage({ force: true });
    } catch (e) {
        _orSetStatus('or-keys-status', `Save failed: ${e.message || e}`, true);
    }
}

async function clearOpenRouterMediaKey() {
    const status = document.getElementById('or-keys-status');
    const mediaEl = document.getElementById('or-media-api-key');
    if (status) status.textContent = 'Clearing media key…';
    try {
        const response = await fetch('/api/openrouter/secrets', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ clear_media_api_key: true }),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        if (mediaEl) mediaEl.value = '';
        _orRenderKeysStatus(data.secrets);
        await loadOpenRouterUsage({ force: true });
    } catch (e) {
        _orSetStatus('or-keys-status', `Clear failed: ${e.message || e}`, true);
    }
}

// ── OpenRouter model slugs editor ──────────────────────────────────────
// Rows mirror the registry model shape: { backend: 'openrouter', id, label,
// context_length, handoff_threshold, aliases[], routes[] }. Saving posts the
// listed rows plus `hidden`: shipped slugs that were listed or already removed
// and are no longer listed. Main validates both against the shared registry
// rules and hot-reloads the pickers.
let _orShippedLoaded = [];  // shipped entries listed in the editor
let _orRemoved = [];        // shipped entries Main reports as removed

function _orModelRow(m = {}) {
    const row = document.createElement('div');
    row.className = 'or-model-row';
    row.innerHTML = `
        <label><span>Slug (OpenRouter ID)</span><input type="text" class="text-input" data-field="id" placeholder="vendor/model-id" spellcheck="false"></label>
        <label><span>Label</span><input type="text" class="text-input" data-field="label" spellcheck="false"></label>
        <label><span>Context</span><input type="number" class="text-input" data-field="context_length" min="1024" step="1"></label>
        <label><span>Handoff ctx</span><input type="number" class="text-input" data-field="handoff_threshold" min="1" step="1" placeholder="—"></label>
        <label><span>Aliases (comma)</span><input type="text" class="text-input" data-field="aliases" spellcheck="false"></label>
        <label><span>Routes (comma)</span><input type="text" class="text-input" data-field="routes" value="openrouter,goose,weave" spellcheck="false"></label>
        <button type="button" class="btn btn-warn or-row-remove" title="Remove this model">✕</button>`;
    const set = (field, v) => {
        const el = row.querySelector(`[data-field="${field}"]`);
        if (el) el.value = v === null || v === undefined ? '' : String(v);
    };
    set('id', m.id);
    set('label', m.label);
    set('context_length', m.context_length);
    set('handoff_threshold', m.handoff_threshold);
    set('aliases', (m.aliases || []).join(', '));
    set('routes', (m.routes || []).join(','));
    row.querySelector('.or-row-remove').addEventListener('click', () => row.remove());
    return row;
}

function _collectOpenRouterModels() {
    const rows = [...document.querySelectorAll('#or-models-rows .or-model-row')];
    const models = [];
    const errors = [];
    const seen = new Set();
    for (const [i, row] of rows.entries()) {
        const get = (field) => {
            const el = row.querySelector(`[data-field="${field}"]`);
            return el ? el.value.trim() : '';
        };
        const id = get('id');
        if (!id) continue; // blank row
        const label = get('label') || id;
        const context = Number(get('context_length'));
        if (!Number.isFinite(context) || context <= 0) {
            errors.push(`Row ${i + 1} (${id}): context length must be a positive integer.`);
            continue;
        }
        const key = id.toLowerCase();
        if (seen.has(key)) errors.push(`Duplicate slug: ${id}`);
        seen.add(key);
        const model = {
            backend: 'openrouter',
            id, label,
            context_length: Math.round(context),
            routes: get('routes').split(',').map(s => s.trim()).filter(Boolean),
            capabilities: { tools: true },
        };
        const threshold = get('handoff_threshold');
        if (threshold !== '') {
            const t = Number(threshold);
            if (Number.isFinite(t) && t > 0) model.handoff_threshold = Math.round(t);
        }
        const aliases = get('aliases').split(',').map(s => s.trim()).filter(Boolean);
        if (aliases.length) model.aliases = aliases;
        models.push(model);
    }
    return { models, errors };
}

// Shows the server's list: rows, plus the shipped slugs Main reports as removed.
function _orApplyModelList(data) {
    const container = document.getElementById('or-models-rows');
    container.innerHTML = '';
    for (const m of data.models || []) container.appendChild(_orModelRow(m));
    _orShippedLoaded = (data.models || []).filter(m => m.shipped);
    _orRenderRemoved(data.hidden || []);
}

function _orRenderRemoved(entries) {
    _orRemoved = entries;
    const box = document.getElementById('or-models-removed');
    if (!box) return;
    box.innerHTML = '';
    box.hidden = !entries.length;
    if (!entries.length) return;
    const label = document.createElement('span');
    label.className = 'empty-note';
    label.textContent = 'Removed shipped models:';
    box.appendChild(label);
    for (const m of entries) {
        const chip = document.createElement('span');
        chip.className = 'or-removed-chip';
        chip.textContent = m.id;
        const restore = document.createElement('button');
        restore.type = 'button';
        restore.className = 'btn btn-ghost';
        restore.textContent = 'Restore';
        restore.addEventListener('click', () => _orRestoreModel(m));
        chip.appendChild(restore);
        box.appendChild(chip);
    }
}

function _orRestoreModel(entry) {
    _orRenderRemoved(_orRemoved.filter(m => m.id !== entry.id));
    _orShippedLoaded.push(entry);
    document.getElementById('or-models-rows').appendChild(_orModelRow(entry));
    document.getElementById('or-models-status').textContent = `Restored ${entry.id}. Save Models to apply.`;
}

async function loadOpenRouterModels({ force = false } = {}) {
    const container = document.getElementById('or-models-rows');
    const status = document.getElementById('or-models-status');
    if (!container) return;
    if (container.dataset.loaded === '1' && !force) return;
    container.dataset.loaded = '1';
    status.textContent = 'Loading models…';
    try {
        const response = await fetch('/api/models/openrouter', { cache: 'no-store' });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        _orApplyModelList(data);
        status.textContent = data.overrides_active
            ? 'Local overrides are active (saved rows replace same-ID catalog entries).'
            : 'No local overrides yet — these entries come from the shipped catalog. Saving starts an override set.';
    } catch (e) {
        status.textContent = `Load failed: ${e.message || e}`;
    }
}

async function saveOpenRouterModels() {
    const status = document.getElementById('or-models-status');
    const { models, errors } = _collectOpenRouterModels();
    if (errors.length) {
        status.textContent = errors.join(' ');
        return;
    }
    // A shipped slug that was listed or already removed, and is not listed now, is removed.
    const listed = new Set(models.map(m => m.id.toLowerCase()));
    const candidates = new Map();
    for (const m of [..._orShippedLoaded, ..._orRemoved]) candidates.set(m.id.toLowerCase(), m.id);
    const hidden = [...candidates].filter(([key]) => !listed.has(key)).map(([, id]) => id);
    status.textContent = 'Validating and saving…';
    try {
        const response = await fetch('/api/models/openrouter', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ models, hidden }),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        _orApplyModelList(data);
        const removedNote = data.hidden?.length ? ` · ${data.hidden.length} removed` : '';
        status.textContent = `Saved ${data.models.length} model(s)${removedNote} — pickers reloaded.`;
        await loadOpenRouterUsage({ force: true });
    } catch (e) {
        status.textContent = `Save failed: ${e.message || e}`;
    }
}

// ── OpenRouter tab wiring ──────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', () => {
    document.getElementById('btn-media-usage-refresh').addEventListener('click', () => loadOpenRouterUsage({ force: true }));
    document.getElementById('btn-or-settings-save')?.addEventListener('click', saveOpenRouterSettings);
    document.getElementById('btn-or-keys-save')?.addEventListener('click', saveOpenRouterKeys);
    document.getElementById('btn-or-media-key-clear')?.addEventListener('click', clearOpenRouterMediaKey);
    document.getElementById('btn-or-settings-reload')?.addEventListener('click', () => loadOpenRouterSettings({ force: true }));
    document.getElementById('btn-or-models-add')?.addEventListener('click', () => {
        const container = document.getElementById('or-models-rows');
        if (container) container.appendChild(_orModelRow());
    });
    document.getElementById('btn-or-models-save')?.addEventListener('click', saveOpenRouterModels);
    document.getElementById('btn-or-models-reload')?.addEventListener('click', () => loadOpenRouterModels({ force: true }));
});
