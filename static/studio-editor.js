/* Edit appearance over the actual, unchanged chat viewport. */
(() => {
    'use strict';
    const panel = document.getElementById('appearance-controls');
    if (!panel || !window.EXOAppearance) return;
    const appearance = window.EXOAppearance;
    const STATES_KEY = 'exo-studio-states-v1';
    const home = document.createComment('Appearance controls return here');
    panel.before(home);
    panel.querySelector('.appearance-fields > label').classList.add('appearance-style-choice');
    const launcher = document.createElement('button');
    launcher.type = 'button';
    launcher.id = 'studio-editor-open';
    launcher.className = 'btn-primary';
    launcher.textContent = 'Open Studio editor';
    const reset = panel.querySelector('#appearance-reset');
    if (reset) reset.before(launcher); else panel.append(launcher);

    const dialog = document.createElement('dialog');
    dialog.id = 'studio-editor';
    dialog.setAttribute('aria-labelledby', 'studio-editor-title');
    dialog.innerHTML = `
        <header class="studio-editor-header">
            <div><h1 id="studio-editor-title">Studio <button type="button" id="studio-help" class="studio-help-button" aria-label="Open Studio walkthrough" aria-expanded="false">?</button></h1><p>Your actual chat is the live preview. Use Background only to inspect the scene alone.</p></div>
            <div class="studio-editor-actions"><span role="status" id="studio-save-status">Preview only — apply when ready</span>
                <label class="studio-preview-toggle"><input type="checkbox" id="studio-show-messages" checked aria-controls="app">Show messages</label>
                <label class="studio-preview-toggle"><input type="checkbox" id="studio-pick-element">Pick a chat element</label>
                <button type="button" id="studio-export">Export theme</button>
                <button type="button" id="studio-import">Import theme</button>
                <input type="file" id="studio-theme-file" accept=".json,application/json" hidden>
                <button type="button" id="studio-import-apply" hidden>Keep imported preview</button>
                <button type="button" id="studio-import-cancel" hidden>Cancel preview</button>
                <button type="button" id="studio-undo">Undo</button>
                <button type="button" id="studio-icon">Workspace icon</button>
                <button type="button" id="studio-reset">Reset Studio</button>
                <button type="button" id="studio-close">Close Studio</button></div>
        </header>
        <div id="studio-help-panel" class="studio-help-panel" hidden>
            <div class="studio-help-header"><strong>Studio walkthrough</strong><button type="button" id="studio-help-close" aria-label="Close Studio walkthrough">&times;</button></div>
            <ol>
                <li><strong>Edit your actual chat.</strong> The viewport, messages and composer stay in place. Hide controls to see the whole view; no sample layout stands in for your chat.</li>
                <li><strong>Pick a look or element.</strong> Use Starting look and Editing, or enable Pick a chat element to select directly without activating chat actions.</li>
                <li><strong>Nothing is saved yet.</strong> Editing changes this tab's preview only; other browsers keep the current Loom look.</li>
                <li><strong>Save state</strong> keeps a named copy in this browser. It is a library entry, not the Loom default.</li>
                <li><strong>Apply to Loom</strong> changes this Loom for every browser that opens it.</li>
                <li><strong>Copy to another Loom:</strong> export the theme here, open that Loom's Studio, import it, then Apply to Loom there.</li>
                <li><strong>Discard draft</strong> drops unsaved appearance and black-hole previews back to this Loom.</li>
                <li>Use <strong>Background only</strong> (under the panel header) to inspect the background alone. Disk speed, angles and camera settings are under <strong>Accretion disk, camera &amp; motion</strong>.</li>
            </ol>
            <p>Clotho still runs while a model is starting. The braille black hole belongs to the page/branch loading splash; it does not replace Clotho.</p>
        </div>
        <div class="studio-editor-layout">
            <section class="studio-simulation" id="studio-simulation" aria-label="Interactive Loom preview">
                <div class="studio-mini-header"><strong>EX umbra Omnia</strong><span>Sample only</span>
                    <button type="button" data-studio-part="favicon" aria-label="Edit active tab spinner color"><span class="studio-tab-spinner">⠋</span> Active tab spinner</button>
                    <button type="button" data-studio-part="spinner" aria-label="Edit Loom flourish color">Loom color</button>
                    <button type="button" data-studio-part="clotho" aria-label="Edit Clotho flourish color">Clotho color</button>
                    <button type="button" data-studio-part="subagent" aria-label="Edit subagent notification color"><span class="studio-subagent-badge">2</span> Subagents</button>
                    <button type="button" data-studio-part="warning" aria-label="Edit notification color"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9M10 21h4"/></svg> <span class="studio-notif-count">2</span></button></div>
                <div class="studio-loading-preview studio-selectable" tabindex="0" role="button" data-studio-part="loader" aria-label="Edit braille loading colors">
                    <div class="studio-loading-caption">Page / branch loading splash &middot; braille black hole</div>
                    <canvas class="studio-blackhole" aria-hidden="true"></canvas>
                    <p class="studio-loading-status">Preparing workspace&hellip; 2s</p>
                    <p class="studio-loading-detail">context 18.4k tokens &middot; provider ETA not reported</p>
                    <div class="studio-clotho-preview">
                        <span class="studio-loading-caption">Waiting for a model &middot; Clotho (unchanged)</span>
                        <span class="studio-working" data-studio-animation="clotho">Clotho</span>
                        <span class="studio-clotho-glyph" aria-hidden="true">═════ ✧ ═════</span>
                        <button type="button" data-studio-part="clotho">Clotho color</button>
                    </div>
                </div>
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
                        <button type="button" class="studio-controls-sample" data-studio-part="controls">Controls &amp; dropdowns ▾</button>
                    </div>
                </div>
            </section>
            <aside class="studio-editor-controls" aria-label="Studio controls">
                <section class="studio-state-library">
                    <div class="studio-state-library-header"><strong>Studio states</strong><span>Preview only</span></div>
                    <label for="studio-state-list">Saved states<select id="studio-state-list"><option value="">Current draft</option></select></label>
                    <div class="studio-state-save-row">
                        <input type="text" id="studio-state-name" maxlength="80" placeholder="Name this state" aria-label="Name this Studio state">
                        <button type="button" id="studio-state-save">Save state</button>
                    </div>
                    <div class="studio-state-actions">
                        <button type="button" id="studio-apply" class="btn-primary">Apply to Loom</button>
                        <button type="button" id="studio-revert">Discard draft</button>
                        <button type="button" id="studio-state-delete">Delete state</button>
                    </div>
                    <p class="hint" id="studio-state-hint">Save state keeps a browser-local copy. Apply changes this Loom only. To copy elsewhere, export here and import in the other Loom.</p>
                </section>
                <section class="studio-background-controls" aria-label="Background renderer">
                    <h2>Exoloom background</h2>
                    <label for="studio-scene-mode">Rendering<select id="studio-scene-mode">
                        <option value="" disabled>Current non-Exoloom background</option>
                        <option value="animated">Live portal renderer — editable disk and camera</option>
                        <option value="video">Video loop (30 fps)</option>
                        <option value="reference">Supplied artwork (exact)</option>
                    </select></label>
                    <button type="button" id="studio-original-scene">Restore original Exoloom scene</button>
                    <p class="hint" id="studio-renderer-hint">Live mode lets you edit the accretion disk and camera. Video and image use their recorded angle.</p>
                </section>
                <details class="studio-more-controls" id="studio-blackhole-controls" open>
                    <summary>Accretion disk, camera &amp; motion</summary>
                    <div id="studio-scene-fields"></div>
                    <div class="studio-scene-actions"><button type="button" id="studio-scene-reset">Reset black-hole defaults</button></div>
                    <p class="hint" id="studio-scene-status">Loading black-hole settings…</p>
                </details>
                <section class="studio-color-inspector">
                    <label for="studio-preset">Starting look<select id="studio-preset">
                        <option value="">Current / custom</option>
                        <option value="blackhole">Black hole</option>
                        <option value="legacy">Legacy Loom</option>
                        <option value="exoloom">Exoloom</option>
                        <option value="custom">Custom colors</option>
                        <option value="acidburnDark">Acid Burn (Dark)</option>
                        <option value="acidburnLight">Acid Burn (Light)</option>
                    </select></label>
                    <label for="studio-part">Editing<select id="studio-part">
                        <option value="base">Background</option><option value="surface">Card surfaces</option>
                        <option value="controls">Controls / dropdown background</option>
                        <option value="text">Primary text</option><option value="muted">Secondary text</option>
                        <option value="accent">UI accent / highlights</option><option value="border">Borders</option>
                        <option value="braille">Braille background (solid)</option><option value="loader">Braille loading (3-color)</option><option value="spinner">Loom flourish color</option><option value="clotho">Clotho flourish color</option>
                        <option value="subagent">Subagent notifications</option>
                        <option value="favicon">Active tab spinner color</option>
                        <option value="telemetry">Telemetry / token stats</option><option value="request">Requested model</option>
                        <option value="verified">Verified model</option><option value="configured">Configured model</option>
                        <option value="success">Success</option><option value="warning">Notifications / warnings</option>
                        <option value="error">Errors</option></select></label>
                    <div class="color-picker-row"><input type="color" id="studio-color" aria-label="Selected element color">
                        <input type="text" id="studio-color-hex" aria-label="Selected element hex color" maxlength="7" spellcheck="false"></div>
                    <div class="studio-loader-colors" id="studio-loader-colors" hidden>
                        <label class="studio-loader-shades"><input type="checkbox" id="studio-loader-shades" checked> Shades of colour 2</label>
                        <label>Color 1<input type="color" id="studio-loader-color1" aria-label="Braille loading color 1"></label>                        <label>Color 2<input type="color" id="studio-loader-color2" aria-label="Braille loading color 2"></label>
                        <label>Color 3<input type="color" id="studio-loader-color3" aria-label="Braille loading color 3"></label>
                        <label class="studio-loader-alpha">Color 1 opacity <output id="studio-loader-alpha-value">100%</output>
                            <input type="range" id="studio-loader-alpha" min="0" max="100" step="5" aria-label="Braille loading color 1 opacity"></label>
                        <label class="studio-loader-alpha">Shading <output id="studio-loader-shading-value">50</output>
                            <input type="range" id="studio-loader-shading" min="0" max="100" step="5" aria-label="Braille loading shading"></label>
                        <label class="studio-loader-alpha">Colour 1 at <output id="studio-loader-stop1-value">0</output>%
                            <input type="range" id="studio-loader-stop1" min="0" max="90" step="1" aria-label="Braille loading colour 1 position"></label>
                        <label class="studio-loader-alpha">Colour 2 at <output id="studio-loader-stop2-value">50</output>%
                            <input type="range" id="studio-loader-stop2" min="2" max="98" step="1" aria-label="Braille loading colour 2 position"></label>
                    </div>
                    <p class="hint">Loom and Clotho keep their original animations. Their colors are separate. The loading art uses three braille colors: these swatches edit all three, and the main picker edits the middle one. Color 1 opacity fades the dark gas so the bright ring stands out; 100 paints it flat. The Braille background keeps its own solid/gradient setting.</p>
                    <p class="hint">Active tab spinner color applies while that tab is Looming. Workspace icon opens the existing per-Loom tab icon picker.</p>
                    <p class="hint" id="studio-draft-hint">Edits are a draft. Save a state or apply to this Loom when you are ready.</p>
                </section>
                <details class="studio-more-controls" id="studio-palette-controls"><summary>Palette, glass, backdrop &amp; effects</summary><div id="studio-controls-host"></div></details>
            </aside>
        </div>`;
    document.body.append(dialog);
    // Samples are an optional color reference, never the chat preview.
    const samples = document.createElement('details');
    samples.id = 'studio-component-samples';
    samples.className = 'studio-more-controls';
    samples.innerHTML = '<summary>Component samples (not your chat layout)</summary>';
    samples.append(dialog.querySelector('#studio-simulation'));
    dialog.querySelector('.studio-editor-controls').append(samples);
    const controlsToggle = document.createElement('button');
    controlsToggle.type = 'button';
    controlsToggle.id = 'studio-controls-toggle';
    controlsToggle.setAttribute('aria-controls', 'studio-editor');
    // View toggles float over the chat so they stay reachable while the panel
    // scrolls; "Background only" is the one-click way to see the scene alone.
    const backgroundToggle = document.createElement('button');
    backgroundToggle.type = 'button';
    backgroundToggle.id = 'studio-background-toggle';
    backgroundToggle.textContent = 'Background only';
    backgroundToggle.setAttribute('aria-pressed', 'false');
    backgroundToggle.title = 'Hide the chat and Studio panel to inspect the background';
    const viewToggles = document.createElement('div');
    viewToggles.id = 'studio-view-toggles';
    viewToggles.append(backgroundToggle, controlsToggle);
    // While the panel is open the toggles sit in a strip under its header, so they
    // never cover the scrolling controls. Once it is hidden they float bottom-left
    // to bring it back.
    function dockViews(docked) {
        viewToggles.classList.toggle('studio-view-toggles-docked', docked);
        if (docked) dialog.querySelector('.studio-editor-header').after(viewToggles);
        else document.body.append(viewToggles);
    }
    dockViews(false);
    function showControls(show) {
        document.body.classList.toggle('studio-controls-hidden', !show);
        dockViews(show);
        controlsToggle.textContent = show ? 'Hide Studio controls' : 'Show Studio controls';
        controlsToggle.setAttribute('aria-expanded', String(show));
    }
    controlsToggle.addEventListener('click', () => showControls(document.body.classList.contains('studio-controls-hidden')));
    function setBackgroundOnly(on) {
        document.body.classList.toggle('studio-background-only', on);
        backgroundToggle.setAttribute('aria-pressed', String(on));
        const box = dialog.querySelector('#studio-show-messages');
        if (box) box.checked = !on;
    }
    backgroundToggle.addEventListener('click', () =>
        setBackgroundOnly(!document.body.classList.contains('studio-background-only')));
    const presetSelect = dialog.querySelector('#studio-preset');
    const select = dialog.querySelector('#studio-part');
    const picker = dialog.querySelector('#studio-color');
    const hex = dialog.querySelector('#studio-color-hex');
    const history = [];
    let replaying = false;
    let lastFocus;
    let lastEdit = '';
    let ticker;
    let importedPreview;
    let sceneFields = [];
    let sceneBaseline = null;
    let sceneDraft = null;
    let sceneLoaded = false;
    let originalProfilePromise;

    function originalProfile() {
        if (!originalProfilePromise) {
            originalProfilePromise = fetch('/static/exoloom/original-scene.json?v=1', {cache: 'no-store'})
                .then(response => {
                    if (!response.ok) throw new Error('The original Exoloom scene could not be loaded.');
                    return response.json();
                }).catch(error => { originalProfilePromise = null; throw error; });
        }
        return originalProfilePromise;
    }
    async function previewOriginalScene() {
        try {
            const profile = await originalProfile();
            if (!dialog.open) return;
            appearance.preview({...appearance.snapshot(), ...appearance.presets.exoloomPublished, sceneProfile: {...profile}});
            if (sceneLoaded) sceneDraft = {...profile};
            setStatus('Original Exoloom scene previewed — Apply to Loom to keep it');
            sync();
        } catch (error) {
            setStatus(error.message);
        }
    }

    function setStatus(text) {
        dialog.querySelector('#studio-save-status').textContent = text;
    }
    function sceneDirty() {
        return Boolean(sceneLoaded && sceneBaseline && sceneDraft
            && JSON.stringify(sceneDraft) !== JSON.stringify(sceneBaseline));
    }
    function anyDirty() {
        return appearance.isDirty() || sceneDirty();
    }
    function readStates() {
        try {
            const value = JSON.parse(localStorage.getItem(STATES_KEY) || '[]');
            return Array.isArray(value)
                ? value.filter(item => item && typeof item === 'object'
                    && typeof item.id === 'string'
                    && item.settings && typeof item.settings === 'object').slice(0, 50)
                : [];
        } catch {
            return [];
        }
    }
    function writeStates(states) {
        try { localStorage.setItem(STATES_KEY, JSON.stringify(states.slice(0, 50))); } catch {}
    }
    function stateLabel(state, edited = false) {
        const when = state.updatedAt ? new Date(state.updatedAt).toLocaleDateString() : '';
        return [state.name, when, edited ? 'edited' : ''].filter(Boolean).join(' · ');
    }
    // Key order must not change the comparison, so the check uses a sorted form.
    function stableJSON(value) {
        if (Array.isArray(value)) return `[${value.map(stableJSON).join(',')}]`;
        if (value && typeof value === 'object') {
            return `{${Object.keys(value).sort().map(key => `${JSON.stringify(key)}:${stableJSON(value[key])}`).join(',')}}`;
        }
        return JSON.stringify(value);
    }
    // A saved state whose draft has since changed is marked, so the dropdown no
    // longer implies the current preview is still exactly that state.
    function markEditedState() {
        const list = dialog.querySelector('#studio-state-list');
        const option = list.options[list.selectedIndex];
        if (!option || !option.value) return;
        const state = readStates().find(item => item.id === option.value);
        if (!state) return;
        const edited = stableJSON(appearance.snapshot()) !== stableJSON(state.settings);
        option.text = stateLabel(state, edited);
    }
    function renderStateList(selectedId = '') {
        const list = dialog.querySelector('#studio-state-list');
        list.replaceChildren(new Option('Current draft', ''));
        for (const state of readStates()) list.add(new Option(stateLabel(state), state.id));
        if (selectedId) list.value = selectedId;
        dialog.querySelector('#studio-state-delete').disabled = !list.value;
    }
    function saveState() {
        const input = dialog.querySelector('#studio-state-name');
        const name = (input.value.trim() || `Studio state ${readStates().length + 1}`).slice(0, 80);
        const state = {
            id: crypto.randomUUID ? crypto.randomUUID() : `state-${Date.now()}-${Math.random().toString(36).slice(2)}`,
            name,
            settings: appearance.snapshot(),
            sceneProfile: sceneLoaded && sceneDraft ? {...sceneDraft} : null,
            updatedAt: Date.now(),
        };
        const states = readStates();
        const existing = states.findIndex(item => String(item.name).toLowerCase() === name.toLowerCase());
        if (existing >= 0) states[existing] = state;
        else states.unshift(state);
        writeStates(states);
        renderStateList(state.id);
        input.value = '';
        setStatus('State saved locally — not applied to this Loom');
        sync();
    }
    function loadState(id) {
        const state = readStates().find(item => item.id === id);
        if (!state) return;
        const next = {...appearance.snapshot(), ...state.settings};
        appearance.preview(next);
        if (sceneLoaded) {
            sceneDraft = {...sceneBaseline, ...(next.sceneProfile || {})};
        }
        setStatus('Previewing saved state — Apply to Loom to keep it');
        sync();
    }
    function deleteState() {
        const list = dialog.querySelector('#studio-state-list');
        if (!list.value) return;
        writeStates(readStates().filter(item => item.id !== list.value));
        renderStateList();
        setStatus('Saved state deleted');
        sync();
    }
    function previewScene() {
        if (!sceneLoaded || !sceneDraft) return;
        // The scene profile travels with the appearance draft, so color edits
        // and saved states keep the black-hole preview together.
        appearance.preview({...appearance.snapshot(), sceneProfile: {...sceneDraft}});
    }
    function markScenePreview() {
        setStatus('Previewing black-hole settings — Apply to Loom to keep them');
        dialog.querySelector('#studio-scene-status').textContent = 'Previewing black-hole settings — not saved until you Apply to Loom.';
        sync();
    }
    function renderSceneFields() {
        const host = dialog.querySelector('#studio-scene-fields');
        host.replaceChildren();
        const groups = new Map();
        const labels = {'look.disk_speed': 'Disk rotation speed', 'look.disk_tilt': 'Accretion disk tilt (°)',
            'look.disk_yaw': 'Disk tilt direction (°)'};
        for (const field of [...sceneFields].sort((a, b) => Number(!a.path.includes('disk')) - Number(!b.path.includes('disk')))) {
            const group = field.path.startsWith('observer.') || field.path === 'time_scale' ? 'Orbit and motion'
                : field.path.startsWith('camera.') ? 'Camera'
                : field.path.includes('disk') || field.path === 'neon_grid' ? 'Disk'
                : field.path.includes('floor') ? 'Floor'
                : field.path.includes('nebula') || field.path.includes('hole_glow') ? 'Nebula and glow' : 'Rendering';
            if (!groups.has(group)) {
                const section = document.createElement('fieldset');
                section.className = 'studio-scene-group';
                const legend = document.createElement('legend');
                legend.textContent = group;
                const grid = document.createElement('div');
                grid.className = 'studio-scene-grid';
                section.append(legend, grid);
                host.append(section);
                groups.set(group, grid);
            }
            const label = document.createElement('label');
            label.className = 'studio-scene-field';
            const caption = document.createElement('span');
            caption.textContent = labels[field.path] || field.label;
            const input = document.createElement(Array.isArray(field.min) ? 'select' : 'input');
            input.name = field.path;
            if (Array.isArray(field.min)) {
                for (const choice of field.min) input.add(new Option(choice, choice));
            } else {
                input.type = typeof field.default === 'boolean' ? 'checkbox'
                    : typeof field.default === 'string' ? 'color' : 'number';
            }
            if (input.type === 'number') {
                input.min = field.min;
                input.max = field.max;
                input.step = 'any';
            }
            if (input.type === 'checkbox') input.checked = Boolean(sceneDraft[field.path]);
            else input.value = sceneDraft[field.path];
            input.addEventListener('input', () => {
                sceneDraft[field.path] = input.type === 'checkbox' ? input.checked
                    : input.type === 'number' ? Number(input.value) : input.value;
                previewScene();
                markScenePreview();
            });
            label.append(caption, input);
            groups.get(group).append(label);
        }
        dialog.querySelector('#studio-scene-status').textContent = 'Black-hole settings are a preview until you apply them to this Loom.';
        sync();
    }
    async function loadSceneSettings() {
        const status = dialog.querySelector('#studio-scene-status');
        try {
            const [response, original] = await Promise.all([
                fetch('/api/visual-settings/schema', {cache: 'no-store'}), originalProfile(),
            ]);
            if (!response.ok) throw new Error('Black-hole settings require a Main restart.');
            const data = await response.json();
            if (!dialog.open) return;
            sceneFields = Array.isArray(data.fields) ? data.fields.map(field => ({...field,
                default: original[field.path] ?? field.default})) : [];
            const saved = (appearance.committed() || {}).sceneProfile
                || appearance.snapshot().sceneProfile || {};
            sceneBaseline = {...(data.values || {}), ...saved};
            sceneDraft = {...(data.values || {}), ...(appearance.snapshot().sceneProfile || {})};
            sceneLoaded = true;
            renderSceneFields();
        } catch (error) {
            sceneLoaded = false;
            status.textContent = error.message || 'Black-hole settings are unavailable.';
        }
    }
    async function applyToLoom() {
        const button = dialog.querySelector('#studio-apply');
        const hadScene = sceneLoaded && sceneDirty();
        button.disabled = true;
        try {
            const next = {...appearance.snapshot()};
            if (sceneLoaded && sceneDraft) next.sceneProfile = {...sceneDraft};
            // Save first so a rejected server write leaves the preview intact
            // and the Apply button available for a retry.
            await appearance.saveNow(next);
            appearance.commit(next);
            history.length = 0;
            if (sceneLoaded) sceneBaseline = {...sceneDraft};
            setStatus(hadScene
                ? 'Applied appearance and black-hole settings to this Loom'
                : 'Applied to this Loom');
            renderStateList(dialog.querySelector('#studio-state-list').value);
        } catch (error) {
            setStatus(`Not applied: ${error.message}`);
        } finally {
            button.disabled = false;
            sync();
        }
    }
    function revertAll() {
        appearance.revert();
        if (sceneLoaded) sceneDraft = {...sceneBaseline};
        setStatus('Reverted to this Loom');
        sync();
    }
    function finishImport(keep) {
        if (!importedPreview) return;
        const original = importedPreview;
        importedPreview = null;
        if (!keep) {
            replaying = true;
            appearance.preview(original);
            replaying = false;
        }
        if (sceneLoaded) {
            sceneDraft = {...sceneBaseline, ...(appearance.snapshot().sceneProfile || {})};
        }
        dialog.querySelector('.studio-editor-controls').inert = false;
        for (const id of ['studio-export', 'studio-import', 'studio-reset', 'studio-undo', 'studio-apply']) {
            dialog.querySelector('#' + id).disabled = false;
        }
        dialog.querySelector('#studio-import-apply').hidden = true;
        dialog.querySelector('#studio-import-cancel').hidden = true;
        setStatus(keep ? 'Imported theme previewed — Apply to Loom to keep it' : 'Preview canceled');
        sync();
    }
    function open() {
        if (dialog.open) return;
        lastFocus = document.activeElement;
        history.length = 0;
        lastEdit = '';
        dialog.querySelector('#studio-controls-host').append(panel);
        document.body.classList.add('studio-editing');
        document.body.classList.remove('studio-background-only');
        dialog.querySelector('#studio-show-messages').checked = true;
        backgroundToggle.setAttribute('aria-pressed', 'false');
        dialog.querySelector('#studio-pick-element').checked = false;
        samples.open = !document.querySelector('#app .message');
        showControls(true);
        dialog.show();
        renderStateList();
        setStatus(appearance.isDirty() ? 'Preview only — apply when ready' : 'Preview only — not saved to this Loom');
        if (!matchMedia('(prefers-reduced-motion: reduce)').matches) {
            let frame = 0;
            ticker = setInterval(() => {
                dialog.querySelector('.studio-tab-spinner').textContent = ['⠋','⠙','⠹','⠸','⠼','⠴','⠦','⠧','⠇','⠏'][frame % 10];
                if (!document.hidden) dialog.querySelectorAll('[data-studio-animation]').forEach(el => {
                    const frames = window.LoomActivityFrames?.[el.dataset.studioAnimation];
                    if (frames) el.textContent = frames[frame % frames.length];
                });
                frame++;
            }, 120);
        }
        sync();
        void loadSceneSettings();
        dialog.querySelector('#studio-close').focus();
    }
    function close() {
        finishImport(false);
        if (anyDirty()) revertAll();
        window.EXOScene?.reloadProfile?.();
        clearInterval(ticker);
        dialog.close();
        home.after(panel);
        document.body.classList.remove('studio-editing', 'studio-background-only', 'studio-controls-hidden');
        backgroundToggle.setAttribute('aria-pressed', 'false');
        lastFocus?.focus();
    }
    function sync() {
        const s = appearance.snapshot();
        const live = s.theme === 'exoloom' && s.scene === 'animated';
        dialog.querySelector('#studio-scene-mode').value = s.theme === 'exoloom' ? s.scene : '';
        dialog.querySelector('#studio-renderer-hint').textContent = live
            ? 'Live preview: disk rotation speed, tilt, direction and camera controls are below.'
            : s.theme === 'exoloom'
                ? 'Video loop and supplied artwork use their recorded angle. Choose Live portal renderer to edit the disk and camera.'
                : 'This background is not Exoloom. Pick a renderer above to switch this Loom back to Exoloom.';
        dialog.querySelectorAll('.studio-scene-group').forEach(group => { group.disabled = !live; });
        // The disk and camera controls only describe the Exoloom renderer.
        dialog.querySelector('#studio-blackhole-controls').hidden = s.theme !== 'exoloom';
        const css = getComputedStyle(document.documentElement);
        const value = select.value === 'base' ? (s.baseColor === 'custom' ? s.customBaseColor : appearance.baseColors[s.baseColor])
            : select.value === 'surface' ? css.getPropertyValue('--studio-surface').trim()
            : select.value === 'accent' ? (s.color === 'custom' ? s.customColor : appearance.colors[s.color])
            : s[fields[select.value]];
        picker.value = colorHex(value);
        if (document.activeElement !== hex) hex.value = picker.value;
        const loaderColors = dialog.querySelector('#studio-loader-colors');
        if (loaderColors) {
            loaderColors.hidden = select.value !== 'loader';
            if (!loaderColors.hidden) {
                for (const n of [1, 2, 3]) {
                    dialog.querySelector(`#studio-loader-color${n}`).value =
                        s[`brailleColor${n}`];
                }
            }
        }
        const loaderAlpha = dialog.querySelector('#studio-loader-alpha');
        if (loaderAlpha) {
            const opacity = Number(s.brailleLoaderOpacity);
            const shown = Number.isFinite(opacity) ? opacity : 40;
            loaderAlpha.value = shown;
            dialog.querySelector('#studio-loader-alpha-value').textContent = `${shown}%`;
            const shading = Number(s.brailleLoaderShading);
            const level = Number.isFinite(shading) ? shading : 50;
            dialog.querySelector('#studio-loader-shading').value = level;
            dialog.querySelector('#studio-loader-shading-value').textContent = String(level);
            dialog.querySelector('#studio-loader-shades').checked = s.brailleLoaderShades !== false;
            for (const [id, field, fallback] of [['studio-loader-stop1', 'brailleLoaderStop1', 0],
                                                 ['studio-loader-stop2', 'brailleLoaderStop2', 50]]) {
                const value = Number(s[field]);
                const shown = Number.isFinite(value) ? value : fallback;
                dialog.querySelector(`#${id}`).value = shown;
                dialog.querySelector(`#${id}-value`).textContent = String(shown);
            }
        }
        dialog.querySelector('#studio-undo').disabled = !history.length;
        dialog.querySelector('#studio-apply').disabled = !anyDirty();
        dialog.querySelector('#studio-revert').disabled = !anyDirty();
        dialog.querySelector('#studio-state-delete').disabled = !dialog.querySelector('#studio-state-list').value;
        markEditedState();
        if (sceneLoaded) {
            dialog.querySelectorAll('#studio-scene-fields [name]').forEach(input => {
                if (!(input.name in sceneDraft) || document.activeElement === input) return;
                if (input.type === 'checkbox') input.checked = Boolean(sceneDraft[input.name]);
                else input.value = sceneDraft[input.name];
            });
        }
        dialog.querySelectorAll('[data-studio-animation]').forEach(el => {
            const frames = window.LoomActivityFrames?.[el.dataset.studioAnimation];
            if (frames) el.textContent = frames[0];
        });
        dialog.querySelectorAll('[data-studio-part]').forEach(el => {
            el.classList.toggle('studio-selected', el.dataset.studioPart === select.value);
        });
    }
    const fields = {controls: 'controlColor', text: 'textColor', muted: 'mutedColor', border: 'borderColor',
        success: 'successColor', warning: 'warningColor', error: 'errorColor', braille: 'brailleSolidColor',
        loader: 'brailleColor2', spinner: 'spinnerColor', clotho: 'clothoSpinnerColor', subagent: 'subagentColor',
        favicon: 'faviconSpinnerColor', telemetry: 'telemetryColor',
        request: 'requestColor', verified: 'verifiedColor', configured: 'configuredColor'};
    function colorHex(value) {
        const rgb = value.match(/[\d.]+/g);
        return value.startsWith('#') ? value : rgb?.length >= 3
            ? '#' + rgb.slice(0, 3).map(v => Math.round(Number(v)).toString(16).padStart(2, '0')).join('') : '#94a3b8';
    }
    function edit(value) {
        if (!/^#[0-9a-f]{6}$/i.test(value)) return;
        const s = appearance.snapshot();
        const part = select.value;
        const patch = part === 'base' ? {baseColor: 'custom', customBaseColor: value}
            : part === 'surface' ? {surfaceTone: 'custom', customSurfaceColor: value}
            : part === 'accent' ? {color: 'custom', customColor: value}
            : part === 'loader' ? {brailleColor2: value}
            : part === 'braille' ? {brailleSolidColor: value, brailleGradient: 'solid'}
            : {[fields[part]]: value, ...(part === 'border' ? {customBorders: true} : {})};
        appearance.preview({...s, ...patch});
        setStatus('Previewing changes — Apply to Loom to keep them');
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
            appearance.preview(candidate);
            dialog.querySelector('.studio-editor-controls').inert = true;
            for (const id of ['studio-export', 'studio-import', 'studio-reset', 'studio-undo', 'studio-apply']) {
                dialog.querySelector('#' + id).disabled = true;
            }
            dialog.querySelector('#studio-import-apply').hidden = false;
            dialog.querySelector('#studio-import-cancel').hidden = false;
            setStatus('Previewing imported theme — keep preview or cancel');
        } catch (error) {
            setStatus(error.message);
        }
    });
    dialog.querySelector('#studio-import-apply').addEventListener('click', () => finishImport(true));
    dialog.querySelector('#studio-import-cancel').addEventListener('click', () => finishImport(false));
    dialog.querySelector('#studio-help').addEventListener('click', () => {
        const help = dialog.querySelector('#studio-help-panel');
        const button = dialog.querySelector('#studio-help');
        const open = help.hidden;
        help.hidden = !open;
        button.setAttribute('aria-expanded', String(open));
    });
    dialog.querySelector('#studio-help-close').addEventListener('click', () => {
        dialog.querySelector('#studio-help-panel').hidden = true;
        dialog.querySelector('#studio-help').setAttribute('aria-expanded', 'false');
    });
    dialog.querySelector('#studio-state-save').addEventListener('click', saveState);
    dialog.querySelector('#studio-state-name').addEventListener('keydown', event => {
        if (event.key === 'Enter') { event.preventDefault(); saveState(); }
    });
    dialog.querySelector('#studio-state-list').addEventListener('change', event => {
        if (event.target.value) loadState(event.target.value);
        sync();
    });
    dialog.querySelector('#studio-state-delete').addEventListener('click', deleteState);
    dialog.querySelector('#studio-apply').addEventListener('click', applyToLoom);
    dialog.querySelector('#studio-revert').addEventListener('click', revertAll);
    dialog.querySelector('#studio-scene-reset').addEventListener('click', () => {
        if (!sceneLoaded) return;
        for (const field of sceneFields) {
            const input = dialog.querySelector(`[name="${field.path}"]`);
            if (!input) continue;
            if (input.type === 'checkbox') input.checked = Boolean(field.default);
            else input.value = field.default;
            sceneDraft[field.path] = field.default;
        }
        previewScene();
        markScenePreview();
    });
    launcher.addEventListener('click', open);
    dialog.querySelector('#studio-show-messages').addEventListener('change', event => {
        setBackgroundOnly(!event.target.checked);
    });
    dialog.querySelector('#studio-original-scene').addEventListener('click', previewOriginalScene);
    dialog.querySelector('#studio-scene-mode').addEventListener('change', event => {
        appearance.preview({...appearance.snapshot(), theme: 'exoloom', scene: event.target.value, blackhole: true});
        setStatus('Background renderer previewed — Apply to Loom to keep it');
        sync();
    });
    dialog.querySelector('#studio-close').addEventListener('click', close);
    dialog.addEventListener('cancel', event => { event.preventDefault(); close(); });
    dialog.querySelector('#studio-reset').addEventListener('click', () => {
        lastEdit = '';
        appearance.previewResetStudio();
        setStatus('Studio reset previewed — Apply to Loom to keep it');
        sync();
    });
    presetSelect.addEventListener('change', async () => {
        const preset = presetSelect.value;
        if (preset === 'exoloom') void previewOriginalScene();
        else if (preset) await appearance.previewPreset(preset);
        presetSelect.value = '';
        setStatus('Previewing preset — Apply to Loom to keep it');
        sync();
    });
    dialog.querySelector('#studio-icon').addEventListener('click', () => {
        document.getElementById('workspace-favicon-file')?.click();
    });
    dialog.querySelector('#studio-undo').addEventListener('click', () => {
        const previous = history.pop();
        if (!previous) return;
        replaying = true;
        appearance.preview(previous);
        replaying = false;
        lastEdit = '';
        setStatus('Previewing changes — Apply to Loom to keep them');
        sync();
    });
    select.addEventListener('change', () => { lastEdit = ''; sync(); });
    picker.addEventListener('input', () => edit(picker.value));
    hex.addEventListener('input', () => edit(hex.value));
    for (const n of [1, 2, 3]) {
        dialog.querySelector(`#studio-loader-color${n}`).addEventListener('input', event => {
            const s = appearance.snapshot();
            appearance.preview({...s, [`brailleColor${n}`]: event.target.value});
            setStatus('Previewing changes — Apply to Loom to keep them');
            sync();
        });
    }
    dialog.querySelector('#studio-loader-alpha').addEventListener('input', event => {
        const value = Number(event.target.value);
        dialog.querySelector('#studio-loader-alpha-value').textContent = `${value}%`;
        appearance.preview({...appearance.snapshot(), brailleLoaderOpacity: value});
        setStatus('Previewing changes - Apply to Loom to keep them');
        sync();
    });
    dialog.querySelector('#studio-loader-shades').addEventListener('change', event => {
        appearance.preview({...appearance.snapshot(), brailleLoaderShades: event.target.checked});
        setStatus('Previewing changes - Apply to Loom to keep them');
        sync();
    });
    dialog.querySelector('#studio-loader-shading').addEventListener('input', event => {
        const value = Number(event.target.value);
        dialog.querySelector('#studio-loader-shading-value').textContent = String(value);
        appearance.preview({...appearance.snapshot(), brailleLoaderShading: value});
        setStatus('Previewing changes - Apply to Loom to keep them');
        sync();
    });
    for (const [id, field] of [['studio-loader-stop1', 'brailleLoaderStop1'],
                               ['studio-loader-stop2', 'brailleLoaderStop2']]) {
        dialog.querySelector(`#${id}`).addEventListener('input', event => {
            const value = Number(event.target.value);
            dialog.querySelector(`#${id}-value`).textContent = String(value);
            appearance.preview({...appearance.snapshot(), [field]: value});
            setStatus('Previewing changes - Apply to Loom to keep them');
            sync();
        });
    }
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
    document.addEventListener('keydown', event => {
        if (!dialog.open || event.key !== 'Escape') return;
        event.preventDefault();
        event.stopImmediatePropagation();
        close();
    }, true);
    document.addEventListener('click', event => {
        if (!dialog.open || !dialog.querySelector('#studio-pick-element').checked || !event.target.closest('#app')) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        const parts = [
            ['.model-attestation-requested', 'request'], ['.model-attestation-verified', 'verified'],
            ['.model-attestation-configured', 'configured'], ['.gen-stats, .message-telemetry', 'telemetry'],
            ['.loom-anim, .looming-phase', 'spinner'],
            ['.clotho-spinner, .stream-waiting-anim', 'clotho'],
            ['.studio-braille-spinner, .loading-blackhole, .studio-blackhole', 'loader'],
            ['input, textarea, select', 'controls'], ['.message-content, .message-role', 'text'],
            ['.message, .tool-block', 'surface'], ['button, a', 'accent'],
        ];
        select.value = parts.find(([selector]) => event.target.closest(selector))?.[1] || 'base';
        lastEdit = '';
        showControls(true);
        sync();
        picker.focus();
    }, true);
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
        setStatus(save ? 'Applied to this Loom' : 'Preview only — not saved to this Loom');
        sync();
    });
})();
