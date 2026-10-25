/* A full-page presentation editor. The live conversation stays mounted underneath. */
(() => {
    'use strict';
    const panel = document.getElementById('appearance-controls');
    if (!panel || !window.EXOAppearance) return;
    const appearance = window.EXOAppearance;
    const home = document.createComment('Appearance controls return here');
    panel.before(home);
    panel.querySelector('.appearance-fields > label').classList.add('appearance-style-choice');
    const launcher = document.createElement('button');
    launcher.type = 'button';
    launcher.id = 'studio-editor-open';
    launcher.className = 'btn-primary';
    launcher.textContent = 'Open Studio editor';
    panel.append(launcher);

    const dialog = document.createElement('dialog');
    dialog.id = 'studio-editor';
    dialog.setAttribute('aria-labelledby', 'studio-editor-title');
    dialog.innerHTML = `
        <header class="studio-editor-header">
            <div><h1 id="studio-editor-title">Studio</h1><p>Choose something in the preview to change its color.</p></div>
            <div class="studio-editor-actions"><span role="status" id="studio-save-status">Saved in this browser</span>
                <button type="button" id="studio-export">Export theme</button>
                <button type="button" id="studio-import">Import theme</button>
                <input type="file" id="studio-theme-file" accept=".json,application/json" hidden>
                <button type="button" id="studio-import-apply" hidden>Apply imported theme</button>
                <button type="button" id="studio-import-cancel" hidden>Cancel preview</button>
                <button type="button" id="studio-undo">Undo</button>
                <button type="button" id="studio-reset">Reset Studio</button>
                <button type="button" id="studio-close">Close Studio</button></div>
        </header>
        <div class="studio-editor-layout">
            <section class="studio-simulation" aria-label="Interactive Loom preview">
                <div class="studio-mini-header"><strong>EX umbra Omnia</strong><span>Example space</span>
                    <button type="button" data-studio-part="favicon" aria-label="Edit active tab spinner color"><span class="studio-tab-spinner">⠋</span> Active tab spinner</button>
                    <button type="button" data-studio-part="spinner" aria-label="Edit Loom and Clotho color">Loom / Clotho color</button>
                    <button type="button" data-studio-part="warning" aria-label="Edit notification color"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9M10 21h4"/></svg> <span class="studio-notif-count">2</span></button></div>
                <div class="studio-mini-body">
                    <nav class="studio-mini-nav" aria-label="Preview branches">
                        <button type="button" data-studio-part="surface">α Main branch</button>
                        <button type="button" data-studio-part="border">β Research branch</button>
                        <button type="button" data-studio-part="base">Background</button>
                    </nav>
                    <div class="studio-mini-chat">
                        <article class="message user studio-selectable" tabindex="0" role="button" data-studio-part="surface" aria-label="Edit message surface">
                            <div class="message-role">YOU</div><p>Let's make this space feel like home.</p>
                            <button type="button" data-studio-part="muted">Today, 10:42 AM · secondary text</button>
                        </article>
                        <article class="message assistant studio-selectable" tabindex="0" role="button" data-studio-part="surface" aria-label="Edit assistant surface">
                            <div class="message-role">ASSISTANT</div>
                            <div class="studio-sample-statuses">
                                <button type="button" class="model-attestation-requested" data-studio-part="request">Requested model</button>
                                <button type="button" class="model-attestation-verified" data-studio-part="verified">✓ Verified model</button>
                                <button type="button" class="model-attestation-configured" data-studio-part="configured">Configured model</button>
                            </div>
                            <p tabindex="0" role="button" data-studio-part="text" aria-label="Edit primary text">Your ideas, branches, and tools—all in one space.</p>
                            <div class="tool-block"><div class="tool-block-header"><span class="studio-working" data-studio-animation="clotho">Clotho flourish</span> Reading notes…</div></div>
                            <div class="studio-sample-statuses">
                                <button type="button" data-studio-part="success">✓ Finished</button>
                                <button type="button" data-studio-part="warning">! Approval needed</button>
                                <button type="button" data-studio-part="error">× Retry needed</button></div>
                            <button type="button" data-studio-part="telemetry" class="gen-stats">↓256 · 12 tok/s · 0:32</button>
                            <button type="button" data-studio-part="spinner"><span class="studio-working" data-studio-animation="loom">Loom flourish</span> Looming…</button>
                        </article>
                        <div class="studio-sample-notification studio-selectable" tabindex="0" role="button" data-studio-part="surface" aria-label="Edit notification surface">
                            <strong>Notifications</strong><p>A branch has finished working.</p><span>Open branch ↗</span>
                        </div>
                        <div class="studio-mini-composer"><span>Message your space…</span><button type="button" data-studio-part="accent">Send ↑</button></div>
                        <button type="button" class="studio-background-target" data-studio-part="base">Edit background</button>
                        <button type="button" class="studio-controls-sample" data-studio-part="controls">Controls & dropdowns ▾</button>
                    </div>
                </div>
            </section>
            <aside class="studio-editor-controls" aria-label="Studio controls">
                <section class="studio-color-inspector">
                    <label for="studio-part">Editing<select id="studio-part">
                        <option value="base">Background</option><option value="surface">Card surfaces</option>
                        <option value="controls">Controls / dropdown background</option>
                        <option value="text">Primary text</option><option value="muted">Secondary text</option>
                        <option value="accent">UI accent / highlights</option><option value="border">Borders</option>
                        <option value="braille">Braille background (solid)</option><option value="spinner">Loom / Clotho flourish color</option>
                        <option value="favicon">Active tab spinner color</option>
                        <option value="telemetry">Telemetry / token stats</option><option value="request">Requested model</option>
                        <option value="verified">Verified model</option><option value="configured">Configured model</option>
                        <option value="success">Success</option><option value="warning">Notifications / warnings</option>
                        <option value="error">Errors</option></select></label>
                    <div class="color-picker-row"><input type="color" id="studio-color" aria-label="Selected element color">
                        <input type="text" id="studio-color-hex" aria-label="Selected element hex color" maxlength="7" spellcheck="false"></div>
                    <p class="hint">Loom and Clotho keep their original animations. Only their color changes.</p>
                    <p class="hint">Active tab spinner color applies while that tab is Looming. To replace the idle workspace icon, close Studio and use Settings → Appearance → Workspace tab icon.</p>
                    <p class="hint">Changes save automatically and apply to your real space.</p>
                </section>
                <details class="studio-more-controls"><summary>Palette, glass, backdrop & effects</summary><div id="studio-controls-host"></div></details>
            </aside>
        </div>`;
    document.body.append(dialog);
    const select = dialog.querySelector('#studio-part');
    const picker = dialog.querySelector('#studio-color');
    const hex = dialog.querySelector('#studio-color-hex');
    const history = [];
    let replaying = false;
    let lastFocus;
    let lastEdit = '';
    let ticker;
    let importedPreview;
    function finishImport(save) {
        if (!importedPreview) return;
        const original = importedPreview;
        const selected = appearance.snapshot();
        importedPreview = null;
        replaying = true;
        appearance.apply(original, false);
        replaying = false;
        if (save) { lastEdit = ''; appearance.apply(selected); }
        dialog.querySelector('.studio-editor-controls').inert = false;
        for (const id of ['studio-export', 'studio-import', 'studio-reset', 'studio-undo']) {
            dialog.querySelector('#' + id).disabled = false;
        }
        dialog.querySelector('#studio-import-apply').hidden = true;
        dialog.querySelector('#studio-import-cancel').hidden = true;
        dialog.querySelector('#studio-save-status').textContent = save ? 'Imported theme saved' : 'Preview canceled';
        sync();
    }
    dialog.querySelector('#studio-export').addEventListener('click', () => {
        const url = URL.createObjectURL(new Blob([JSON.stringify(appearance.exportTheme(), null, 2)], {type: 'application/json'}));
        const link = document.createElement('a');
        link.href = url;
        link.download = 'studio-theme.json';
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
    });
    const themeFile = dialog.querySelector('#studio-theme-file');
    dialog.querySelector('#studio-import').addEventListener('click', () => themeFile.click());
    themeFile.addEventListener('change', async () => {
        const file = themeFile.files[0];
        themeFile.value = '';
        if (!file) return;
        try {
            if (file.size > 128 * 1024) throw new Error('Theme files must be smaller than 128 KB.');
            const candidate = appearance.readTheme(JSON.parse(await file.text()));
            if (!dialog.open) return;
            importedPreview = appearance.snapshot();
            appearance.apply(candidate, false);
            dialog.querySelector('.studio-editor-controls').inert = true;
            for (const id of ['studio-export', 'studio-import', 'studio-reset', 'studio-undo']) {
                dialog.querySelector('#' + id).disabled = true;
            }
            dialog.querySelector('#studio-import-apply').hidden = false;
            dialog.querySelector('#studio-import-cancel').hidden = false;
            dialog.querySelector('#studio-save-status').textContent = 'Previewing imported theme — apply or cancel';
        } catch (error) {
            dialog.querySelector('#studio-save-status').textContent = error.message;
        }
    });
    dialog.querySelector('#studio-import-apply').addEventListener('click', () => finishImport(true));
    dialog.querySelector('#studio-import-cancel').addEventListener('click', () => finishImport(false));
    const fields = {controls: 'controlColor', text: 'textColor', muted: 'mutedColor', border: 'borderColor',
        success: 'successColor', warning: 'warningColor', error: 'errorColor', braille: 'brailleSolidColor',
        spinner: 'spinnerColor', favicon: 'faviconSpinnerColor', telemetry: 'telemetryColor', request: 'requestColor', verified: 'verifiedColor', configured: 'configuredColor'};
    function colorHex(value) {
        const rgb = value.match(/[\d.]+/g);
        return value.startsWith('#') ? value : rgb?.length >= 3
            ? '#' + rgb.slice(0, 3).map(v => Math.round(Number(v)).toString(16).padStart(2, '0')).join('') : '#94a3b8';
    }
    function sync() {
        const s = appearance.snapshot();
        const css = getComputedStyle(document.documentElement);
        const value = select.value === 'base' ? (s.baseColor === 'custom' ? s.customBaseColor : appearance.baseColors[s.baseColor])
            : select.value === 'surface' ? css.getPropertyValue('--studio-surface').trim()
            : select.value === 'accent' ? (s.color === 'custom' ? s.customColor : appearance.colors[s.color])
            : s[fields[select.value]];
        picker.value = colorHex(value);
        if (document.activeElement !== hex) hex.value = picker.value;
        dialog.querySelector('#studio-undo').disabled = !history.length;
        dialog.querySelectorAll('.studio-working').forEach(el => {
            const frames = window.LoomActivityFrames?.[el.dataset.studioAnimation];
            if (frames) el.textContent = frames[0];
        });
        dialog.querySelectorAll('[data-studio-part]').forEach(el => {
            el.classList.toggle('studio-selected', el.dataset.studioPart === select.value);
        });
    }
    function edit(value) {
        if (!/^#[0-9a-f]{6}$/i.test(value)) return;
        const s = appearance.snapshot();
        const part = select.value;
        const patch = part === 'base' ? {baseColor: 'custom', customBaseColor: value}
            : part === 'surface' ? {surfaceTone: 'custom', customSurfaceColor: value}
            : part === 'accent' ? {color: 'custom', customColor: value}
            : part === 'braille' ? {brailleSolidColor: value, brailleGradient: 'solid'}
            : {[fields[part]]: value, ...(part === 'border' ? {customBorders: true} : {})};
        appearance.apply({...s, ...patch});
    }
    function open() {
        if (dialog.open) return;
        lastFocus = document.activeElement;
        history.length = 0;
        lastEdit = '';
        dialog.querySelector('#studio-controls-host').append(panel);
        document.body.classList.add('studio-editing');
        dialog.showModal();
        if (!matchMedia('(prefers-reduced-motion: reduce)').matches) {
            let frame = 0;
            ticker = setInterval(() => {
                dialog.querySelector('.studio-tab-spinner').textContent = ['⠋','⠙','⠹','⠸','⠼','⠴','⠦','⠧','⠇','⠏'][frame % 10];
                if (!document.hidden) dialog.querySelectorAll('.studio-working').forEach(el => {
                    const frames = window.LoomActivityFrames?.[el.dataset.studioAnimation];
                    if (frames) el.textContent = frames[frame % frames.length];
                });
                frame++;
            }, 120);
        }
        sync();
        dialog.querySelector('#studio-close').focus();
    }
    function close() {
        finishImport(false);
        clearInterval(ticker);
        dialog.close();
        home.after(panel);
        document.body.classList.remove('studio-editing');
        lastFocus?.focus();
    }
    launcher.addEventListener('click', open);
    dialog.querySelector('#studio-close').addEventListener('click', close);
    dialog.addEventListener('cancel', event => { event.preventDefault(); close(); });
    dialog.querySelector('#studio-reset').addEventListener('click', () => {
        lastEdit = '';
        appearance.resetStudio();
    });
    dialog.querySelector('#studio-undo').addEventListener('click', () => {
        const previous = history.pop();
        if (!previous) return;
        replaying = true;
        appearance.apply(previous);
        replaying = false;
        lastEdit = '';
        sync();
    });
    select.addEventListener('change', () => { lastEdit = ''; sync(); });
    picker.addEventListener('input', () => edit(picker.value));
    hex.addEventListener('input', () => edit(hex.value));
    dialog.addEventListener('change', () => { lastEdit = ''; });
    function choose(event) {
        const target = event.target.closest('[data-studio-part]');
        if (!target) return;
        if (event.type === 'keydown' && !['Enter', ' '].includes(event.key)) return;
        if (event.type === 'keydown') event.preventDefault();
        select.value = target.dataset.studioPart;
        lastEdit = '';
        sync();
        picker.focus();
    }
    dialog.addEventListener('click', choose);
    dialog.addEventListener('keydown', choose);
    document.getElementById('appearance-theme').addEventListener('change', event => {
        if (event.target.value === 'studio') open();
    });
    document.addEventListener('loom-appearance-change', event => {
        if (!dialog.open) return;
        const {previous, settings, save} = event.detail;
        if (!replaying && !importedPreview && JSON.stringify(previous) !== JSON.stringify(settings)) {
            const field = document.activeElement?.id || 'action';
            if (lastEdit !== field) history.push(previous);
            lastEdit = field;
            if (history.length > 50) history.shift();
        }
        // Existing sliders preview on input and persist on change.
        dialog.querySelector('#studio-save-status').textContent = save ? 'Saved in this browser' : 'Previewing';
        sync();
    });
})();
