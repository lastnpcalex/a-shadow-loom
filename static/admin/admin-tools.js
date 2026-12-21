// Admin tools and operational cards exposed over existing admin_server.py routes.
// Classic script loaded after admin.js; uses esc, confirmDialog, confirmTool, runTool, showToast.
(() => {
    let authPollTimer = null;
    let authPollCount = 0;

    function stopAuthPoll() {
        if (authPollTimer) {
            clearTimeout(authPollTimer);
            authPollTimer = null;
        }
        authPollCount = 0;
    }

    function safeClaudeUrl(rawUrl) {
        try {
            const parsed = new URL(String(rawUrl || ''));
            if (parsed.protocol === 'https:' && (parsed.hostname === 'claude.com' || parsed.hostname.endsWith('.claude.com'))) {
                return parsed.toString();
            }
        } catch { /* ignore invalid URLs */ }
        return '';
    }

    function setPreOutput(id, text, isError = false) {
        const out = document.getElementById(id);
        if (!out) return;
        out.textContent = text || '(no output)';
        out.classList.toggle('error', !!isError);
    }

    // ── Diagnostics: Claude CLI Auth, Host Maintenance, ttyd Controls ──
    function mountDiagnosticsTools() {
        const diagnostics = document.getElementById('view-diagnostics');
        if (!diagnostics) return;

        const acceptance = document.getElementById('acceptance-monitor');
        if (acceptance && !document.getElementById('claude-auth-card')) {
            const authCard = document.createElement('div');
            authCard.className = 'card';
            authCard.id = 'claude-auth-card';
            authCard.innerHTML = `
                <div class="card-head">
                    <h2>Claude CLI auth</h2>
                    <div class="head-actions">
                        <button type="button" class="btn btn-ghost" id="btn-auth-status">Check Auth</button>
                        <button type="button" class="btn btn-cyan" id="btn-auth-refresh">Refresh / Login</button>
                    </div>
                </div>
                <p class="empty-note">Verify Claude Code CLI authentication or start an interactive OAuth login (supports pasting a remote callback code over LAN/Tailscale).</p>
                <div id="claude-auth-login-box" class="claude-auth-login-box" hidden>
                    <div class="action-row">
                        <a id="claude-auth-login-link" class="btn btn-cyan" target="_blank" rel="noopener" hidden>Open Claude Login ↗</a>
                        <span id="claude-auth-poll-status" class="empty-note" role="status"></span>
                    </div>
                    <form id="claude-auth-code-form" class="claude-auth-code-row">
                        <input id="claude-auth-code-input" class="text-input" type="text" autocomplete="off" spellcheck="false" placeholder="Paste callback code (if browser redirected remotely)">
                        <button type="submit" class="btn btn-cyan" id="btn-auth-submit-code">Submit Code</button>
                    </form>
                </div>
                <pre class="server-out" id="out-claude-auth"></pre>`;
            acceptance.insertAdjacentElement('afterend', authCard);
            bindClaudeAuthCard(authCard);
        }

        const specsCard = document.getElementById('specs-panel')?.closest('.card');
        if (specsCard && !document.getElementById('host-tools-card')) {
            const hostCard = document.createElement('div');
            hostCard.className = 'card';
            hostCard.id = 'host-tools-card';
            hostCard.innerHTML = `
                <div class="card-head">
                    <h2>Host maintenance</h2>
                    <div class="head-actions">
                        <button type="button" class="btn btn-ghost" id="btn-tool-disk-usage">Disk Usage</button>
                        <button type="button" class="btn btn-ghost" id="btn-tool-llama-models">List GGUF Files</button>
                        <button type="button" class="btn btn-warn" id="btn-tool-clear-vram">Clear VRAM</button>
                    </div>
                </div>
                <p class="empty-note">Inspect Loom database and log disk sizes, list raw GGUF model files on disk, or force-stop <code>llama-server.exe</code> to reclaim VRAM.</p>
                <pre class="server-out" id="out-host-tools"></pre>`;
            specsCard.insertAdjacentElement('beforebegin', hostCard);
            document.getElementById('btn-tool-disk-usage')?.addEventListener('click', () =>
                runTool('disk-usage', { target: 'out-host-tools' }));
            document.getElementById('btn-tool-llama-models')?.addEventListener('click', () =>
                runTool('llama-models', { target: 'out-host-tools' }));
            document.getElementById('btn-tool-clear-vram')?.addEventListener('click', () =>
                confirmTool('clear-vram', 'Force-stop llama-server.exe to release all VRAM?', { target: 'out-host-tools' }));
        }

        const terminalCard = document.getElementById('terminal-card');
        if (terminalCard && !document.getElementById('btn-ttyd-start')) {
            const controls = document.createElement('div');
            controls.className = 'action-row';
            controls.style.marginTop = '10px';
            controls.innerHTML = `
                <select id="ttyd-shell" class="select" aria-label="Terminal shell">
                    <option value="powershell">PowerShell</option>
                    <option value="cmd">Command Prompt (cmd)</option>
                    <option value="claude">Claude CLI</option>
                </select>
                <button type="button" class="btn btn-green" id="btn-ttyd-start">Start ttyd</button>
                <button type="button" class="btn btn-warn" id="btn-ttyd-stop">Stop ttyd</button>`;
            const out = document.createElement('pre');
            out.className = 'server-out';
            out.id = 'out-ttyd';
            terminalCard.append(controls, out);
            bindTerminalControls();
        }
    }

    function bindClaudeAuthCard() {
        const statusBtn = document.getElementById('btn-auth-status');
        const refreshBtn = document.getElementById('btn-auth-refresh');
        const loginBox = document.getElementById('claude-auth-login-box');
        const loginLink = document.getElementById('claude-auth-login-link');
        const pollStatus = document.getElementById('claude-auth-poll-status');
        const codeForm = document.getElementById('claude-auth-code-form');
        const codeInput = document.getElementById('claude-auth-code-input');

        async function pollLoginStatus() {
            if (authPollCount >= 100) {
                pollStatus.textContent = 'Login check timed out; click Check Auth after signing in.';
                stopAuthPoll();
                return;
            }
            authPollCount += 1;
            try {
                const response = await fetch('/tools/auth-login-status', { cache: 'no-store' });
                const data = await response.json();
                pollStatus.textContent = data.output || data.status || '';
                if (data.status === 'ok' || data.status === 'error' || data.status === 'idle') {
                    setPreOutput('out-claude-auth', data.output, data.status === 'error');
                    if (data.status === 'ok') loginBox.hidden = true;
                    stopAuthPoll();
                    return;
                }
            } catch (error) {
                pollStatus.textContent = `Login status unavailable: ${error.message || error}`;
                stopAuthPoll();
                return;
            }
            authPollTimer = setTimeout(pollLoginStatus, 3000);
        }

        statusBtn?.addEventListener('click', () => {
            stopAuthPoll();
            loginBox.hidden = true;
            runTool('auth-status', { target: 'out-claude-auth' });
        });

        refreshBtn?.addEventListener('click', async () => {
            stopAuthPoll();
            refreshBtn.disabled = true;
            const out = document.getElementById('out-claude-auth');
            if (out) {
                out.classList.remove('error');
                out.innerHTML = '<span class="spinner"></span> Checking auth / starting login…';
            }
            try {
                const response = await fetch('/tools/auth-refresh', { method: 'POST' });
                const data = await response.json();
                setPreOutput('out-claude-auth', data.output, data.status === 'error');
                if (data.status === 'login_started') {
                    const url = safeClaudeUrl(data.url);
                    if (url) {
                        loginLink.href = url;
                        loginLink.hidden = false;
                    } else {
                        loginLink.hidden = true;
                    }
                    loginBox.hidden = false;
                    pollStatus.textContent = 'Waiting for login completion…';
                    authPollCount = 0;
                    authPollTimer = setTimeout(pollLoginStatus, 3000);
                } else {
                    loginBox.hidden = true;
                }
            } catch (error) {
                setPreOutput('out-claude-auth', `Request failed: ${error.message || error}`, true);
                loginBox.hidden = true;
            } finally {
                refreshBtn.disabled = false;
            }
        });

        codeForm?.addEventListener('submit', async event => {
            event.preventDefault();
            const code = (codeInput?.value || '').trim();
            if (!code) {
                pollStatus.textContent = 'Enter the callback code first.';
                return;
            }
            const submitBtn = document.getElementById('btn-auth-submit-code');
            if (submitBtn) submitBtn.disabled = true;
            try {
                const response = await fetch('/tools/auth-submit-code', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ code }),
                });
                const data = await response.json();
                pollStatus.textContent = data.output || 'Submitted.';
                if (data.status === 'ok' && codeInput) codeInput.value = '';
            } catch (error) {
                pollStatus.textContent = `Submit failed: ${error.message || error}`;
            } finally {
                if (submitBtn) submitBtn.disabled = false;
            }
        });
    }

    function bindTerminalControls() {
        const startBtn = document.getElementById('btn-ttyd-start');
        const stopBtn = document.getElementById('btn-ttyd-stop');
        const shellSel = document.getElementById('ttyd-shell');

        startBtn?.addEventListener('click', async () => {
            startBtn.disabled = true;
            setPreOutput('out-ttyd', 'Starting ttyd…', false);
            try {
                const response = await fetch('/tools/ttyd-start', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ shell: shellSel?.value || 'powershell' }),
                });
                const data = await response.json();
                setPreOutput('out-ttyd', data.output, data.status === 'error');
                await window.loadTerminalStatus?.();
            } catch (error) {
                setPreOutput('out-ttyd', `Failed to start ttyd: ${error.message || error}`, true);
            } finally {
                startBtn.disabled = false;
            }
        });

        stopBtn?.addEventListener('click', async () => {
            if (!await confirmDialog('Stop the ttyd web terminal process?', 'Stop ttyd')) return;
            stopBtn.disabled = true;
            await runTool('ttyd-stop', { target: 'out-ttyd' });
            await window.loadTerminalStatus?.();
            stopBtn.disabled = false;
        });
    }

    // ── Activity: Scheduled Jobs (Cron) ──
    let cronLoading = false;

    function fmtInterval(seconds) {
        const s = Number(seconds) || 0;
        if (s >= 3600 && s % 3600 === 0) return `every ${s / 3600}h`;
        if (s >= 60 && s % 60 === 0) return `every ${s / 60}m`;
        return `every ${s}s`;
    }

    function renderCronJob(job) {
        const archived = !!job.archived;
        const enabled = !!job.enabled && !archived;
        const stateLabel = archived ? 'archived' : (enabled ? 'active' : 'paused');
        const stateColor = archived ? 'var(--text-dim)' : (enabled ? 'var(--green)' : 'var(--amber)');
        const lastAt = job.last_run_at ? new Date(job.last_run_at * 1000).toLocaleString() : 'never';
        const nextAt = job.next_run_at ? new Date(job.next_run_at * 1000).toLocaleString() : '-';
        const details = [job.last_error ? `Error:\n${job.last_error}` : '', job.last_output ? `Output:\n${job.last_output}` : '']
            .filter(Boolean).join('\n\n');
        const actions = archived ? '' : `
            <div class="permission-actions">
                <button type="button" class="btn btn-ghost" data-cron-toggle="${esc(job.id)}" data-enabled="${enabled ? '1' : '0'}">${enabled ? 'Pause' : 'Resume'}</button>
                <button type="button" class="btn btn-warn" data-cron-archive="${esc(job.id)}">Archive</button>
            </div>`;
        return `
            <article class="generation-card cron-job-card">
                <div class="card-head" style="margin-bottom:4px">
                    <strong>${esc(job.script || '(unnamed script)')}</strong>
                    <span class="port-tag" style="color:${stateColor}">${esc(stateLabel)} · ${esc(fmtInterval(job.every_seconds))}</span>
                </div>
                ${job.description ? `<p class="empty-note">${esc(job.description)}</p>` : ''}
                <div class="activity-meta">Conv #${esc(job.conv_id)} · Runs ${esc(job.run_count ?? 0)} · Skips ${esc(job.skip_count ?? 0)} · Last: ${esc(lastAt)}${enabled ? ` · Next: ${esc(nextAt)}` : ''}</div>
                <div class="activity-path">${esc(job.workspace || '')}</div>
                ${details ? `<details class="cron-detail" style="margin-top:8px"><summary>Last run output / error</summary><pre>${esc(details)}</pre></details>` : ''}
                ${actions}
            </article>`;
    }

    async function loadCronJobs() {
        const list = document.getElementById('cron-jobs-list');
        const status = document.getElementById('cron-jobs-status');
        const count = document.getElementById('cron-jobs-count');
        if (!list || !status || cronLoading) return;
        cronLoading = true;
        const includeArchived = !!document.getElementById('cron-show-archived')?.checked;
        try {
            const response = await fetch(`/api/cron-proxy?include_archived=${includeArchived ? 'true' : 'false'}`, { cache: 'no-store' });
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || data.detail || `HTTP ${response.status}`);
            const jobs = Array.isArray(data) ? data : [];
            if (count) count.textContent = jobs.length ? `(${jobs.length})` : '';
            status.textContent = jobs.length ? '' : 'No scheduled jobs.';
            list.innerHTML = jobs.map(renderCronJob).join('');
        } catch (error) {
            if (count) count.textContent = '';
            status.textContent = `Scheduled jobs unavailable: ${error.message || error}`;
            list.innerHTML = '';
        } finally {
            cronLoading = false;
        }
    }

    async function toggleCronHelp() {
        const box = document.getElementById('cron-help-box');
        if (!box) return;
        if (!box.hidden) {
            box.hidden = true;
            return;
        }
        box.hidden = false;
        box.innerHTML = '<span class="empty-note">Loading cron specification…</span>';
        try {
            const response = await fetch('/api/cron-help-proxy', { cache: 'no-store' });
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
            box.innerHTML = `<pre class="server-out" style="display:block;max-height:240px">${esc(JSON.stringify(data, null, 2))}</pre>`;
        } catch (error) {
            box.innerHTML = `<span class="empty-note">Help unavailable: ${esc(error.message || error)}</span>`;
        }
    }

    function mountCronCard() {
        const activity = document.getElementById('view-activity');
        if (!activity || document.getElementById('cron-jobs-card')) return;
        const card = document.createElement('div');
        card.className = 'card';
        card.id = 'cron-jobs-card';
        card.innerHTML = `
            <div class="card-head">
                <h2>Scheduled jobs <span id="cron-jobs-count" class="count"></span></h2>
                <div class="head-actions">
                    <label class="check-inline"><input type="checkbox" id="cron-show-archived"><span>Show archived</span></label>
                    <button type="button" class="btn btn-ghost" id="btn-cron-help">Help</button>
                    <button type="button" class="btn btn-ghost" id="btn-cron-refresh">↻ Refresh</button>
                </div>
            </div>
            <p class="empty-note">Workspace interval jobs managed by Main Loom. Pause, resume, or archive active schedules.</p>
            <div id="cron-help-box" class="cron-help-box" hidden></div>
            <div id="cron-jobs-status" class="empty-note" role="status">No scheduled jobs.</div>
            <div id="cron-jobs-list"></div>`;
        activity.appendChild(card);

        document.getElementById('btn-cron-refresh')?.addEventListener('click', loadCronJobs);
        document.getElementById('btn-cron-help')?.addEventListener('click', toggleCronHelp);
        document.getElementById('cron-show-archived')?.addEventListener('change', loadCronJobs);
        card.addEventListener('click', async event => {
            const toggleBtn = event.target.closest('[data-cron-toggle]');
            if (toggleBtn) {
                const jobId = toggleBtn.dataset.cronToggle;
                const enabled = toggleBtn.dataset.enabled !== '1';
                toggleBtn.disabled = true;
                try {
                    const response = await fetch(`/api/cron-proxy/${encodeURIComponent(jobId)}`, {
                        method: 'PUT',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ enabled }),
                    });
                    if (!response.ok) throw new Error(`HTTP ${response.status}`);
                    await loadCronJobs();
                } catch (error) {
                    showToast(`Cron update failed: ${error.message || error}`);
                    toggleBtn.disabled = false;
                }
                return;
            }
            const archiveBtn = event.target.closest('[data-cron-archive]');
            if (archiveBtn) {
                const jobId = archiveBtn.dataset.cronArchive;
                if (!await confirmDialog('Archive and disable this scheduled job?', 'Archive Scheduled Job')) return;
                archiveBtn.disabled = true;
                try {
                    const response = await fetch(`/api/cron-proxy/${encodeURIComponent(jobId)}`, { method: 'DELETE' });
                    if (!response.ok) throw new Error(`HTTP ${response.status}`);
                    await loadCronJobs();
                } catch (error) {
                    showToast(`Cron archive failed: ${error.message || error}`);
                    archiveBtn.disabled = false;
                }
            }
        });
        window.loadCronJobs = loadCronJobs;
    }

    // ── Extensions: Optional FacultyOps Classroom Services ──
    let classroomLoading = false;

    function normalizeClassroomEntries(data) {
        if (!data || typeof data !== 'object') return [];
        const source = (data.services && typeof data.services === 'object' ? data.services
            : (data.features && typeof data.features === 'object' ? data.features : data));
        const rows = [];
        for (const key of ['labs', 'radis', 'raids']) {
            if (source[key] && typeof source[key] === 'object') {
                rows.push({ feature: key, ...source[key] });
            }
        }
        return rows;
    }

    async function runClassroomAction(feature, action, button) {
        if (action === 'shutdown' && !await confirmDialog(`Shut down classroom service "${feature}"?`, 'Classroom Service')) {
            return;
        }
        const out = document.getElementById('out-classroom');
        if (button) button.disabled = true;
        if (out) {
            out.hidden = false;
            out.classList.remove('error');
            out.textContent = `Running ${feature} ${action}…`;
        }
        try {
            const response = await fetch(`/tools/classroom-services/${encodeURIComponent(feature)}/${encodeURIComponent(action)}`, {
                method: 'POST',
            });
            const data = await response.json();
            if (out) {
                out.textContent = JSON.stringify(data, null, 2);
                out.classList.toggle('error', !response.ok);
            }
            await loadClassroomServices();
        } catch (error) {
            if (out) {
                out.textContent = `Classroom action failed: ${error.message || error}`;
                out.classList.add('error');
            }
        } finally {
            if (button) button.disabled = false;
        }
    }

    async function loadClassroomServices() {
        const list = document.getElementById('classroom-services-list');
        const status = document.getElementById('classroom-services-status');
        if (!list || !status || classroomLoading) return;
        classroomLoading = true;
        try {
            const response = await fetch('/tools/classroom-services', { cache: 'no-store' });
            const data = await response.json();
            if (!response.ok) {
                list.innerHTML = '';
                status.textContent = response.status === 409
                    ? 'Optional FacultyOps classroom controller not configured on this host.'
                    : (data.error || `Classroom status unavailable (HTTP ${response.status}).`);
                return;
            }
            const rows = normalizeClassroomEntries(data);
            if (!rows.length) {
                list.innerHTML = '';
                status.textContent = data.fixture ? 'Classroom controller online (no active service blocks reported).' : 'Optional FacultyOps classroom controller not configured on this host.';
                return;
            }
            status.textContent = '';
            list.innerHTML = rows.map(row => {
                const state = row.status || (row.running ? 'running' : 'stopped');
                const detail = [row.url || '', row.detail || ''].filter(Boolean).join(' · ');
                return `
                    <article class="extension-card">
                        <div class="card-head" style="margin-bottom:6px">
                            <h3>${esc(row.feature.toUpperCase())}</h3>
                            <span class="port-tag">${esc(state)}</span>
                        </div>
                        ${detail ? `<div class="extension-meta">${esc(detail)}</div>` : ''}
                        <div class="action-row" style="margin-top:10px">
                            <button type="button" class="btn btn-green" data-classroom-feature="${esc(row.feature)}" data-classroom-action="launch">Launch</button>
                            <button type="button" class="btn btn-cyan" data-classroom-feature="${esc(row.feature)}" data-classroom-action="restart">Restart</button>
                            <button type="button" class="btn btn-warn" data-classroom-feature="${esc(row.feature)}" data-classroom-action="shutdown">Shutdown</button>
                        </div>
                    </article>`;
            }).join('');
        } catch {
            list.innerHTML = '';
            status.textContent = 'Optional FacultyOps classroom controller not configured on this host.';
        } finally {
            classroomLoading = false;
        }
    }

    function mountClassroomCard() {
        const extensions = document.getElementById('view-extensions');
        if (!extensions || document.getElementById('classroom-services-card')) return;
        const card = document.createElement('div');
        card.className = 'card';
        card.id = 'classroom-services-card';
        card.innerHTML = `
            <div class="card-head">
                <h2>Classroom services <span class="port-tag">FacultyOps</span></h2>
                <button type="button" class="btn btn-ghost" id="btn-classroom-refresh">↻ Refresh</button>
            </div>
            <p class="empty-note">Optional host FacultyOps classroom stack (<code>labs</code>, <code>radis</code>, <code>raids</code>).</p>
            <div id="classroom-services-status" class="empty-note" role="status">Optional FacultyOps classroom controller not configured on this host.</div>
            <div id="classroom-services-list" class="classroom-grid"></div>
            <pre class="server-out" id="out-classroom" hidden></pre>`;
        extensions.appendChild(card);
        document.getElementById('btn-classroom-refresh')?.addEventListener('click', loadClassroomServices);
        card.addEventListener('click', event => {
            const btn = event.target.closest('[data-classroom-feature]');
            if (!btn) return;
            runClassroomAction(btn.dataset.classroomFeature, btn.dataset.classroomAction, btn);
        });
        window.loadClassroomServices = loadClassroomServices;
    }

    mountDiagnosticsTools();
    mountCronCard();
    mountClassroomCard();
})();
