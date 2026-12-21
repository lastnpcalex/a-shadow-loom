/* Studio element picker: hover preview and a wider color-part map.

   Studio's own pick mode only maps a handful of selectors and falls back to
   "accent" for every button, so the notification bell, subagent badges and
   panel backgrounds all resolve to the wrong part. This companion listens in
   the capture phase (before Studio's own document handler), previews the
   candidate under the cursor, and maps the rest of the chrome. */
(() => {
    'use strict';
    const PART_NAMES = {
        base: 'Background', surface: 'Card surfaces', controls: 'Controls / dropdowns',
        text: 'Primary text', muted: 'Secondary text', accent: 'UI accent',
        border: 'Borders', braille: 'Braille', loader: 'Braille loading',
        spinner: 'Loom', clotho: 'Clotho',
        subagent: 'Subagents', favicon: 'Tab spinner', telemetry: 'Telemetry',
        request: 'Requested model', verified: 'Verified model',
        configured: 'Configured model', success: 'Success', warning: 'Warnings',
        error: 'Errors',
    };
    // Ordered most specific first; the first selector with an ancestor match wins.
    const TARGETS = [
        ['#notif-bell.notif-urgent', 'warning', 'Urgent notification'],
        ['#notif-bell.notif-running', 'accent', 'Running notification'],
        ['#notif-bell, .notif-bell-icon, #notif-badge', 'muted', 'Notification icon'],
        ['.agent-dock-completed', 'success', 'Completed agents'],
        ['.agent-manager-toggle, .agent-manager-count, .agent-dock-attention',
         'subagent', 'Subagent control'],
        ['.agent-dock-failed', 'error', 'Subagent failure'],
        ['.model-attestation-requested', 'request', 'Requested model'],
        ['.model-attestation-verified', 'verified', 'Verified model'],
        ['.model-attestation-configured', 'configured', 'Configured model'],
        ['.gen-stats, .message-telemetry, .message-telemetry-panel', 'telemetry', 'Telemetry'],
        ['.studio-braille-spinner, .loading-blackhole, .studio-blackhole',
         'loader', 'Braille loading'],
        ['.clotho-spinner, .stream-waiting-anim, .studio-working[data-studio-animation="clotho"]',
         'clotho', 'Clotho'],
        ['.loom-anim, .looming-phase, .studio-working[data-studio-animation="loom"]',
         'spinner', 'Loom'],
        ['.perm-allowed, .tool-succeeded, .text-success', 'success', 'Success'],
        ['.perm-denied, .tool-errored, .message-error, .text-danger', 'error', 'Error'],
        ['.notif-perm-risk, .notif-plan, .approval-needed', 'warning', 'Warning'],
        ['input, textarea, select, .form-select, .permission-feedback-input', 'controls', 'Controls'],
        ['.message-content, .message-role, .markdown-body, #conv-title', 'text', 'Primary text'],
        ['.message-time, .notif-time, .workspace-item small, .hint, .muted', 'muted', 'Secondary text'],
        ['.message, .tool-block, .notif-item, .agent-run-card, .state-card, .ask-question-block',
         'surface', 'Card surface'],
        ['button, a, .workspace-item', 'accent', 'Accent'],
        ['#workspace-left, #app-header, #header-left, #header-right, #notif-dropdown, '
         + '#agent-manager-panel, #workspace-agents-pane', 'surface', 'Panel surface'],
        ['hr, .divider, .compact-marker', 'border', 'Border'],
        ['#messages-container, #chat-container, #chat-workspace-body, #view-chat, '
         + '#blackhole-container, #studio-braille-canvas, #studio-braille-bh-canvas, #app, body, html', 'base', 'Background'],
    ];
    const CSS = `
#studio-pick-hint { position: fixed; z-index: 10002; display: none; align-items: center; gap: 6px;
    max-width: 280px; padding: 4px 8px; border: 1px solid var(--accent); border-radius: 6px;
    pointer-events: none; background: var(--bg-secondary); color: var(--text-primary);
    font: 11px/1.35 var(--font-main, sans-serif); box-shadow: 0 4px 14px rgba(0, 0, 0, .45); }
#studio-pick-hint[data-show="1"] { display: flex; }
#studio-pick-hint .studio-pick-swatch { flex: none; width: 10px; height: 10px; border-radius: 3px;
    border: 1px solid var(--border); }
#studio-pick-hint .studio-pick-part { color: var(--text-muted); }
.studio-pick-hover { outline: 2px dashed var(--accent) !important; outline-offset: 2px !important; }
body.studio-picking #app, body.studio-picking #app * { cursor: crosshair !important; }
body.studio-picking #blackhole-container { cursor: crosshair !important; }
`;
    let hint = null;
    let hintText = null;
    let hintPart = null;
    let hintSwatch = null;
    let hoverEl = null;
    let dialog = null;

    function active() {
        const box = document.querySelector('#studio-pick-element');
        return Boolean(dialog?.open && box?.checked);
    }

    function chrome(target) {
        return Boolean(target.closest?.(
            '#studio-editor, #studio-controls-toggle, #studio-pick-hint, .modal'));
    }

    function partFor(target) {
        if (!(target instanceof Element) || chrome(target)) return null;
        for (const [selector, part, label] of TARGETS) {
            const el = target.closest(selector);
            if (el) return {el, part, label};
        }
        return {el: document.body, part: 'base', label: 'Page background'};
    }

    function swatch(hit) {
        const style = getComputedStyle(hit.el);
        const prop = hit.part === 'border' ? 'borderTopColor'
            : ['base', 'surface', 'controls'].includes(hit.part) ? 'backgroundColor' : 'color';
        const value = style[prop];
        return value && value !== 'rgba(0, 0, 0, 0)' ? value : style.color;
    }

    function clearHover() {
        hoverEl?.classList.remove('studio-pick-hover');
        hoverEl = null;
        if (hint) hint.dataset.show = '0';
    }

    function showHover(hit, x, y) {
        const el = hit.part === 'base' && hit.el === document.body ? null : hit.el;
        if (hoverEl !== el) {
            hoverEl?.classList.remove('studio-pick-hover');
            hoverEl = el;
            hoverEl?.classList.add('studio-pick-hover');
        }
        hintText.textContent = hit.label || PART_NAMES[hit.part] || hit.part;
        hintPart.textContent = PART_NAMES[hit.part] || hit.part;
        hintSwatch.style.background = swatch(hit);
        hint.dataset.show = '1';
        const width = hint.offsetWidth || 200;
        const left = Math.min(window.innerWidth - width - 8, x + 16);
        const top = Math.min(window.innerHeight - 34, y + 18);
        hint.style.left = `${Math.max(8, left)}px`;
        hint.style.top = `${Math.max(8, top)}px`;
    }

    function syncMode() {
        document.body.classList.toggle('studio-picking', active());
        if (!active()) clearHover();
    }

    function install() {
        dialog = document.getElementById('studio-editor');
        if (!dialog || document.getElementById('studio-pick-hint')) return Boolean(dialog);
        const style = document.createElement('style');
        style.textContent = CSS;
        document.head.append(style);
        hint = document.createElement('div');
        hint.id = 'studio-pick-hint';
        hint.dataset.show = '0';
        hint.innerHTML = '<span class="studio-pick-swatch"></span>'
            + '<span class="studio-pick-label"></span><span class="studio-pick-part"></span>';
        hintText = hint.querySelector('.studio-pick-label');
        hintPart = hint.querySelector('.studio-pick-part');
        hintSwatch = hint.querySelector('.studio-pick-swatch');
        document.body.append(hint);
        new MutationObserver(syncMode)
            .observe(dialog, {attributes: true, attributeFilter: ['open']});
        dialog.addEventListener('change', event => {
            if (event.target?.id === 'studio-pick-element') syncMode();
        });
        // Window capture runs before Studio's own document-capture pick handler.
        window.addEventListener('pointermove', event => {
            if (!active()) { clearHover(); return; }
            const hit = partFor(event.target);
            if (!hit) { clearHover(); return; }
            showHover(hit, event.clientX, event.clientY);
        }, true);
        window.addEventListener('pointerdown', event => {
            if (!active() || chrome(event.target)) return;
            event.preventDefault();
            event.stopImmediatePropagation();
        }, true);
        window.addEventListener('click', event => {
            if (!active() || chrome(event.target)) return;
            const hit = partFor(event.target);
            if (!hit) return;
            event.preventDefault();
            event.stopImmediatePropagation();
            const select = document.getElementById('studio-part');
            if (!select) return;
            select.value = hit.part;
            select.dispatchEvent(new Event('change', {bubbles: true}));
            document.getElementById('studio-color')?.focus();
        }, true);
        syncMode();
        window.EXOPickPart = partFor;
        return true;
    }

    if (!install()) document.addEventListener('DOMContentLoaded', install, {once: true});
})();
