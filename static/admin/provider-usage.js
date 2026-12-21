// Shared admin quota cards and main UI warnings. All values come from telemetry.
(() => {
    const card = document.getElementById('provider-usage-monitor');
    const mainUI = !!document.getElementById('app-header');
    const banner = document.createElement('div');
    banner.id = 'provider-usage-warning';
    banner.setAttribute('role', 'status');
    banner.hidden = true;
    let dismissed = false;
    const warningText = document.createElement('span');
    const dismiss = document.createElement('button');
    dismiss.type = 'button';
    dismiss.textContent = '×';
    dismiss.setAttribute('aria-label', 'Dismiss usage warning until refresh');
    dismiss.addEventListener('click', () => { dismissed = true; banner.hidden = true; syncUsageDot(); });
    banner.append(warningText, dismiss);
    // The warning ribbon lives at the top of the Usage panel, not in the page chrome.
    function mountBanner() {
        const host = document.getElementById('usage-summary');
        if (mainUI && host && banner.parentNode !== host) host.prepend(banner);
    }
    let loading = false;
    let lastAttempt = 0;
    let snapshot = null;
    let failed = false;
    const escape = value => String(value ?? '').replace(/[&<>"']/g, ch =>
        ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));
    const numeric = value => typeof value === 'number' && Number.isFinite(value);
    const clampPercent = value => numeric(value) ? Math.min(100, Math.max(0, value)) : null;
    const quotaScales = new Map([
        [300, {segments: 5, hint: 'One segment is one hour’s share of the quota (20%).'}],
        [10080, {segments: 7, hint: 'One segment is one day’s share of the quota (about 14.3%).'}],
    ]);

    function quotaPeriodWindow(period, clipToMonth = false, now = new Date()) {
        const y = now.getUTCFullYear(), m = now.getUTCMonth(), d = now.getUTCDate();
        const monthStart = Date.UTC(y, m, 1), monthEnd = Date.UTC(y, m + 1, 1);
        let start, end;
        if (period === 'daily') {
            start = Date.UTC(y, m, d);
            end = Date.UTC(y, m, d + 1);
        } else if (period === 'weekly') {
            const dow = now.getUTCDay() || 7;
            const prevMonday = Date.UTC(y, m, d - (dow - 1));
            const nextMonday = Date.UTC(y, m, d + (8 - dow));
            start = clipToMonth ? Math.max(monthStart, prevMonday) : prevMonday;
            end = clipToMonth ? Math.min(monthEnd, nextMonday) : nextMonday;
        } else if (period === 'monthly') {
            start = monthStart;
            end = monthEnd;
        } else {
            return null;
        }
        const elapsed = end > start ? clampPercent(((now.getTime() - start) / (end - start)) * 100) : null;
        return {start, end, elapsed};
    }

    function quotaBurnMetrics(usedPercent, elapsedPercent) {
        const used = clampPercent(usedPercent);
        const elapsed = clampPercent(elapsedPercent);
        if (used === null || elapsed === null) return null;
        return {elapsed: Number(elapsed.toFixed(2)), overlap: Number(Math.max(0, used - elapsed).toFixed(2))};
    }

    function quotaBurnOverlayHtml(usedPercent, elapsedPercent, segments = 0, meta = null) {
        const overlay = quotaBurnOverlayElement(usedPercent, elapsedPercent, segments, meta);
        return overlay ? overlay.outerHTML : '';
    }

    function quotaBurnOverlayElement(usedPercent, elapsedPercent, segments = 0, meta = null) {
        const metrics = quotaBurnMetrics(usedPercent, elapsedPercent);
        if (!metrics) return null;
        const overlay = document.createElement('div');
        overlay.className = segments > 0 ? 'quota-pace-overlay quota-segmented' : 'quota-pace-overlay';
        overlay.setAttribute('aria-hidden', 'true');
        if (segments > 0) overlay.style.setProperty('--quota-segments', String(segments));
        if (meta?.period) {
            overlay.dataset.burnPeriod = meta.period;
            overlay.dataset.burnClip = meta.clipToMonth ? '1' : '0';
            overlay.dataset.burnUsed = String(clampPercent(usedPercent));
        }
        overlay.style.setProperty('--elapsed', `${metrics.elapsed}%`);
        overlay.style.setProperty('--overlap', `${metrics.overlap}%`);
        for (const cls of ['quota-pace-overlap', 'quota-pace-time', 'quota-pace-tick']) {
            const layer = document.createElement('div');
            layer.className = cls;
            overlay.append(layer);
        }
        return overlay;
    }

    function quotaBurnTick(now = new Date()) {
        document.querySelectorAll('.quota-pace-overlay[data-burn-period]').forEach(el => {
            const win = quotaPeriodWindow(el.dataset.burnPeriod, el.dataset.burnClip === '1', now);
            const metrics = quotaBurnMetrics(Number(el.dataset.burnUsed), win?.elapsed);
            if (!metrics) return;
            el.style.setProperty('--elapsed', `${metrics.elapsed}%`);
            el.style.setProperty('--overlap', `${metrics.overlap}%`);
        });
    }

    window.quotaBurnOverlay = {
        periodWindow: quotaPeriodWindow,
        metrics: quotaBurnMetrics,
        html: quotaBurnOverlayHtml,
        element: quotaBurnOverlayElement,
        tick: quotaBurnTick,
    };
    const resetDuration = seconds => {
        const totalMinutes = Math.max(1, Math.ceil(seconds / 60));
        const days = Math.floor(totalMinutes / 1440);
        const hours = Math.floor((totalMinutes % 1440) / 60);
        const minutes = totalMinutes % 60;
        return [days ? `${days}d` : '', hours ? `${hours}h` : '', minutes ? `${minutes}m` : '']
            .filter(Boolean).join(' ');
    };

    // The collapsed header has no room for the strip; the Usage icon carries a dot instead.
    function syncUsageDot() {
        document.getElementById('btn-usage')?.classList.toggle('usage-alert', mainUI && !banner.hidden);
    }

    function render() {
        mountBanner();
        if (!snapshot) {
            if (card) {
                document.getElementById('provider-usage-status').textContent = loading
                    ? 'Checking quota observations…'
                    : failed ? 'Quota monitor unavailable; check Main EXO. Refresh to retry.' : 'Usage has not been loaded.';
            }
            if (mainUI && failed) {
                warningText.textContent = 'Quota monitor unavailable; remaining capacity is unknown.';
                banner.hidden = dismissed;
                syncUsageDot();
            }
            return;
        }
        const now = Date.now() / 1000;
        const providers = Array.isArray(snapshot.providers) ? snapshot.providers : [];
        const warnings = [];
        let critical = false;
        const displayProviders = card ? providers.flatMap(provider => {
            if (provider.provider !== 'antigravity' && !/antigravity/i.test(provider.label || '')) return [provider];
            const rows = (provider.windows || []).filter(row => numeric(row.used_percent));
            const representative = matches => rows.filter(matches).sort((a, b) => {
                const expired = row => numeric(row.resets_at) && row.resets_at <= now ? 1 : 0;
                return expired(a) - expired(b) || String(a.label).localeCompare(String(b.label));
            })[0];
            if (rows.some(row => row.pool)) {
                const pools = new Map([['google', 'AGY · Gemini'], ['third_party', 'ExoGoo']]);
                for (const row of rows) {
                    if (row.pool && !pools.has(row.pool)) pools.set(row.pool, row.pool_label || row.pool);
                }
                return [...pools].map(([pool, label]) => ({
                    ...provider, label, windows: rows.filter(row => row.pool === pool),
                }));
            }
            return [
                ['AGY', representative(row => /gemini|google/i.test(row.label || ''))],
                ['ExoGoo', representative(row => /gpt[\s_-]*oss|claude/i.test(row.label || ''))],
            ].map(([label, row]) => ({...provider, label, windows: row ? [row] : [],
                note: row ? `Representative model: ${row.label}. ${provider.note || ''}`
                    : `No representative model quota available. ${provider.note || ''}`}));
        }) : providers;
        const html = displayProviders.map(provider => {
            const old = !numeric(provider.observed_at) || now - provider.observed_at > (snapshot.stale_seconds || 900);
            const stale = failed || old || provider.status !== 'ok';
            const rows = Array.isArray(provider.windows) ? provider.windows : [];
            // Keep each pool's five-hour and weekly warnings independent;
            // coalesce repeated model observations from older snapshots.
            const pools = new Map();
            const content = rows.map(row => {
                if (!numeric(row.used_percent)) return '';
                const expired = numeric(row.resets_at) && row.resets_at <= now;
                const used = Math.min(100, Math.max(0, row.used_percent));
                const displayUsed = Number(used.toFixed(1));
                const displayRemaining = Number((100 - used).toFixed(1));
                const severity = used >= 90 ? 'critical' : used >= 80 ? 'nearing' : '';
                if (!stale && !expired && severity) {
                    if (provider.provider === 'antigravity') {
                        const family = row.pool_label || (row.pool === 'google' || /gemini|google/i.test(row.label || '') ? 'Google models' : 'Non-Google models');
                        const duration = row.window_minutes === 300 ? '5-hour' : row.window_minutes === 10080 ? 'Weekly' : '';
                        const pool = [family, duration].filter(Boolean).join(' ');
                        pools.set(pool, Math.max(pools.get(pool) || 0, displayUsed));
                    } else {
                        const rowLabel = provider.provider === 'codex' ? String(row.label).replace(/^codex: /i, '') : row.label;
                        warnings.push(`${provider.label} ${rowLabel}: ${displayUsed}% used`);
                    }
                    if (severity === 'critical') critical = true;
                }
                const reset = !numeric(row.resets_at) ? 'Reset unavailable'
                    : expired ? 'Awaiting reset update'
                    : `${resetDuration(row.resets_at - now)} · ${new Date(row.resets_at * 1000).toLocaleString([], {
                        ...(row.window_minutes === 300 ? {} : {weekday: 'short'}), hour: 'numeric', minute: '2-digit'})}`;
                const label = row.pool ? (row.window_minutes === 300 ? '5-hour' : 'Weekly')
                    : provider.provider === 'codex' ? String(row.label).replace(/^codex: /i, '') : row.label;
                const scale = quotaScales.get(row.window_minutes);
                const scaleAttrs = scale
                    ? `class="quota-segmented" style="--quota-segments: ${scale.segments}" title="${scale.hint}"` : '';
                const hasTimeWindow = !stale && !expired && numeric(row.resets_at) && numeric(row.window_minutes) && row.window_minutes > 0;
                const elapsedPercent = hasTimeWindow
                    ? (1 - Math.max(0, row.resets_at - now) / (row.window_minutes * 60)) * 100
                    : null;
                const overlayHtml = quotaBurnOverlayHtml(used, elapsedPercent, scale ? scale.segments : 0);
                return `<div class="quota-window ${stale || expired ? 'stale' : severity}">
                    <strong>${escape(label)}</strong><span title="${displayRemaining}% remaining${stale || expired ? ' (last observation)' : ''}">${displayUsed}% used${stale || expired ? ' (stale)' : ''}</span>
                    <progress ${scaleAttrs} max="100" value="${used}" aria-label="${escape(provider.label + ' ' + row.label)} usage" aria-valuetext="${displayUsed}% used, ${displayRemaining}% remaining${stale || expired ? ' (last observation)' : ''}"></progress>${overlayHtml}
                    <small title="${numeric(row.resets_at) ? escape(new Date(row.resets_at * 1000).toLocaleString()) : ''}" aria-label="${escape('Reset: ' + reset)}">${escape(reset)}</small></div>`;
            }).join('');
            for (const [pool, used] of pools) {
                const label = pool === provider.label || pool.startsWith(provider.label + ' ')
                    ? pool : `${provider.label} ${pool}`;
                warnings.push(`${label}: ${used}% used`);
            }
            const status = failed ? 'Stale — connection failed' : provider.status === 'unavailable' ? 'Unavailable'
                : old || provider.status === 'stale' ? 'Stale' : 'Current';
            return `<section class="quota-provider"><h3>${escape(provider.label)} <small>${status}</small></h3>
                ${content || '<p>No quota data available.</p>'}
                <details class="quota-details"><summary>Details</summary><small>${escape(provider.note)}</small>
                ${numeric(provider.observed_at) ? `<small>Observed ${escape(new Date(provider.observed_at * 1000).toLocaleString())}</small>` : ''}</details></section>`;
        }).join('');
        if (card) {
            document.getElementById('provider-usage-cards').innerHTML = html;
            document.getElementById('provider-usage-status').textContent = loading ? 'Checking quota observations…'
                : failed ? 'Refresh failed; previous observations retained. Refresh to retry.'
                : 'Refreshes every 5m · Warnings at 80% / 90%';
            document.getElementById('provider-usage-status').classList.toggle('quota-ready', !loading && !failed);
        }
        if (mainUI) {
            const uncertain = providers.filter(p =>
                (failed || p.status !== 'ok' || !numeric(p.observed_at) || now - p.observed_at > (snapshot.stale_seconds || 900)
                    || p.windows?.some(w => numeric(w.resets_at) && w.resets_at <= now)));
            const labels = [...new Set(uncertain.map(p => p.label || p.provider || 'Unknown provider'))];
            const uncertainty = labels.length ? `Quota data unavailable or stale for ${labels.join(', ')}. Check Settings Usage for details.` : '';
            warningText.textContent = [...warnings, uncertainty].filter(Boolean).join(' · ');
            banner.classList.toggle('critical', critical);
            banner.hidden = dismissed || !warningText.textContent;
            syncUsageDot();
        }
    }

    async function refresh(force = false) {
        if (loading || document.hidden || (!force && Date.now() - lastAttempt < 60000)) return;
        if (card && !mainUI && !document.getElementById('view-quotas')?.classList.contains('active')) return;
        loading = true;
        lastAttempt = Date.now();
        const button = document.getElementById('btn-provider-usage-refresh');
        if (button) button.disabled = true;
        render();
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 30000);
        try {
            const response = await fetch('/api/provider-usage', {signal: controller.signal, cache: 'no-store'});
            if (!response.ok) throw new Error('Unavailable');
            const data = await response.json();
            if (!Array.isArray(data.providers)) throw new Error('Invalid snapshot');
            snapshot = data;
            failed = false;
        } catch (_) {
            failed = true;
            if (card) document.getElementById('provider-usage-status').textContent = 'Quota monitor unavailable; check Main EXO.';
        } finally {
            clearTimeout(timeout);
            loading = false;
            if (button) button.disabled = false;
            render();
        }
    }

    document.getElementById('btn-provider-usage-refresh')?.addEventListener('click', () => refresh(true));
    document.addEventListener('visibilitychange', () => refresh());
    window.loadProviderUsage = refresh;
    setInterval(() => { render(); refresh(); }, 60000);
    refresh();
})();
