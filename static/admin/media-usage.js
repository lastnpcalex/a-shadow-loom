// Both usage panels render the media key from their existing OpenRouter fetch.
(() => {
    const panel = document.getElementById('media-usage-monitor');
    if (!panel) return;
    const content = panel.querySelector('.media-usage-content');
    const status = panel.querySelector('[role="status"]');
    const number = value => Number.isFinite(value) ? value : null;
    const currency = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD', maximumFractionDigits: 4});
    const money = value => value === null ? 'Unavailable' : currency.format(value);
    const periods = [['daily', 'Daily'], ['weekly', 'Weekly'], ['monthly', 'Monthly']];
    const budgetScales = new Map([
        ['weekly', {segments: 7, hint: 'One segment is one day’s share of the weekly budget (about 14.3%).'}],
        ['monthly', {segments: 4, hint: 'One segment is a weekly pacing target of 25% of the monthly budget.'}],
    ]);

    function reset(period, localBudget, now) {
        const y = now.getUTCFullYear(), m = now.getUTCMonth(), d = now.getUTCDate();
        const month = Date.UTC(y, m + 1, 1);
        const monday = Date.UTC(y, m, d + 8 - (now.getUTCDay() || 7));
        const next = period === 'daily' ? Date.UTC(y, m, d + 1)
            : period === 'weekly' ? (localBudget ? Math.min(month, monday) : monday) : month;
        return `Resets ${new Date(next).toLocaleString([], {month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'})}`;
    }

    function element(tag, className, text) {
        const node = document.createElement(tag);
        node.className = className;
        node.textContent = text;
        return node;
    }

    function budget(card, label, cap, remaining, period, localBudget = true) {
        const balance = remaining === null ? 'Balance unavailable'
            : remaining < 0 ? `${money(-remaining)} over` : `${money(remaining)} left`;
        const percent = remaining === null ? null : cap === 0 ? 100 : Math.max(0, (cap - remaining) / cap * 100);
        const usedText = percent === null ? '' : `${percent.toFixed(1)}% used`;
        const readout = [`${label} ${money(cap)}`, balance, usedText].filter(Boolean).join(' · ');
        card.append(element('small', 'media-usage-budget', readout));
        if (percent === null) return;
        const clamped = Math.min(100, percent);
        const meter = document.createElement('progress');
        meter.max = 100;
        meter.value = clamped;
        meter.setAttribute('aria-label', label);
        meter.setAttribute('aria-valuetext', `${usedText}, ${balance}`);
        const scale = budgetScales.get(period);
        if (scale) {
            meter.classList.add('quota-segmented');
            meter.style.setProperty('--quota-segments', scale.segments);
            meter.title = scale.hint;
        }
        if (percent >= 90) card.classList.add('critical');
        else if (percent >= 80) card.classList.add('nearing');
        card.append(meter);
        const periodWin = window.quotaBurnOverlay?.periodWindow(period, localBudget);
        const overlay = window.quotaBurnOverlay?.element(clamped, periodWin?.elapsed, scale ? scale.segments : 0, {period, clipToMonth: localBudget});
        if (overlay) card.append(overlay);
    }

    function render(key, limits) {
        const now = new Date();
        const monthly = number(key.usage_monthly);
        const grid = element('div', 'media-usage-periods', '');
        for (const [period, label] of periods) {
            const reported = number(key[`usage_${period}`]);
            const used = period === 'weekly' && reported !== null && monthly !== null
                ? Math.min(reported, monthly) : reported;
            const cap = number(limits?.[`${period}_limit_usd`]);
            const card = element('div', 'quota-provider media-usage-period', '');
            card.dataset.mediaPeriod = period;
            card.append(element('h3', '', label), element('div', 'media-usage-spend', money(used)));
            if (cap > 0) {
                const hasSpend = used !== null && (period !== 'weekly' || monthly !== null);
                budget(card, `${label} Loom budget`, cap, hasSpend ? cap - used : null, period, true);
            }
            card.append(element('small', 'media-usage-reset', reset(period, true, now)));
            grid.append(card);
        }

        const keyCap = element('div', 'quota-provider media-usage-key-cap', '');
        const cap = number(key.limit);
        const label = 'OpenRouter media key cap';
        if (cap === null) {
            keyCap.append(element('small', 'media-usage-budget', key.limit === null
                ? 'OpenRouter media key has no spending cap.' : 'OpenRouter media key cap unavailable.'));
        } else {
            const period = key.limit_reset;
            budget(keyCap, label, cap, number(key.limit_remaining), period, false);
            const timing = periods.some(([value]) => value === period) ? reset(period, false, now)
                : period === null ? 'No scheduled reset' : 'Reset unavailable';
            keyCap.append(element('small', 'media-usage-reset', timing + (key.include_byok_in_limit ? ' · Includes BYOK' : '')));
        }
        content.replaceChildren(grid, keyCap);
    }

    window.renderMediaUsage = snapshot => {
        if (snapshot && snapshot.media_key_configured !== true) {
            panel.hidden = panel.hasAttribute('data-hide-unconfigured');
            panel.classList.remove('stale');
            content.replaceChildren();
            status.textContent = 'No OpenRouter media key configured.';
            return;
        }
        const key = snapshot?.media_key;
        const current = key && !snapshot.media_key_error && typeof key === 'object' && !Array.isArray(key);
        panel.hidden = false;
        panel.classList.toggle('stale', !current);
        if (current) {
            render(key, snapshot.media_limits);
            status.textContent = `Updated ${new Date().toLocaleTimeString()}.`;
        } else {
            status.textContent = content.childElementCount
                ? 'Media usage unavailable. Showing the last known values.' : 'Media usage unavailable. Refresh to retry.';
        }
    };
})();
