"""Braille dot mapping, palette controls, and opt-in real WebGL acceptance."""
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_braille_dot_order_and_palette():
    pw = pytest.importorskip('playwright.sync_api')
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.add_script_tag(path=str(ROOT / 'static/braille-palette.js'))
        assert page.evaluate("StudioBrailleTools.gradientColor(['#000000','#ff0000','#ffffff'], .5)") == '#ff0000'
        assert page.evaluate("StudioBrailleTools.gradientColor(['#000000','#ffffff'], .5)") == '#808080'
        result = page.evaluate('''() => {
            const pixels = new Uint8Array(2 * 4 * 4);
            // Top-left is dot 1; bottom-right is dot 8. WebGL storage is inverted.
            for (const i of [6 * 4, 1 * 4]) pixels.fill(255, i, i + 4);
            return StudioBrailleTools.glyph(pixels, 2, 4, 0, 0).text.charCodeAt(0);
        }''')
        assert result == 0x2881
        browser.close()


@pytest.mark.skipif(not os.getenv('LOOM_TEST_THREE_JS'), reason='Set LOOM_TEST_THREE_JS to the deployed Three r128 file for GPU acceptance')
def test_real_schwarzschild_braille(tmp_path):
    pw = pytest.importorskip('playwright.sync_api')
    three = Path(os.environ['LOOM_TEST_THREE_JS'])
    html = '''<!doctype html><html><head><meta charset="utf-8">
        <link rel="stylesheet" href="/static/style.css"><link rel="stylesheet" href="/static/appearance.css">
        <script src="/three.js"></script><script src="/static/braille-palette.js"></script>
        <script src="/static/appearance.js"></script></head><body>
        <div id="blackhole-container"></div><canvas id="studio-braille-canvas"></canvas>
        <p id="braille-blackhole-status"></p><script src="/static/blackhole.js"></script></body></html>'''
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(args=['--enable-webgl', '--use-gl=angle', '--use-angle=swiftshader'])
        page = browser.new_page(viewport={'width': 800, 'height': 600}, reduced_motion='reduce')
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        def serve(route):
            url = route.request.url
            if url.endswith('/three.js'):
                route.fulfill(path=str(three), content_type='text/javascript')
            elif '/static/' in url:
                route.fulfill(path=str(ROOT / 'static' / url.split('/static/', 1)[1]))
            else:
                route.fulfill(body=html, content_type='text/html')
        page.route('**/*', serve)
        page.add_init_script("localStorage.setItem('exo-appearance-v1', JSON.stringify({theme:'studio', ambience:'braille', brailleScene:'blackhole', bgOpacity:100, stationary:true, brailleGradient:'intensity'}))")
        page.goto('http://braille.test/')
        page.wait_for_function("document.getElementById('braille-blackhole-status').textContent.includes('up to 15 fps')", timeout=30000)
        sample = page.evaluate('''() => {
            const frame = LoomBlackhole.sampleBraille(200, 152);
            return {width: frame.width, height: frame.height, bright: [...frame.pixels].filter((v,i) => i % 4 !== 3 && v > 25).length};
        }''')
        assert sample['bright'] > 100, sample
        assert sample['width'] == 200 and sample['height'] == 152
        page.evaluate('LoomBlackhole.disable()')
        assert page.evaluate('LoomBlackhole.sampleBraille(200, 152)') is None
        page.evaluate('LoomBlackhole.enable()')
        assert page.evaluate('LoomBlackhole.sampleBraille(200, 152).pixels.length') == 200 * 152 * 4
        page.screenshot(path=str(tmp_path / 'braille-blackhole.png'))
        if os.getenv('LOOM_BRAILLE_SCREENSHOT'):
            output = Path(os.environ['LOOM_BRAILLE_SCREENSHOT'])
            assert not output.exists(), 'Choose a new screenshot path'
            page.screenshot(path=str(output))
        page.evaluate("EXOAppearance.apply({...EXOAppearance.snapshot(), brailleScene:'contours', brailleGradient:'vertical', bgOpacity:0})")
        assert page.evaluate("EXOAppearance.snapshot().bgOpacity") == 0
        page.evaluate("EXOAppearance.apply({...EXOAppearance.snapshot(), theme:'legacy'})")
        assert page.locator('#studio-braille-canvas').is_hidden()
        assert not errors, errors
        browser.close()


