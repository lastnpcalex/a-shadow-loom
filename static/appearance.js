/* Browser-local presentation; never changes server or conversation settings. */
(function () {
    'use strict';
    const key = 'exo-appearance-v1';
    const portal = location.hostname === 'portal.example.invalid';
    const defaults = {
        theme: portal ? 'exoloom' : 'legacy',
        font: 'readable',
        scene: 'animated',
        color: portal ? 'reference' : 'original',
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
        spinnerColor: '#94a3b8',
        faviconSpinnerColor: '#94a3b8',
        brailleSolidColor: '#94a3b8',
        highlight: 'subdued',
        ambience: 'flat',
        brailleScene: 'contours',
        brailleGradient: 'solid',
        brailleColor1: '#38bdf8',
        brailleColor2: '#c084fc',
        brailleColor3: '#fb7185',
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
        floor: portal,
        stationary: false,
        fps: 30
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

    let settings;
    try {
        const saved = JSON.parse(localStorage.getItem(key) || '{}');
        settings = {...defaults, ...saved};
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
                'telemetryColor', 'requestColor', 'verifiedColor', 'configuredColor', 'spinnerColor', 'faviconSpinnerColor']
                .map(field => [field, normalizeHex(value[field] || defaults[field])])),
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
            effectScanlines: value.effectScanlines === true,
            effectVignette: value.effectVignette === true,
            effectGrain: value.effectGrain === true,
            effectAura: value.effectAura === true,
            grid: value.grid === true,
            floor: value.floor === true,
            stationary: value.stationary === true,
            fps: [20,30,60].includes(Number(value.fps)) ? Number(value.fps) : 30
        };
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

        // Swell Scene: moonlit ocean wave with crest
        function swell(nx, ny, t, cx, cy) {
            const A = W / H, hz = 0.60, SX = A * 0.78, SY = 0.31, SR = 0.085;
            const d = Math.hypot(nx - SX, ny - SY), halo = Math.exp(-d * d / 0.03);
            let lum = 0;
            if (ny < hz + 0.012 * Math.sin(nx * 5 + t * 0.6)) {
                const g = ny / hz;
                lum = 0.09 + 0.30 * g * g;
                const cl = fbm(nx * 1.7 + t * 0.03, ny * 8, 4), band = sst(0.46, 0.7, cl) * sst(0.12, 0.8, g);
                if (band > 0.02) { const l = 0.2 + 0.6 * band * (0.4 + 1.5 * halo); if (l > lum) lum = l; }
                if (halo > 0.12 && lum < 0.15 + halo * 0.6) lum = 0.15 + halo * 0.6;
                if (d < SR) lum = 0.78 + 0.2 * Math.sin(d * 220 - t * 0.8);
                else if (ny < 0.5 && lum < 0.4) {
                    const h = hash(cx, cy);
                    if (h > 0.988) lum = 0.5 + 0.45 * Math.abs(Math.sin(t * 1.7 + h * 90));
                }
            } else {
                let k = -1, yk = 0;
                for (let i = 0; i < 6; i++) {
                    const y = hz + 0.015 + 0.058 * i + 0.011 * Math.sin(nx * (6 + 1.7 * i) + t * (0.7 + 0.15 * i) + i * 1.9) + 0.005 * Math.sin(nx * (19 + 2 * i) - t * (1.1 + 0.2 * i));
                    if (ny >= y) { k = i; yk = y; }
                }
                if (k < 0) lum = 0.2;
                else {
                    const dd = ny - yk;
                    lum = 0.16 + 0.05 * k + 0.22 * Math.exp(-dd * (26 - k * 2.5)) + 0.2 * (vnoise(nx * 26 + t * 0.25 * (k + 1), ny * 85) - 0.5);
                    if (dd < 0.007 + 0.0035 * k) lum = 0.62 + 0.35 * vnoise(nx * 60 + k * 5, ny * 30 + t);
                    const gx = Math.abs(nx - SX), w = 0.05 + (ny - hz) * 0.22;
                    if (gx < w) { const q = vnoise(nx * 55, ny * 110 + t * 1.4); if (q > 0.58) lum = Math.max(lum, 0.35 + 0.6 * (1 - gx / w) * (q - 0.5) * 2.2); }
                }
            }
            const C1X = 0.55, C1Y = 0.68, R1 = 0.46, C2X = 0.72, C2Y = 0.74 + 0.012 * Math.sin(t * 0.5), R2 = 0.36 + 0.008 * Math.sin(t * 0.7);
            const p1 = Math.hypot(nx - C1X, ny - C1Y), p2 = Math.hypot(nx - C2X, ny - C2Y), lim = 0.80 + 0.02 * Math.sin(nx * 9 + t);
            if (p1 < R1 && p2 > R2 && ny < lim) {
                const e1 = R1 - p1, e2 = p2 - R2, s = 0.5 + 0.5 * Math.sin(e2 * 80 + fbm(nx * 3, ny * 3, 3) * 7 - t * 0.7);
                lum = 0.22 + 0.38 * (1 - sst(0, 0.22, e2)) + 0.2 * s;
                if (e1 < 0.011 || (e2 < 0.014 && ny < 0.62) || ny > lim - 0.012) lum = 0.72 + 0.25 * s;
            } else if (ny < 0.8) {
                const TX = 0.96, TY = 0.47 + 0.01 * Math.sin(t * 0.5), dT = Math.hypot(nx - TX, ny - TY);
                if (dT < 0.2) { const q = vnoise(nx * 48 + t * 0.6, ny * 48 - t * 0.9); if (q > 0.52 + dT * 1.6) lum = 0.55 + 0.45 * q; }
            }
            return lum;
        }

        // Aurora Scene: celestial ribbon curtains
        function aurora(nx, ny, t, cx, cy) {
            const A = W / H, hz = 0.80;
            let best = 0;
            for (let k = 0; k < 3; k++) {
                const yc = 0.20 + 0.10 * k + 0.06 * Math.sin(nx * (2.6 + 0.7 * k) + t * (0.25 + 0.1 * k) + k * 1.7) + 0.03 * Math.sin(nx * 7.3 - t * 0.45 + k);
                const w = 0.075 + 0.025 * k, dy = ny - yc;
                if (dy < -0.3 * w || dy > 0.3 * w) continue;
                const prof = dy > 0 ? Math.exp(-dy * dy / 0.0007) : Math.exp(dy / w);
                if (prof < 0.04) continue;
                const ray = 0.45 + 0.55 * vnoise(nx * (60 + 10 * k) + k * 13, t * 0.35 + k);
                const body = 0.6 + 0.5 * vnoise(nx * 4 + t * 0.15, ny * 3 + k * 4);
                const l = prof * ray * body * (1.15 - 0.15 * k);
                if (l > best) best = l;
            }
            if (ny < hz) {
                const base = 0.08 + 0.12 * ny;
                return Math.max(base, best);
            }
            return 0.05 + best * 0.55 * (0.65 + 0.35 * Math.sin(ny * 160 + t * 1.8 + nx * 10));
        }

        // Peaks Scene: mountain ridgeline contours
        const PKL = [
            { b: 0.52, a: 0.26, f: 1.0, o: 3.1, s: 0.006 },
            { b: 0.60, a: 0.22, f: 1.5, o: 11.7, s: 0.010 },
            { b: 0.70, a: 0.19, f: 2.1, o: 5.3, s: 0.016 },
            { b: 0.79, a: 0.15, f: 3.0, o: 21.4, s: 0.024 },
            { b: 0.89, a: 0.10, f: 4.4, o: 8.8, s: 0.034 }
        ];
        function peaks(nx, ny, t, cx, cy) {
            let lum = 0.10 + 0.28 * sst(0, 0.62, ny);
            for (let k = 4; k >= 0; k--) {
                const L = PKL[k];
                const y0 = L.b - L.a * ridge1(nx * L.f + L.o + t * L.s, 4);
                if (ny >= y0) {
                    const dd = ny - y0;
                    const peakLum = [0.58, 0.46, 0.36, 0.27, 0.17][k] + 0.14 * fbm(nx * 9 + k * 5, ny * 12, 3);
                    return clamp(peakLum * (1 - dd * 0.5), 0.1, 1);
                }
            }
            return lum;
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

            const speed = (currentSettings?.stationary || (window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches))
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
        }

        function setAppearance(newSettings) {
            const sceneChanged = currentSettings?.brailleScene !== newSettings.brailleScene;
            currentSettings = newSettings;
            const shouldRun = newSettings.theme === 'studio' && newSettings.ambience === 'braille';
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
            fps: settings.fps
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
                    'verifiedColor', 'configuredColor', 'spinnerColor', 'faviconSpinnerColor', 'brailleSolidColor'].map(field => [field, settings[field]])),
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

    function apply(value, save = true) {
        const previous = {...settings};
        settings = normalize(value);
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
            requestColor: 'request', verifiedColor: 'verified', configuredColor: 'configured', spinnerColor: 'spinner', faviconSpinnerColor: 'favicon-spinner'})) {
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

        if (save) { try {
            localStorage.setItem(key, JSON.stringify({...settings, version: 4}));
            if (settings.theme === 'studio') localStorage.setItem('exo-studio-v1', JSON.stringify(settings));
        } catch {} }
        window.LoomBlackhole?.setAppearance(settings);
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

    window.EXOAppearance = {
        exportTheme: () => ({format: 'exo-studio-theme', version: 1, settings: {...settings, theme: 'studio'}}),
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
            return normalize({...defaults, ...imported, theme: 'studio'});
        },
        settings: exportedSettings,
        snapshot: () => ({...settings}),
        resetStudio: () => apply({...settings, ...defaults, theme: 'studio', color: 'slate', ambience: 'braille', floor: false}),
        apply,
        reset: () => apply({...defaults}),
        colors,
        baseColors
    };

    apply(settings, false);

    // Other open tabs share these saved preferences, but retain their own
    // in-memory settings until explicitly notified. Do not write back here.
    window.addEventListener('storage', event => {
        if (event.storageArea !== localStorage || event.key !== key || !event.newValue) return;
        try {
            const value = JSON.parse(event.newValue);
            if (value && typeof value === 'object' && !Array.isArray(value)) apply(value, false);
        } catch {}
    });

    document.addEventListener('DOMContentLoaded', () => {
        const panel = document.getElementById('appearance-controls');
        panel?.addEventListener('change', event => {
            const id = event.target.id;
            const field = id.replace('appearance-', '');
            const value = event.target.type === 'checkbox' ? event.target.checked : event.target.value;

            if (field === 'customColorText') {
                const hex = normalizeHex(value);
                apply({...settings, customColor: hex, color: 'custom'});
                return;
            }
            if (field === 'customColor') {
                apply({...settings, customColor: value, color: 'custom'});
                return;
            }
            if (field === 'customBaseColorText') {
                const hex = normalizeHex(value);
                apply({...settings, customBaseColor: hex, baseColor: 'custom'});
                return;
            }
            if (field === 'customBaseColor') {
                apply({...settings, customBaseColor: value, baseColor: 'custom'});
                return;
            }
            if (field === 'customSurfaceColorText') {
                const hex = normalizeHex(value);
                apply({...settings, customSurfaceColor: hex, surfaceTone: 'custom'});
                return;
            }
            if (field === 'customSurfaceColor') {
                apply({...settings, customSurfaceColor: value, surfaceTone: 'custom'});
                return;
            }

            if (!Object.hasOwn(settings, field)) return;
            const next = {...settings, [field]: value};
            if (field === 'theme' && value === 'exoloom') {
                Object.assign(next, {scene:'animated', color:'reference', floor:true, stationary:false});
            }
            if (field === 'theme' && value === 'legacy' && (settings.color === 'reference' || settings.color === 'slate' || settings.color === 'sage' || settings.color === 'custom' || settings.color === 'navy' || settings.color === 'crimson')) {
                next.color = 'original';
            }
            if (field === 'theme' && value === 'studio') {
                Object.assign(next, {color: 'slate', baseColor: 'obsidian', surfaceTone: 'auto', highlight: 'subdued', ambience: 'braille', brailleScene: 'contours', floor: false});
                try {
                    const studio = JSON.parse(localStorage.getItem('exo-studio-v1') || 'null');
                    if (studio && typeof studio === 'object') Object.assign(next, studio, {theme: 'studio'});
                } catch {}
            }
            apply(next);
        });

        // Live input listeners for color and sliders for immediate visual feedback
        panel?.addEventListener('input', event => {
            const id = event.target.id;
            if (/^appearance-braille(?:Color[123]|SolidColor)$/.test(id)) {
                apply({...settings, [id.replace('appearance-', '')]: event.target.value});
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
                window.StudioBraille?.setAppearance({...settings, bgOpacity: event.target.value});
            } else if (id === 'appearance-bgBlur') {
                const pill = document.getElementById('bg-blur-val');
                if (pill) pill.textContent = `${event.target.value}px`;
                const backdrop = document.getElementById('studio-backdrop');
                if (backdrop) backdrop.style.filter = `blur(${event.target.value}px)`;
            }
        });

        document.getElementById('appearance-reset')?.addEventListener('click', () => window.EXOAppearance.reset());
        apply(settings, false);
    });
})();
