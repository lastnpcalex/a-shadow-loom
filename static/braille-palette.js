/* Shared color interpolation and the Unicode 2-by-4 Braille dot layout. */
window.StudioBrailleTools = (() => {
    function gradientColor(stops, fraction) {
        const t = Math.max(0, Math.min(1, fraction)) * (stops.length - 1);
        const i = Math.min(stops.length - 2, Math.floor(t));
        const a = stops[i].match(/\w\w/g).map(v => parseInt(v, 16));
        const b = stops[i + 1].match(/\w\w/g).map(v => parseInt(v, 16));
        return '#' + a.map((v, k) => Math.round(v + (b[k] - v) * (t - i)).toString(16).padStart(2, '0')).join('');
    }
    function glyph(pixels, width, height, cellX, cellY) {
        // readRenderTargetPixels starts at the bottom; Unicode dots start at top left.
        const bits = [[0, 3], [1, 4], [2, 5], [6, 7]];
        let mask = 0, luminance = 0;
        for (let y = 0; y < 4; y++) for (let x = 0; x < 2; x++) {
            const px = cellX * 2 + x, py = cellY * 4 + y;
            if (px >= width || py >= height) continue;
            const i = ((height - 1 - py) * width + px) * 4;
            const l = (pixels[i] * .2126 + pixels[i + 1] * .7152 + pixels[i + 2] * .0722) / 255;
            luminance += l / 8;
            if (l > .10) mask |= 1 << bits[y][x];
        }
        return {text: mask ? String.fromCharCode(0x2800 + mask) : '', luminance};
    }
    return {gradientColor, glyph};
})();
