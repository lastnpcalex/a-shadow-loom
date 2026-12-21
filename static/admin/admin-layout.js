// Move existing panels intact so their controls and state keep their owners.
(() => {
    const overview = document.getElementById('view-overview');
    const settings = document.getElementById('view-settings');
    const nav = document.getElementById('nav');
    function view(name, label, icon) {
        const section = document.createElement('section');
        section.id = `view-${name}`; section.className = 'view';
        overview.parentNode.appendChild(section);
        const button = document.createElement('button');
        button.className = 'nav-item'; button.dataset.view = name;
        button.innerHTML = `<span class="nav-icon">${icon}</span><span class="nav-label">${label}</span>`;
        nav.insertBefore(button, nav.querySelector('[data-view="guide"]'));
        return section;
    }
    const quotas = view('quotas', 'Quotas', '<svg class="loom-nav-icon" viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="1.35" fill="currentColor" stroke="none"/><path d="M8 4.4A3.6 3.6 0 1 1 4.6 9.3M8 2A6 6 0 1 1 2.2 9.7"/></svg>');
    const diagnostics = view('diagnostics', 'Diagnostics', '<svg class="loom-nav-icon" viewBox="0 0 16 16" aria-hidden="true"><circle cx="7" cy="7" r="4.5"/><path d="m10.3 10.3 3.3 3.3"/><path d="M5.2 8.8c.2-2.1 1.6-3.5 3.6-3.7-.2 2-1.5 3.4-3.6 3.7Z"/></svg>');
    const orNav = nav.querySelector('[data-view="openrouter"]');
    const orLabel = orNav?.querySelector('.nav-label');
    if (orLabel) orLabel.textContent = 'Models & OR';
    if (orNav) orNav.title = 'Models & OpenRouter';
    const navOrder = [
        { section: 'Operations', views: ['overview', 'activity', 'quotas', 'usage'] },
        { section: 'Models & Services', views: ['openrouter', 'extensions', 'secrets', 'backups'] },
        { section: 'System', views: ['diagnostics', 'settings', 'guide'] },
    ];
    const itemsByView = new Map(
        Array.from(nav.querySelectorAll('.nav-item')).map(button => [button.dataset.view, button])
    );
    nav.replaceChildren();
    for (const group of navOrder) {
        const heading = document.createElement('div');
        heading.className = 'nav-section-label';
        heading.setAttribute('aria-hidden', 'true');
        heading.textContent = group.section;
        nav.appendChild(heading);
        for (const viewName of group.views) {
            const button = itemsByView.get(viewName);
            if (button) nav.appendChild(button);
            itemsByView.delete(viewName);
        }
    }
    for (const button of itemsByView.values()) nav.appendChild(button);

    function move(id, target) { target.appendChild(document.getElementById(id).closest('.card')); }
    const openrouterView = document.getElementById('view-openrouter');
    const subagentOrderCard = document.getElementById('subagent-order-card');
    if (openrouterView && subagentOrderCard) openrouterView.prepend(subagentOrderCard);
    move('provider-usage-monitor', quotas);
    move('openrouter-monitor', quotas);
    move('media-usage-monitor', quotas);
    move('db-folder', settings);
    move('devices-card', settings);
    settings.appendChild(document.getElementById('visual-form').closest('.card'));
    move('acceptance-monitor', diagnostics);
    move('specs-panel', diagnostics);
    const legacy = document.createElement('details');
    legacy.className = 'card legacy-services';
    legacy.innerHTML = '<summary>Legacy standalone Dream Engine</summary><p class="empty-note">Retired launch path. Supported Dream workflows run through Claude Code, Goose or Weave.</p>';
    legacy.appendChild(document.querySelector('[data-server="dream"]'));
    diagnostics.appendChild(legacy);
    const health = document.createElement('div');
    health.className = 'card';
    health.innerHTML = '<div class="card-head"><h2>Service reachability</h2><button class="btn btn-ghost" onclick="setView(\'diagnostics\')">Diagnostics</button></div><p class="empty-note">Port probes show reachable services, not model readiness. Optional services can remain offline.</p><div id="service-health" class="health-grid" role="status">Waiting for port probes\u2026</div>';
    overview.prepend(health);
    const terminal = document.createElement('div');
    terminal.className = 'card';
    terminal.id = 'terminal-card';
    terminal.innerHTML = '<div class="card-head"><h2>Web terminal (ttyd)</h2><button class="btn btn-ghost" id="terminal-check">Check status</button></div><p id="terminal-status" class="empty-note" role="status">Check installation and listener status. An online listener does not verify interactive terminal usability.</p>';
    diagnostics.insertBefore(terminal, legacy);
    window.loadTerminalStatus = async () => {
        const output = document.getElementById('terminal-status');
        try {
            const response = await fetch('/api/ttyd-status', {cache: 'no-store'});
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            const data = await response.json();
            output.textContent = `Executable: ${data.exe ? 'found' : 'not found'} \u00b7 Listener: ${data.running ? 'online' : 'offline'} \u00b7 Host: ${data.host ?? 'unknown'}:${data.port ?? '?'} \u00b7 TLS: ${data.ssl ? 'on' : 'off'} \u00b7 Authentication: ${data.auth ? 'on' : 'off'}. Interactive usability has not been verified.`;
        } catch (error) { output.textContent = `Terminal status unavailable: ${error.message}`; }
    };
    document.getElementById('terminal-check').addEventListener('click', window.loadTerminalStatus);
    nav.querySelectorAll('.nav-item').forEach(button => {
        const label = button.querySelector('.nav-label').textContent;
        button.setAttribute('aria-label', label);
        if (!button.title) button.title = label;
    });
    window.syncAdminViewIcon = viewName => {
        const host = document.getElementById('view-title-icon');
        if (!host) return;
        const icon = nav.querySelector(`.nav-item[data-view="${viewName}"] .nav-icon`);
        host.innerHTML = icon ? icon.innerHTML : '';
    };
    window.syncAdminViewIcon('overview');
})();