def _studio_braille_fixture_html():
    return '''<!doctype html><html><head><meta charset="utf-8">
        <link rel="stylesheet" href="/static/style.css"><link rel="stylesheet" href="/static/appearance.css">
        <script src="/static/braille-palette.js"></script>
        <script src="/static/studio-braille-bh.js"></script>
        <script src="/static/appearance.js"></script></head><body>
        <div id="blackhole-container"></div><div id="studio-backdrop"></div>
        <canvas id="studio-braille-canvas"></canvas>
        <p id="braille-blackhole-status"></p></body></html>'''


def _serve_static_fixture(route):
    url = route.request.url
    if '/static/' in url:
        rel = url.split('/static/', 1)[1].split('?', 1)[0]
        path = ROOT / 'static' / rel
        if path.is_file():
            route.fulfill(path=str(path))
            return
    route.fulfill(body=_studio_braille_fixture_html(), content_type='text/html')


def test_studio_braille_bh_webgl2_and_light_dark_rendering():
    pw = pytest.importorskip('playwright.sync_api')
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(args=['--enable-webgl', '--use-gl=angle', '--use-angle=swiftshader'])
        page = browser.new_page(viewport={'width': 960, 'height': 600}, reduced_motion='no-preference')
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.route('**/*', _serve_static_fixture)
        page.goto('http://braille.test/')

        page.evaluate("EXOAppearance.apply(EXOAppearance.presets.acidburnDark)")
        page.wait_for_function("window.__STUDIO_BRAILLE_BH_STATE__?.ready && window.__STUDIO_BRAILLE_BH_STATE__.frames >= 1", timeout=20000)

        dark_state = page.evaluate('''() => {
            const c = document.getElementById('studio-braille-bh-canvas');
            const c2 = document.createElement('canvas');
            c2.width = c.width; c2.height = c.height;
            const x = c2.getContext('2d');
            x.drawImage(c, 0, 0);
            const d = x.getImageData(0, 0, c2.width, c2.height).data;
            let colored = 0;
            for (let i = 0; i < d.length; i += 16) {
                if (d[i] > 30 || d[i + 1] > 30 || d[i + 2] > 35) colored++;
            }
            return {
                mode: StudioBrailleBH.getMode(),
                bhVisible: getComputedStyle(c).display !== 'none',
                c2dHidden: getComputedStyle(document.getElementById('studio-braille-canvas')).display === 'none',
                corner: [d[0], d[1], d[2], d[3]],
                colored,
                status: document.getElementById('braille-blackhole-status').textContent
            };
        }''')
        assert dark_state['mode'] == 'webgl2', dark_state
        assert dark_state['bhVisible'] and dark_state['c2dHidden'], dark_state
        assert dark_state['corner'][0] < 20 and dark_state['corner'][1] < 20 and dark_state['corner'][2] < 25, dark_state
        assert dark_state['colored'] > 500, dark_state
        assert 'WebGL2' in dark_state['status']

        frame1 = page.evaluate("document.getElementById('studio-braille-bh-canvas').toDataURL()")
        page.wait_for_timeout(240)
        frame2 = page.evaluate("document.getElementById('studio-braille-bh-canvas').toDataURL()")
        assert frame1 != frame2, 'Orbit Braille BH should animate when stationary=false'

        page.evaluate("EXOAppearance.apply({...EXOAppearance.snapshot(), stationary: true})")
        phi1 = page.evaluate("window.__STUDIO_BRAILLE_BH_STATE__.phi")
        page.wait_for_timeout(160)
        phi2 = page.evaluate("window.__STUDIO_BRAILLE_BH_STATE__.phi")
        assert phi1 == phi2, (phi1, phi2)

        page.evaluate("EXOAppearance.apply(EXOAppearance.presets.acidburnLight)")
        page.wait_for_function("window.__STUDIO_BRAILLE_BH_STATE__?.lightMode === true", timeout=15000)
        light_state = page.evaluate('''() => {
            const c = document.getElementById('studio-braille-bh-canvas');
            const c2 = document.createElement('canvas');
            c2.width = c.width; c2.height = c.height;
            const x = c2.getContext('2d');
            x.drawImage(c, 0, 0);
            const d = x.getImageData(0, 0, c2.width, c2.height).data;
            let inkPixels = 0;
            for (let i = 0; i < d.length; i += 16) {
                if (d[i] < 205 || d[i + 1] < 215 || d[i + 2] < 230) inkPixels++;
            }
            return {
                polarity: document.documentElement.dataset.loomPolarity,
                corner: [d[0], d[1], d[2], d[3]],
                inkPixels
            };
        }''')
        assert light_state['polarity'] == 'light', light_state
        assert light_state['corner'][0] > 225 and light_state['corner'][1] > 235 and light_state['corner'][2] > 240, light_state
        assert light_state['inkPixels'] > 500, light_state

        page.reload()
        page.wait_for_function(
            "window.__STUDIO_BRAILLE_BH_STATE__?.ready && window.__STUDIO_BRAILLE_BH_STATE__.frames >= 1 && window.__STUDIO_BRAILLE_BH_STATE__.lightMode === true",
            timeout=20000
        )
        reload_state = page.evaluate('''() => {
            const c = document.getElementById('studio-braille-bh-canvas');
            const c2 = document.createElement('canvas');
            c2.width = c.width; c2.height = c.height;
            const x = c2.getContext('2d');
            x.drawImage(c, 0, 0);
            const d = x.getImageData(0, 0, c2.width, c2.height).data;
            let inkPixels = 0;
            for (let i = 0; i < d.length; i += 16) {
                if (d[i] < 205 || d[i + 1] < 215 || d[i + 2] < 230) inkPixels++;
            }
            return {width: c.width, height: c.height, inkPixels};
        }''')
        assert reload_state['width'] >= 960 and reload_state['height'] >= 600 and reload_state['inkPixels'] > 500, reload_state

        page.evaluate("EXOAppearance.apply({...EXOAppearance.snapshot(), brailleScene: 'contours'})")
        assert page.evaluate("StudioBrailleBH.getMode()") is None
        assert page.evaluate("getComputedStyle(document.getElementById('studio-braille-bh-canvas')).display === 'none'")
        assert page.evaluate("getComputedStyle(document.getElementById('studio-braille-canvas')).display !== 'none'")
        assert not errors, errors
        browser.close()


