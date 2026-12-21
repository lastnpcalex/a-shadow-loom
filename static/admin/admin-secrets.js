// Admin-only Shared Secrets Vault UI (AES-256-GCM + DPAPI key, approval-gated blind broker).
(function () {
    const tbody = document.getElementById('secrets-tbody');
    const form = document.getElementById('secret-form');
    if (!tbody || !form) return;

    const nameEl = document.getElementById('secret-name');
    const descEl = document.getElementById('secret-desc');
    const valueEl = document.getElementById('secret-value');
    const kindEl = document.getElementById('secret-kind');
    const scopeEl = document.getElementById('secret-scope');
    const cmdsEl = document.getElementById('secret-allowed-commands');
    const hostsEl = document.getElementById('secret-allowed-hosts');
    const reposPicker = document.getElementById('secret-repos-picker');
    const reposList = document.getElementById('secret-repos-list');
    const repoCustomEl = document.getElementById('secret-repo-custom');
    const statusEl = document.getElementById('secret-form-status');
    const cancelBtn = document.getElementById('btn-secret-cancel');
    const cipherBadge = document.getElementById('secrets-cipher-badge');

    let editingName = null;
    let availableRepos = [];
    let revealed = new Map();

    function syncScopeVisibility() {
        reposPicker.hidden = scopeEl.value !== 'repos';
    }
    scopeEl.addEventListener('change', syncScopeVisibility);

    function splitCsv(raw) {
        return String(raw || '').split(',').map(s => s.trim()).filter(Boolean);
    }

    function selectedRepos() {
        const picked = Array.from(reposList.querySelectorAll('input[type="checkbox"]:checked'))
            .map(el => el.value)
            .filter(Boolean);
        const extra = String(repoCustomEl.value || '').trim();
        if (extra && !picked.includes(extra)) picked.push(extra);
        return picked;
    }

    function renderRepos(preselected = []) {
        const chosen = new Set(preselected);
        const merged = Array.from(new Set([...availableRepos, ...preselected])).sort((a, b) => a.toLowerCase().localeCompare(b.toLowerCase()));
        reposList.replaceChildren();
        if (!merged.length) {
            const note = document.createElement('span');
            note.className = 'empty-note';
            note.textContent = 'No reachable repos yet — enter a path below or start Main Loom.';
            reposList.appendChild(note);
            return;
        }
        for (const repo of merged) {
            const label = document.createElement('label');
            label.style.display = 'flex';
            label.style.gap = '.45rem';
            label.style.alignItems = 'center';
            const cb = document.createElement('input');
            cb.type = 'checkbox';
            cb.value = repo;
            cb.checked = chosen.has(repo);
            const txt = document.createElement('code');
            txt.textContent = repo;
            label.append(cb, txt);
            reposList.appendChild(label);
        }
    }

    async function loadRepos() {
        try {
            const r = await fetch('/api/secrets/trees', { cache: 'no-store' });
            if (r.ok) {
                const data = await r.json();
                availableRepos = data.repos || [];
            }
        } catch (_) {
            availableRepos = [];
        }
        renderRepos(selectedRepos());
    }

    function clearForm() {
        editingName = null;
        nameEl.disabled = false;
        form.reset();
        scopeEl.value = 'wide';
        cancelBtn.hidden = true;
        renderRepos([]);
        syncScopeVisibility();
    }

    cancelBtn.addEventListener('click', () => {
        clearForm();
        statusEl.textContent = '';
    });

    function scopeSummary(entry) {
        const parts = [];
        if (entry.scope === 'repos') {
            parts.push(`repos (${(entry.allowed_repos || []).length})`);
        } else if (entry.scope === 'local_only') {
            parts.push('local only');
        } else if (entry.scope === 'trees') {
            parts.push(`trees (${(entry.allowed_trees || []).length})`);
        } else {
            parts.push('wide (full Loom)');
        }
        if ((entry.allowed_commands || []).length) {
            parts.push(`cmds: ${entry.allowed_commands.join(', ')}`);
        }
        if ((entry.allowed_hosts || []).length) {
            parts.push(`hosts: ${entry.allowed_hosts.join(', ')}`);
        }
        return parts.join(' · ');
    }

    function renderRows(items) {
        tbody.replaceChildren();
        if (!items.length) {
            const tr = document.createElement('tr');
            const td = document.createElement('td');
            td.colSpan = 5;
            td.className = 'empty-note';
            td.textContent = 'No shared secrets stored yet.';
            tr.appendChild(td);
            tbody.appendChild(tr);
            return;
        }
        for (const entry of items) {
            const tr = document.createElement('tr');
            const nameTd = document.createElement('td');
            const code = document.createElement('code');
            code.textContent = entry.name;
            const kindTag = document.createElement('div');
            kindTag.className = 'empty-note';
            kindTag.textContent = entry.kind || 'env';
            nameTd.append(code, kindTag);

            const descTd = document.createElement('td');
            descTd.textContent = entry.description || '—';

            const scopeTd = document.createElement('td');
            scopeTd.textContent = scopeSummary(entry);

            const valTd = document.createElement('td');
            const shown = revealed.get(entry.name);
            const valCode = document.createElement('code');
            valCode.style.wordBreak = 'break-all';
            valCode.textContent = shown !== undefined ? shown : '•'.repeat(Math.min(12, Math.max(6, entry.value_length || 8)));
            valTd.appendChild(valCode);

            const actTd = document.createElement('td');
            actTd.style.display = 'flex';
            actTd.style.gap = '.35rem';
            actTd.style.flexWrap = 'wrap';

            const revBtn = document.createElement('button');
            revBtn.className = 'btn btn-ghost';
            revBtn.textContent = shown !== undefined ? 'Hide' : 'Reveal';
            revBtn.onclick = async () => {
                if (revealed.has(entry.name)) {
                    revealed.delete(entry.name);
                    renderRows(items);
                    return;
                }
                const r = await fetch(`/api/secrets/${encodeURIComponent(entry.name)}/reveal`, { cache: 'no-store' });
                if (!r.ok) {
                    const err = await r.json().catch(() => ({}));
                    statusEl.textContent = err.detail || `Reveal failed (HTTP ${r.status})`;
                    return;
                }
                const data = await r.json();
                revealed.set(entry.name, data.value);
                renderRows(items);
            };

            const editBtn = document.createElement('button');
            editBtn.className = 'btn btn-ghost';
            editBtn.textContent = 'Edit';
            editBtn.onclick = () => {
                editingName = entry.name;
                nameEl.value = entry.name;
                nameEl.disabled = true;
                descEl.value = entry.description || '';
                valueEl.value = '';
                kindEl.value = entry.kind || 'env';
                scopeEl.value = entry.scope === 'trees' ? 'repos' : (entry.scope || 'wide');
                cmdsEl.value = (entry.allowed_commands || []).join(', ');
                hostsEl.value = (entry.allowed_hosts || []).join(', ');
                repoCustomEl.value = '';
                renderRepos(entry.allowed_repos || []);
                syncScopeVisibility();
                cancelBtn.hidden = false;
                statusEl.textContent = `Editing ${entry.name}`;
            };

            const delBtn = document.createElement('button');
            delBtn.className = 'btn btn-warn';
            delBtn.textContent = 'Delete';
            delBtn.onclick = async () => {
                if (!confirm(`Delete secret ${entry.name}?`)) return;
                const r = await fetch(`/api/secrets/${encodeURIComponent(entry.name)}`, { method: 'DELETE', cache: 'no-store' });
                if (!r.ok) {
                    const err = await r.json().catch(() => ({}));
                    statusEl.textContent = err.detail || `Delete failed (HTTP ${r.status})`;
                    return;
                }
                revealed.delete(entry.name);
                if (editingName === entry.name) clearForm();
                await loadSecrets();
            };

            actTd.append(revBtn, editBtn, delBtn);
            tr.append(nameTd, descTd, scopeTd, valTd, actTd);
            tbody.appendChild(tr);
        }
    }

    async function loadSecrets() {
        try {
            const r = await fetch('/api/secrets', { cache: 'no-store' });
            if (!r.ok) throw new Error(`HTTP ${r.status}`);
            const data = await r.json();
            if (cipherBadge) {
                cipherBadge.textContent = [data.cipher, data.key_protection].filter(Boolean).join(' · ');
            }
            renderRows(data.secrets || []);
        } catch (err) {
            tbody.replaceChildren();
            const tr = document.createElement('tr');
            const td = document.createElement('td');
            td.colSpan = 5;
            td.className = 'empty-note';
            td.textContent = `Secrets unavailable: ${err.message}`;
            tr.appendChild(td);
            tbody.appendChild(tr);
        }
    }

    form.addEventListener('submit', async e => {
        e.preventDefault();
        const payload = {
            name: nameEl.value.trim(),
            description: descEl.value.trim(),
            kind: kindEl.value,
            scope: scopeEl.value,
            allowed_repos: scopeEl.value === 'repos' ? selectedRepos() : [],
            allowed_commands: splitCsv(cmdsEl.value),
            allowed_hosts: splitCsv(hostsEl.value),
        };
        if (valueEl.value) payload.value = valueEl.value;
        const url = editingName ? `/api/secrets/${encodeURIComponent(editingName)}` : '/api/secrets';
        const method = editingName ? 'PUT' : 'POST';
        const r = await fetch(url, {
            method,
            cache: 'no-store',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) {
            statusEl.textContent = data.detail || data.error || `Save failed (HTTP ${r.status})`;
            return;
        }
        revealed.delete(data.name);
        clearForm();
        statusEl.textContent = `Saved ${data.name}.`;
        await loadSecrets();
    });

    async function loadBrokerStatus() {
        const el = document.getElementById('isolated-broker-status');
        const link = document.getElementById('btn-open-isolated-broker');
        if (!el) return;
        try {
            const r = await fetch('/api/secrets/broker-status', { cache: 'no-store' });
            const d = await r.json();
            if (d.online) {
                if (link && d.url) link.href = d.url;
                el.textContent = `Online · instance ${d.instance_id} · ${d.openssl || ''} ${d.pq_kex ? '(' + d.pq_kex + ')' : ''}`.trim();
            } else {
                el.textContent = `Offline / not set up yet: ${d.error || 'Run tools/setup_secret_broker.ps1 elevated once.'}`;
            }
        } catch (err) {
            el.textContent = `Status unavailable: ${err.message}`;
        }
    }

    document.getElementById('btn-secrets-refresh').addEventListener('click', async () => {
        revealed.clear();
        await Promise.all([loadRepos(), loadSecrets(), loadBrokerStatus()]);
    });

    document.querySelectorAll('#nav .nav-item').forEach(btn => {
        btn.addEventListener('click', () => {
            if (btn.dataset.view === 'secrets') {
                loadRepos();
                loadSecrets();
                loadBrokerStatus();
            } else if (revealed.size) {
                revealed.clear();
                loadSecrets();
            }
        });
    });

    scopeEl.value = 'wide';
    syncScopeVisibility();
    loadSecrets();
    loadBrokerStatus();
})();
