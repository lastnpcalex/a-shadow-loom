/* Collapsible top bar. The header can shrink to the folders diamond, workspace
 * title, right-hand icons and a bumper that re-expands the brand, breadcrumb and
 * paste controls. Phones start collapsed to leave the transcript room; a choice
 * made in this browser is remembered and overrides that default. Owns
 * #btn-header-toggle and the header-collapsed class on #app-header. */
(() => {
    'use strict';
    const header = document.getElementById('app-header');
    const bumper = document.getElementById('btn-header-toggle');
    if (!header || !bumper) return;
    const KEY = 'loom-header-collapsed';
    const narrow = window.matchMedia('(max-width: 600px)');

    function stored() {
        try { return localStorage.getItem(KEY); } catch { return null; }
    }

    function apply(collapsed) {
        // Brand, breadcrumb and paste row fold away. Focus on one of those moves to
        // the bumper; the icons, diamond and workspace title stay visible and keep focus.
        const focused = document.activeElement;
        const staysVisible = focused && (
            focused.id === 'btn-folders' ||
            focused.id === 'conv-title' ||
            focused.classList?.contains('conv-title-input')
        );
        if (collapsed && focused && !staysVisible && focused.closest('#header-left')) {
            bumper.focus();
        }
        header.classList.toggle('header-collapsed', collapsed);
        const label = collapsed ? 'Show header' : 'Hide header';
        bumper.setAttribute('aria-expanded', String(!collapsed));
        bumper.setAttribute('aria-label', label);
        bumper.title = label;
    }

    apply(stored() === null ? narrow.matches : stored() === '1');

    bumper.addEventListener('click', () => {
        const collapsed = !header.classList.contains('header-collapsed');
        try { localStorage.setItem(KEY, collapsed ? '1' : '0'); } catch { /* private mode */ }
        apply(collapsed);
    });

    // Without a saved choice, follow the screen width when it crosses the phone breakpoint.
    narrow.addEventListener('change', () => {
        if (stored() === null) apply(narrow.matches);
    });
})();