def test_studio_braille_bh_2d_fallback_when_webgl2_unavailable():
    pw = pytest.importorskip('playwright.sync_api')
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={'width': 800, 'height': 500}, reduced_motion='no-preference')
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.add_init_script('''(() => {
            const orig = HTMLCanvasElement.prototype.getContext;
            HTMLCanvasElement.prototype.getContext = function (type, attrs) {
                if (type === 'webgl2') return null;
                return orig.call(this, type, attrs);
            };
        })();''')
        page.route('**/*', _serve_static_fixture)
        page.goto('http://braille.test/')

        page.evaluate("EXOAppearance.apply({...EXOAppearance.presets.acidburnDark, stationary: true})")
        page.wait_for_function("window.__STUDIO_BRAILLE_BH_STATE__?.mode === 'canvas2d'", timeout=20000)
        dark_ink = page.evaluate('''() => {
            const c = document.getElementById('studio-braille-canvas');
            const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
            let count = 0;
            for (let i = 3; i < d.length; i += 16) if (d[i] > 20) count++;
            return {mode: StudioBrailleBH.getMode(), count, visible: getComputedStyle(c).display !== 'none'};
        }''')
        assert dark_ink['mode'] == 'canvas2d' and dark_ink['visible'] and dark_ink['count'] > 200, dark_ink

        page.evaluate("EXOAppearance.apply({...EXOAppearance.presets.acidburnLight, stationary: true})")
        page.wait_for_function("window.__STUDIO_BRAILLE_BH_STATE__?.lightMode === true", timeout=20000)
        light_ink = page.evaluate('''() => {
            const c = document.getElementById('studio-braille-canvas');
            const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
            let count = 0;
            for (let i = 3; i < d.length; i += 16) if (d[i] > 20) count++;
            return {count};
        }''')
        assert light_ink['count'] > 200, light_ink
        assert not errors, errors
        browser.close()


