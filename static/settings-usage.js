// Read-only account spending. No keys, provisioning or provider settings here.
(() => {
    let loading = false;
    let lastAttempt = 0;
    const status = document.getElementById('settings-openrouter-status');
    const money = value => typeof value === 'number' && Number.isFinite(value) ? `$${value.toFixed(2)}` : 'Unavailable';
    // Windows reset at 00:00 UTC: daily each day, monthly on the 1st, and EXO's
    // weekly window on Monday or the 1st, whichever comes first.
    function resetText(period) {
        const now = new Date(), y = now.getUTCFullYear(), m = now.getUTCMonth(), d = now.getUTCDate();
        const month = Date.UTC(y, m + 1, 1);
        const next = new Date(period === 'daily' ? Date.UTC(y, m, d + 1)
            : period === 'weekly' ? Math.min(month, Date.UTC(y, m, d + (8 - (now.getUTCDay() || 7))))
            : month);
        let minutes = Math.max(1, Math.ceil((next - now) / 60000));
        const days = Math.floor(minutes / 1440), hours = Math.floor(minutes % 1440 / 60);
        minutes %= 60;
        const span = days ? `${days}d ${hours}h` : hours ? `${hours}h ${minutes}m` : `${minutes}m`;
        return `Resets in ${span} · ${next.toLocaleString([], {weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'})}`;
    }
    setInterval(() => {
        if (document.hidden) return;
        document.querySelectorAll('#settings-openrouter-periods .openrouter-reset').forEach(el => { el.textContent = resetText(el.dataset.resetPeriod); });
        window.quotaBurnOverlay?.tick();
    }, 60000);
    async function refresh(force = false) {
        if (loading || (!force && Date.now() - lastAttempt < 60000)) return;
        loading = true; lastAttempt = Date.now();
        const button = document.getElementById('btn-settings-openrouter-refresh');
        button.disabled = true; status.textContent = 'Checking OpenRouter spending…';
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), 30000);
        try {
            const response = await fetch('/api/openrouter/usage', {cache: 'no-store', signal: controller.signal});
            if (!response.ok) throw new Error('Usage unavailable');
            const data = await response.json();
            if (typeof data.api_key_configured !== 'boolean') throw new Error('Usage unavailable');
            window.renderMediaUsage(data);
            const key = data.current_key || {};
            const periods = document.getElementById('settings-openrouter-periods');
            periods.replaceChildren();
            for (const [period, label] of [['daily', 'Daily'], ['weekly', 'Weekly'], ['monthly', 'Monthly']]) {
                const card = document.createElement('section'); card.className = 'quota-provider';
                const heading = document.createElement('h3'); heading.textContent = label;
                heading.title = period === 'daily'
                    ? 'Resets daily at 00:00 UTC (5:00 PM PDT / 4:00 PM PST)'
                    : period === 'weekly' ? 'Resets Mondays and on the 1st at 00:00 UTC' : 'Resets monthly at 00:00 UTC';
                const spend = document.createElement('p'); spend.textContent = `${money(key[`usage_${period}`])} used`;
                const providerCap = key.limit_reset === period && typeof key.limit === 'number';
                const budget = data.limits?.[`${period}_limit_usd`];
                const localBudget = Number.isFinite(budget) && budget > 0;
                const useKeyCap = providerCap && !localBudget;
                const cap = localBudget ? budget : useKeyCap ? key.limit : null;
                const limit = document.createElement('small');
                limit.textContent = Number.isFinite(cap) && (useKeyCap || cap > 0)
                    ? `${useKeyCap ? 'Key cap' : 'EXO budget'}: ${money(cap)}` : 'No period budget reported';
                const used = key[`usage_${period}`];
                const remaining = useKeyCap ? key.limit_remaining : typeof cap === 'number' && cap > 0 && typeof used === 'number' ? cap - used : null;
                const left = document.createElement('small');
                left.textContent = typeof remaining === 'number' ? `${money(remaining)} remaining` : 'Remaining unavailable';
                const reset = document.createElement('small'); reset.className = 'openrouter-reset'; reset.dataset.resetPeriod = period;
                reset.textContent = resetText(period);
                card.append(heading, spend, limit, left, reset); periods.appendChild(card);
                if (localBudget && providerCap) {
                    const provider = document.createElement('small');
                    provider.textContent = `OpenRouter key cap: ${money(key.limit)}; ${money(key.limit_remaining)} remaining`;
                    card.appendChild(provider);
                }
                if (Number.isFinite(cap) && cap > 0 && Number.isFinite(used) && used >= 0) {
                    const consumed = useKeyCap && Number.isFinite(remaining) ? cap - remaining : used;
                    const percent = Math.min(100, Math.max(0, consumed / cap * 100));
                    card.classList.toggle('nearing', percent >= 80 && percent < 90);
                    card.classList.toggle('critical', percent >= 90);
                    const bar = document.createElement('progress');
                    bar.max = 100; bar.value = percent;
                    bar.setAttribute('aria-label', `OpenRouter ${label} budget usage`);
                    bar.setAttribute('aria-valuetext', `${percent.toFixed(1)}% used, ${(100 - percent).toFixed(1)}% remaining`);
                    if (period !== 'daily') {
                        bar.classList.add('quota-segmented');
                        bar.style.setProperty('--quota-segments', period === 'weekly' ? '7' : '4');
                        bar.title = period === 'weekly'
                            ? 'One segment is one day’s share of the weekly budget (about 14.3%).'
                            : 'One segment is a weekly pacing target of 25% of the monthly budget.';
                    }
                    card.appendChild(bar);
                    const segments = period === 'weekly' ? 7 : period === 'monthly' ? 4 : 0;
                    const periodWin = window.quotaBurnOverlay?.periodWindow(period, !useKeyCap);
                    const overlay = window.quotaBurnOverlay?.element(percent, periodWin?.elapsed, segments, {period, clipToMonth: !useKeyCap});
                    if (overlay) card.appendChild(overlay);
                }
                if (typeof key[`byok_usage_${period}`] === 'number' && key[`byok_usage_${period}`] > 0) {
                    const byok = document.createElement('small'); byok.textContent = `BYOK: ${money(key[`byok_usage_${period}`])} (separate)`;
                    card.appendChild(byok);
                }
            }
            status.textContent = !data.api_key_configured ? 'OpenRouter is not configured. Provider configuration is in Admin.'
                : !data.current_key ? 'OpenRouter spending unavailable. Refresh to retry.'
                : `Updated ${new Date().toLocaleTimeString()}. Key remaining: ${money(key.limit_remaining)}.`;
            const account = data.account || {};
            document.getElementById('settings-openrouter-account').textContent = typeof account.total_credits === 'number' && typeof account.total_usage === 'number'
                ? `Account credits remaining: ${money(account.total_credits - account.total_usage)}` : '';
        } catch (_) {
            window.renderMediaUsage(null);
            status.textContent = 'OpenRouter usage unavailable; previous observations retained. Refresh to retry.';
        } finally { clearTimeout(timer); loading = false; button.disabled = false; }
    }
    window.loadSettingsOpenRouterUsage = refresh;
    document.getElementById('btn-settings-openrouter-refresh').addEventListener('click', () => refresh(true));
})();
