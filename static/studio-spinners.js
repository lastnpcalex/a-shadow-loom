/* Animated spinner gallery for Studio: the real braille loading art (painted by
   the shared BrailleLoader) plus the tab and activity flourishes, each
   clickable to edit its color. Depends on: window.BrailleLoader, EXOAppearance. */
(() => {
    'use strict';
    const DIALOG_ID = 'studio-editor';
    const TAB_FRAMES = ['\u280B', '\u2819', '\u2839', '\u2838', '\u283C',
                        '\u2834', '\u2826', '\u2827', '\u2807', '\u280F'];
    const CSS = `
#studio-spinner-gallery { display: grid; gap: 10px; padding: 12px; border: 1px solid var(--border);
    border-radius: var(--radius, 8px); background: var(--bg-secondary); }
#studio-spinner-gallery .studio-spinner-head { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
#studio-spinner-gallery .studio-spinner-head strong { font-size: 13px; }
#studio-spinner-gallery .studio-spinner-head span { color: var(--text-muted); font-size: 10px;
    text-transform: uppercase; letter-spacing: .06em; }
#studio-spinner-gallery .studio-spinner-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
#studio-spinner-gallery .studio-spinner-tile { display: grid; justify-items: center; gap: 4px;
    padding: 8px 4px; background: var(--bg-tertiary); }
#studio-spinner-gallery .studio-spinner-tile[data-studio-part="loader"] { grid-column: 1 / -1; }
#studio-spinner-gallery .studio-spinner-name { font-size: 11px; color: var(--text-secondary); }
#studio-spinner-gallery .studio-braille-spinner { display: block; width: 100%; height: 120px; }
#studio-spinner-gallery .studio-spinner-tab { display: grid; place-items: center; height: 42px;
    font-family: var(--font-mono, monospace); font-size: 28px; line-height: 1; color: var(--studio-favicon-spinner); }
#studio-spinner-gallery .studio-spinner-art { display: grid; place-items: center; height: 42px;
    overflow: hidden; font-family: var(--font-mono, monospace); font-size: 6px; line-height: 1.05;
    white-space: pre; color: var(--studio-spinner); }
#studio-spinner-gallery .studio-spinner-tile[data-studio-part="clotho"] .studio-spinner-art {
    color: var(--studio-clotho-spinner); }
`;
    let tabTimer = null;
    let frame = 0;
    let stops = [];

    function settings() {
        try { return window.EXOAppearance?.snapshot?.() || {}; } catch { return {}; }
    }

    function tickTab() {
        const tab = document.querySelector('#studio-spinner-gallery .studio-spinner-tab');
        if (tab) tab.textContent = TAB_FRAMES[frame++ % TAB_FRAMES.length];
    }

    // The gallery tile and the splash sample in the inspector paint the same
    // frames from the same renderer, so neither can drift from the real
    // loading splash.
    function start() {
        if (tabTimer) return;
        tickTab();
        tabTimer = window.setInterval(tickTab, 90);
        const dialog = document.getElementById(DIALOG_ID);
        stops = [...(dialog?.querySelectorAll('.studio-braille-spinner, .studio-blackhole') || [])]
            .map(canvas => window.BrailleLoader?.attach(canvas, settings))
            .filter(Boolean);
    }

    function stop() {
        if (tabTimer) window.clearInterval(tabTimer);
        tabTimer = null;
        stops.forEach(stopLoader => stopLoader());
        stops = [];
    }

    function install() {
        const dialog = document.getElementById(DIALOG_ID);
        const host = dialog?.querySelector('.studio-color-inspector');
        if (!dialog || !host || host.querySelector('#studio-spinner-gallery')) return Boolean(host);
        if (!document.getElementById('studio-spinner-styles')) {
            const style = document.createElement('style');
            style.id = 'studio-spinner-styles';
            style.textContent = CSS;
            document.head.append(style);
        }
        const gallery = document.createElement('section');
        gallery.id = 'studio-spinner-gallery';
        gallery.setAttribute('aria-label', 'Animated spinners');
        gallery.innerHTML = `
            <div class="studio-spinner-head"><strong>Animated spinners</strong><span>Click one to edit its colors</span></div>
            <div class="studio-spinner-grid">
                <button type="button" class="studio-spinner-tile" data-studio-part="loader"
                        title="Edit the braille loading colors">
                    <canvas class="studio-braille-spinner" aria-hidden="true"></canvas>
                    <span class="studio-spinner-name">Braille loading</span>
                </button>
                <button type="button" class="studio-spinner-tile" data-studio-part="favicon"
                        title="Edit the active tab spinner color">
                    <span class="studio-spinner-tab" aria-hidden="true">${TAB_FRAMES[0]}</span>
                    <span class="studio-spinner-name">Tab spinner</span>
                </button>
                <button type="button" class="studio-spinner-tile" data-studio-part="spinner"
                        title="Edit the Loom flourish color">
                    <span class="studio-spinner-art" data-studio-animation="loom" aria-hidden="true"></span>
                    <span class="studio-spinner-name">Loom</span>
                </button>
                <button type="button" class="studio-spinner-tile" data-studio-part="clotho"
                        title="Edit the Clotho flourish color">
                    <span class="studio-spinner-art" data-studio-animation="clotho" aria-hidden="true"></span>
                    <span class="studio-spinner-name">Clotho</span>
                </button>
            </div>`;
        host.prepend(gallery);
        new MutationObserver(() => (dialog.open ? start() : stop()))
            .observe(dialog, {attributes: true, attributeFilter: ['open']});
        if (dialog.open) start();
        return true;
    }

    if (!install()) document.addEventListener('DOMContentLoaded', install, {once: true});
})();