def _extract_shader_source(js_source, var_name):
    import re
    pattern = rf'var\s+{re.escape(var_name)}\s*=\s*\[(.*?)\]\.join\(\s*[\'"]\\n[\'"]\s*\);'
    match = re.search(pattern, js_source, re.S)
    assert match is not None, f'Could not find shader {var_name} in static/studio-braille-bh.js'
    lines = re.findall(r"'((?:\\.|[^'\\])*)'", match.group(1))
    return '\n'.join(line.encode('utf-8').decode('unicode_escape') for line in lines)


def test_studio_braille_bh_shader_seam_and_mask_fixes():
    import re
    pw = pytest.importorskip('playwright.sync_api')
    src = (ROOT / 'static/studio-braille-bh.js').read_text(encoding='utf-8')
    quad_vs = _extract_shader_source(src, 'QUAD_VS')
    raytrace_fs = _extract_shader_source(src, 'RAYTRACE_FS')
    comp_fs = _extract_shader_source(src, 'COMP_FS')

    # Static GLSL contract checks for the 7 upstream fixes
    assert 'dFdx(' not in raytrace_fs
    assert 'dFdy(' not in raytrace_fs
    assert 'atan(gdir' not in raytrace_fs
    assert 'asin(' not in raytrace_fs
    for edge0_str, edge1_str in re.findall(r'smoothstep\(\s*([+-]?\d+(?:\.\d+)?)\s*,\s*([+-]?\d+(?:\.\d+)?)\s*,', raytrace_fs):
        assert float(edge0_str) < float(edge1_str), f'Invalid inverted smoothstep({edge0_str}, {edge1_str})'
    for token in (
        'vec4 vnoised(vec3 x)',
        'OCT_ROT',
        'OCT_ROT_T',
        'hScale',
        'u < 0.16 && du < 0.0',
        'dot(gdir, vec3(0.30, 0.35, 0.55))',
        '((ki % 3) + 3) % 3',
        'capPhi = 0.42',
        'bMask',
        'deflMask',
        'lensAmp',
    ):
        assert token in raytrace_fs, f'Missing expected fix token in RAYTRACE_FS: {token}'
    assert 'sampleIsoEff(' in comp_fs

    with pw.sync_playwright() as p:
        browser = p.chromium.launch(args=['--enable-webgl', '--use-gl=angle', '--use-angle=swiftshader'])
        page = browser.new_page()
        probes = page.evaluate('''([vsSrc, rayFsSrc, compFsSrc]) => {
            function compile(gl, type, src) {
                const s = gl.createShader(type);
                gl.shaderSource(s, src);
                gl.compileShader(s);
                if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) {
                    throw new Error(gl.getShaderInfoLog(s) || 'Shader compile failed');
                }
                return s;
            }
            function link(gl, vs, fs) {
                const prog = gl.createProgram();
                gl.attachShader(prog, compile(gl, gl.VERTEX_SHADER, vs));
                gl.attachShader(prog, compile(gl, gl.FRAGMENT_SHADER, fs));
                gl.linkProgram(prog);
                if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
                    throw new Error(gl.getProgramInfoLog(prog) || 'Program link failed');
                }
                return prog;
            }
            function rowJumpStats(px, w, h, yStart, yEnd, xStart, xEnd) {
                const rows = [];
                let maxR = 0;
                for (let y = yStart; y < yEnd; y++) {
                    let diff = 0;
                    for (let x = xStart; x < xEnd; x++) {
                        const i0 = ((y - 1) * w + x) * 4;
                        const i1 = (y * w + x) * 4;
                        diff += Math.abs(px[i1] - px[i0]) + Math.abs(px[i1 + 3] - px[i0 + 3]);
                        if (px[i1] > maxR) maxR = px[i1];
                    }
                    rows.push({ y, diff: diff / (xEnd - xStart) });
                }
                const sorted = rows.slice().sort((a, b) => a.diff - b.diff);
                const medianDiff = sorted[Math.floor(sorted.length / 2)].diff;
                const worst = sorted[sorted.length - 1];
                const centerRow = rows.find(r => r.y === 128) || { diff: 0 };
                return {
                    medianDiff,
                    maxR,
                    maxDiff: worst.diff,
                    maxRow: worst.y,
                    row128Diff: centerRow.diff,
                    ratioCenter: centerRow.diff / Math.max(medianDiff, 1e-4),
                    ratioMax: worst.diff / Math.max(medianDiff, 1e-4),
                };
            }

            const canvas = document.createElement('canvas');
            canvas.width = 256;
            canvas.height = 256;
            const gl = canvas.getContext('webgl2');
            if (!gl) throw new Error('WebGL2 unavailable');

            const vao = gl.createVertexArray();
            gl.bindVertexArray(vao);
            const vbo = gl.createBuffer();
            gl.bindBuffer(gl.ARRAY_BUFFER, vbo);
            gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);

            const rayProg = link(gl, vsSrc, rayFsSrc);
            const compProg = link(gl, vsSrc, compFsSrc);
            for (const prog of [rayProg, compProg]) {
                const loc = gl.getAttribLocation(prog, 'aPos');
                gl.enableVertexAttribArray(loc);
                gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
            }

            function makeTex(w, h, data, filter = gl.LINEAR) {
                const tex = gl.createTexture();
                gl.bindTexture(gl.TEXTURE_2D, tex);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, filter);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, filter);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
                gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, data);
                return tex;
            }

            const rtBh = makeTex(256, 256, null);
            const rtIso = makeTex(256, 256, null);
            const dummyTex = makeTex(4, 4, new Uint8Array(4 * 4 * 4).fill(128));
            const fbo = gl.createFramebuffer();
            gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
            gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, rtBh, 0);
            gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT1, gl.TEXTURE_2D, rtIso, 0);
            gl.drawBuffers([gl.COLOR_ATTACHMENT0, gl.COLOR_ATTACHMENT1]);

            function runRay(camPos, camX, camY, camZ, fovMult) {
                gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
                gl.viewport(0, 0, 256, 256);
                gl.useProgram(rayProg);
                gl.uniform2f(gl.getUniformLocation(rayProg, 'uResolution'), 256, 256);
                gl.uniform2f(gl.getUniformLocation(rayProg, 'uCssSize'), 1280, 720);
                gl.uniform1f(gl.getUniformLocation(rayProg, 'uTime'), 0.0);
                gl.uniform1f(gl.getUniformLocation(rayProg, 'uIsoPhase'), 0.0);
                gl.uniform1f(gl.getUniformLocation(rayProg, 'uFovMult'), fovMult);
                gl.uniform3f(gl.getUniformLocation(rayProg, 'uCamPos'), camPos[0], camPos[1], camPos[2]);
                gl.uniform3f(gl.getUniformLocation(rayProg, 'uCamX'), camX[0], camX[1], camX[2]);
                gl.uniform3f(gl.getUniformLocation(rayProg, 'uCamY'), camY[0], camY[1], camY[2]);
                gl.uniform3f(gl.getUniformLocation(rayProg, 'uCamZ'), camZ[0], camZ[1], camZ[2]);
                gl.uniform3f(gl.getUniformLocation(rayProg, 'uCamVel'), 0, 0, 0);
                gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, dummyTex);
                gl.uniform1i(gl.getUniformLocation(rayProg, 'uDiskTex'), 0);
                gl.activeTexture(gl.TEXTURE1); gl.bindTexture(gl.TEXTURE_2D, dummyTex);
                gl.uniform1i(gl.getUniformLocation(rayProg, 'uSpectrumTex'), 1);
                gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
                const bh = new Uint8Array(256 * 256 * 4);
                const iso = new Uint8Array(256 * 256 * 4);
                gl.readBuffer(gl.COLOR_ATTACHMENT0);
                gl.readPixels(0, 0, 256, 256, gl.RGBA, gl.UNSIGNED_BYTE, bh);
                gl.readBuffer(gl.COLOR_ATTACHMENT1);
                gl.readPixels(0, 0, 256, 256, gl.RGBA, gl.UNSIGNED_BYTE, iso);
                return { bh, iso };
            }

            // Probe A: atan branch cut where gdir.x < 0 and gdir.y crosses 0 at row 128
            const probeAOut = runRay(
                [0, -40, 0],
                [0.70710678, 0, -0.70710678],
                [0.70710678, 0, 0.70710678],
                [0, -1, 0],
                1.5
            );
            const probeA = rowJumpStats(probeAOut.iso, 256, 256, 16, 240, 16, 240);

            // Probe B: pole continuity near gdir = (0, 0, 1)
            const probeBOut = runRay(
                [28.284271, 0, -28.284271],
                [0, 1, 0],
                [0.70710678, 0, 0.70710678],
                [0.70710678, 0, -0.70710678],
                1.5
            );
            const probeB = rowJumpStats(probeBOut.iso, 256, 256, 16, 240, 16, 240);

            // Probe C: photon-ring / impactB masking near critical curve (impactB in [2.62, 2.82]) vs outer field
            const camR = 14.0;
            const u0 = 1.0 / camR;
            const fovC = 1.6;
            const probeCOut = runRay(
                [0, 0, camR],
                [1, 0, 0],
                [0, 1, 0],
                [0, 0, -1],
                fovC
            );
            let nearRingSum = 0, nearRingCount = 0;
            let outerSum = 0, outerCount = 0;
            for (let y = 0; y < 256; y++) {
                const py = -1.0 + 2.0 * (y + 0.5) / 256.0;
                for (let x = 0; x < 256; x++) {
                    const px = -1.0 + 2.0 * (x + 0.5) / 256.0;
                    const p2 = px * px + py * py;
                    const sinPsi = Math.sqrt(p2 / (p2 + fovC * fovC));
                    const impactB = sinPsi / (u0 * Math.sqrt(Math.max(1.0 - u0 * sinPsi * sinPsi, 1e-4)));
                    const idx = (y * 256 + x) * 4;
                    const captured = probeCOut.bh[idx + 3];
                    const isoVis = probeCOut.iso[idx + 3];
                    if (captured < 128 && impactB >= 2.62 && impactB <= 2.82) {
                        nearRingSum += isoVis;
                        nearRingCount++;
                    } else if (captured < 128 && impactB >= 5.0) {
                        outerSum += isoVis;
                        outerCount++;
                    }
                }
            }
            const probeC = {
                nearRingCount,
                nearRingMeanVis: nearRingCount ? nearRingSum / nearRingCount : -1,
                outerCount,
                outerMeanVis: outerCount ? outerSum / outerCount : -1,
            };

            // Probe D: COMP_FS 5-tap sampleIsoEff integration
            const cw = 160, ch = 112;
            const zeroBhTex = makeTex(cw, ch, new Uint8Array(cw * ch * 4));
            const isoData = new Uint8Array(cw * ch * 4).fill(255);
            // Cell (cx=5, cy=4) center in top-down CSS coords is (44, 63), which is (44, 49) in GL tex coords.
            // Zero out a 2x2 block [43..44] x [48..49] so center sample is 0 while 4 diagonal taps remain 1.
            for (let ty = 48; ty <= 49; ty++) {
                for (let tx = 43; tx <= 44; tx++) {
                    const off = (ty * cw + tx) * 4;
                    isoData[off] = 0; isoData[off + 1] = 0; isoData[off + 2] = 0; isoData[off + 3] = 0;
                }
            }
            const testIsoTex = makeTex(cw, ch, isoData);
            const compCanvas = document.createElement('canvas');
            compCanvas.width = cw; compCanvas.height = ch;
            const gl2 = compCanvas.getContext('webgl2');
            const cVao = gl2.createVertexArray(); gl2.bindVertexArray(cVao);
            const cVbo = gl2.createBuffer(); gl2.bindBuffer(gl2.ARRAY_BUFFER, cVbo);
            gl2.bufferData(gl2.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl2.STATIC_DRAW);
            const cProg = link(gl2, vsSrc, compFsSrc);
            const cLoc = gl2.getAttribLocation(cProg, 'aPos');
            gl2.enableVertexAttribArray(cLoc); gl2.vertexAttribPointer(cLoc, 2, gl2.FLOAT, false, 0, 0);
            function mkTex2(w, h, data) {
                const t = gl2.createTexture(); gl2.bindTexture(gl2.TEXTURE_2D, t);
                gl2.texParameteri(gl2.TEXTURE_2D, gl2.TEXTURE_MIN_FILTER, gl2.LINEAR);
                gl2.texParameteri(gl2.TEXTURE_2D, gl2.TEXTURE_MAG_FILTER, gl2.LINEAR);
                gl2.texParameteri(gl2.TEXTURE_2D, gl2.TEXTURE_WRAP_S, gl2.CLAMP_TO_EDGE);
                gl2.texParameteri(gl2.TEXTURE_2D, gl2.TEXTURE_WRAP_T, gl2.CLAMP_TO_EDGE);
                gl2.texImage2D(gl2.TEXTURE_2D, 0, gl2.RGBA8, w, h, 0, gl2.RGBA, gl2.UNSIGNED_BYTE, data);
                return t;
            }
            const tBh2 = mkTex2(cw, ch, new Uint8Array(cw * ch * 4));
            const tIso2 = mkTex2(cw, ch, isoData);
            gl2.bindFramebuffer(gl2.FRAMEBUFFER, null);
            gl2.viewport(0, 0, cw, ch);
            gl2.useProgram(cProg);
            gl2.activeTexture(gl2.TEXTURE0); gl2.bindTexture(gl2.TEXTURE_2D, tBh2);
            gl2.uniform1i(gl2.getUniformLocation(cProg, 'uBhTex'), 0);
            gl2.activeTexture(gl2.TEXTURE1); gl2.bindTexture(gl2.TEXTURE_2D, tIso2);
            gl2.uniform1i(gl2.getUniformLocation(cProg, 'uIsoTex'), 1);
            gl2.uniform2f(gl2.getUniformLocation(cProg, 'uCssSize'), cw, ch);
            gl2.uniform1f(gl2.getUniformLocation(cProg, 'uDpr'), 1.0);
            gl2.uniform1f(gl2.getUniformLocation(cProg, 'uExposure'), 1.28);
            gl2.uniform1f(gl2.getUniformLocation(cProg, 'uOpacity'), 1.0);
            gl2.uniform1f(gl2.getUniformLocation(cProg, 'uLightMode'), 0.0);
            gl2.uniform1f(gl2.getUniformLocation(cProg, 'uTransparentBg'), 0.0);
            gl2.uniform1i(gl2.getUniformLocation(cProg, 'uGradMode'), 0);
            gl2.uniform3f(gl2.getUniformLocation(cProg, 'uBgColor'), 0, 0, 0);
            gl2.uniform3f(gl2.getUniformLocation(cProg, 'uInkTop'), 1, 1, 1);
            gl2.uniform3f(gl2.getUniformLocation(cProg, 'uInkMid'), 1, 1, 1);
            gl2.uniform3f(gl2.getUniformLocation(cProg, 'uInkBot'), 1, 1, 1);
            gl2.drawArrays(gl2.TRIANGLE_STRIP, 0, 4);
            const compPx = new Uint8Array(cw * ch * 4);
            gl2.readPixels(0, 0, cw, ch, gl2.RGBA, gl2.UNSIGNED_BYTE, compPx);
            // Cell (5, 4) spans top-Y [56..70) => GL-Y [42..56), X [40..48)
            let cellLit = 0, cellMax = 0;
            for (let y = 42; y < 56; y++) {
                for (let x = 40; x < 48; x++) {
                    const v = compPx[(y * cw + x) * 4];
                    if (v > 40) cellLit++;
                    if (v > cellMax) cellMax = v;
                }
            }
            const glError = gl.getError() | gl2.getError();
            return { probeA, probeB, probeC, probeD: { cellLit, cellMax }, glError };
        }''', [quad_vs, raytrace_fs, comp_fs])
        browser.close()

    assert probes['glError'] == 0, probes
    assert probes['probeA']['medianDiff'] > 1.0 and probes['probeA']['maxR'] > 100, probes['probeA']
    assert probes['probeA']['ratioCenter'] < 2.2, probes['probeA']
    assert probes['probeA']['ratioMax'] < 3.5, probes['probeA']
    assert probes['probeB']['medianDiff'] > 1.0 and probes['probeB']['maxR'] > 100, probes['probeB']
    assert probes['probeB']['ratioMax'] < 3.5, probes['probeB']
    assert probes['probeC']['nearRingCount'] > 20, probes['probeC']
    assert probes['probeC']['nearRingMeanVis'] < 5.0, probes['probeC']
    assert probes['probeC']['outerCount'] > 100 and probes['probeC']['outerMeanVis'] > 120.0, probes['probeC']
    assert probes['probeD']['cellLit'] > 10 and probes['probeD']['cellMax'] > 150, probes['probeD']


