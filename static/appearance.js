/* Presentation belongs to the Loom: the server copy wins across browsers.
   Conversation and provider settings are never touched here. */
(function () {
    'use strict';
    const key = 'exo-appearance-v1';
    // The Exoloom look is the default: 'Reset appearance' and a Loom with no saved
    // look start from it. It is the look set on the owner's laptop. DEFAULTS in
    // exo/web/appearance_settings.py must match it (tests/test_appearance_defaults_match.py).
    // The scene part equals exoloomScene's published portal values: original-scene.json.
    const exoloomScene = {
        'observer.motion': false,
        'observer.orbit': 'eccentric',
        'observer.distance': 30,
        'observer.periapsis': 3.2,
        'observer.apoapsis': 22.6,
        'observer.orbital_inclination': 4.27,
        'observer.azimuth': 0,
        'observer.elevation': 0,
        'observer.rotation_speed': 0,
        'time_scale': 3.18,
        'camera.height': -5.4,
        'camera.pitch': 6.466322021484357,
        'camera.yaw': -0.23993316650455654,
        'look.disk_tilt': 17,
        'look.disk_yaw': 90,
        'look.disk_outer': 13,
        'look.disk_speed': 4.06,
        'look.nebula_amount': 1.7,
        'look.nebula_scale': 8,
        'look.nebula_color': '#ff00ff',
        'look.hole_glow_color': '#00ffff',
        'look.floor_color': '#00ffff',
        'look.floor_major_color': '#00ffff',
        'neon_floor': true,
        'neon_grid': false,
        'look.floor_cell': 2.5,
        'look.floor_reflection': 0.45,
        'look.floor_height': 6,
        'look.exposure': 1.381,
        'look.bloom_strength': 0.693,
        'look.render_scale': 1,
        'look.auto_res': true
    };
    const defaults = {
        theme: 'exoloom',
        font: 'readable',
        scene: 'animated',
        color: 'reference',
        customColor: '#00ffff',
        baseColor: 'obsidian',
        customBaseColor: '#08090d',
        surfaceTone: 'auto',
        customSurfaceColor: '#0c071c',
        controlColor: '#180e2c',
        textColor: '#f2edff',
        mutedColor: '#d0c0e3',
        borderColor: '#b778ff',
        customBorders: false,
        successColor: '#00ffaa',
        warningColor: '#ffaa00',
        errorColor: '#ff3355',
        telemetryColor: '#bba8ce',
        requestColor: '#ffaa00',
        verifiedColor: '#4ade80',
        configuredColor: '#67e8f9',
        spinnerColor: '#00ffff',
        faviconSpinnerColor: '#00ffff',
        clothoSpinnerColor: '#00ffff',
        subagentColor: '#38bdf8',
        brailleSolidColor: '#00ffff',
        highlight: 'subdued',
        ambience: 'flat',
        brailleScene: 'contours',
        brailleGradient: 'solid',
        brailleColor1: '#75fbfd',
        brailleColor2: '#75fbfd',
        brailleColor3: '#a600ff',
        brailleLoaderOpacity: 10,
        brailleLoaderShading: 75,
        brailleLoaderShades: false,
        brailleLoaderStop1: 63,
        brailleLoaderStop2: 98,
        surface: 'opaque',
        bgImage: 'none',
        bgUrl: '',
        bgOpacity: 25,
        bgBlur: 0,
        effectScanlines: false,
        effectVignette: false,
        effectGrain: false,
        effectAura: false,
        grid: false,
        floor: true,
        stationary: true,
        fps: 20,
        blackhole: true,
        sceneProfile: {...exoloomScene}
    };
    // The generic grey look that 'Reset Studio' builds on, unchanged by the Exoloom default.
    const studioBase = {
        theme: 'exoloom',
        font: 'readable',
        scene: 'animated',
        color: 'reference',
        customColor: '#94a3b8',
        baseColor: 'obsidian',
        customBaseColor: '#08090d',
        surfaceTone: 'auto',
        customSurfaceColor: '#12151e',
        controlColor: '#252832',
        textColor: '#f0f3f6',
        mutedColor: '#9da7b7',
        borderColor: '#414752',
        customBorders: false,
        successColor: '#4ade80',
        warningColor: '#fbbf24',
        errorColor: '#fb7185',
        telemetryColor: '#9da7b7',
        requestColor: '#fbbf24',
        verifiedColor: '#94a3b8',
        configuredColor: '#94a3b8',
        spinnerColor: '#00ffff',
        faviconSpinnerColor: '#00ffff',
        clothoSpinnerColor: '#00ffff',
        subagentColor: '#38bdf8',
        brailleSolidColor: '#94a3b8',
        highlight: 'subdued',
        ambience: 'flat',
        brailleScene: 'contours',
        brailleGradient: 'solid',
        brailleColor1: '#38bdf8',
        brailleColor2: '#c084fc',
        brailleColor3: '#fb7185',
        brailleLoaderOpacity: 15,
        brailleLoaderShading: 60,
        brailleLoaderShades: true,
        brailleLoaderStop1: 0,
        brailleLoaderStop2: 50,
        surface: 'opaque',
        bgImage: 'none',
        bgUrl: '',
        bgOpacity: 25,
        bgBlur: 0,
        effectScanlines: false,
        effectVignette: false,
        effectGrain: false,
        effectAura: false,
        grid: false,
        floor: true,
        stationary: false,
        fps: 30,
        blackhole: true,
        sceneProfile: {}
    };
    const colors = {
        reference: '#00ffff',
        original: '#ffffff',
        slate: '#94a3b8',
        sage: '#4ade80',
        amber: '#f59e0b',
        navy: '#38bdf8',
        crimson: '#f43f5e',
        cyan: '#00ffff',
        violet: '#c084fc',
        ember: '#ffad66',
        mint: '#68ffbb'
    };
    const baseColors = {
        obsidian: '#08090d',
        midnight: '#070b14',
        charcoal: '#101216',
        espresso: '#13100e',
        forest: '#07130d'
    };
    const bgMap = {
        none: '',
        milkyway: '/static/img/milkyway.jpg',
        stars: '/static/img/stars.png',
        accretion: '/static/img/accretion-disk.png',
        reference: '/static/exoloom/reference.png'
    };
    // One Studio surface for the looks that used to live in separate modes:
    // the black-hole/legacy renderer, the signature Exoloom scene, and the
    // sedate custom-colour work look.
    // Choosing a preset writes its look. Exoloom is the default look itself, so it
    // carries the scene profile too; the Admin background preset is not consulted.
    async function presetValue(name) {
        return presets[name];
    }
    // The Studio output saved as "ExoLoom-Default" is this browser's Exoloom look.
    function savedExoloomDefault() {
        try {
            const states = JSON.parse(localStorage.getItem('exo-studio-states-v1') || '[]');
            const match = Array.isArray(states) && states.find(state => state && typeof state.name === 'string'
                && state.name.trim().toLowerCase() === 'exoloom-default'
                && state.settings && typeof state.settings === 'object');
            return match ? match.settings : null;
        } catch {
            return null;
        }
    }

    const presets = {
        blackhole: {theme:'legacy', scene:'animated', color:'original', floor:false, grid:false,
            ambience:'flat', blackhole:true, bgImage:'none'},
        legacy: {theme:'legacy', scene:'animated', color:'original', floor:true, grid:true,
            ambience:'flat', blackhole:true, bgImage:'none'},
        // Exoloom is the default look (see `defaults` above): choosing it writes that look.
        exoloom: {...defaults},
        custom: {theme:'studio', color:'slate', baseColor:'obsidian', surfaceTone:'auto',
            customSurfaceColor:'#12151e', controlColor:'#252832', textColor:'#f0f3f6',
            mutedColor:'#9da7b7', borderColor:'#414752', brailleSolidColor:'#94a3b8',
            highlight:'subdued', ambience:'braille', brailleScene:'contours', brailleGradient:'solid',
            floor:false, grid:false, blackhole:false, bgImage:'none', surface:'opaque', stationary:false,
            spinnerColor:'#94a3b8', faviconSpinnerColor:'#94a3b8', clothoSpinnerColor:'#94a3b8'},
        acidburnDark: {
            theme:'studio', font:'readable', scene:'animated',
            color:'custom', customColor:'#75fbfd',
            baseColor:'custom', customBaseColor:'#07060d',
            surfaceTone:'custom', customSurfaceColor:'#120c22',
            controlColor:'#1a1230', textColor:'#e8f6ff', mutedColor:'#9bb7d0',
            borderColor:'#5b3ea6', customBorders:true,
            successColor:'#00ff88', warningColor:'#fbbf24', errorColor:'#ff3385',
            telemetryColor:'#8b82ad', requestColor:'#fbbf24',
            verifiedColor:'#00ff88', configuredColor:'#75fbfd',
            spinnerColor:'#75fbfd', faviconSpinnerColor:'#75fbfd',
            clothoSpinnerColor:'#c084fc', subagentColor:'#c084fc',
            brailleSolidColor:'#75fbfd', highlight:'vivid',
            ambience:'braille', brailleScene:'blackhole', brailleGradient:'vertical',
            brailleColor1:'#b54cff', brailleColor2:'#74b2ff', brailleColor3:'#86fdff',
            brailleLoaderOpacity:10, brailleLoaderShading:75, brailleLoaderShades:false,
            brailleLoaderStop1:20, brailleLoaderStop2:65,
            surface:'glass', bgImage:'none', bgUrl:'', bgOpacity:90, bgBlur:0,
            effectScanlines:false, effectVignette:false, effectGrain:false, effectAura:false,
            grid:false, floor:false, stationary:false, fps:30, blackhole:false
        },
        acidburnLight: {
            theme:'studio', font:'readable', scene:'animated',
            color:'custom', customColor:'#0369a1',
            baseColor:'custom', customBaseColor:'#eef4fb',
            surfaceTone:'custom', customSurfaceColor:'#f8fbff',
            controlColor:'#e5eefb', textColor:'#16233d', mutedColor:'#4a6085',
            borderColor:'#b6c9e8', customBorders:true,
            successColor:'#15803d', warningColor:'#b45309', errorColor:'#b91c1c',
            telemetryColor:'#4a6085', requestColor:'#b45309',
            verifiedColor:'#15803d', configuredColor:'#0369a1',
            spinnerColor:'#0369a1', faviconSpinnerColor:'#1d4ed8',
            clothoSpinnerColor:'#7c3aed', subagentColor:'#7c3aed',
            brailleSolidColor:'#1d4ed8', highlight:'subdued',
            ambience:'braille', brailleScene:'blackhole', brailleGradient:'vertical',
            brailleColor1:'#7c3aed', brailleColor2:'#1d4ed8', brailleColor3:'#0284c7',
            brailleLoaderOpacity:15, brailleLoaderShading:60, brailleLoaderShades:false,
            brailleLoaderStop1:20, brailleLoaderStop2:65,
            surface:'subtle', bgImage:'none', bgUrl:'', bgOpacity:90, bgBlur:0,
            effectScanlines:false, effectVignette:false, effectGrain:false, effectAura:false,
            grid:false, floor:false, stationary:false, fps:30, blackhole:false
        }
    };
    // The published portal look that Studio's "Restore original" applies: the complete
    // exported ExoLoom-Default settings. Its scene profile comes from original-scene.json,
    // which holds the same values.
    presets.exoloomPublished = {theme:'exoloom', scene:'animated', font:'readable', color:'reference',
        customColor:'#00ffff', baseColor:'obsidian', customBaseColor:'#08090d',
        surfaceTone:'auto', customSurfaceColor:'#0c071c', controlColor:'#180e2c',
        textColor:'#f2edff', mutedColor:'#d0c0e3', borderColor:'#b778ff', customBorders:false,
        successColor:'#00ffaa', warningColor:'#ffaa00', errorColor:'#ff3355',
        telemetryColor:'#bba8ce', requestColor:'#ffaa00', verifiedColor:'#4ade80', configuredColor:'#67e8f9',
        spinnerColor:'#00ffff', faviconSpinnerColor:'#00ffff', clothoSpinnerColor:'#00ffff',
        subagentColor:'#38bdf8', brailleSolidColor:'#00ffff',
        highlight:'subdued', ambience:'flat', brailleScene:'contours', brailleGradient:'solid',
        brailleColor1:'#75fbfd', brailleColor2:'#75fbfd', brailleColor3:'#a600ff',
        brailleLoaderOpacity:10, brailleLoaderShading:75, brailleLoaderShades:false,
        brailleLoaderStop1:63, brailleLoaderStop2:98,
        surface:'opaque', bgImage:'none', bgUrl:'', bgOpacity:25, bgBlur:0,
        effectScanlines:false, effectVignette:false, effectGrain:false, effectAura:false,
        grid:false, floor:true, stationary:true, fps:20, blackhole:true};

    let settings;
    let committed = null;
    let hasLocalSaved = false;
    try {
        const saved = JSON.parse(localStorage.getItem(key) || '{}');
        hasLocalSaved = Boolean(saved && typeof saved === 'object' && !Array.isArray(saved)
            && Object.keys(saved).length > 0);
        settings = {...defaults, ...saved};
        if (!Object.hasOwn(saved, 'blackhole')) {
            // Preserve the pre-Studio background toggle for existing browsers.
            try {
                if (localStorage.getItem('loom-blackhole-disabled') === '1') settings.blackhole = false;
            } catch {}
        }
        if (saved.version !== 4 && settings.theme === 'exoloom') {
            Object.assign(settings, {scene:'animated', color:'reference', floor:true, stationary:false});
        }
    }
    catch { settings = {...defaults}; }

    function normalizeHex(hex) {
        if (!hex || typeof hex !== 'string') return '#94a3b8';
        let clean = hex.trim();
        if (!clean.startsWith('#')) clean = '#' + clean;
        if (/^#[0-9a-fA-F]{6}$/.test(clean)) return clean.toLowerCase();
        if (/^#[0-9a-fA-F]{3}$/.test(clean)) {
            const r = clean[1], g = clean[2], b = clean[3];
            return (`#${r}${r}${g}${g}${b}${b}`).toLowerCase();
        }
        return '#94a3b8';
    }

    function hexToRgb(hex) {
        let clean = (hex || '#94a3b8').replace('#', '').trim();
        if (clean.length === 3) clean = clean.split('').map(c => c + c).join('');
        const num = parseInt(clean, 16);
        return isNaN(num) ? [148, 163, 184] : [(num >> 16) & 255, (num >> 8) & 255, num & 255];
    }

    function isLightHex(hex) {
        const [r, g, b] = hexToRgb(hex);
        return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255 > 0.55;
    }

    function normalize(value) {
        const theme = ['legacy','exoloom','studio'].includes(value.theme) ? value.theme : defaults.theme;
        const color = (value.color === 'custom' || Object.hasOwn(colors, value.color))
            ? value.color
            : (theme === 'studio' ? 'slate' : defaults.color);
        const baseColor = (value.baseColor === 'custom' || Object.hasOwn(baseColors, value.baseColor))
            ? value.baseColor
            : 'obsidian';
        const surfaceTone = ['auto', 'matched', 'contrast', 'custom'].includes(value.surfaceTone)
            ? value.surfaceTone
            : 'auto';

        return {
            theme,
            scene: ['reference','animated','video'].includes(value.scene) ? value.scene : 'animated',
            font: ['readable','orbitron','mono'].includes(value.font) ? value.font : 'readable',
            color,
            customColor: normalizeHex(value.customColor || defaults.customColor),
            baseColor,
            customBaseColor: normalizeHex(value.customBaseColor || defaults.customBaseColor),
            surfaceTone,
            customSurfaceColor: normalizeHex(value.customSurfaceColor || defaults.customSurfaceColor),
            ...Object.fromEntries(['controlColor', 'textColor', 'mutedColor', 'borderColor', 'successColor', 'warningColor', 'errorColor',
                'telemetryColor', 'requestColor', 'verifiedColor', 'configuredColor', 'spinnerColor', 'faviconSpinnerColor',
                'subagentColor']
                .map(field => [field, normalizeHex(value[field] || defaults[field])])),
            // Older saves coupled Clotho to the Loom colour; keep that look
            // until the new field is edited on its own.
            clothoSpinnerColor: normalizeHex(
                value.clothoSpinnerColor || value.spinnerColor || defaults.clothoSpinnerColor),
            brailleSolidColor: normalizeHex(value.brailleSolidColor || (value.color === 'custom' ? value.customColor : colors[value.color]) || defaults.brailleSolidColor),
            customBorders: value.customBorders === true,
            highlight: ['subdued','vivid'].includes(value.highlight) ? value.highlight : 'subdued',
            ambience: ['flat','braille','dim','full'].includes(value.ambience) ? value.ambience : 'flat',
            brailleScene: ['contours','swell','aurora','peaks','blackhole'].includes(value.brailleScene) ? value.brailleScene : 'contours',
            brailleGradient: ['solid','horizontal','vertical','intensity'].includes(value.brailleGradient) ? value.brailleGradient : 'solid',
            ...Object.fromEntries(['brailleColor1', 'brailleColor2', 'brailleColor3']
                .map(field => [field, normalizeHex(value[field] || defaults[field])])),
            surface: ['opaque','subtle','glass','ghost'].includes(value.surface) ? value.surface : 'opaque',
            bgImage: ['none','milkyway','stars','accretion','reference','custom'].includes(value.bgImage) ? value.bgImage : 'none',
            bgUrl: typeof value.bgUrl === 'string' ? value.bgUrl : '',
            bgOpacity: Math.max(0, Math.min(100, Number.isFinite(Number(value.bgOpacity)) ? Number(value.bgOpacity) : 25)),
            bgBlur: Math.max(0, Math.min(25, Number(value.bgBlur) || 0)),
            // Dim-end alpha for the loading art: the baked art's shadows are
            // see-through, so under 100 keeps the gas from flattening into
            // colour 1.
            brailleLoaderOpacity: Math.max(0, Math.min(100, Number.isFinite(Number(value.brailleLoaderOpacity)) ? Number(value.brailleLoaderOpacity) : defaults.brailleLoaderOpacity)),
            // 50 is the neutral tone curve; higher deepens the shadows.
            brailleLoaderShading: Math.max(0, Math.min(100, Number.isFinite(Number(value.brailleLoaderShading)) ? Number(value.brailleLoaderShading) : defaults.brailleLoaderShading)),
            brailleLoaderShades: value.brailleLoaderShades === undefined ? defaults.brailleLoaderShades : value.brailleLoaderShades !== false,
            brailleLoaderStop1: Math.max(0, Math.min(90, Number.isFinite(Number(value.brailleLoaderStop1)) ? Number(value.brailleLoaderStop1) : defaults.brailleLoaderStop1)),
            brailleLoaderStop2: Math.max(2, Math.min(98, Number.isFinite(Number(value.brailleLoaderStop2)) ? Number(value.brailleLoaderStop2) : defaults.brailleLoaderStop2)),
            effectScanlines: value.effectScanlines === true,
            effectVignette: value.effectVignette === true,
            effectGrain: value.effectGrain === true,
            effectAura: value.effectAura === true,
            grid: value.grid === true,
            floor: value.floor === true,
            stationary: value.stationary === true,
            fps: [20,30,60].includes(Number(value.fps)) ? Number(value.fps) : 30,
            blackhole: value.blackhole !== false,
            sceneProfile: value.sceneProfile && typeof value.sceneProfile === 'object'
                && !Array.isArray(value.sceneProfile) ? {...value.sceneProfile} : {}
        };
    }

    // ── Per-Loom persistence ──
    // The look belongs to the Loom, not the browser. Existing browser-local
    // values are migrated once when this server has no saved appearance yet;
    // a fresh browser then adopts the server copy instead of overwriting it
    // with defaults.
    let saveTimer = null;
    let editRevision = 0;
    let applyingServer = false;
    function persistLocal() {
        try {
            localStorage.setItem(key, JSON.stringify({...settings, version: 4}));
            if (settings.theme === 'studio') localStorage.setItem('exo-studio-v1', JSON.stringify(settings));
        } catch {}
    }
    function scheduleServerSave() {
        if (saveTimer) clearTimeout(saveTimer);
        saveTimer = setTimeout(() => {
            saveTimer = null;
            fetch('/api/appearance', {
                method: 'PUT',
                credentials: 'same-origin',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(settings)
            }).catch(() => {});
        }, 350);
    }
    async function saveNow(value = settings) {
        if (saveTimer) { clearTimeout(saveTimer); saveTimer = null; }
        const response = await fetch('/api/appearance', {
            method: 'PUT',
            credentials: 'same-origin',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(value)
        });
        if (!response.ok) {
            let detail = '';
            try {
                const data = await response.json();
                detail = data.detail || data.error || '';
            } catch {}
            throw new Error(detail || `Save failed (${response.status})`);
        }
        return response.json().catch(() => null);
    }
    function commit(value) {
        apply(value, false, true);
        persistLocal();
    }
    async function loadServerAppearance() {
        const revision = editRevision;
        try {
            const response = await fetch('/api/appearance', {credentials: 'same-origin', cache: 'no-store'});
            if (!response.ok) return;
            const payload = await response.json();
            if (revision !== editRevision) return;
            const remote = payload && payload.settings;
            if (remote && typeof remote === 'object' && !Array.isArray(remote)) {
                applyingServer = true;
                try {
                    apply({...settings, ...remote}, false, true);
                } finally {
                    applyingServer = false;
                }
                persistLocal();
            } else if (hasLocalSaved) {
                // One-time migration from the browser that still remembers the
                // look the user configured before appearance was per-Loom.
                await fetch('/api/appearance', {
                    method: 'PUT',
                    credentials: 'same-origin',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify(settings)
                }).catch(() => {});
            }
        } catch {
            // Offline or standalone test pages keep the browser-local look.
        }
    }

    /* ── Procedural Braille Matrix Engine ── */
    const StudioBraille = (function () {
        const RAMPS = {
            braille: [' ', '\u2802', '\u2812', '\u2832', '\u2836', '\u2876', '\u28F6', '\u28FE']
        };
        let canvas = null;
        let ctx = null;
        let running = false;
        let rafId = null;
        let W = 0, H = 0, dpr = 1, cols = 0, rows = 0;
        let cw = 9, ch = 16, fontSize = 13;
        let nxs = [], nys = [];
        let tAcc = 0, lastTime = performance.now(), lastDraw = 0;
        let currentSettings = null;

        const clamp = (x, a, b) => (x < a ? a : x > b ? b : x);
        const mix = (a, b, t) => a + (b - a) * t;
        const sst = (a, b, x) => { x = clamp((x - a) / (b - a), 0, 1); return x * x * (3 - 2 * x); };
        function hash(x, y) {
            let h = Math.imul(x | 0, 374761393) ^ Math.imul(y | 0, 668265263);
            h = Math.imul(h ^ (h >>> 13), 1274126177);
            return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
        }
        function vnoise(x, y) {
            const xi = Math.floor(x), yi = Math.floor(y), xf = x - xi, yf = y - yi;
            const u = xf * xf * (3 - 2 * xf), v = yf * yf * (3 - 2 * yf);
            const a = hash(xi, yi), b = hash(xi + 1, yi), c = hash(xi, yi + 1), d = hash(xi + 1, yi + 1);
            return a + (b - a) * u + (c - a) * v + (a - b - c + d) * u * v;
        }
        function fbm(x, y, o) {
            let s = 0, a = 0.5;
            for (let i = 0; i < o; i++) { s += a * vnoise(x, y); x = x * 2.03 + 17.1; y = y * 2.03 + 9.7; a *= 0.5; }
            return s;
        }
        function ridge1(x, o) {
            let s = 0, a = 0.5, f = 1;
            for (let i = 0; i < o; i++) { s += a * (1 - Math.abs(2 * vnoise(x * f, 7.3 + i * 3.1) - 1)); f *= 2.1; a *= 0.5; }
            return s / 0.94;
        }

        // Contours Scene: moving topographic elevation lines (isolines)
        function contours(nx, ny, t, cx, cy) {
            const scale = 1.6;
            const x = nx * scale;
            const y = ny * scale;
            const tShift = t * 0.09;

            // Multi-octave continuous elevation terrain
            const e1 = vnoise(x + tShift * 0.6, y + tShift * 0.35);
            const e2 = vnoise(x * 2.2 - tShift * 0.4 + 11.3, y * 2.2 + tShift * 0.25 + 7.1) * 0.48;
            const e3 = vnoise(x * 4.4 + tShift * 0.2 + 23.7, y * 4.4 - tShift * 0.3 + 17.9) * 0.24;
            const elev = (e1 + e2 + e3) / 1.72; // Normalized elevation ~0..1

            // Number of elevation isoline bands across the height range
            const numBands = 9.0;
            const u = elev * numBands;
            const k = Math.round(u);
            const dist = Math.abs(u - k); // 0 at line center, 0.5 between lines

            // Contour line width
            const lineWidth = 0.17;
            if (dist > lineWidth) return 0; // Empty space between lines

            const closeness = 1.0 - (dist / lineWidth);
            const isIndex = (k % 3 === 0); // Every 3rd line is a major index contour
            const baseLum = isIndex ? 0.95 : 0.62;
            const lum = baseLum * Math.pow(closeness, 0.75) * (0.65 + 0.35 * elev);

            return clamp(lum, 0, 1);
        }

        // Swell Scene: moonlit sea. Crest rows bunch toward the horizon and spread
        // toward the viewer; a glitter path shimmers from the moon into the near water.
        function swell(nx, ny, t, cx, cy) {
            const A = W / H, hz = 0.56, SX = A * 0.68, SY = 0.24, SR = 0.05;
            if (ny < hz) {
                const d = Math.hypot(nx - SX, ny - SY);
                if (d < SR) return 0.92;
                const sky = 0.03 + 0.08 * sst(0, hz, ny);
                return Math.max(sky, 0.5 * Math.exp(-d * d / 0.03));
            }
            const z = (ny - hz) / (1 - hz); // 0 at the horizon, 1 at the bottom edge
            // The wobble bends each crest row as it travels toward the viewer.
            const phase = 9 / (z + 0.08) + 0.35 * Math.sin(nx * 2.2 - t * 0.4) / (z + 0.2) - t * 0.9;
            const s = phase - Math.floor(phase);
            const crest = sst(0, 0.18, s) * (1 - sst(0.18, 0.5, s));
            let lum = 0.06 + 0.14 * z + 0.75 * crest * (0.4 + 0.6 * vnoise(nx * 40 + t * 0.6, phase * 3));
            lum += 0.12 * Math.exp(-((ny - hz) ** 2) / 0.0006); // faint glow along the horizon
            // Glitter: hashed sparkles that flicker inside a column under the moon.
            const gx = Math.abs(nx - SX), w = 0.015 + 0.14 * z;
            if (gx < w) {
                const h = hash(cx * 3 + Math.floor(t * 4), cy);
                const fall = 1 - gx / w;
                if (h < 0.8 * fall * (1 - 0.4 * z)) lum = Math.max(lum, 0.8 + 0.2 * h);
                else lum = Math.max(lum, 0.12 * fall);
            }
            return lum;
        }

        // Aurora Scene: vertical curtains of light over a night sky with twinkling stars.
        // Each curtain is brightest at its lower hem, streaked by thin rays, and folds
        // along its width as the folds travel.
        function aurora(nx, ny, t, cx, cy) {
            let lum = 0.03 + 0.05 * sst(0, 1, ny);
            const star = hash(cx, cy);
            if (star > 0.9965) lum = Math.max(lum, 0.3 + 0.35 * Math.abs(Math.sin(t * 1.3 + star * 200)));
            for (let k = 0; k < 2; k++) {
                const hem = (k === 0 ? 0.72 : 0.5) + 0.06 * Math.sin(nx * (1.5 + 0.6 * k) + t * (0.16 + 0.05 * k) + k * 2.1)
                    + 0.04 * Math.sin(nx * 4.1 - t * 0.31 + k);
                const h = hem - ny; // height above the hem; below it there is no light
                if (h < 0 || h > 0.6) continue;
                const rise = Math.exp(-h / 0.28);
                const edge = 0.6 * Math.exp(-((h - 0.01) * (h - 0.01)) / 0.0006);
                const rays = vnoise(nx * 60 + k * 31 + t * 0.35, ny * 1.6 - t * 0.5);
                const streaks = vnoise(nx * 40 - t * 0.2 + k * 9, ny * 1.3 + t * 0.1);
                const fold = sst(0.3, 0.8, 0.5 + 0.5 * Math.sin(nx * 5.2 + k * 1.7 + t * 0.42 + 1.5 * Math.sin(nx * 1.3 - t * 0.2)));
                const band = (0.25 + 0.75 * sst(0.35, 0.8, rays)) * (0.45 + 0.55 * streaks) * (0.6 + 0.4 * fold);
                lum = Math.max(lum, 1.25 * (rise * band + edge) * (k === 0 ? 1 : 0.8));
            }
            return clamp(lum, 0, 1);
        }

        // Peaks Scene: layered mountain ranges at dusk. Nearer ranges are darker, each
        // skyline is rim-lit, and the ranges drift at different speeds for parallax.
        const PEAK_RANGES = [
            { base: 0.46, amp: 0.20, f: 0.9, off: 3.1, speed: 0.025, lum: 0.36 },
            { base: 0.58, amp: 0.18, f: 1.4, off: 11.7, speed: 0.045, lum: 0.32 },
            { base: 0.72, amp: 0.15, f: 2.1, off: 5.3, speed: 0.080, lum: 0.27 },
            { base: 0.86, amp: 0.11, f: 3.2, off: 21.4, speed: 0.130, lum: 0.22 }
        ];
        function peaks(nx, ny, t) {
            const A = W / H, SX = A * 0.7 + 0.02 * Math.sin(t * 0.05), SY = 0.24;
            const d = Math.hypot(nx - SX, ny - SY);
            // Dusk sky with a low sun behind the farthest range.
            let lum = 0.02 + 0.10 * sst(0.2, 0.6, ny) + 0.85 * Math.exp(-d * d / 0.004) + 0.2 * Math.exp(-d * d / 0.03)
                + 0.5 * (fbm(nx * 1.2 + t * 0.06, ny * 3, 3) - 0.3);
            for (let k = 0; k < PEAK_RANGES.length; k++) {
                const R = PEAK_RANGES[k];
                const r = clamp((ridge1(nx * R.f + R.off + t * R.speed, 5) - 0.7) / 0.25, 0, 1);
                const skyline = R.base - R.amp * r;
                if (ny < skyline) continue;
                const depth = ny - skyline;
                let v = R.lum * (1 - 0.35 * sst(0, 0.5, depth));
                v += 0.9 * (fbm(nx * 1.5 + t * 0.2 + k * 4, ny * 5 - t * 0.08, 3) - 0.44);
                if (depth < 0.012) v = Math.max(v, 0.72 + 0.2 * vnoise(nx * 60 + k * 7, t * 0.4));
                v += 0.05 * (vnoise(nx * 40 + k * 9, ny * 70 + t * 0.8) - 0.5);
                lum = v; // nearer ranges are drawn later and cover farther ones
            }
            return clamp(lum, 0, 1);
        }

        const SCENES = {
            contours: contours,
            swell: swell,
            aurora: aurora,
            peaks: peaks
        };

        function resize() {
            if (!canvas) canvas = document.getElementById('studio-braille-canvas');
            if (!canvas) return;
            W = window.innerWidth;
            H = window.innerHeight;
            dpr = Math.min(window.devicePixelRatio || 1, 2);
            canvas.width = Math.round(W * dpr);
            canvas.height = Math.round(H * dpr);
            ctx = canvas.getContext('2d', { alpha: true });
            if (!ctx) return;
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

            cw = currentSettings?.brailleScene === 'blackhole' ? 8 : 9;
            ch = 16;
            fontSize = 13;
            cols = Math.ceil(W / cw);
            rows = Math.ceil(H / ch);

            nxs = new Float32Array(cols);
            for (let x = 0; x < cols; x++) nxs[x] = (x + 0.5) * cw / H;
            nys = new Float32Array(rows);
            for (let y = 0; y < rows; y++) nys[y] = (y + 0.5) * ch / H;
        }

        function draw(t) {
            if (!ctx || !currentSettings || cols === 0 || rows === 0) return;
            ctx.clearRect(0, 0, W, H);

            const activeColor = currentSettings.brailleSolidColor;
            const [r, g, b] = hexToRgb(activeColor);
            const stops = [currentSettings.brailleColor1, currentSettings.brailleColor2, currentSettings.brailleColor3];
            const mode = currentSettings.brailleGradient;
            let spatialColor;
            if (mode === 'horizontal' || mode === 'vertical') {
                spatialColor = ctx.createLinearGradient(0, 0, mode === 'horizontal' ? W : 0, mode === 'vertical' ? H : 0);
                stops.forEach((color, i) => spatialColor.addColorStop(i / 2, color));
            }
            function ink(luminance) {
                return spatialColor || (mode === 'intensity'
                    ? window.StudioBrailleTools.gradientColor(stops, luminance) : `rgb(${r}, ${g}, ${b})`);
            }
            ctx.font = `${fontSize}px 'Cascadia Code', ui-monospace, monospace`;
            ctx.textBaseline = 'top';
            const userOpacity = Number(currentSettings.bgOpacity) / 100;
            if (currentSettings.brailleScene === 'blackhole') {
                const sample = window.LoomBlackhole?.sampleBraille(cols * 2, rows * 4);
                if (!sample) return;
                const cellW = W / (sample.width / 2), cellH = H / (sample.height / 4);
                ctx.font = `${cellH * .88}px 'Cascadia Code', ui-monospace, monospace`;
                for (let y = 0; y < sample.height / 4; y++) for (let x = 0; x < sample.width / 2; x++) {
                    const dot = window.StudioBrailleTools.glyph(sample.pixels, sample.width, sample.height, x, y);
                    if (!dot.text) continue;
                    ctx.fillStyle = ink(dot.luminance);
                    ctx.globalAlpha = userOpacity * (.35 + .65 * Math.sqrt(dot.luminance));
                    ctx.fillText(dot.text, x * cellW, y * cellH);
                }
                ctx.globalAlpha = 1;
                return;
            }

            const sceneFn = SCENES[currentSettings.brailleScene] || SCENES.contours;
            const ramp = RAMPS.braille;
            const nRamp = ramp.length; // 8: 0 is space, 1..7 are glyphs

            // Buckets for glyphs 1 to 7
            const buckets = [[], [], [], [], [], [], [], []];
            const cut = 0.08;

            for (let y = 0; y < rows; y++) {
                const ny = nys[y];
                const py = y * ch;
                for (let x = 0; x < cols; x++) {
                    const l = sceneFn(nxs[x], ny, t, x, y);
                    if (l <= cut) continue;
                    const clampedL = l > 1 ? 1 : l;
                    const idx = Math.min(nRamp - 1, Math.floor(clampedL * nRamp));
                    if (idx === 0) continue;
                    buckets[idx].push(x * cw, py, ramp[idx]);
                }
            }

            ctx.font = `${fontSize}px 'JetBrains Mono', 'Cascadia Code', 'Fira Code', ui-monospace, monospace`;
            ctx.textBaseline = 'top';

            const isVivid = currentSettings.highlight === 'vivid';

            for (let k = 1; k < 8; k++) {
                const bArr = buckets[k];
                if (!bArr.length) continue;
                const lumFrac = Math.pow(k / 7, 1.15);
                let alpha = (0.12 + 0.72 * lumFrac) * userOpacity;
                if (isVivid) alpha = Math.min(1, alpha * 1.35);
                ctx.fillStyle = ink(k / 7);
                ctx.globalAlpha = alpha;
                for (let i = 0; i < bArr.length; i += 3) {
                    ctx.fillText(bArr[i + 2], bArr[i], bArr[i + 1]);
                }
            }
            ctx.globalAlpha = 1;
        }

        function loop(now) {
            if (!running) return;
            rafId = requestAnimationFrame(loop);
            if (document.hidden) return;

            const targetInterval = 1000 / (currentSettings?.brailleScene === 'blackhole' ? Math.min(15, currentSettings.fps) : currentSettings?.fps || 30);
            if (now - lastDraw < targetInterval - 1) return;

            const dt = Math.min(0.1, (now - lastTime) / 1000);
            lastTime = now;
            lastDraw = now;

            const speed = (window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches)
                ? 0
                : 0.8;
            tAcc += dt * speed;

            draw(tAcc);
        }

        function start() {
            if (running) return;
            running = true;
            lastTime = performance.now();
            lastDraw = 0;
            rafId = requestAnimationFrame(loop);
        }

        function stop() {
            running = false;
            if (rafId !== null) {
                cancelAnimationFrame(rafId);
                rafId = null;
            }
            if (ctx) ctx.clearRect(0, 0, W, H);
            window.StudioBrailleBH?.stop();
        }

        function setAppearance(newSettings) {
            const sceneChanged = currentSettings?.brailleScene !== newSettings.brailleScene;
            currentSettings = newSettings;
            const shouldRun = newSettings.theme === 'studio' && newSettings.ambience === 'braille';
            if (shouldRun && newSettings.brailleScene === 'blackhole' && window.StudioBrailleBH) {
                if (running) {
                    running = false;
                    if (rafId !== null) {
                        cancelAnimationFrame(rafId);
                        rafId = null;
                    }
                    if (ctx) ctx.clearRect(0, 0, W, H);
                }
                const activeBase = newSettings.baseColor === 'custom'
                    ? newSettings.customBaseColor
                    : (baseColors[newSettings.baseColor] || '#08090d');
                window.StudioBrailleBH.sync(newSettings, {
                    baseHex: activeBase,
                    isLight: isLightHex(activeBase),
                    hasWallpaper: newSettings.bgImage !== 'none'
                });
                return;
            }
            window.StudioBrailleBH?.stop();
            if (!canvas || sceneChanged) resize();
            if (shouldRun) {
                if (!running) start();
                else draw(tAcc);
            } else {
                if (running) stop();
            }
        }

        window.addEventListener('resize', () => {
            if (currentSettings && currentSettings.theme === 'studio' && currentSettings.ambience === 'braille') {
                if (currentSettings.brailleScene === 'blackhole' && window.StudioBrailleBH?.getMode()) {
                    window.StudioBrailleBH.resize();
                    return;
                }
                resize();
                draw(tAcc);
            }
        });

        return {
            setAppearance,
            resize,
            start,
            stop
        };
    })();

    window.StudioBraille = StudioBraille;

    function exportedSettings() {
        const s = {
            theme: settings.theme,
            scene: settings.scene,
            font: settings.font,
            color: settings.color,
            grid: settings.grid,
            floor: settings.floor,
            stationary: settings.stationary,
            fps: settings.fps,
            blackhole: settings.blackhole,
            sceneProfile: {...settings.sceneProfile}
        };
        if (settings.theme === 'studio') {
            Object.assign(s, {
                customColor: settings.customColor,
                baseColor: settings.baseColor,
                customBaseColor: settings.customBaseColor,
                surfaceTone: settings.surfaceTone,
                customSurfaceColor: settings.customSurfaceColor,
                ...Object.fromEntries(['controlColor', 'textColor', 'mutedColor', 'borderColor', 'customBorders',
                    'successColor', 'warningColor', 'errorColor', 'telemetryColor', 'requestColor',
                    'verifiedColor', 'configuredColor', 'spinnerColor', 'faviconSpinnerColor', 'clothoSpinnerColor',
                    'subagentColor', 'brailleSolidColor'].map(field => [field, settings[field]])),
                highlight: settings.highlight,
                ambience: settings.ambience,
                brailleScene: settings.brailleScene,
                brailleGradient: settings.brailleGradient,
                brailleColor1: settings.brailleColor1,
                brailleColor2: settings.brailleColor2,
                brailleColor3: settings.brailleColor3,
                surface: settings.surface,
                bgImage: settings.bgImage,
                bgUrl: settings.bgUrl,
                bgOpacity: settings.bgOpacity,
                bgBlur: settings.bgBlur,
                effectScanlines: settings.effectScanlines,
                effectVignette: settings.effectVignette,
                effectGrain: settings.effectGrain,
                effectAura: settings.effectAura
            });
        }
        return s;
    }

    function apply(value, save = true, commit = save) {
        if (!applyingServer) editRevision++;
        const previous = {...settings};
        const prevActiveColor = (previous.color === 'custom'
            ? previous.customColor
            : (colors[previous.color] || '#ffffff')).toLowerCase();
        settings = normalize(value);
        const nextActiveColor = (settings.color === 'custom'
            ? settings.customColor
            : (colors[settings.color] || '#ffffff')).toLowerCase();
        if (settings.theme === 'studio') {
            // Prevent unmodified Exoloom purple/cyan defaults from bleeding into Studio mode.
            const hasExoloomTriad = settings.controlColor === defaults.controlColor
                && settings.customSurfaceColor === defaults.customSurfaceColor
                && settings.borderColor === defaults.borderColor;
            if (previous.theme !== 'studio' || hasExoloomTriad) {
                if (settings.controlColor === defaults.controlColor) settings.controlColor = studioBase.controlColor;
                if (settings.customSurfaceColor === defaults.customSurfaceColor) settings.customSurfaceColor = studioBase.customSurfaceColor;
                if (!settings.customBorders && settings.borderColor === defaults.borderColor) settings.borderColor = studioBase.borderColor;
            }
            if (settings.customSurfaceColor !== previous.customSurfaceColor
                && settings.customSurfaceColor !== defaults.customSurfaceColor
                && settings.customSurfaceColor !== studioBase.customSurfaceColor
                && settings.surfaceTone === previous.surfaceTone
                && settings.surfaceTone === 'auto') {
                settings.surfaceTone = 'custom';
            }
            const brailleUnchanged = settings.brailleSolidColor === previous.brailleSolidColor;
            if ((settings.brailleSolidColor === defaults.brailleSolidColor && nextActiveColor !== defaults.brailleSolidColor)
                || (brailleUnchanged && previous.brailleSolidColor === prevActiveColor && nextActiveColor !== prevActiveColor)) {
                settings.brailleSolidColor = nextActiveColor;
            }
        }
        if (commit) committed = {...settings};
        const root = document.documentElement;
        root.dataset.loomTheme = settings.theme;
        root.dataset.loomFont = settings.font;
        root.dataset.loomFloor = String(settings.floor);
        root.dataset.loomScene = settings.scene;
        root.dataset.loomHighlight = settings.highlight;
        root.dataset.loomAmbience = settings.ambience;
        root.dataset.loomBrailleScene = settings.brailleScene;
        root.dataset.loomSurface = settings.surface;
        root.dataset.loomEffectScanlines = String(settings.effectScanlines);
        root.dataset.loomEffectVignette = String(settings.effectVignette);
        root.dataset.loomEffectGrain = String(settings.effectGrain);
        root.dataset.loomEffectAura = String(settings.effectAura);

        const activeColor = settings.color === 'custom'
            ? settings.customColor
            : (colors[settings.color] || '#ffffff');
        root.style.setProperty('--scene-color', activeColor);
        if (settings.theme === 'studio') {
            root.style.setProperty('--accent', activeColor);
            root.style.setProperty('--cyan', activeColor);
            root.style.setProperty('--accent-dim', `color-mix(in srgb, ${activeColor} 18%, transparent)`);
        } else {
            root.style.removeProperty('--accent');
            root.style.removeProperty('--cyan');
            root.style.removeProperty('--accent-dim');
        }

        // Compute and set Studio base background and surface colors
        const activeBase = settings.baseColor === 'custom'
            ? settings.customBaseColor
            : (baseColors[settings.baseColor] || '#08090d');
        const isLightStudio = settings.theme === 'studio' && isLightHex(activeBase);
        root.dataset.loomPolarity = isLightStudio ? 'light' : 'dark';

        let activeSurface;
        if (settings.surfaceTone === 'custom') {
            activeSurface = settings.customSurfaceColor;
        } else if (settings.surfaceTone === 'matched') {
            activeSurface = activeBase;
        } else if (settings.surfaceTone === 'contrast') {
            const [br, bg, bb] = hexToRgb(activeBase);
            activeSurface = `rgb(${Math.min(255, br + 22)}, ${Math.min(255, bg + 24)}, ${Math.min(255, bb + 30)})`;
        } else {
            const [br, bg, bb] = hexToRgb(activeBase);
            activeSurface = `rgb(${Math.min(255, br + 10)}, ${Math.min(255, bg + 12)}, ${Math.min(255, bb + 16)})`;
        }

        root.style.setProperty('--studio-base', activeBase);
        root.style.setProperty('--studio-surface', activeSurface);
        for (const [field, token] of Object.entries({controlColor: 'controls', textColor: 'text', mutedColor: 'muted',
            successColor: 'success', warningColor: 'warning', errorColor: 'error', telemetryColor: 'telemetry',
            requestColor: 'request', verifiedColor: 'verified', configuredColor: 'configured', spinnerColor: 'spinner',
            faviconSpinnerColor: 'favicon-spinner', clothoSpinnerColor: 'clotho-spinner',
            subagentColor: 'subagent'})) {
            root.style.setProperty(`--studio-${token}`, settings[field]);
        }
        root.dataset.loomCustomBorders = String(settings.customBorders);
        root.style.setProperty('--studio-border', settings.borderColor);
        if (settings.theme === 'studio') {
            root.style.setProperty('--loom-neon-rgb', hexToRgb(activeColor).join(', '));
            root.style.setProperty('--loom-purple-rgb', hexToRgb(activeColor).join(', '));
            root.style.setProperty('--loom-success-rgb', hexToRgb(settings.successColor).join(', '));
        } else {
            for (const token of ['--loom-neon-rgb', '--loom-purple-rgb', '--loom-success-rgb']) root.style.removeProperty(token);
        }

        // Update Wallpaper on #studio-backdrop
        const backdrop = document.getElementById('studio-backdrop');
        if (backdrop) {
            const isStudio = settings.theme === 'studio';
            let imgSrc = '';
            if (isStudio && settings.bgImage !== 'none') {
                imgSrc = settings.bgImage === 'custom' ? settings.bgUrl : (bgMap[settings.bgImage] || '');
            }
            if (imgSrc) {
                backdrop.style.backgroundImage = `url("${imgSrc}")`;
                backdrop.style.opacity = String(settings.bgOpacity / 100);
                backdrop.style.filter = `blur(${settings.bgBlur}px)`;
                backdrop.style.display = 'block';
            } else {
                backdrop.style.backgroundImage = 'none';
                backdrop.style.display = 'none';
            }
        }

        if (save) {
            persistLocal();
            scheduleServerSave();
        }
        window.LoomBlackhole?.setAppearance(settings);
        if (window.LoomBlackhole) {
            // The Studio preset is authoritative. Enable/disable only changes
            // when the saved look asks for a different background.
            if (settings.blackhole === false) {
                if (window.LoomBlackhole.isEnabled()) window.LoomBlackhole.disable();
            } else if (!window.LoomBlackhole.isEnabled()) {
                window.LoomBlackhole.enable();
            }
        }
        window.StudioBraille?.setAppearance(settings);
        window.EXOBranding?.refresh();

        // Sync inputs
        for (const field of Object.keys(settings)) {
            const input = document.getElementById(`appearance-${field}`);
            if (input) {
                if (input.type === 'checkbox') input.checked = settings[field];
                else input.value = settings[field];
            }
        }
        const customColorInput = document.getElementById('appearance-customColor');
        if (customColorInput) customColorInput.value = settings.customColor;
        const customColorText = document.getElementById('appearance-customColorText');
        if (customColorText) customColorText.value = settings.customColor.toUpperCase();

        const customBaseColorInput = document.getElementById('appearance-customBaseColor');
        if (customBaseColorInput) customBaseColorInput.value = settings.customBaseColor;
        const customBaseColorText = document.getElementById('appearance-customBaseColorText');
        if (customBaseColorText) customBaseColorText.value = settings.customBaseColor.toUpperCase();

        const customSurfaceColorInput = document.getElementById('appearance-customSurfaceColor');
        if (customSurfaceColorInput) customSurfaceColorInput.value = settings.customSurfaceColor;
        const customSurfaceColorText = document.getElementById('appearance-customSurfaceColorText');
        if (customSurfaceColorText) customSurfaceColorText.value = settings.customSurfaceColor.toUpperCase();

        const opacityPill = document.getElementById('bg-opacity-val');
        if (opacityPill) opacityPill.textContent = `${settings.bgOpacity}%`;
        const blurPill = document.getElementById('bg-blur-val');
        if (blurPill) blurPill.textContent = `${settings.bgBlur}px`;

        const isExoloom = settings.theme === 'exoloom';
        const isStudio = settings.theme === 'studio';
        const isBraille = isStudio && settings.ambience === 'braille';
        const still = isExoloom && settings.scene !== 'animated';
        const flatStudio = isStudio && settings.ambience === 'flat';

        for (const field of ['grid','floor','stationary','fps']) {
            const input = document.getElementById(`appearance-${field}`);
            if (input) input.disabled = still || flatStudio;
        }
        const scene = document.getElementById('appearance-scene');
        if (scene) scene.disabled = !isExoloom;

        // Toggle UI field wrappers
        const wrapScene = document.getElementById('wrap-appearance-scene');
        if (wrapScene) wrapScene.style.display = isExoloom ? '' : 'none';

        const wrapCustomColor = document.getElementById('wrap-appearance-custom-color');
        if (wrapCustomColor) wrapCustomColor.style.display = (isStudio && settings.color === 'custom') ? '' : 'none';

        const wrapBaseColor = document.getElementById('wrap-appearance-base-color');
        if (wrapBaseColor) wrapBaseColor.style.display = isStudio ? '' : 'none';

        const wrapCustomBaseColor = document.getElementById('wrap-appearance-custom-base-color');
        if (wrapCustomBaseColor) wrapCustomBaseColor.style.display = (isStudio && settings.baseColor === 'custom') ? '' : 'none';

        const wrapSurfaceTone = document.getElementById('wrap-appearance-surface-tone');
        if (wrapSurfaceTone) wrapSurfaceTone.style.display = isStudio ? '' : 'none';

        const wrapCustomSurfaceTone = document.getElementById('wrap-appearance-custom-surface-tone');
        if (wrapCustomSurfaceTone) wrapCustomSurfaceTone.style.display = (isStudio && settings.surfaceTone === 'custom') ? '' : 'none';

        const wrapSurface = document.getElementById('wrap-appearance-surface');
        if (wrapSurface) wrapSurface.style.display = isStudio ? '' : 'none';

        const wrapBgImage = document.getElementById('wrap-appearance-bgImage');
        if (wrapBgImage) wrapBgImage.style.display = isStudio ? '' : 'none';

        const wrapBgUrl = document.getElementById('wrap-appearance-bgUrl');
        if (wrapBgUrl) wrapBgUrl.style.display = (isStudio && settings.bgImage === 'custom') ? '' : 'none';

        const wrapBgOpacity = document.getElementById('wrap-appearance-bgOpacity');
        if (wrapBgOpacity) wrapBgOpacity.style.display = (isStudio && (settings.bgImage !== 'none' || isBraille)) ? '' : 'none';

        const wrapBgBlur = document.getElementById('wrap-appearance-bgBlur');
        if (wrapBgBlur) wrapBgBlur.style.display = (isStudio && settings.bgImage !== 'none') ? '' : 'none';

        const wrapHighlight = document.getElementById('wrap-appearance-highlight');
        if (wrapHighlight) wrapHighlight.style.display = isStudio ? '' : 'none';

        const wrapAmbience = document.getElementById('wrap-appearance-ambience');
        if (wrapAmbience) wrapAmbience.style.display = isStudio ? '' : 'none';

        const wrapBrailleScene = document.getElementById('wrap-appearance-brailleScene');
        if (wrapBrailleScene) wrapBrailleScene.style.display = isBraille ? '' : 'none';
        const palette = document.getElementById('wrap-appearance-braille-palette');
        if (palette) palette.style.display = isBraille ? '' : 'none';

        const wrapEffects = document.getElementById('wrap-appearance-studio-effects');
        if (wrapEffects) wrapEffects.style.display = isStudio ? '' : 'none';
        document.dispatchEvent(new CustomEvent('loom-appearance-change', {detail: {previous, settings: {...settings}, save}}));
    }

    // Studio edits are previews: they update the live page but do not become
    // the Loom default until the user explicitly applies them.
    function preview(value) { apply(value, false, false); }
    function isDirty() {
        return Boolean(committed) && JSON.stringify(settings) !== JSON.stringify(committed);
    }

    window.EXOAppearance = {
        exportTheme: () => ({format: 'exo-studio-theme', version: 1, settings: {...settings}}),
        readTheme: value => {
            if (!value || value.format !== 'exo-studio-theme' || value.version !== 1
                || !value.settings || typeof value.settings !== 'object' || Array.isArray(value.settings)) {
                throw new Error('Choose an EXO Studio theme file (version 1).');
            }
            const imported = {};
            for (const [field, fallback] of Object.entries(defaults)) {
                if (!(field in value.settings)) continue;
                const item = value.settings[field];
                if (typeof item !== typeof fallback || (typeof item === 'number' && !Number.isFinite(item))) {
                    throw new Error(`Invalid theme setting: ${field}`);
                }
                imported[field] = item;
            }
            return normalize({...defaults, ...imported, theme: imported.theme || 'studio'});
        },
        settings: exportedSettings,
        snapshot: () => ({...settings}),
        committed: () => ({...committed}),
        preview,
        saveNow,
        commit,
        isDirty,
        revert: () => { if (committed) preview(committed); },
        previewPreset: async name => {
            const preset = await presetValue(name);
            if (preset) preview({...settings, ...preset});
        },
        previewResetStudio: () => preview({...settings, ...studioBase, ...presets.custom}),
        resetStudio: () => apply({...settings, ...studioBase, ...presets.custom}),
        presets,
        applyPreset: async name => {
            const preset = await presetValue(name);
            if (preset) apply({...settings, ...preset});
        },
        apply,
        reset: () => apply({...defaults}),
        colors,
        baseColors
    };

    apply(settings, false, true);
    // Pick up an appearance applied from another browser of this Loom,
    // without disturbing an open Studio draft.
    const refreshFromLoom = () => {
        if (!document.hidden && !saveTimer && !isDirty()
            && !document.getElementById('studio-editor')?.open
            && document.getElementById('modal-settings')?.classList.contains('hidden') !== false) {
            void loadServerAppearance();
        }
    };
    window.addEventListener('focus', refreshFromLoom);
    document.addEventListener('visibilitychange', refreshFromLoom);

    // Other open tabs share these saved preferences, but retain their own
    // in-memory settings until explicitly notified. Do not write back here.
    window.addEventListener('storage', event => {
        if (event.storageArea !== localStorage || event.key !== key || !event.newValue) return;
        try {
            const value = JSON.parse(event.newValue);
            if (value && typeof value === 'object' && !Array.isArray(value)) apply(value, false, true);
        } catch {}
    });

    document.addEventListener('DOMContentLoaded', () => {
        const panel = document.getElementById('appearance-controls');
        const studioOpen = () => Boolean(document.getElementById('studio-editor')?.open);
        const settingsOpen = () => document.getElementById('modal-settings')?.classList.contains('hidden') === false;
        const change = value => ((studioOpen() || settingsOpen()) ? preview(value) : apply(value));
        panel?.addEventListener('change', async event => {
            const id = event.target.id;
            const field = id.replace('appearance-', '');
            const value = event.target.type === 'checkbox' ? event.target.checked : event.target.value;

            if (field === 'customColorText') {
                const hex = normalizeHex(value);
                change({...settings, customColor: hex, color: 'custom'});
                return;
            }
            if (field === 'customColor') {
                change({...settings, customColor: value, color: 'custom'});
                return;
            }
            if (field === 'customBaseColorText') {
                const hex = normalizeHex(value);
                change({...settings, customBaseColor: hex, baseColor: 'custom'});
                return;
            }
            if (field === 'customBaseColor') {
                change({...settings, customBaseColor: value, baseColor: 'custom'});
                return;
            }
            if (field === 'customSurfaceColorText') {
                const hex = normalizeHex(value);
                change({...settings, customSurfaceColor: hex, surfaceTone: 'custom'});
                return;
            }
            if (field === 'customSurfaceColor') {
                change({...settings, customSurfaceColor: value, surfaceTone: 'custom'});
                return;
            }

            if (!Object.hasOwn(settings, field)) return;
            const next = {...settings, [field]: value};
            if (field === 'theme' && value === 'exoloom') {
                const saved = savedExoloomDefault();
                Object.assign(next, saved ? {...saved, theme: 'exoloom'} : await presetValue('exoloom'));
            }
            if (field === 'theme' && value === 'legacy') {
                Object.assign(next, presets.legacy);
            }
            if (field === 'theme' && value === 'studio') {
                Object.assign(next, presets.custom);
                try {
                    const studio = JSON.parse(localStorage.getItem('exo-studio-v1') || 'null');
                    if (studio && typeof studio === 'object') Object.assign(next, studio, {theme: 'studio'});
                } catch {}
            }
            change(next);
        });

        // Live input listeners for color and sliders for immediate visual feedback
        panel?.addEventListener('input', event => {
            const id = event.target.id;
            if (/^appearance-braille(?:Color[123]|SolidColor)$/.test(id)) {
                change({...settings, [id.replace('appearance-', '')]: event.target.value});
                return;
            }
            if (id === 'appearance-customColor') {
                apply({...settings, customColor: event.target.value, color: 'custom'}, false);
            } else if (id === 'appearance-customColorText') {
                const val = event.target.value.trim();
                if (/^#?[0-9a-fA-F]{3,6}$/.test(val)) {
                    apply({...settings, customColor: normalizeHex(val), color: 'custom'}, false);
                }
            } else if (id === 'appearance-customBaseColor') {
                apply({...settings, customBaseColor: event.target.value, baseColor: 'custom'}, false);
            } else if (id === 'appearance-customBaseColorText') {
                const val = event.target.value.trim();
                if (/^#?[0-9a-fA-F]{3,6}$/.test(val)) {
                    apply({...settings, customBaseColor: normalizeHex(val), baseColor: 'custom'}, false);
                }
            } else if (id === 'appearance-customSurfaceColor') {
                apply({...settings, customSurfaceColor: event.target.value, surfaceTone: 'custom'}, false);
            } else if (id === 'appearance-customSurfaceColorText') {
                const val = event.target.value.trim();
                if (/^#?[0-9a-fA-F]{3,6}$/.test(val)) {
                    apply({...settings, customSurfaceColor: normalizeHex(val), surfaceTone: 'custom'}, false);
                }
            } else if (id === 'appearance-bgOpacity') {
                const pill = document.getElementById('bg-opacity-val');
                if (pill) pill.textContent = `${event.target.value}%`;
                const backdrop = document.getElementById('studio-backdrop');
                if (backdrop) backdrop.style.opacity = String(event.target.value / 100);
                window.StudioBraille?.setAppearance({...settings, bgOpacity: Number(event.target.value)});
            } else if (id === 'appearance-bgBlur') {
                const pill = document.getElementById('bg-blur-val');
                if (pill) pill.textContent = `${event.target.value}px`;
                const backdrop = document.getElementById('studio-backdrop');
                if (backdrop) backdrop.style.filter = `blur(${event.target.value}px)`;
            }
        });

        // Reset is an explicit choice, so it saves. A preview would be reverted when Settings closes.
        document.getElementById('appearance-reset')?.addEventListener('click', () => apply({...defaults}));
        apply(settings, false);
        void loadServerAppearance();
    });
})();
