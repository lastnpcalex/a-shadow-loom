/* Shared braille loading art: decodes the baked black-hole GIF once and paints
 * it with the braille palette, so the page/branch loading splash and Studio's
 * previews are the same animation instead of two hand-maintained lookalikes.
 * Depends on: window.StudioBrailleTools (braille-palette.js) for intensity mode.
 */
(() => {
    'use strict';
    const SHEET_URL = '/static/img/blackhole-spinner-sheet.png';
    const GIF_URL = '/static/img/blackhole-spinner.gif';
    const FRAME_MS = 80;
    const CELL_W = 9;
    const CELL_H = 15;
    const FONT = 13;
    const ART_WIDTH = 240;
    const ART_HEIGHT = 136;
    // Unicode dot order for a 2x4 braille cell: [x][y] -> bit.
    const DOTS = [[0, 3], [1, 4], [2, 5], [6, 7]];
    let frames = null;
    let decoding = false;
    let failed = false;
    let decodeStartedAt = 0;
    let cachedTintKey = '';
    let cachedTintedFrames = null;

    // Baked frame 0 of the real black hole spinner as base64 PNG. Decodes synchronously
    // in < 0.5ms so the splash shows the exact baked art on the very first frame without
    // any procedural stand-in flashing or blank delays.
    const FRAME0_PNG = 'data:image/png;base64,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';

    function initFrame0() {
        if (frames && frames.length) return;
        const img0 = new Image();
        img0.src = FRAME0_PNG;
        img0.onload = () => {
            if (frames && frames.length > 1) return;
            const c = document.createElement('canvas');
            c.width = ART_WIDTH;
            c.height = ART_HEIGHT;
            const ctx = c.getContext('2d');
            ctx.drawImage(img0, 0, 0);
            const raw = ctx.getImageData(0, 0, ART_WIDTH, ART_HEIGHT).data;
            const lums = new Uint16Array(ART_WIDTH * ART_HEIGHT);
            for (let p = 0; p < ART_WIDTH * ART_HEIGHT; p++) {
                const off = p * 4;
                if (raw[off + 3] === 0) {
                    lums[p] = 256;
                } else {
                    lums[p] = Math.min(255, Math.round(
                        (0.2126 * raw[off] + 0.7152 * raw[off + 1] + 0.0722 * raw[off + 2]) * 1.25
                    ));
                }
            }
            if (!frames || frames.length <= 1) {
                frames = [{width: ART_WIDTH, height: ART_HEIGHT, lums}];
                try { getTintedFrames(window.EXOAppearance?.snapshot?.() || {}); } catch (_) {}
            }
        };
    }
    initFrame0();

    function decode() {
        if ((frames && frames.length > 1) || decoding || failed) return;
        decoding = true;
        decodeStartedAt = performance.now();
        void (async () => {
            try {
                // High-performance path: load the 30-frame PNG spritesheet in a single GPU operation (< 10ms)
                const sheet = new Image();
                sheet.src = SHEET_URL;
                try {
                    await sheet.decode();
                    const sw = sheet.naturalWidth || 1440;
                    const sh = sheet.naturalHeight || 680;
                    const c = document.createElement('canvas');
                    c.width = sw;
                    c.height = sh;
                    const ctx = c.getContext('2d');
                    ctx.drawImage(sheet, 0, 0);
                    const raw = ctx.getImageData(0, 0, sw, sh).data;
                    const decoded = [];
                    for (let i = 0; i < 30; i++) {
                        const col = i % 6;
                        const row = Math.floor(i / 6);
                        const lums = new Uint16Array(ART_WIDTH * ART_HEIGHT);
                        for (let y = 0; y < ART_HEIGHT; y++) {
                            const srcY = row * ART_HEIGHT + y;
                            for (let x = 0; x < ART_WIDTH; x++) {
                                const srcX = col * ART_WIDTH + x;
                                const srcOffset = (srcY * sw + srcX) * 4;
                                const dstIdx = y * ART_WIDTH + x;
                                if (raw[srcOffset + 3] === 0) {
                                    lums[dstIdx] = 256;
                                } else {
                                    lums[dstIdx] = Math.min(255, Math.round(
                                        (0.2126 * raw[srcOffset] + 0.7152 * raw[srcOffset + 1] + 0.0722 * raw[srcOffset + 2]) * 1.25
                                    ));
                                }
                            }
                        }
                        decoded.push({width: ART_WIDTH, height: ART_HEIGHT, lums});
                    }
                    frames = decoded;
                    cachedTintKey = '';
                    try { getTintedFrames(window.EXOAppearance?.snapshot?.() || {}); } catch (_) {}
                    return;
                } catch {
                    // Spritesheet unavailable; proceed to GIF decoder fallback below
                }

                if ('ImageDecoder' in window) {
                    const response = await fetch(GIF_URL, {cache: 'force-cache'});
                    if (!response.ok) throw new Error('loader gif unavailable');
                    const decoder = new ImageDecoder({
                        data: await response.arrayBuffer(), type: 'image/gif'});
                    await decoder.tracks.ready;
                    const count = decoder.tracks.selectedTrack?.frameCount || 0;
                    if (!count) throw new Error('loader gif has no frames');
                    const decoded = [];
                    for (let i = 0; i < count; i++) {
                        const {image} = await decoder.decode({frameIndex: i});
                        const w = image.displayWidth;
                        const h = image.displayHeight;
                        const frameCanvas = document.createElement('canvas');
                        frameCanvas.width = w;
                        frameCanvas.height = h;
                        const ctx = frameCanvas.getContext('2d');
                        ctx.drawImage(image, 0, 0);
                        const imgData = ctx.getImageData(0, 0, w, h);
                        const raw = imgData.data;
                        image.close();

                        const numPixels = w * h;
                        const lums = new Uint16Array(numPixels);
                        for (let p = 0; p < numPixels; p++) {
                            const offset = p * 4;
                            if (raw[offset + 3] === 0) {
                                lums[p] = 256;
                            } else {
                                lums[p] = Math.min(255, Math.round(
                                    (0.2126 * raw[offset] + 0.7152 * raw[offset + 1] + 0.0722 * raw[offset + 2]) * 1.25
                                ));
                            }
                        }
                        decoded.push({width: w, height: h, lums});
                    }
                    frames = decoded;
                    cachedTintKey = '';
                    try { getTintedFrames(window.EXOAppearance?.snapshot?.() || {}); } catch (_) {}
                    return;
                }

                const image = new Image();
                image.src = GIF_URL;
                await image.decode();
                const w = image.naturalWidth || ART_WIDTH;
                const h = image.naturalHeight || ART_HEIGHT;
                const c = document.createElement('canvas');
                c.width = w;
                c.height = h;
                const ctx = c.getContext('2d');
                ctx.drawImage(image, 0, 0);
                const imgData = ctx.getImageData(0, 0, w, h);
                const raw = imgData.data;
                const numPixels = w * h;
                const lums = new Uint16Array(numPixels);
                for (let p = 0; p < numPixels; p++) {
                    const offset = p * 4;
                    if (raw[offset + 3] === 0) {
                        lums[p] = 256;
                    } else {
                        lums[p] = Math.min(255, Math.round(
                            (0.2126 * raw[offset] + 0.7152 * raw[offset + 1] + 0.0722 * raw[offset + 2]) * 1.25
                        ));
                    }
                }
                frames = [{width: w, height: h, lums}];
                try { getTintedFrames(window.EXOAppearance?.snapshot?.() || {}); } catch (_) {}
            } catch {
                failed = true;
            } finally {
                decoding = false;
            }
        })();
    }

    function palette(settings = {}) {
        const custom = [settings.brailleColor1 || '#38bdf8', settings.brailleColor2 || '#c084fc',
                        settings.brailleColor3 || '#fb7185'];
        if (settings.brailleLoaderShades === false) return custom;
        // Shades of one colour keep the dithered art coherent; three unrelated
        // hues speckle it, which is what the baked art never did.
        return shadeStops(custom[1]) || custom;
    }

    function hexToRgb(hex) {
        const value = String(hex || '').replace('#', '').trim();
        const full = value.length === 3 ? value.split('').map(c => c + c).join('') : value;
        if (!/^[0-9a-f]{6}$/i.test(full)) return null;
        const number = parseInt(full, 16);
        return [(number >> 16) & 255, (number >> 8) & 255, number & 255];
    }

    function rgbToHex(rgb) {
        return '#' + rgb.map(channel => Math.max(0, Math.min(255, Math.round(channel)))
            .toString(16).padStart(2, '0')).join('');
    }

    /** Dark / base / light stops of one colour, like the baked art's own ramp. */
    function shadeStops(base) {
        const rgb = hexToRgb(base);
        if (!rgb) return null;
        const [r, g, b] = rgb.map(channel => channel / 255);
        const max = Math.max(r, g, b);
        const min = Math.min(r, g, b);
        const lightness = (max + min) / 2;
        const delta = max - min;
        const saturation = delta === 0 ? 0 : delta / (1 - Math.abs(2 * lightness - 1));
        let hue = 0;
        if (delta !== 0) {
            if (max === r) hue = ((g - b) / delta) % 6;
            else if (max === g) hue = (b - r) / delta + 2;
            else hue = (r - g) / delta + 4;
            hue *= 60;
            if (hue < 0) hue += 360;
        }
        const at = level => {
            const chroma = (1 - Math.abs(2 * level - 1)) * saturation;
            const second = chroma * (1 - Math.abs(((hue / 60) % 2) - 1));
            const match = level - chroma / 2;
            const pick = hue < 60 ? [chroma, second, 0] : hue < 120 ? [second, chroma, 0]
                : hue < 180 ? [0, chroma, second] : hue < 240 ? [0, second, chroma]
                : hue < 300 ? [second, 0, chroma] : [chroma, 0, second];
            return rgbToHex(pick.map(channel => (channel + match) * 255));
        };
        return [at(Math.max(0.05, lightness * 0.3)), at(lightness),
                at(Math.min(0.95, lightness + (1 - lightness) * 0.85))];
    }

    /** Alpha kept at the dim end of the art (colour 1), 1 = flat tint. */
    function dimOpacity(settings = {}) {
        const value = Number(settings.brailleLoaderOpacity);
        return Number.isFinite(value) ? Math.min(100, Math.max(0, value)) / 100 : .15;
    }

    /** Tone curve for the art: 50 is neutral, higher deepens the shadows. */
    function shadingGamma(settings = {}) {
        const value = Number(settings.brailleLoaderShading);
        return Number.isFinite(value)
            ? Math.pow(2, (Math.min(100, Math.max(0, value)) - 50) / 50) : 1.1487;
    }

    /** Where each colour sits along the art's brightness, ascending 0..1. */
    function stopPositions(settings = {}) {
        const read = (value, fallback) => {
            const number = Number(value);
            return Number.isFinite(number) ? Math.min(100, Math.max(0, number)) / 100 : fallback;
        };
        const first = Math.min(read(settings.brailleLoaderStop1, 0), .9);
        const second = Math.min(Math.max(read(settings.brailleLoaderStop2, .5), first + .02), .98);
        return [first, second, 1];
    }

    // The loader is a multi-tone raster, not a flat glyph tint. Map its
    // luminance through the three braille colours so the art keeps its depth
    // even when the background braille is set to a solid colour.
    let lutCache = {key: '', data: null};

    function loaderLut(stops, positions) {
        const key = `${stops.join('|')}@${positions.join('|')}`;
        if (lutCache.key === key) return lutCache.data;
        const strip = document.createElement('canvas');
        strip.width = 256;
        strip.height = 1;
        const context = strip.getContext('2d');
        const gradient = context.createLinearGradient(0, 0, 256, 0);
        stops.forEach((color, index) => gradient.addColorStop(positions[index], color));
        context.fillStyle = gradient;
        context.fillRect(0, 0, 256, 1);
        lutCache = {key, data: context.getImageData(0, 0, 256, 1).data};
        return lutCache.data;
    }

    // Generates pre-tinted offscreen canvases for all frames using 32-bit typed arrays.
    // Entire loop across all 30 frames takes ~2ms and completely avoids per-frame CPU math.
    function getTintedFrames(settings = {}) {
        if (!frames || !frames.length) return null;
        const stops = palette(settings);
        const positions = stopPositions(settings);
        const dim = dimOpacity(settings);
        const gamma = shadingGamma(settings);
        const key = `${stops.join('|')}@${positions.join('|')}@${dim}@${gamma}@${frames.length}`;
        if (cachedTintKey === key && cachedTintedFrames && cachedTintedFrames.length === frames.length) return cachedTintedFrames;

        const base = loaderLut(stops, positions);
        const lut32 = new Uint32Array(257);
        for (let lum = 0; lum < 256; lum++) {
            const shaped = Math.pow(lum / 255, gamma);
            const j = Math.min(255, Math.round(shaped * 255)) * 4;
            const r = base[j];
            const g = base[j + 1];
            const b = base[j + 2];
            const a = Math.max(0, Math.min(255, Math.round(255 * (dim + (1 - dim) * shaped))));
            // 32-bit little-endian RGBA: (A << 24) | (B << 16) | (G << 8) | R
            lut32[lum] = (a << 24) | (b << 16) | (g << 8) | r;
        }
        lut32[256] = 0; // Transparent

        const tintedList = [];
        for (const frame of frames) {
            const c = document.createElement('canvas');
            c.width = frame.width;
            c.height = frame.height;
            const ctx = c.getContext('2d');
            const imgData = ctx.createImageData(frame.width, frame.height);
            const d32 = new Uint32Array(imgData.data.buffer);
            const lums = frame.lums;
            const len = lums.length;
            for (let p = 0; p < len; p++) {
                d32[p] = lut32[lums[p]];
            }
            ctx.putImageData(imgData, 0, 0);
            tintedList.push(c);
        }
        cachedTintKey = key;
        cachedTintedFrames = tintedList;
        return cachedTintedFrames;
    }

    /** Paint one loader frame into `canvas` for the given appearance settings. */
    function paint(canvas, settings = {}, now = 0, frameIndex = null) {
        if (!canvas) return false;
        let cssW = canvas._cachedCssW;
        let cssH = canvas._cachedCssH;
        if (!cssW || !cssH) {
            cssW = canvas.clientWidth;
            cssH = canvas.clientHeight;
            if (!cssW || !cssH) return false;
            canvas._cachedCssW = cssW;
            canvas._cachedCssH = cssH;
        }
        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        const width = Math.round(cssW * dpr);
        const height = Math.round(cssH * dpr);
        if (canvas.width !== width || canvas.height !== height) {
            canvas.width = width;
            canvas.height = height;
            const ctx = canvas.getContext('2d');
            if (ctx) ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        }
        const ctx = canvas.getContext('2d');
        if (!ctx) return false;

        decode();
        const tintedFrames = getTintedFrames(settings);
        if (tintedFrames && tintedFrames.length) {
            ctx.clearRect(0, 0, cssW, cssH);
            const globalStartTime = window._brailleGlobalStartTime || (window._brailleGlobalStartTime = performance.now());
            const idx = frameIndex !== null ? frameIndex : Math.floor(((now || performance.now()) - globalStartTime) / FRAME_MS);
            const art = tintedFrames[Math.abs(Math.floor(idx)) % tintedFrames.length];
            const fw = art.width;
            const fh = art.height;
            if (fw && fh) {
                const scale = Math.min(cssW / fw, cssH / fh);
                const dw = fw * scale;
                const dh = fh * scale;
                ctx.drawImage(art, (cssW - dw) / 2, (cssH - dh) / 2, dw, dh);
                return true;
            }
        }
        return false;
    }

    /** Keep one canvas animated smoothly with VSync from the current settings; returns a stopper. */
    function attach(canvas, readSettings) {
        if (!canvas) return () => {};
        if (canvas._brailleLoaderStop) canvas._brailleLoaderStop();
        let running = true;
        let rafId = 0;
        const globalStartTime = window._brailleGlobalStartTime || (window._brailleGlobalStartTime = performance.now());
        let lastDrawnFrameIndex = -1;

        let resizeObserver = null;
        if (typeof ResizeObserver === 'function') {
            resizeObserver = new ResizeObserver(entries => {
                for (const entry of entries) {
                    if (entry.contentRect && entry.contentRect.width > 0 && entry.contentRect.height > 0) {
                        canvas._cachedCssW = entry.contentRect.width;
                        canvas._cachedCssH = entry.contentRect.height;
                    }
                }
            });
            try { resizeObserver.observe(canvas); } catch (_) {}
        }

        const loop = (now) => {
            if (!running) return;
            if (document.hidden) {
                rafId = requestAnimationFrame(loop);
                return;
            }

            // Frame timing locked directly to synchronized wall-clock elapsed time
            const frameIndex = Math.floor((now - globalStartTime) / FRAME_MS);
            if (frameIndex !== lastDrawnFrameIndex) {
                lastDrawnFrameIndex = frameIndex;
                let settings = {};
                try { settings = readSettings?.() || {}; } catch { /* keep defaults */ }
                paint(canvas, settings, now, frameIndex);
            }
            rafId = requestAnimationFrame(loop);
        };

        let initialSettings = {};
        try { initialSettings = readSettings?.() || {}; } catch { /* keep defaults */ }
        const initialNow = performance.now();
        const initialIndex = Math.floor((initialNow - globalStartTime) / FRAME_MS);
        paint(canvas, initialSettings, initialNow, initialIndex);
        lastDrawnFrameIndex = initialIndex;
        rafId = requestAnimationFrame(loop);

        const stop = () => {
            running = false;
            cancelAnimationFrame(rafId);
            if (resizeObserver) {
                try { resizeObserver.disconnect(); } catch (_) {}
                resizeObserver = null;
            }
            if (canvas._brailleLoaderStop === stop) canvas._brailleLoaderStop = null;
        };
        canvas._brailleLoaderStop = stop;
        return stop;
    }

    window.BrailleLoader = {
        attach, paint, decode, palette,
        GIF_URL, FRAME_MS, ART_WIDTH, ART_HEIGHT,
        _debug: () => ({ framesCount: frames?.length, decoding, failed, cachedTintedCount: cachedTintedFrames?.length }),
    };
    // Start the fetch and decode now, not when the first splash attaches
    decode();
})();