def test_studio_braille_bh_gradient_modes_and_transparent_wallpaper():
    pw = pytest.importorskip('playwright.sync_api')
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(args=['--enable-webgl', '--use-gl=angle', '--use-angle=swiftshader'])
        page = browser.new_page(viewport={'width': 640, 'height': 400}, reduced_motion='no-preference')
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.route('**/*', _serve_static_fixture)
        page.goto('http://braille.test/')

        snapshots = {}
        for mode in ('solid', 'horizontal', 'vertical', 'intensity'):
            page.evaluate('''(gradMode) => {
                EXOAppearance.apply({
                    ...EXOAppearance.presets.acidburnDark,
                    stationary: true,
                    brailleGradient: gradMode,
                    brailleSolidColor: '#22d3ee',
                    brailleColor1: '#ff0044',
                    brailleColor2: '#22d3ee',
                    brailleColor3: '#facc15',
                    bgImage: 'none'
                });
            }''', mode)
            page.wait_for_function("window.__STUDIO_BRAILLE_BH_STATE__?.ready && StudioBrailleBH.getMode() === 'webgl2'", timeout=20000)
            info = page.evaluate('''() => {
                const c = document.getElementById('studio-braille-bh-canvas');
                const c2 = document.createElement('canvas');
                c2.width = c.width; c2.height = c.height;
                const x = c2.getContext('2d');
                x.drawImage(c, 0, 0);
                const d = x.getImageData(0, 0, c2.width, c2.height).data;
                let colored = 0;
                for (let i = 0; i < d.length; i += 16) {
                    if (d[i] > 30 || d[i + 1] > 30 || d[i + 2] > 35) colored++;
                }
                return { url: c.toDataURL(), colored };
            }''')
            assert info['colored'] > 400, (mode, info)
            snapshots[mode] = info['url']

        assert len(set(snapshots.values())) == 4, 'Gradient modes should produce distinct renders'

        tiny_png = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=='
        page.evaluate('''(bgUrl) => {
            EXOAppearance.apply({
                ...EXOAppearance.presets.acidburnDark,
                stationary: true,
                bgImage: 'custom',
                bgUrl,
                bgOpacity: 90
            });
        }''', tiny_png)
        page.wait_for_function("window.__STUDIO_BRAILLE_BH_STATE__?.ready && StudioBrailleBH.getMode() === 'webgl2'", timeout=20000)
        alpha_stats = page.evaluate('''() => {
            const c = document.getElementById('studio-braille-bh-canvas');
            const c2 = document.createElement('canvas');
            c2.width = c.width; c2.height = c.height;
            const x = c2.getContext('2d');
            x.drawImage(c, 0, 0);
            const d = x.getImageData(0, 0, c2.width, c2.height).data;
            let transparentPx = 0, visiblePx = 0;
            for (let i = 3; i < d.length; i += 16) {
                if (d[i] === 0) transparentPx++;
                else if (d[i] > 30) visiblePx++;
            }
            return { transparentPx, visiblePx };
        }''')
        assert alpha_stats['transparentPx'] > 500, alpha_stats
        assert alpha_stats['visiblePx'] > 400, alpha_stats
        assert not errors, errors
        browser.close()
