// Fleet usage: one number — what this machine asked a model to compute.
// Every request re-sends the whole prompt, so the total is the sum of every
// request's input (cache hits included) plus its output. Per-harness rows show
// where the number came from, so it is auditable without a second definition.
(() => {
    const card = document.getElementById('fleet-usage');
    if (!card) return;

    const body = document.getElementById('fleet-usage-body');
    const windowLine = document.getElementById('fleet-usage-window');
    const snapshotBox = document.getElementById('fleet-usage-snapshots');
    const snapshotStatus = document.getElementById('fleet-snapshot-status');
    let activeWindow = 'day';
    let controller = null;

    const escape = value => String(value ?? '').replace(/[&<>"']/g,
        ch => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));

    const compact = value => {
        const number = Number(value) || 0;
        if (Math.abs(number) >= 1e9) return `${(number / 1e9).toFixed(2)}B`;
        if (Math.abs(number) >= 1e6) return `${(number / 1e6).toFixed(1)}M`;
        if (Math.abs(number) >= 1e3) return `${(number / 1e3).toFixed(0)}k`;
        return String(number);
    };
    const full = value => (Number(value) || 0).toLocaleString();
    const pct = value => (value === null || value === undefined) ? '—' : `${Number(value).toFixed(1)}%`;

    function tile(title, big, io, note) {
        return `<div class="usage-period">
            <h3>${escape(title)}</h3>
            <div class="usage-tokens">${big}</div>
            <div class="usage-io">${io}</div>
            <div class="usage-coverage">${note}</div>
        </div>`;
    }

    function renderSnapshot(record) {
        const compute = record.compute || {};
        const loom = record.loom || {};
        const total = compute.total ?? ((loom.input || 0) + (loom.output || 0));
        return `<tr>
            <td>${escape(record.label)}${typeof compute.total === 'number' ? '' : '<div class="fleet-meta">old accounting</div>'}</td>
            <td>${record.partial ? '<span class="fleet-meta">in progress</span>' : 'closed'}</td>
            <td>${compact(total)}</td>
            <td>${pct(compute.cache_rate)}</td>
            <td class="fleet-meta">${new Date((record.frozen_at || 0) * 1000).toLocaleString()}</td>
        </tr>`;
    }

    function render(data) {
        const window = data.window || {};
        const instances = data.instances || [];
        const compute = data.compute || {};

        const days = Number(window.days_elapsed || 0);
        const dayWord = Number(window.days_total) === 1 ? 'day' : 'days';
        windowLine.textContent = window.partial
            ? `${window.label || ''} · in progress — ${days.toFixed(1)} of ${window.days_total} ${dayWord} so far`
            : `${window.label || ''} · closed`;

        if (compute.error) {
            body.innerHTML = `<p class="empty-note fleet-offline">Token total unavailable: ${escape(compute.error)}</p>`;
            return;
        }

        const answered = instances.filter(item => item.available).length;
        const harnesses = (compute.sources || []).length;
        const tiles = [
            tile('Tokens computed', compact(compute.total || 0),
                `${compact(compute.input)} in · ${compact(compute.output)} out`,
                `${full(compute.requests)} requests · ${harnesses} harness${harnesses === 1 ? '' : 'es'}`),
            tile('Cache read rate', pct(compute.cache_rate),
                compute.cache_input
                    ? `${compact(compute.cached_input)} of ${compact(compute.cache_input)} input tokens`
                    : 'no harness reported cache',
                'share of input tokens read from cache; cache-reporting harnesses only'),
        ].join('');

        const sourceRows = (compute.sources || []).map(item => `<tr>
            <td>${escape(item.label)}<div class="fleet-meta">${escape(item.origin)}</div></td>
            <td>${full(item.requests)}</td>
            <td>${compact(item.input)}</td>
            <td>${compact(item.output)}</td>
            <td class="fleet-meta">${item.cache_known ? pct(item.cache_input ? item.cached / item.cache_input * 100 : null) : '—'}</td>
            <td class="fleet-meta">${item.share.toFixed(1)}%</td>
        </tr>`).join('');

        const instanceRows = instances.map(item => `<tr>
            <td>${escape(item.label)}${item.port ? ` <span class="port-tag">:${item.port}</span>` : ''}
                <div class="fleet-meta${item.available ? '' : ' fleet-offline'}">${item.available
                    ? escape(Object.keys(item.by_harness || {}).join(' · ') || 'no saved replies')
                    : escape(item.error || 'unavailable')}</div></td>
            <td>${item.available ? full(item.turns) : '—'}</td>
        </tr>`).join('');

        const sourceTable = `<table class="data-table fleet-table">
            <thead><tr><th>Harness</th><th>Requests</th><th>Input</th><th>Output</th><th>Cache read</th><th>Share</th></tr></thead>
            <tbody>
                ${sourceRows || '<tr><td colspan="6" class="fleet-meta">No model requests recorded in this window.</td></tr>'}
                <tr class="fleet-total"><td>Tokens computed<div class="fleet-meta">every request, cache or not</div></td>
                    <td>${full(compute.requests || 0)}</td><td>${compact(compute.input)}</td>
                    <td>${compact(compute.output)}</td><td class="fleet-meta">${pct(compute.cache_rate)}</td>
                    <td class="fleet-meta">100%</td></tr>
            </tbody>
        </table>`;

        body.innerHTML = `
            <div class="usage-periods fleet-summary">${tiles}</div>
            <p class="empty-note">${escape(compute.note || '')}</p>
            <div class="card-head sub"><h3>Where the tokens went</h3></div>
            ${sourceTable}
            <div class="card-head sub"><h3>Looms that ran work <span class="fleet-meta">saved replies, not tokens</span></h3></div>
            <table class="data-table fleet-table">
                <thead><tr><th>Loom</th><th>Saved replies</th></tr></thead>
                <tbody>${instanceRows || '<tr><td colspan="2" class="fleet-meta">No instance databases found.</td></tr>'}</tbody>
            </table>
            <p class="empty-note">${answered} of ${instances.length} Looms answered. Turn counts are the Loom-side view; the total above is what the models were actually asked to compute.</p>`;
    }

    async function load() {
        if (controller) controller.abort();
        controller = new AbortController();
        body.innerHTML = '<p class="empty-note" role="status">Counting requests…</p>';
        try {
            const response = await fetch(`/api/usage/fleet?window=${encodeURIComponent(activeWindow)}`,
                { cache: 'no-store', signal: controller.signal });
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
            render(data);
        } catch (error) {
            if (error.name === 'AbortError') return;
            body.innerHTML = `<p class="empty-note fleet-offline">Fleet usage unavailable: ${escape(error.message)}</p>`;
        }
    }

    async function loadSnapshots() {
        try {
            const response = await fetch('/api/usage/fleet/snapshots', { cache: 'no-store' });
            const data = await response.json();
            const rows = ['day', 'week', 'month', 'year']
                .flatMap(kind => (data[kind] || []).map(renderSnapshot)).join('');
            snapshotBox.innerHTML = rows
                ? `<table class="data-table fleet-table"><thead><tr><th>Window</th><th>State</th>
                       <th>Tokens computed</th><th>Cache</th><th>Frozen</th></tr></thead>
                       <tbody>${rows}</tbody></table>`
                : '<p class="empty-note">No snapshots yet.</p>';
        } catch {
            snapshotBox.innerHTML = '<p class="empty-note">Snapshots unavailable.</p>';
        }
    }

    function selectWindow(button) {
        activeWindow = button.dataset.fleetWindow;
        card.querySelectorAll('[data-fleet-window]').forEach(other => {
            const active = other === button;
            other.classList.toggle('active', active);
            other.setAttribute('aria-pressed', String(active));
        });
        load();
    }

    card.querySelectorAll('[data-fleet-window]').forEach(button => {
        button.addEventListener('click', () => selectWindow(button));
    });

    const freeze = document.getElementById('btn-fleet-snapshot');
    if (freeze) {
        freeze.addEventListener('click', async () => {
            freeze.disabled = true;
            if (snapshotStatus) snapshotStatus.textContent = '';
            try {
                const response = await fetch(`/api/usage/fleet/snapshots/${encodeURIComponent(activeWindow)}`,
                    { method: 'POST', cache: 'no-store' });
                const data = await response.json();
                if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
                await loadSnapshots();
                if (snapshotStatus) snapshotStatus.textContent = `Froze ${data.label || activeWindow}.`;
                const details = snapshotBox.closest('details');
                if (details) details.open = true;
            } catch (error) {
                if (snapshotStatus) {
                    snapshotStatus.textContent = `Snapshot failed: ${error.message}`;
                }
            } finally {
                freeze.disabled = false;
            }
        });
    }

    load();
    loadSnapshots();
})();
