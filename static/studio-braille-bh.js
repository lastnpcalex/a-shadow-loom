/* WebGL2 Orbit Schwarzschild Geodesic Braille Black Hole + Lensed Isolines
   Ported from pyokosmeme/black-hole for Loom Studio mode,
   with a 2D Canvas Schwarzschild Braille fallback when WebGL2 is unavailable. */
(function () {
    'use strict';

    var DEG = Math.PI / 180;
    var TWO_PI = Math.PI * 2;
    var RAMP = [' ', '\u2802', '\u2812', '\u2832', '\u2836', '\u2876', '\u28F6', '\u28FE'];
    var RAMP_BH = [' ', '\u2802', '\u2812', '\u2832', '\u2836', '\u2876', '\u28F6', '\u28FE', '\u28FF'];

    var telemetry = {
        ready: false,
        mode: null,
        webgl2: false,
        r: 0,
        phi: 0,
        frames: 0,
        timeScale: 0,
        lightMode: false,
        error: null
    };
    window.__STUDIO_BRAILLE_BH_STATE__ = telemetry;

    var reducedQuery = window.matchMedia
        ? window.matchMedia('(prefers-reduced-motion: reduce)')
        : { matches: false };

    function clamp(x, a, b) {
        return x < a ? a : (x > b ? b : x);
    }

    function smoothstep(a, b, x) {
        var t = clamp((x - a) / (b - a), 0, 1);
        return t * t * (3 - 2 * t);
    }

    function hexToRgb01(hex) {
        var clean = String(hex || '#94a3b8').replace('#', '').trim();
        if (clean.length === 3) clean = clean.split('').map(function (c) { return c + c; }).join('');
        var num = parseInt(clean, 16);
        if (isNaN(num)) return [0.58, 0.64, 0.72];
        return [((num >> 16) & 255) / 255, ((num >> 8) & 255) / 255, (num & 255) / 255];
    }

    function hexToRgb255(hex) {
        var c = hexToRgb01(hex);
        return [Math.round(c[0] * 255), Math.round(c[1] * 255), Math.round(c[2] * 255)];
    }

    function rgbToCss(rgb) {
        return 'rgb(' + Math.round(clamp(rgb[0], 0, 255)) + ', '
            + Math.round(clamp(rgb[1], 0, 255)) + ', '
            + Math.round(clamp(rgb[2], 0, 255)) + ')';
    }

    function setStatusText(text) {
        var note = document.getElementById('braille-blackhole-status');
        if (note && note.textContent !== text) note.textContent = text;
    }

    function isMotionPaused(settings) {
        return Boolean(settings && settings.stationary) || Boolean(reducedQuery && reducedQuery.matches);
    }

    function resolveGradMode(settings) {
        var g = settings && settings.brailleGradient;
        if (g === 'horizontal') return 1;
        if (g === 'vertical') return 2;
        if (g === 'intensity') return 3;
        return 0;
    }

    function resolveInkStops(settings) {
        var gradMode = resolveGradMode(settings);
        if (gradMode === 0) {
            var solid = (settings && settings.brailleSolidColor) || '#94a3b8';
            return [solid, solid, solid];
        }
        return [
            (settings && settings.brailleColor1) || '#b54cff',
            (settings && settings.brailleColor2) || '#74b2ff',
            (settings && settings.brailleColor3) || '#86fdff'
        ];
    }

    function ensureBhCanvas() {
        var existing = document.getElementById('studio-braille-bh-canvas');
        if (existing) return existing;
        var canvas2d = document.getElementById('studio-braille-canvas');
        // Never create an unattached orphan canvas during <head> script execution.
        if (!(canvas2d && canvas2d.parentNode) && !document.body) return null;
        var created = document.createElement('canvas');
        created.id = 'studio-braille-bh-canvas';
        created.setAttribute('aria-hidden', 'true');
        if (canvas2d && canvas2d.parentNode) {
            canvas2d.parentNode.insertBefore(created, canvas2d.nextSibling);
        } else {
            document.body.appendChild(created);
        }
        return created;
    }

    /* ══════════════════════════════════════════════════════════════════════
       WEBGL2 ORBIT SCHWARZSCHILD GEODESIC BRAILLE BLACK HOLE ENGINE
       ══════════════════════════════════════════════════════════════════════ */

    var QUAD_VS = [
        '#version 300 es',
        'in vec2 aPos;',
        'out vec2 vUv;',
        'void main() {',
        '  vUv = aPos * 0.5 + 0.5;',
        '  gl_Position = vec4(aPos, 0.0, 1.0);',
        '}'
    ].join('\n');

    var RAYTRACE_FS = [
        '#version 300 es',
        'precision highp float;',
        'layout(location = 0) out vec4 outBh;',
        'layout(location = 1) out vec4 outIso;',
        'uniform vec2 uResolution;',
        'uniform vec2 uCssSize;',
        'uniform float uTime;',
        'uniform float uIsoPhase;',
        'uniform float uFovMult;',
        'uniform vec3 uCamPos;',
        'uniform vec3 uCamX;',
        'uniform vec3 uCamY;',
        'uniform vec3 uCamZ;',
        'uniform vec3 uCamVel;',
        'uniform sampler2D uDiskTex;',
        'uniform sampler2D uSpectrumTex;',
        'const float PI = 3.141592653589793;',
        'const float TWO_PI = 6.283185307179586;',
        'const int NSTEPS = 64;',
        'const float MAX_REVOLUTIONS = 2.0;',
        'const float ACCRETION_MIN_R = 1.5;',
        'const float DISK_OUTER = 13.0;',
        'const float DISK_WIDTH = 11.5;',
        'const float DISK_TEMP = 8075.0;',
        'const float DISK_SPEED = 4.06;',
        'const float SPOT_STRENGTH = 4.0;',
        'const float SPEC_TEMP_RANGE = 65504.0;',
        'float vhash(vec3 p) {',
        '  vec3 q = fract(p * vec3(0.1031, 0.1030, 0.0973) + vec3(0.13, 0.27, 0.41));',
        '  q += dot(q, q.yxz + 33.33);',
        '  return fract((q.x + q.y) * q.z);',
        '}',
        'float vnoise(vec3 x) {',
        '  vec3 i = floor(x), f = fract(x);',
        '  f = f * f * f * (f * (f * 6.0 - 15.0) + 10.0);',
        '  float a = mix(vhash(i), vhash(i + vec3(1.0, 0.0, 0.0)), f.x);',
        '  float b = mix(vhash(i + vec3(0.0, 1.0, 0.0)), vhash(i + vec3(1.0, 1.0, 0.0)), f.x);',
        '  float c = mix(vhash(i + vec3(0.0, 0.0, 1.0)), vhash(i + vec3(1.0, 0.0, 1.0)), f.x);',
        '  float d = mix(vhash(i + vec3(0.0, 1.0, 1.0)), vhash(i + vec3(1.0, 1.0, 1.0)), f.x);',
        '  return mix(mix(a, b, f.y), mix(c, d, f.y), f.z);',
        '}',
        'vec4 vnoised(vec3 x) {',
        '  vec3 i = floor(x), f = fract(x);',
        '  vec3 u = f * f * f * (f * (f * 6.0 - 15.0) + 10.0);',
        '  vec3 du = 30.0 * f * f * (f * (f - 2.0) + 1.0);',
        '  float a = vhash(i);',
        '  float b = vhash(i + vec3(1.0, 0.0, 0.0));',
        '  float c = vhash(i + vec3(0.0, 1.0, 0.0));',
        '  float d = vhash(i + vec3(1.0, 1.0, 0.0));',
        '  float e = vhash(i + vec3(0.0, 0.0, 1.0));',
        '  float g = vhash(i + vec3(1.0, 0.0, 1.0));',
        '  float h = vhash(i + vec3(0.0, 1.0, 1.0));',
        '  float k = vhash(i + vec3(1.0, 1.0, 1.0));',
        '  float k1 = b - a;',
        '  float k2 = c - a;',
        '  float k3 = e - a;',
        '  float k4 = a - b - c + d;',
        '  float k5 = a - c - e + h;',
        '  float k6 = a - b - e + g;',
        '  float k7 = -a + b + c - d + e - g - h + k;',
        '  float val = a + k1 * u.x + k2 * u.y + k3 * u.z + k4 * u.x * u.y + k5 * u.y * u.z + k6 * u.z * u.x + k7 * u.x * u.y * u.z;',
        '  vec3 grad = du * vec3(',
        '    k1 + k4 * u.y + k6 * u.z + k7 * u.y * u.z,',
        '    k2 + k5 * u.z + k4 * u.x + k7 * u.z * u.x,',
        '    k3 + k6 * u.x + k5 * u.y + k7 * u.x * u.y',
        '  );',
        '  return vec4(val, grad);',
        '}',
        'float vfbm(vec3 p) {',
        '  float a = 0.5, s = 0.0;',
        '  for (int i = 0; i < 3; i++) { s += a * vnoise(p); p = p * 2.07 + 5.3; a *= 0.5; }',
        '  return s;',
        '}',
        'float diskGas(float r, float ang, float dtEpoch, float seed) {',
        '  float omega = DISK_SPEED * sqrt(0.5 / (r * r * r));',
        '  float a = ang - omega * dtEpoch;',
        '  vec3 q = vec3(cos(a) * 2.2, sin(a) * 2.2, log(r) * 7.0 + seed);',
        '  float n = vfbm(q);',
        '  return n + 0.5 * vfbm(q * 2.6 + vec3(n * 2.0));',
        '}',
        'vec2 rayAdvance(vec2 state, float h) {',
        '  float u = state.x, du = state.y;',
        '  vec2 a = vec2(du, -u * (1.0 - 1.5 * u));',
        '  vec2 bs = state + 0.5 * h * a;',
        '  vec2 b = vec2(bs.y, -bs.x * (1.0 - 1.5 * bs.x));',
        '  vec2 cs = state + 0.5 * h * b;',
        '  vec2 c = vec2(cs.y, -cs.x * (1.0 - 1.5 * cs.x));',
        '  vec2 ds = state + h * c;',
        '  vec2 d = vec2(ds.y, -ds.x * (1.0 - 1.5 * ds.x));',
        '  return state + h * (a + 2.0 * b + 2.0 * c + d) / 6.0;',
        '}',
        'vec3 lorentzTransform(vec3 mv, vec3 fv) {',
        '  float v = length(fv);',
        '  if (v <= 0.0) return mv;',
        '  vec3 va = -fv / v;',
        '  float gamma = 1.0 / sqrt(1.0 - v * v);',
        '  float mp = dot(mv, va);',
        '  vec3 mperp = mv - va * mp;',
        '  return (va * (mp + v) + mperp / gamma) / (1.0 + v * mp);',
        '}',
        'vec4 blackBody(float temp) {',
        '  return texture(uSpectrumTex, vec2(clamp(temp / SPEC_TEMP_RANGE, 0.001, 0.999), 1.0));',
        '}',
        'vec3 packHdr(vec3 c) {',
        '  vec3 v = max(c, vec3(0.0));',
        '  return v / (1.0 + v);',
        '}',
        'void main() {',
        '  vec2 p = -1.0 + 2.0 * gl_FragCoord.xy / uResolution.xy;',
        '  p.y *= uResolution.y / uResolution.x;',
        '  vec3 pos = uCamPos;',
        '  vec3 ray = normalize(p.x * uCamX + p.y * uCamY + uFovMult * uCamZ);',
        '  ray = lorentzTransform(ray, uCamVel);',
        '  float camV2 = clamp(dot(uCamVel, uCamVel), 0.0, 0.85);',
        '  float gammaCam = 1.0 / sqrt(1.0 - camV2);',
        '  float rayDoppler = max(0.25, gammaCam * (1.0 + dot(ray, -uCamVel)));',
        '  float rayIntensity = 1.0 / (rayDoppler * rayDoppler * rayDoppler);',
        '  float u = 1.0 / length(pos);',
        '  float u0 = u;',
        '  vec3 normalVec = normalize(pos);',
        '  vec3 tanCross = cross(normalVec, ray);',
        '  vec3 tangentVec = length(tanCross) > 1e-6 ? normalize(cross(tanCross, normalVec)) : vec3(0.0, 1.0, 0.0);',
        '  float rtDot = dot(ray, tangentVec);',
        '  float paFlat = atan(max(rtDot, 0.0), dot(ray, normalVec));',
        '  float du = abs(rtDot) > 1e-5 ? (-dot(ray, normalVec) / rtDot * u) : 0.0;',
        '  float du0 = du;',
        '  float sinPsi = clamp(length(tanCross), 0.0, 1.0);',
        '  float impactB = sinPsi / (u0 * sqrt(max(1.0 - u0 * sinPsi * sinPsi, 1e-4)));',
        '  float phi = 0.0;',
        '  float t = uTime;',
        '  float dt = 1.0;',
        '  vec3 oldPos = pos - ray;',
        '  float trans = 1.0;',
        '  vec3 bhCol = vec3(0.0);',
        '  float lastU = u, lastDu = du, lastPhi = 0.0;',
        '  float stepSz = MAX_REVOLUTIONS * TWO_PI / float(NSTEPS);',
        '  for (int j = 0; j < NSTEPS; j++) {',
        '    lastU = u; lastDu = du; lastPhi = phi;',
        '    float h = MAX_REVOLUTIONS * TWO_PI / float(NSTEPS);',
        '    float maxRel = (1.0 - log(max(u, 1e-4))) * 10.0 / float(NSTEPS);',
        '    float outRatio = u0 / max(u, 1e-5);',
        '    float hScale = max(smoothstep(-0.01, 0.01, du), (1.0 - smoothstep(3.8, 6.5, outRatio)) * (1.0 - smoothstep(-0.02, 0.02, du0)));',
        '    if (hScale > 0.001 && abs(du) > abs(maxRel * u) / h) {',
        '      float hTarget = maxRel * u / max(abs(du), 1e-5);',
        '      h = mix(h, hTarget, hScale);',
        '    }',
        '    stepSz = h;',
        '    dt = sqrt(du * du + u * u * (1.0 - u)) / max(u * u * (1.0 - u), 1e-5) * h;',
        '    vec2 nxt = rayAdvance(vec2(u, du), h);',
        '    u = nxt.x; du = nxt.y;',
        '    if (u < 0.0) break;',
        '    phi += h;',
        '    oldPos = pos;',
        '    pos = (cos(phi) * normalVec + sin(phi) * tangentVec) / max(u, 1e-5);',
        '    ray = pos - oldPos;',
        '    float rayL = length(ray);',
        '    float blend = 1.0 / (1.0 + exp(-(1.0 / max(u, 1e-5) - 8.0)));',
        '    dt = blend * rayL + (1.0 - blend) * dt;',
        '    if (oldPos.z * pos.z < 0.0) {',
        '      float denomZ = abs(ray.z) > 1e-6 ? ray.z : (ray.z >= 0.0 ? 1e-6 : -1e-6);',
        '      float accT = clamp(-oldPos.z / denomZ, 0.0, 1.0);',
        '      vec3 isec = oldPos + ray * accT;',
        '      float r = length(isec);',
        '      if (r > ACCRETION_MIN_R && r < DISK_OUTER * 1.25) {',
        '        float phiTex = atan(isec.x, isec.y) / PI * 0.5 + 0.5;',
        '        float rTex = (r - ACCRETION_MIN_R) / DISK_WIDTH;',
        '        vec4 diskTex = texture(uDiskTex, vec2(min(rTex, 1.0), phiTex));',
        '        vec3 accV = vec3(-isec.y, isec.x, 0.0) / sqrt(max(2.0 * (r - 1.0), 0.1)) / (r * r);',
        '        float gammaD = 1.0 / sqrt(max(1.0 - dot(accV, accV), 0.04));',
        '        float dopplerD = max(0.25, gammaD * (1.0 + dot(ray / max(rayL, 1e-5), accV)));',
        '        float tHit = t - dt * accT;',
        '        float ang = atan(isec.y, isec.x);',
        '        float c1 = tHit / 90.0, c2 = c1 + 0.5;',
        '        float f1 = fract(c1), f2 = fract(c2);',
        '        float w1 = 1.0 - abs(2.0 * f1 - 1.0), w2 = 1.0 - w1;',
        '        float g1 = diskGas(r, ang, f1 * 90.0, 13.1 * floor(c1));',
        '        float g2 = diskGas(r, ang, f2 * 90.0, 13.1 * floor(c2) + 57.0);',
        '        float gGas = 0.75 + ((g1 - 0.75) * w1 + (g2 - 0.75) * w2) / max(sqrt(w1 * w1 + w2 * w2), 1e-4);',
        '        float clump = smoothstep(0.45, 1.15, gGas);',
        '        diskTex *= 0.25 + 1.6 * clump;',
        '        float edgeR = r * (1.0 - 0.18 * (gGas - 0.75));',
        '        float spot = 0.0;',
        '        for (int k = 0; k < 3; k++) {',
        '          float fk = float(k);',
        '          float rk = 3.4 + 1.9 * fk + 0.6 * sin(fk * 2.3);',
        '          float ok = DISK_SPEED * sqrt(0.5 / (rk * rk * rk));',
        '          float pk = fk * 2.1 + ok * tHit;',
        '          float dphi = mod(ang - pk + PI, TWO_PI) - PI;',
        '          float dr = (r - rk) / 0.35;',
        '          float ds = dphi * rk / 1.1;',
        '          spot += exp(-dr * dr - ds * ds) * (0.8 + 0.4 * sin(fk * 4.7 + tHit * 0.05));',
        '        }',
        '        spot *= SPOT_STRENGTH;',
        '        diskTex = pow(max(diskTex, vec4(0.0)), vec4(1.4)) * 1.5;',
        '        float qI = 3.0 / r;',
        '        float fNt = pow(qI, 0.75) * pow(max(1.0 - sqrt(qI), 0.0), 0.25) / 0.4880;',
        '        float fPl = 0.45 * exp(-pow((r - 3.0) / 0.7, 2.0));',
        '        float fProf = max(fNt, fPl);',
        '        float temp = DISK_TEMP * fProf;',
        '        float inten = 0.9 * 3.5 * fProf * fProf * fProf * fProf;',
        '        diskTex *= 1.0 - smoothstep(0.65 * DISK_OUTER, 1.05 * DISK_OUTER, edgeR);',
        '        inten *= 1.0 + 3.0 * spot;',
        '        temp *= 1.0 + 0.35 * spot;',
        '        diskTex += vec4(0.35 * spot);',
        '        float gGrav = sqrt(max(1.0 - 1.0 / r, 0.0) / max(1.0 - u0, 1e-4));',
        '        temp *= gGrav;',
        '        inten *= gGrav * gGrav * gGrav;',
        '        inten /= dopplerD * dopplerD * dopplerD;',
        '        temp /= rayDoppler * dopplerD;',
        '        vec4 spec = blackBody(temp);',
        '        vec3 layer = diskTex.rgb * inten * spec.rgb;',
        '        bhCol += layer * trans;',
        '      }',
        '    }',
        '    t -= dt;',
        '    if (u > 1.0) break;',
        '  }',
        '  vec3 esc = normalize(pos - oldPos);',
        '  float paEsc = phi;',
        '  if (u < 0.0) {',
        '    float x = clamp(lastU / max(-lastDu, 1e-6), 0.0, stepSz);',
        '    for (int rfi = 0; rfi < 3; rfi++) {',
        '      vec2 er = rayAdvance(vec2(lastU, lastDu), x);',
        '      x = clamp(x - er.x / min(er.y, -1e-6), 0.0, stepSz);',
        '    }',
        '    paEsc = lastPhi + x;',
        '    esc = normalize(cos(paEsc) * normalVec + sin(paEsc) * tangentVec);',
        '  } else if (u < 0.16 && du < 0.0) {',
        '    float x = atan(u, max(-du, 1e-6));',
        '    for (int rfi = 0; rfi < 2; rfi++) {',
        '      vec2 er = rayAdvance(vec2(u, du), x);',
        '      x = clamp(x - er.x / min(er.y, -1e-6), 0.0, 1.5);',
        '    }',
        '    paEsc = phi + x;',
        '    esc = normalize(cos(paEsc) * normalVec + sin(paEsc) * tangentVec);',
        '  }',
        '  float deflect = max(0.0, paEsc - paFlat);',
        '  mat3 rot45 = mat3(0.0, 0.70710678, 0.70710678, 1.0, 0.0, 0.0, 0.0, 0.70710678, -0.70710678);',
        '  vec3 gdir = rot45 * esc;',
        '  float captured = u >= 1.0 ? 1.0 : 0.0;',
        '  float bxRing = abs(impactB - 2.598076) / 2.598076;',
        '  float pRing = exp(-bxRing / 0.046) * smoothstep(0.55, 0.90, 1.0 - u0 * 2.2) * (1.0 - 0.62 * captured);',
        '  bhCol += vec3(0.45, 0.88, 1.0) * pRing * 0.76;',
        '  const mat3 OCT_ROT = mat3(0.00, 0.80, 0.60, -0.80, 0.36, -0.48, -0.60, -0.48, 0.64);',
        '  const mat3 OCT_ROT_T = mat3(0.00, -0.80, -0.60, 0.80, 0.36, -0.48, 0.60, -0.48, 0.64);',
        '  vec4 wx = vnoised(gdir * 1.35 + vec3(uIsoPhase * 0.10, 1.7, 3.2));',
        '  vec4 wy = vnoised(gdir * 1.35 + vec3(9.2, -uIsoPhase * 0.08, 4.1));',
        '  vec4 wz = vnoised(gdir * 1.35 + vec3(5.3, 6.1, uIsoPhase * 0.07));',
        '  vec3 wIso = vec3(wx.x, wy.x, wz.x);',
        '  vec3 qIso = gdir * 2.05 + (wIso - 0.5) * 1.15;',
        '  vec3 qIso2 = OCT_ROT * qIso;',
        '  vec3 qIso3 = OCT_ROT * qIso2;',
        '  vec4 n1 = vnoised(qIso + vec3(uIsoPhase * 0.04, -uIsoPhase * 0.03, 0.0));',
        '  vec4 n2 = vnoised(qIso2 * 2.02 + vec3(14.3, 9.7, 5.1));',
        '  vec4 n3 = vnoised(qIso3 * 4.05 + vec3(26.8, 19.5, 11.2));',
        '  float eIso = (n1.x + n2.x * 0.36 + n3.x * 0.08) / 1.44;',
        '  float phiField = eIso * 9.5 + dot(gdir, vec3(0.30, 0.35, 0.55));',
        '  vec3 gradQ = (n1.yzw + (OCT_ROT_T * n2.yzw) * (2.02 * 0.36) + (OCT_ROT_T * (OCT_ROT_T * n3.yzw)) * (4.05 * 0.08)) / 1.44;',
        '  vec3 dqdxG = vec3(2.05, 0.0, 0.0) + wx.yzw * (1.35 * 1.15);',
        '  vec3 dqdyG = vec3(0.0, 2.05, 0.0) + wy.yzw * (1.35 * 1.15);',
        '  vec3 dqdzG = vec3(0.0, 0.0, 2.05) + wz.yzw * (1.35 * 1.15);',
        '  vec3 gradG = (gradQ.x * dqdxG + gradQ.y * dqdyG + gradQ.z * dqdzG) * 9.5 + vec3(0.30, 0.35, 0.55);',
        '  vec3 gradS2 = gradG - gdir * dot(gradG, gdir);',
        '  float phiGradRad = length(gradS2);',
        '  float radPerCss = (2.0 / max(uCssSize.x, 1.0)) * (uFovMult / (uFovMult * uFovMult + dot(p, p))) / rayDoppler;',
        '  float cosPsi = sqrt(max(0.0, 1.0 - sinPsi * sinPsi) + 0.01);',
        '  float lensAmp = 1.0 + 0.35 * (cosPsi / max(u0, 0.03)) * (deflect / max(impactB - 2.55, 0.30));',
        '  float rawGCss = phiGradRad * radPerCss * lensAmp;',
        '  float gFloor = sqrt(rawGCss * rawGCss + 0.009 * 0.009);',
        '  float kIso = round(phiField);',
        '  int ki = int(kIso);',
        '  int mod3 = ((ki % 3) + 3) % 3;',
        '  float bandAlpha = mod3 == 0 ? 1.0 : (mod3 == 1 ? 0.84 : 0.72);',
        '  float halfWCss = mod3 == 0 ? 13.5 : 10.5;',
        '  float rawW = halfWCss * gFloor;',
        '  float capPhi = 0.42;',
        '  float maxDPhi = capPhi * rawW / sqrt(rawW * rawW + capPhi * capPhi);',
        '  float dPhi = abs(phiField - kIso);',
        '  float isoClose = clamp(1.0 - dPhi / maxDPhi, 0.0, 1.0);',
        '  vec3 tDir = vec3(gdir.y * 0.80 - gdir.z * 0.60, gdir.z * 0.80 + gdir.y * 0.60, gdir.x);',
        '  vec3 tQ = tDir * 2.05 + vec3(19.4 + uIsoPhase * 0.05, 37.2 - uIsoPhase * 0.04, 11.8);',
        '  float tRaw = (vnoise(tQ) + 0.38 * vnoise((OCT_ROT * tQ) * 2.05 + vec3(41.3, 17.9, 63.1))) / 1.38;',
        '  float tangentGain = 0.24 + 0.76 * pow(smoothstep(0.22, 0.74, tRaw), 1.08);',
        '  float dotGain = 0.62 + 0.38 * tangentGain;',
        '  float isoLum = pow(isoClose, 1.05) * dotGain;',
        '  float bMask = smoothstep(2.85, 4.10, impactB);',
        '  float deflMask = 1.0 - smoothstep(1.05, 1.95, deflect);',
        '  float isoVis = (1.0 - captured) * (1.0 - smoothstep(0.02, 0.10, u)) * bMask * deflMask * (1.0 - smoothstep(0.032, 0.16, rawGCss));',
        '  outBh = vec4(packHdr(bhCol * rayIntensity), captured);',
        '  outIso = vec4(isoLum, bandAlpha * tangentGain, tangentGain, isoVis);',
        '}'
    ].join('\n');

    var COMP_FS = [
        '#version 300 es',
        'precision highp float;',
        'in vec2 vUv;',
        'out vec4 fragColor;',
        'uniform sampler2D uBhTex;',
        'uniform sampler2D uIsoTex;',
        'uniform vec2 uCssSize;',
        'uniform float uDpr;',
        'uniform float uExposure;',
        'uniform float uOpacity;',
        'uniform float uLightMode;',
        'uniform float uTransparentBg;',
        'uniform int uGradMode;',
        'uniform vec3 uBgColor;',
        'uniform vec3 uInkTop;',
        'uniform vec3 uInkMid;',
        'uniform vec3 uInkBot;',
        'const int RAMP_BITS[9] = int[9](0x00, 0x02, 0x12, 0x32, 0x36, 0x76, 0xF6, 0xFE, 0xFF);',
        'vec3 unpackHdr(vec3 p) {',
        '  vec3 c = clamp(p, vec3(0.0), vec3(0.992));',
        '  return c / (1.0 - c);',
        '}',
        'vec3 toneMap(vec3 c, float expVal) {',
        '  float L = max(dot(c, vec3(0.2126, 0.7152, 0.0722)), 1e-4);',
        '  vec3 th = c * (1.0 - exp(-L * expVal)) / L;',
        '  vec3 tc = vec3(1.0) - exp(-c * expVal);',
        '  vec3 t = mix(th, tc, 0.28 * smoothstep(1.4, 3.8, L));',
        '  return t / max(1.0, max(t.r, max(t.g, t.b)));',
        '}',
        'vec3 sampleStops(float t) {',
        '  float u = clamp(t, 0.0, 1.0);',
        '  return u < 0.5 ? mix(uInkTop, uInkMid, u * 2.0) : mix(uInkMid, uInkBot, (u - 0.5) * 2.0);',
        '}',
        'float sampleIsoEff(vec2 uv) {',
        '  vec4 s = texture(uIsoTex, clamp(uv, vec2(0.001), vec2(0.999)));',
        '  return clamp(s.r * s.a * (0.48 + 0.52 * s.g) * 1.75, 0.0, 1.0);',
        '}',
        'void main() {',
        '  vec2 cssBottom = gl_FragCoord.xy / max(uDpr, 0.5);',
        '  float cssTopY = max(0.0, uCssSize.y - cssBottom.y);',
        '  vec2 cellSize = vec2(8.0, 14.0);',
        '  vec2 cellCoord = vec2(cssBottom.x, cssTopY);',
        '  vec2 cellId = floor(cellCoord / cellSize);',
        '  vec2 cellLocal = cellCoord - cellId * cellSize;',
        '  int sx = cellLocal.x < 3.9 ? 0 : 1;',
        '  int sy = clamp(int(floor((cellLocal.y - 1.05) / 2.7)), 0, 3);',
        '  vec2 dotCenter = vec2(sx == 0 ? 2.4 : 5.4, 2.4 + float(sy) * 2.7);',
        '  vec2 dDot = abs(cellLocal - dotCenter);',
        '  float dotShape = (1.0 - smoothstep(0.76, 1.05, dDot.x)) * (1.0 - smoothstep(0.76, 1.05, dDot.y));',
        '  int bitIdx = (sy == 3) ? (6 + sx) : (sy + sx * 3);',
        '  int dotBit = 1 << bitIdx;',
        '  vec2 cellCenterTop = (cellId + 0.5) * cellSize;',
        '  vec2 cellUv = clamp(vec2(cellCenterTop.x / uCssSize.x, 1.0 - cellCenterTop.y / uCssSize.y), vec2(0.001), vec2(0.999));',
        '  float captured = texture(uBhTex, vUv).a;',
        '  vec2 dUv = vec2(2.0 / uCssSize.x, -3.5 / uCssSize.y);',
        '  vec3 bhC0 = unpackHdr(texture(uBhTex, cellUv).rgb);',
        '  vec3 bhC1 = unpackHdr(texture(uBhTex, clamp(cellUv + vec2(-dUv.x, -dUv.y), vec2(0.001), vec2(0.999))).rgb);',
        '  vec3 bhC2 = unpackHdr(texture(uBhTex, clamp(cellUv + vec2( dUv.x, -dUv.y), vec2(0.001), vec2(0.999))).rgb);',
        '  vec3 bhC3 = unpackHdr(texture(uBhTex, clamp(cellUv + vec2(-dUv.x,  dUv.y), vec2(0.001), vec2(0.999))).rgb);',
        '  vec3 bhC4 = unpackHdr(texture(uBhTex, clamp(cellUv + vec2( dUv.x,  dUv.y), vec2(0.001), vec2(0.999))).rgb);',
        '  vec3 avgBh = (bhC0 * 2.0 + bhC1 + bhC2 + bhC3 + bhC4) / 6.0;',
        '  vec3 peakBh = max(bhC0, max(max(bhC1, bhC2), max(bhC3, bhC4)));',
        '  vec3 bhCellLin = mix(avgBh, peakBh, 0.45);',
        '  vec3 bhTone = toneMap(bhCellLin * 0.94, uExposure * 0.96);',
        '  float bhLum = max(dot(bhTone, vec3(0.26, 0.56, 0.18)), max(bhTone.r, max(bhTone.g, bhTone.b)) * 0.90);',
        '  float cellCap = texture(uBhTex, cellUv).a;',
        '  float bhCut = uLightMode > 0.5 ? 0.036 : 0.055;',
        '  float bhBoost = uLightMode > 0.5 ? 1.42 : 1.18;',
        '  int bhIdx = bhLum > bhCut ? clamp(int(floor(min(0.999, bhLum * bhBoost) * 8.0)) + 1, 1, 8) : 0;',
        '  float bhDotOn = ((RAMP_BITS[bhIdx] & dotBit) != 0) ? 1.0 : 0.0;',
        '  float isoEff = (sampleIsoEff(cellUv) * 2.0',
        '    + sampleIsoEff(cellUv + vec2(-dUv.x, -dUv.y))',
        '    + sampleIsoEff(cellUv + vec2( dUv.x, -dUv.y))',
        '    + sampleIsoEff(cellUv + vec2(-dUv.x,  dUv.y))',
        '    + sampleIsoEff(cellUv + vec2( dUv.x,  dUv.y))) / 6.0;',
        '  int isoIdx = (bhIdx == 0 && cellCap < 0.55 && isoEff > 0.062) ? clamp(int(floor(min(0.999, isoEff) * 7.0)) + 1, 1, 7) : 0;',
        '  float isoOn = ((RAMP_BITS[isoIdx] & dotBit) != 0) ? 1.0 : 0.0;',
        '  float isoFrac = float(max(isoIdx - 1, 0)) / 6.0;',
        '  vec3 inkCol = uGradMode == 0 ? uInkTop : (uGradMode == 1 ? sampleStops(vUv.x) : (uGradMode == 2 ? sampleStops(1.0 - vUv.y) : sampleStops(isoFrac)));',
        '  float isoCellAlpha = (isoIdx > 0) ? (0.30 + 0.70 * pow(isoFrac, 1.02)) * uOpacity : 0.0;',
        '  vec3 isoCol = uLightMode > 0.5 ? inkCol : clamp(inkCol * 1.16, vec3(0.0), vec3(1.0));',
        '  vec3 lightCol0 = uInkTop * 0.90;',
        '  vec3 lightCol1 = uInkMid * 0.92;',
        '  vec3 lightCol2 = uInkBot * 0.92;',
        '  vec3 lightCol3 = clamp(uInkBot * 1.08 + vec3(0.03, 0.04, 0.05), vec3(0.0), vec3(1.0));',
        '  vec3 lightThermal = bhLum < 0.38 ? mix(lightCol0, lightCol1, bhLum / 0.38) : (bhLum < 0.72 ? mix(lightCol1, lightCol2, (bhLum - 0.38) / 0.34) : mix(lightCol2, lightCol3, clamp((bhLum - 0.72) / 0.28, 0.0, 1.0)));',
        '  vec3 bhDarkCol = uGradMode == 3 ? sampleStops(clamp(bhLum * 1.18, 0.0, 1.0)) : clamp(bhTone * 1.18 + inkCol * 0.08, vec3(0.0), vec3(1.0));',
        '  vec3 bhDotCol = uLightMode > 0.5 ? lightThermal : bhDarkCol;',
        '  float bhDotAlpha = uLightMode > 0.5',
        '    ? clamp(mix(0.42 + 0.58 * pow(clamp(bhLum, 0.0, 1.0), 0.72), 0.58 + 0.42 * clamp(bhLum, 0.0, 1.0), smoothstep(0.25, 0.75, captured)), 0.0, 1.0) * uOpacity',
        '    : clamp(0.36 + 0.64 * pow(clamp(bhLum, 0.0, 1.0), 0.76), 0.0, 0.98) * uOpacity;',
        '  float isoA = isoOn * dotShape * isoCellAlpha;',
        '  float bhA = bhDotOn * dotShape * bhDotAlpha;',
        '  if (uTransparentBg >= 0.5) {',
        '    vec3 premul = isoCol * isoA;',
        '    float alpha = isoA;',
        '    premul = premul * (1.0 - bhA) + bhDotCol * bhA;',
        '    alpha = alpha * (1.0 - bhA) + bhA;',
        '    fragColor = vec4(premul, alpha);',
        '    return;',
        '  }',
        '  vec3 voidBase = uBgColor;',
        '  vec3 horBase = uLightMode > 0.5 ? voidBase : uBgColor * 0.58;',
        '  vec3 bg = mix(voidBase, horBase, smoothstep(0.20, 0.80, captured) * uOpacity);',
        '  vec3 col = mix(bg, isoCol, isoA);',
        '  vec3 bhGlow = unpackHdr(texture(uBhTex, vUv).rgb);',
        '  col += toneMap(bhGlow * 0.24, uExposure) * (uLightMode > 0.5 ? 0.0 : 0.07 * uOpacity);',
        '  col = mix(col, bhDotCol, bhA);',
        '  fragColor = vec4(col, 1.0);',
        '}'
    ].join('\n');

    function v3(x, y, z) { return [x || 0, y || 0, z || 0]; }
    function vAdd(a, b) { return [a[0] + b[0], a[1] + b[1], a[2] + b[2]]; }
    function vSub(a, b) { return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]; }
    function vScale(a, s) { return [a[0] * s, a[1] * s, a[2] * s]; }
    function vLen(a) { return Math.hypot(a[0], a[1], a[2]); }
    function vCross(a, b) {
        return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
    }
    function vNorm(a) {
        var l = vLen(a) || 1;
        return [a[0] / l, a[1] / l, a[2] / l];
    }
    function rotY(v, rad) {
        var c = Math.cos(rad), s = Math.sin(rad);
        return [c * v[0] + s * v[2], v[1], -s * v[0] + c * v[2]];
    }

    function orbitConstants(rp, ra) {
        if (!(rp > 1.0 && ra >= rp)) return null;
        var u1 = 1 / rp, u2 = 1 / ra, B;
        if (ra - rp < 1e-6) {
            if (rp <= 1.5) return null;
            B = (2 * rp - 3) / (rp * rp);
        } else {
            B = ((1 - u2) * u2 * u2 - (1 - u1) * u1 * u1) / (u2 - u1);
        }
        var A = (1 - u1) * (B + u1 * u1);
        var u3 = 1 - u1 - u2;
        if (!(B > 0) || !(u3 >= u1 - 1e-9)) return null;
        var L = 1 / Math.sqrt(B), E = Math.sqrt(A) * L;
        return { L: L, E: E, B: B, u1: u1, u2: u2 };
    }

    function createObserver() {
        var periapsis = 6.2;
        var apoapsis = 26.5;
        var inclination = 7.5;
        var pitch = 7.0;
        var yaw = -6.0;
        var wobblePitch = 3.0;
        var wobbleYaw = 5.2;
        var wobblePeriod = 89.5;
        var C = orbitConstants(periapsis, apoapsis) || orbitConstants(12, 12);

        var st = {
            C: C,
            u: C.u1,
            w: 0,
            phi: 0,
            time: 0,
            tau: 0,
            clock: 0,
            r: periapsis,
            pos: v3(periapsis, 0, 0),
            vel: v3(0, 0.25, 0),
            camX: v3(1, 0, 0),
            camY: v3(0, 0, 1),
            camZ: v3(0, 1, 0)
        };

        function advance(dtau) {
            var L = st.C.L, halfB = st.C.B * 0.5;
            function deriv(uu, ww) { return [ww, -uu + halfB + 1.5 * uu * uu]; }
            var rem = dtau;
            var guard = 0;
            while (rem > 1e-9 && guard++ < 4000) {
                var u = st.u;
                var h = Math.min(rem, 0.004 / Math.max(L * u * u, 1e-6));
                var dphi = L * u * u * h;
                var k1 = deriv(u, st.w);
                var k2 = deriv(u + dphi * 0.5 * k1[0], st.w + dphi * 0.5 * k1[1]);
                var k3 = deriv(u + dphi * 0.5 * k2[0], st.w + dphi * 0.5 * k2[1]);
                var k4 = deriv(u + dphi * k3[0], st.w + dphi * k3[1]);
                st.u += (dphi / 6) * (k1[0] + 2 * k2[0] + 2 * k3[0] + k4[0]);
                st.w += (dphi / 6) * (k1[1] + 2 * k2[1] + 2 * k3[1] + k4[1]);
                if (st.u > st.C.u1) st.u = st.C.u1;
                if (st.u < st.C.u2) st.u = st.C.u2;
                st.phi += dphi;
                st.time += (st.C.E / Math.max(1 - u, 1e-4)) * h;
                st.tau += h;
                rem -= h;
            }
        }

        function updateBasis() {
            var u = st.u, r = 1 / u, f = 1 - u;
            var c = Math.cos(st.phi), s = Math.sin(st.phi);
            var rhat = v3(c, s, 0);
            var that = v3(-s, c, 0);
            var gamma = st.C.E / Math.sqrt(Math.max(f, 1e-4));
            var rdot = -st.w * st.C.L;
            var vr = rdot / Math.sqrt(Math.max(f, 1e-4)) / gamma;
            var vt = (st.C.L * u) / gamma;
            var inc = inclination * DEG;

            st.pos = rotY(vScale(rhat, r), inc);
            st.vel = rotY(vAdd(vScale(rhat, vr), vScale(that, vt)), inc);
            st.r = r;

            var lookT = rotY(that, inc);
            var posNorm = vNorm(st.pos);
            var oy = vNorm(vSub(vScale(lookT, 0.5), posNorm));
            var oz = vNorm(vCross(st.pos, oy));
            var ox = vCross(oy, oz);

            var wk = (2 * Math.PI) / wobblePeriod;
            var tt = st.clock;
            var wp = wobblePitch * (0.75 * Math.sin(wk * tt) + 0.25 * Math.sin(wk * 2.618 * tt + 1.3));
            var wy = wobbleYaw * (0.7 * Math.sin(wk * 0.73 * tt + 0.5) + 0.3 * Math.sin(wk * 1.91 * tt + 2.1));
            var a = -(pitch + wp) * DEG;
            var b = -(yaw + wy) * DEG;
            var ca = Math.cos(a), sa = Math.sin(a);
            var cb = Math.cos(b), sb = Math.sin(b);

            function combine(lx, ly, lz) {
                return vAdd(vScale(ox, lx), vAdd(vScale(oy, ly), vScale(oz, lz)));
            }
            st.camX = combine(cb, sb, 0);
            st.camY = combine(sa * sb, -sa * cb, ca);
            st.camZ = combine(-ca * sb, ca * cb, sa);
        }

        advance(62.0);
        st.clock = 4.0;
        updateBasis();

        return {
            state: st,
            step: function (wallDt, timeScale) {
                var dtScaled = wallDt * timeScale;
                if (dtScaled > 0) {
                    advance(dtScaled);
                    st.clock += dtScaled;
                }
                updateBasis();
            }
        };
    }

    function compileShader(gl, type, src) {
        var sh = gl.createShader(type);
        gl.shaderSource(sh, src);
        gl.compileShader(sh);
        if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
            var info = gl.getShaderInfoLog(sh) || 'Shader compile error';
            gl.deleteShader(sh);
            throw new Error(info);
        }
        return sh;
    }

    function linkProgram(gl, vsSrc, fsSrc) {
        var vs = compileShader(gl, gl.VERTEX_SHADER, vsSrc);
        var fs = compileShader(gl, gl.FRAGMENT_SHADER, fsSrc);
        var prog = gl.createProgram();
        gl.attachShader(prog, vs);
        gl.attachShader(prog, fs);
        gl.linkProgram(prog);
        gl.deleteShader(vs);
        gl.deleteShader(fs);
        if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
            var info = gl.getProgramInfoLog(prog) || 'Program link error';
            gl.deleteProgram(prog);
            throw new Error(info);
        }
        return prog;
    }

    function createColorTex(gl, w, h, pixels, clampEdge) {
        var tex = gl.createTexture();
        gl.bindTexture(gl.TEXTURE_2D, tex);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
        var wrap = clampEdge ? gl.CLAMP_TO_EDGE : gl.REPEAT;
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, wrap);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, pixels || null);
        return tex;
    }

    function makeFallbackSpectrum(gl) {
        var w = 256, h = 4;
        var data = new Uint8Array(w * h * 4);
        for (var x = 0; x < w; x++) {
            var t = x / (w - 1);
            var r = Math.min(255, Math.round(255 * Math.min(1, 0.35 + t * 2.2)));
            var g = Math.min(255, Math.round(255 * Math.min(1, t * 1.45)));
            var b = Math.min(255, Math.round(255 * Math.pow(t, 1.35)));
            for (var y = 0; y < h; y++) {
                var i = (y * w + x) * 4;
                data[i] = r;
                data[i + 1] = g;
                data[i + 2] = b;
                data[i + 3] = 255;
            }
        }
        return createColorTex(gl, w, h, data, true);
    }

    function makeFallbackDisk(gl) {
        var w = 128, h = 32;
        var data = new Uint8Array(w * h * 4);
        for (var y = 0; y < h; y++) {
            for (var x = 0; x < w; x++) {
                var u = x / (w - 1);
                var ring = Math.sin(u * Math.PI) * (0.65 + 0.35 * Math.sin(u * 38.0 + y * 0.4));
                var v = Math.max(0, Math.min(255, Math.round(ring * 235)));
                var i = (y * w + x) * 4;
                data[i] = v;
                data[i + 1] = v;
                data[i + 2] = v;
                data[i + 3] = 255;
            }
        }
        return createColorTex(gl, w, h, data, false);
    }

    function loadImageIntoTexture(gl, url, tex, clampEdge, onReady) {
        var img = new Image();
        img.onload = function () {
            try {
                gl.bindTexture(gl.TEXTURE_2D, tex);
                gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, 1);
                gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, img);
                gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, 0);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, clampEdge ? gl.CLAMP_TO_EDGE : gl.REPEAT);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
                if (onReady) onReady();
            } catch (_) {
                /* Retain procedural LUT if pixel upload fails */
            }
        };
        img.onerror = function () {};
        img.src = url;
    }

    function createWebGL2Renderer(canvasEl) {
        var gl = null;
        try {
            gl = canvasEl ? canvasEl.getContext('webgl2', {
                alpha: true,
                premultipliedAlpha: true,
                antialias: false,
                depth: false,
                stencil: false,
                preserveDrawingBuffer: true
            }) : null;
        } catch (_) {
            gl = null;
        }

        if (!gl) {
            telemetry.webgl2 = false;
            telemetry.error = 'WebGL2 unavailable';
            return null;
        }

        var rayProg, compProg;
        var vao = gl.createVertexArray();
        var vbo = gl.createBuffer();
        gl.bindVertexArray(vao);
        gl.bindBuffer(gl.ARRAY_BUFFER, vbo);
        gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);

        try {
            rayProg = linkProgram(gl, QUAD_VS, RAYTRACE_FS);
            compProg = linkProgram(gl, QUAD_VS, COMP_FS);
        } catch (err) {
            telemetry.webgl2 = false;
            telemetry.error = String(err && err.message ? err.message : err);
            gl.deleteBuffer(vbo);
            gl.deleteVertexArray(vao);
            return null;
        }

        [rayProg, compProg].forEach(function (prog) {
            var loc = gl.getAttribLocation(prog, 'aPos');
            if (loc >= 0) {
                gl.enableVertexAttribArray(loc);
                gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
            }
        });

        var obs = createObserver();
        var specTex = makeFallbackSpectrum(gl);
        var diskTex = makeFallbackDisk(gl);
        var dirty = true;

        var mrtFbo = gl.createFramebuffer();
        var rtBh = createColorTex(gl, 2, 2, null, true);
        var rtIso = createColorTex(gl, 2, 2, null, true);
        gl.bindFramebuffer(gl.FRAMEBUFFER, mrtFbo);
        gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, rtBh, 0);
        gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT1, gl.TEXTURE_2D, rtIso, 0);
        gl.drawBuffers([gl.COLOR_ATTACHMENT0, gl.COLOR_ATTACHMENT1]);
        gl.bindFramebuffer(gl.FRAMEBUFFER, null);

        var rayLoc = {
            uResolution: gl.getUniformLocation(rayProg, 'uResolution'),
            uCssSize: gl.getUniformLocation(rayProg, 'uCssSize'),
            uTime: gl.getUniformLocation(rayProg, 'uTime'),
            uIsoPhase: gl.getUniformLocation(rayProg, 'uIsoPhase'),
            uFovMult: gl.getUniformLocation(rayProg, 'uFovMult'),
            uCamPos: gl.getUniformLocation(rayProg, 'uCamPos'),
            uCamX: gl.getUniformLocation(rayProg, 'uCamX'),
            uCamY: gl.getUniformLocation(rayProg, 'uCamY'),
            uCamZ: gl.getUniformLocation(rayProg, 'uCamZ'),
            uCamVel: gl.getUniformLocation(rayProg, 'uCamVel'),
            uDiskTex: gl.getUniformLocation(rayProg, 'uDiskTex'),
            uSpectrumTex: gl.getUniformLocation(rayProg, 'uSpectrumTex')
        };

        var compLoc = {
            uBhTex: gl.getUniformLocation(compProg, 'uBhTex'),
            uIsoTex: gl.getUniformLocation(compProg, 'uIsoTex'),
            uCssSize: gl.getUniformLocation(compProg, 'uCssSize'),
            uDpr: gl.getUniformLocation(compProg, 'uDpr'),
            uExposure: gl.getUniformLocation(compProg, 'uExposure'),
            uOpacity: gl.getUniformLocation(compProg, 'uOpacity'),
            uLightMode: gl.getUniformLocation(compProg, 'uLightMode'),
            uTransparentBg: gl.getUniformLocation(compProg, 'uTransparentBg'),
            uGradMode: gl.getUniformLocation(compProg, 'uGradMode'),
            uBgColor: gl.getUniformLocation(compProg, 'uBgColor'),
            uInkTop: gl.getUniformLocation(compProg, 'uInkTop'),
            uInkMid: gl.getUniformLocation(compProg, 'uInkMid'),
            uInkBot: gl.getUniformLocation(compProg, 'uInkBot')
        };

        var cssW = 1280, cssH = 720, dpr = 1, rtW = 960, rtH = 540;
        var active = false;
        var timeScale = 4.2;
        var frameInterval = 33;
        var opacityVal = 0.90;
        var lightMode = false;
        var transparentBg = false;
        var gradMode = 2;
        var bgRgb = [0.02745, 0.02353, 0.05098];
        var inkRgb = [
            [181 / 255, 76 / 255, 1],
            [116 / 255, 178 / 255, 1],
            [134 / 255, 253 / 255, 1]
        ];
        var isoPhase = 0;
        var raf = 0;
        var lastT = 0;
        var lastDraw = 0;
        var disposed = false;

        loadImageIntoTexture(gl, '/static/img/spectra.png', specTex, true, function () {
            if (disposed) return;
            dirty = true;
            if (active && !raf) renderFrame();
        });
        loadImageIntoTexture(gl, '/static/img/accretion-disk.png', diskTex, false, function () {
            if (disposed) return;
            dirty = true;
            if (active && !raf) renderFrame();
        });

        function syncSize() {
            if (!canvasEl || disposed) return;
            cssW = Math.max(1, window.innerWidth || 1280);
            cssH = Math.max(1, window.innerHeight || 720);
            dpr = Math.min(window.devicePixelRatio || 1, 2);
            var pw = Math.round(cssW * dpr);
            var ph = Math.round(cssH * dpr);
            if (canvasEl.width !== pw || canvasEl.height !== ph) {
                canvasEl.width = pw;
                canvasEl.height = ph;
            }
            var nextRtW = Math.max(240, Math.round(cssW * 0.72));
            var nextRtH = Math.max(160, Math.round(cssH * 0.72));
            if (nextRtW !== rtW || nextRtH !== rtH) {
                rtW = nextRtW;
                rtH = nextRtH;
                [rtBh, rtIso].forEach(function (tex) {
                    gl.bindTexture(gl.TEXTURE_2D, tex);
                    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, rtW, rtH, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
                });
            }
            dirty = true;
        }

        function renderFrame() {
            if (disposed) return;
            syncSize();
            var st = obs.state;
            var aspect = rtW / Math.max(1, rtH);
            var hfov = Math.min(Math.PI * 0.5, 2 * Math.atan(Math.tan(72 * DEG * 0.5) * aspect));
            var fovMult = 1 / Math.tan(hfov * 0.5);

            gl.bindVertexArray(vao);

            gl.bindFramebuffer(gl.FRAMEBUFFER, mrtFbo);
            gl.viewport(0, 0, rtW, rtH);
            gl.useProgram(rayProg);
            gl.uniform2f(rayLoc.uResolution, rtW, rtH);
            gl.uniform2f(rayLoc.uCssSize, cssW, cssH);
            gl.uniform1f(rayLoc.uTime, st.time);
            gl.uniform1f(rayLoc.uIsoPhase, isoPhase);
            gl.uniform1f(rayLoc.uFovMult, fovMult);
            gl.uniform3f(rayLoc.uCamPos, st.pos[0], st.pos[1], st.pos[2]);
            gl.uniform3f(rayLoc.uCamX, st.camX[0], st.camX[1], st.camX[2]);
            gl.uniform3f(rayLoc.uCamY, st.camY[0], st.camY[1], st.camY[2]);
            gl.uniform3f(rayLoc.uCamZ, st.camZ[0], st.camZ[1], st.camZ[2]);
            gl.uniform3f(rayLoc.uCamVel, st.vel[0], st.vel[1], st.vel[2]);

            gl.activeTexture(gl.TEXTURE0);
            gl.bindTexture(gl.TEXTURE_2D, diskTex);
            gl.uniform1i(rayLoc.uDiskTex, 0);
            gl.activeTexture(gl.TEXTURE1);
            gl.bindTexture(gl.TEXTURE_2D, specTex);
            gl.uniform1i(rayLoc.uSpectrumTex, 1);
            gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);

            gl.bindFramebuffer(gl.FRAMEBUFFER, null);
            gl.viewport(0, 0, canvasEl.width, canvasEl.height);
            gl.useProgram(compProg);
            gl.activeTexture(gl.TEXTURE0);
            gl.bindTexture(gl.TEXTURE_2D, rtBh);
            gl.uniform1i(compLoc.uBhTex, 0);
            gl.activeTexture(gl.TEXTURE1);
            gl.bindTexture(gl.TEXTURE_2D, rtIso);
            gl.uniform1i(compLoc.uIsoTex, 1);
            gl.uniform2f(compLoc.uCssSize, cssW, cssH);
            gl.uniform1f(compLoc.uDpr, dpr);
            gl.uniform1f(compLoc.uExposure, 1.28);
            gl.uniform1f(compLoc.uOpacity, opacityVal);
            gl.uniform1f(compLoc.uLightMode, lightMode ? 1.0 : 0.0);
            gl.uniform1f(compLoc.uTransparentBg, transparentBg ? 1.0 : 0.0);
            gl.uniform1i(compLoc.uGradMode, gradMode);
            gl.uniform3f(compLoc.uBgColor, bgRgb[0], bgRgb[1], bgRgb[2]);
            gl.uniform3f(compLoc.uInkTop, inkRgb[0][0], inkRgb[0][1], inkRgb[0][2]);
            gl.uniform3f(compLoc.uInkMid, inkRgb[1][0], inkRgb[1][1], inkRgb[1][2]);
            gl.uniform3f(compLoc.uInkBot, inkRgb[2][0], inkRgb[2][1], inkRgb[2][2]);
            gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);

            telemetry.ready = true;
            telemetry.mode = 'webgl2';
            telemetry.webgl2 = true;
            telemetry.error = null;
            telemetry.r = Math.round(st.r * 1000) / 1000;
            telemetry.phi = Math.round(st.phi * 1000) / 1000;
            telemetry.frames++;
            telemetry.timeScale = timeScale;
            telemetry.lightMode = lightMode;
            dirty = false;
        }

        function stopLoop() {
            if (raf) {
                cancelAnimationFrame(raf);
                raf = 0;
            }
        }

        function loop(now) {
            raf = 0;
            if (!active || disposed) return;
            raf = requestAnimationFrame(loop);
            if (document.hidden) {
                lastT = now;
                return;
            }
            if (timeScale <= 0) {
                if (dirty) renderFrame();
                cancelAnimationFrame(raf);
                raf = 0;
                return;
            }
            if (now - lastDraw < frameInterval) return;
            var dt = Math.min(0.08, Math.max(0.001, (now - lastT) * 0.001));
            lastT = now;
            lastDraw = now;

            obs.step(dt, timeScale);
            isoPhase += dt * (timeScale * 0.24);
            renderFrame();
        }

        syncSize();
        telemetry.webgl2 = true;

        return {
            resize: function () {
                syncSize();
                if (active) renderFrame();
            },
            setMode: function (settings, meta) {
                active = true;
                var paused = isMotionPaused(settings);
                timeScale = paused ? 0 : 4.2;
                var fps = Number(settings && settings.fps) || 30;
                frameInterval = Math.max(16, Math.round(1000 / fps));
                opacityVal = clamp((Number(settings && settings.bgOpacity) || 0) / 100, 0, 1);
                if (settings && (settings.bgOpacity === undefined || settings.bgOpacity === null)) opacityVal = 0.9;
                lightMode = Boolean(meta && meta.isLight);
                transparentBg = Boolean(meta && meta.hasWallpaper);
                gradMode = resolveGradMode(settings);
                bgRgb = hexToRgb01((meta && meta.baseHex) || (lightMode ? '#eef4fb' : '#07060d'));
                var stops = resolveInkStops(settings);
                inkRgb = [hexToRgb01(stops[0]), hexToRgb01(stops[1]), hexToRgb01(stops[2])];

                renderFrame();
                stopLoop();
                if (timeScale > 0) {
                    lastT = performance.now();
                    lastDraw = lastT;
                    raf = requestAnimationFrame(loop);
                }
            },
            stop: function () {
                active = false;
                stopLoop();
            },
            dispose: function () {
                active = false;
                disposed = true;
                stopLoop();
                [specTex, diskTex, rtBh, rtIso].forEach(function (t) { gl.deleteTexture(t); });
                gl.deleteFramebuffer(mrtFbo);
                gl.deleteBuffer(vbo);
                gl.deleteVertexArray(vao);
                gl.deleteProgram(rayProg);
                gl.deleteProgram(compProg);
            }
        };
    }

    /* ══════════════════════════════════════════════════════════════════════
       2D CANVAS SCHWARZSCHILD GEODESIC BRAILLE FALLBACK (NO WEBGL2)
       ══════════════════════════════════════════════════════════════════════ */

    function createCanvas2DFallback(canvasEl) {
        var ctx = canvasEl ? canvasEl.getContext('2d', { alpha: true }) : null;
        var W = 1280, H = 720, cw = 8, ch = 14, cols = 160, rows = 52;
        var raf = 0;
        var active = false;
        var simTime = 0;
        var lastT = 0;
        var lastDraw = 0;
        var currentSettings = {};
        var currentMeta = {};
        var geodesicMap = null;
        var sheetBuf = { n: 0, phi: null, elev: null, vis: null, arm: null, tMod: null };

        var R_CAM = 32.0;
        var U0 = 1.0 / R_CAM;
        var SQRT_F0 = Math.sqrt(1.0 - U0);
        var BC = 1.5 * Math.sqrt(3.0);
        var ALPHA_CAM = 21.5 * DEG;
        var CA = Math.cos(ALPHA_CAM);
        var SA = Math.sin(ALPHA_CAM);
        var ROLL_CAM = -3.5 * DEG;
        var CR = Math.cos(ROLL_CAM);
        var SR = Math.sin(ROLL_CAM);
        var R_DISK_IN = 2.15;
        var R_DISK_OUT = 9.80;
        var OMEGA_ARM = 1.38;
        var SP_PHASE0 = -0.66;

        function wrapAngle(a) {
            return ((a + Math.PI) % TWO_PI + TWO_PI) % TWO_PI - Math.PI;
        }

        function hash2(x, y) {
            var h = Math.imul(x | 0, 374761393) ^ Math.imul(y | 0, 668265263);
            h = Math.imul(h ^ (h >>> 13), 1274126177);
            return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
        }

        function vnoise(x, y) {
            var xi = Math.floor(x), yi = Math.floor(y);
            var xf = x - xi, yf = y - yi;
            var u = xf * xf * (3 - 2 * xf);
            var v = yf * yf * (3 - 2 * yf);
            var a = hash2(xi, yi), b = hash2(xi + 1, yi);
            var c = hash2(xi, yi + 1), d = hash2(xi + 1, yi + 1);
            return a + (b - a) * u + (c - a) * v + (a - b - c + d) * u * v;
        }

        function evalZSheet(r) {
            var well = smoothstep(7.4, 3.4, r);
            var farBowl = 0.22 * Math.max(0.0, r - 20.0) * smoothstep(18.0, 48.0, r);
            return -4.6 / Math.sqrt(r * r + 9.0) - 3.8 * well * Math.sqrt(well) + farBowl;
        }

        function ensureBuffers(n) {
            if (sheetBuf.n === n) return;
            sheetBuf.n = n;
            sheetBuf.phi = new Float32Array(n);
            sheetBuf.elev = new Float32Array(n);
            sheetBuf.vis = new Float32Array(n);
            sheetBuf.arm = new Float32Array(n);
            sheetBuf.tMod = new Float32Array(n);
        }

        function resize() {
            if (!canvasEl) return;
            W = Math.max(1, window.innerWidth || 1280);
            H = Math.max(1, window.innerHeight || 720);
            var dpr = Math.min(window.devicePixelRatio || 1, 2);
            canvasEl.width = Math.round(W * dpr);
            canvasEl.height = Math.round(H * dpr);
            ctx = canvasEl.getContext('2d', { alpha: true });
            if (ctx) ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
            cw = 8;
            ch = 14;
            cols = Math.max(1, Math.ceil(W / cw));
            rows = Math.max(1, Math.ceil(H / ch));
        }

        function ensureGeodesicMap() {
            var bhScalePx = clamp(Math.min(H * 0.095, W * 0.046), 14.0, 28.0);
            var focalPx = (bhScalePx * R_CAM) / SQRT_F0;
            var throatX = W * 0.50;
            var throatY = H * 0.48;
            var gridW = Math.max(2, cols * 2);
            var gridH = Math.max(4, rows * 4);
            var key = gridW + '|' + gridH + '|' + Math.round(bhScalePx * 10) + '|' + W + '|' + H;
            if (geodesicMap && geodesicMap.key === key) return geodesicMap;

            var n = gridW * gridH;
            var impactB = new Float32Array(n);
            var captured = new Uint8Array(n);
            var sheetHit = new Uint8Array(n);
            var sheetX = new Float32Array(n);
            var sheetY = new Float32Array(n);
            var sheetFw = new Float32Array(n);
            var sheetWrap = new Float32Array(n);
            var lzArr = new Float32Array(n);
            var d0r = new Float32Array(n), d0a = new Float32Array(n), d0g = new Float32Array(n), d0t = new Float32Array(n);
            var d1r = new Float32Array(n), d1a = new Float32Array(n), d1g = new Float32Array(n), d1t = new Float32Array(n);

            var e1y = -CA, e1z = SA;
            var camY = R_CAM * e1y, camZ = R_CAM * e1z;
            var fSheetInit = camZ - evalZSheet(Math.abs(camY));
            var fDiskInit = camZ;

            for (var gy = 0; gy < gridH; gy++) {
                var py = ((gy + 0.5) / gridH) * H;
                var dyR = (throatY - py) / focalPx;
                var rowBase = gy * gridW;
                for (var gx = 0; gx < gridW; gx++) {
                    var idx = rowBase + gx;
                    var px = ((gx + 0.5) / gridW) * W;
                    var dxR = (px - throatX) / focalPx;
                    var sx = dxR * CR - dyR * SR;
                    var sy = dxR * SR + dyR * CR;
                    var tanLen2 = sx * sx + sy * sy;
                    var tanLen = Math.sqrt(tanLen2);
                    var sinPsi = tanLen / Math.sqrt(1.0 + tanLen2);
                    var b = (R_CAM * sinPsi) / SQRT_F0;
                    impactB[idx] = b;
                    if (tanLen < 1e-5) {
                        captured[idx] = 1;
                        continue;
                    }
                    var invT = 1.0 / tanLen;
                    var psi = Math.atan(tanLen);
                    var e2x = sx * invT, e2y = (sy * SA) * invT, e2z = (sy * CA) * invT;
                    lzArr[idx] = b * e2x * CA;

                    var u = U0, du = (U0 * SQRT_F0) * invT, phi = 0.0;
                    var x0 = 0.0, y0 = camY, z0 = camZ;
                    var fSheet0 = fSheetInit, fDisk0 = fDiskInit;
                    var arcLen = 0.0, dCount = 0, sheetOccluded = false, escaped = false;
                    var phiInf = Math.PI - psi;

                    for (var step = 0; step < 220; step++) {
                        var h = u > 0.35 ? 0.018 : (u > 0.14 ? 0.036 : (u > 0.06 ? 0.075 : 0.115));
                        var k1u = du, k1v = 1.5 * u * u - u;
                        var u2 = u + 0.5 * h * k1u, v2 = du + 0.5 * h * k1v;
                        var k2u = v2, k2v = 1.5 * u2 * u2 - u2;
                        var u3 = u + 0.5 * h * k2u, v3 = du + 0.5 * h * k2v;
                        var k3u = v3, k3v = 1.5 * u3 * u3 - u3;
                        var u4 = u + h * k3u, v4 = du + h * k3v;
                        var k4u = v4, k4v = 1.5 * u4 * u4 - u4;
                        var uNext = u + (h / 6.0) * (k1u + 2 * k2u + 2 * k3u + k4u);
                        var duNext = du + (h / 6.0) * (k1v + 2 * k2v + 2 * k3v + k4v);

                        if (uNext >= 1.0) {
                            if (!sheetOccluded) captured[idx] = 1;
                            break;
                        }
                        var phiNext = phi + h;
                        if (!sheetOccluded && uNext > 0.004) {
                            var rNext = 1.0 / uNext;
                            var cNext = Math.cos(phiNext), sNext = Math.sin(phiNext);
                            var x1 = rNext * (sNext * e2x);
                            var y1 = rNext * (cNext * e1y + sNext * e2y);
                            var z1 = rNext * (cNext * e1z + sNext * e2z);
                            var stepLen = Math.hypot(x1 - x0, y1 - y0, z1 - z0);
                            var rPlane1 = Math.hypot(x1, y1);
                            var fDisk1 = z1;
                            if (dCount < 2 && ((fDisk0 >= 0.0 && fDisk1 < 0.0) || (fDisk0 <= 0.0 && fDisk1 > 0.0))) {
                                var fracD = fDisk0 / (fDisk0 - fDisk1);
                                var xd = x0 + fracD * (x1 - x0);
                                var yd = y0 + fracD * (y1 - y0);
                                var rd = Math.hypot(xd, yd);
                                if (rd >= R_DISK_IN && rd <= R_DISK_OUT) {
                                    var angD = Math.atan2(yd, xd);
                                    var omK = Math.sqrt(0.5 / (rd * rd * rd));
                                    var gD = Math.sqrt(Math.max(0.04, 1.0 - 1.5 / rd)) / Math.max(0.28, 1.0 + omK * lzArr[idx]);
                                    var tRet = Math.min(25.0, (arcLen + fracD * stepLen) * 0.06);
                                    if (dCount === 0) {
                                        d0r[idx] = rd; d0a[idx] = angD; d0g[idx] = gD; d0t[idx] = tRet;
                                    } else {
                                        d1r[idx] = rd; d1a[idx] = angD; d1g[idx] = gD; d1t[idx] = tRet;
                                    }
                                    dCount++;
                                }
                            }
                            var fSheet1 = z1 - evalZSheet(rPlane1);
                            if ((fSheet0 >= 0.0 && fSheet1 < 0.0) || (fSheet0 <= 0.0 && fSheet1 > 0.0)) {
                                sheetOccluded = true;
                            }
                            x0 = x1; y0 = y1; z0 = z1;
                            fDisk0 = fDisk1; fSheet0 = fSheet1;
                            arcLen += stepLen;
                        }
                        if (uNext <= 0.004 || (duNext < 0.0 && uNext < 0.028)) {
                            phiInf = phiNext + Math.atan2(Math.max(0.0, uNext), Math.max(1e-6, -duNext));
                            escaped = true;
                            break;
                        }
                        if (phiNext > 3.1 * Math.PI) {
                            phiInf = phiNext;
                            escaped = true;
                            break;
                        }
                        u = uNext; du = duNext; phi = phiNext;
                    }

                    if (!captured[idx] && escaped) {
                        var deflect = Math.max(0.0, phiInf - (Math.PI - psi));
                        var deflectEff = deflect / (1.0 + 0.15 * deflect);
                        var rScr = tanLen * (R_CAM / SQRT_F0);
                        var rLens = rScr - 2.85 * deflectEff;
                        var swirl = -1.45 / Math.pow(b + 1.1, 1.30);
                        var cs = Math.cos(swirl), ss = Math.sin(swirl);
                        var uBase = (sx * invT) * rLens, vBase = (sy * invT) * rLens;
                        sheetHit[idx] = 1;
                        sheetX[idx] = uBase * cs - vBase * ss;
                        sheetY[idx] = uBase * ss + vBase * cs;
                        sheetWrap[idx] = smoothstep(BC + 0.16, BC + 0.72, b) * smoothstep(2.75 * Math.PI, 1.65 * Math.PI, phiInf);
                    }
                }
            }

            for (var jy = 0; jy < gridH; jy++) {
                var rOff = jy * gridW;
                for (var jx = 0; jx < gridW; jx++) {
                    var jIdx = rOff + jx;
                    if (!sheetHit[jIdx]) continue;
                    var baseX = sheetX[jIdx], baseY = sheetY[jIdx], maxD = 0.06;
                    if (jx + 1 < gridW && sheetHit[jIdx + 1]) {
                        var dRight = Math.hypot(sheetX[jIdx + 1] - baseX, sheetY[jIdx + 1] - baseY);
                        if (dRight < 12.0 && dRight > maxD) maxD = dRight;
                    }
                    if (jy + 1 < gridH && sheetHit[jIdx + gridW]) {
                        var dDown = Math.hypot(sheetX[jIdx + gridW] - baseX, sheetY[jIdx + gridW] - baseY);
                        if (dDown < 12.0 && dDown > maxD) maxD = dDown;
                    }
                    sheetFw[jIdx] = maxD;
                }
            }

            var sinPsiC = (BC * SQRT_F0) / R_CAM;
            var rShadowPx = focalPx * (sinPsiC / Math.sqrt(Math.max(1e-6, 1.0 - sinPsiC * sinPsiC)));
            geodesicMap = {
                key: key, w: gridW, h: gridH,
                bhScalePx: bhScalePx, rShadowPx: rShadowPx,
                throatX: throatX, throatY: throatY,
                impactB: impactB, captured: captured,
                sheetHit: sheetHit, sheetX: sheetX, sheetY: sheetY,
                sheetFw: sheetFw, sheetWrap: sheetWrap, lz: lzArr,
                d0r: d0r, d0a: d0a, d0g: d0g, d0t: d0t,
                d1r: d1r, d1a: d1a, d1g: d1g, d1t: d1t
            };
            return geodesicMap;
        }

        var phiScratch = { phi: 0, elev: 0, arm: 0, tMod: 1.0 };
        var diskScratch = { lum: 0, temp: 0 };
        var bandScratch = { bandAlpha: 0 };

        function evalSpiralPhase(r, ang, t) {
            return (ang - OMEGA_ARM * t) + 2.55 * Math.log(Math.max(1.4, r) * 0.25 + 0.42) + SP_PHASE0;
        }

        function evalSheetPhi(x, y, t, out) {
            var rIso = Math.hypot(x, y);
            var ellBlend = smoothstep(14.5, 5.2, rIso);
            var rCorr = rIso + 0.72 * ellBlend;
            var rRatio = rCorr / Math.max(1e-4, rIso);
            var xArm = x * rRatio;
            var yArm = y * rRatio * (1.0 + 0.55 * ellBlend);
            var rArm = Math.hypot(xArm, yArm);
            var angArm = Math.atan2(yArm, xArm) + 0.11 * smoothstep(13.5, 5.0, rIso);

            var sw = 0.048, td = t * 0.075;
            var bx = x * sw, by = y * sw;
            var wx = bx + 0.28 * Math.sin(by * 1.60 + td * 0.52 + 1.15);
            var wy = by + 0.28 * Math.cos(bx * 1.50 - td * 0.46 + 2.35);

            var e1 = vnoise((wx * 0.8988 - wy * 0.4384) + td * 0.46 + 5.2, (wx * 0.4384 + wy * 0.8988) + td * 0.26 + 3.4);
            var e2 = vnoise(((wx * 0.7986 + wy * 0.6018) * 2.08) - td * 0.30 + 14.3, ((-wx * 0.6018 + wy * 0.7986) * 2.08) + td * 0.20 + 9.7) * 0.44;
            var e3 = vnoise(((wx * 0.4695 - wy * 0.8829) * 4.12) + td * 0.15 + 26.8, ((wx * 0.8829 + wy * 0.4695) * 4.12) - td * 0.22 + 19.5) * 0.10;
            var elev = (e1 + e2 + e3) / 1.54;
            var fBg = 3.0 + (elev - 0.50) * 8.6;

            var sp = evalSpiralPhase(rArm, angArm, t);
            var rimAnchor = 0.64 * smoothstep(12.2, 5.6, rArm);
            var fWell = 1.15 * smoothstep(16.5, 5.5, rArm);
            var armDecay = smoothstep(3.2, 5.4, rArm) * smoothstep(20.5, 9.0, rArm);
            var fBgAnchored = fBg * (1.0 - rimAnchor) + 3.0 * rimAnchor;
            var radRipple = 0.20 * Math.sin(0.56 * rArm - 1.85 * t) * smoothstep(5.8, 8.8, rArm) * smoothstep(18.0, 9.5, rArm);
            var fRadiate = armDecay * 0.92 * Math.sin(sp) + radRipple;

            var armRidge = Math.max(
                Math.exp(-Math.pow(wrapAngle(sp) / 0.34, 2.0)),
                0.92 * Math.exp(-Math.pow(wrapAngle(sp - Math.PI) / 0.36, 2.0))
            );
            var tx = x * 0.062 + t * 0.036, ty = y * 0.062 - t * 0.028;
            var tr1 = vnoise(tx * 0.6018 + ty * 0.7986 + 41.7, -tx * 0.7986 + ty * 0.6018 + 19.3);
            var tr2 = vnoise(tx * 1.54 - ty * 1.18 + 73.1, tx * 1.18 + ty * 1.54 + 58.4) * 0.38;
            var tSmooth = smoothstep(0.26, 0.74, (tr1 + tr2) / 1.38);

            out.phi = fBgAnchored + fWell + fRadiate;
            out.elev = elev;
            out.arm = armRidge * smoothstep(4.2, 6.0, rArm) * smoothstep(17.0, 9.0, rArm);
            out.tMod = 0.18 + 0.82 * Math.pow(tSmooth, 1.12);
        }

        function evalContourLum(phi, elev, gPx, vis, halfWMinor, halfWIndex, armBoost, bandOut, tMod) {
            if (vis <= 0.02) { bandOut.bandAlpha = 0; return 0; }
            var k = Math.round(phi);
            var dist = Math.abs(phi - k);
            var mod3 = ((k % 3) + 3) % 3;
            var isIndex = mod3 === 0;
            var halfWPx = (isIndex ? halfWIndex : halfWMinor) * (1.0 + 0.20 * (armBoost || 0));
            var dPx = dist / Math.max(0.0085, gPx);
            if (dPx > halfWPx) { bandOut.bandAlpha = 0; return 0; }
            var closeness = 1.0 - (dPx / halfWPx);
            var bandAlpha = isIndex ? 1.0 : (mod3 === 1 ? 0.78 : 0.62);
            bandOut.bandAlpha = bandAlpha * tMod;
            var baseLum = (isIndex ? 0.94 : 0.86) + (isIndex ? 0.10 : 0.05) * (armBoost || 0);
            var dotGain = 0.54 + 0.46 * tMod;
            return clamp(baseLum * Math.pow(closeness, 1.05) * dotGain, 0.0, 1.0) * vis;
        }

        function diskGas(r, ang, dtEpoch, seed) {
            var omega = OMEGA_ARM * Math.pow(4.1 / Math.max(2.0, r), 0.44);
            var a = ang - omega * dtEpoch;
            var n1 = vnoise(Math.cos(a) * 2.1 + seed, Math.sin(a) * 2.1 + Math.log(r) * 5.2);
            var a2 = a * 2.0 + (n1 - 0.5) * 1.25;
            var n2 = vnoise(Math.cos(a2) * 3.1 + Math.log(r) * 8.2, Math.sin(a2) * 3.1 + seed * 1.73);
            return n1 * 0.64 + n2 * 0.46;
        }

        function evalDiskRelativistic(r, ang, g, tRet, t, lumOut) {
            lumOut.lum = 0; lumOut.temp = 0;
            if (r <= R_DISK_IN || r >= R_DISK_OUT) return 0;
            var innerEdge = smoothstep(R_DISK_IN, R_DISK_IN + 0.55, r);
            var rNorm = r / R_DISK_IN;
            var nt = Math.max(0, 1 - Math.sqrt(1 / rNorm)) / Math.pow(rNorm, 1.24);
            var baseEmis = clamp(nt * 19.5, 0, 1.48) * innerEdge;
            var tauDisk = t - tRet * 0.10, tauArm = t - tRet * 0.03;
            var spDisk = evalSpiralPhase(r, ang, tauArm);
            var EPOCH = 18.0;
            var c1 = tauDisk / EPOCH, c2 = c1 + 0.5;
            var f1 = c1 - Math.floor(c1), f2 = c2 - Math.floor(c2);
            var w1 = 1 - Math.abs(2 * f1 - 1), w2 = 1 - w1;
            var g1 = diskGas(r, ang, f1 * EPOCH, 13.1 * Math.floor(c1));
            var g2 = diskGas(r, ang, f2 * EPOCH, 13.1 * Math.floor(c2) + 57.0);
            var gGas = 0.62 + ((g1 - 0.62) * w1 + (g2 - 0.62) * w2) / Math.max(1e-4, Math.hypot(w1, w2));
            var armA = Math.exp(-Math.pow(wrapAngle(spDisk) / 0.24, 2.0));
            var armB = Math.exp(-Math.pow(wrapAngle(spDisk - Math.PI) / 0.25, 2.0));
            var armEnv = Math.max(armA, 0.95 * armB);
            var bodyOuter = smoothstep(6.35, 4.35, r);
            var bodyEdge = bodyOuter * Math.pow(Math.max(0, bodyOuter), 0.28);
            var wingFactor = 0.10 + 0.90 * Math.pow(Math.abs(Math.cos(ang)), 1.50);
            var streamerFlux = smoothstep(4.4, 5.5, r) * smoothstep(8.5, 5.9, r) * wingFactor * armEnv * 0.90;
            if (bodyEdge <= 0.005 && streamerFlux <= 0.015) return 0;
            var clump = smoothstep(0.24, 0.88, gGas);
            var spiralLane = 0.5 + 0.5 * Math.cos(2.0 * spDisk + 1.55 * Math.log(r) + 0.65 * (gGas - 0.5));
            var darkChannel = 0.14 + 0.86 * Math.pow(spiralLane, 1.75);
            var rGap = 3.68 + 0.42 * Math.sin(spDisk + 0.80);
            var midGap = 1.0 - 0.62 * Math.exp(-Math.pow((r - rGap) / 0.44, 2.0));
            var dA0 = wrapAngle(ang - (1.85 + OMEGA_ARM * tauDisk));
            var dr0 = (r - 3.85) / 0.34, ds0 = (dA0 * 3.85) / 1.15;
            var flare = 1.75 * Math.exp(-(dr0 * dr0 + ds0 * ds0));
            var bodyFlux = baseEmis * bodyEdge * (0.24 + 1.55 * Math.pow(clump, 1.15)) * darkChannel * midGap;
            var beam = Math.pow(g, 0.92);
            var preFlux = bodyFlux * (0.60 + 0.46 * beam) + streamerFlux * (0.78 + 0.28 * beam);
            lumOut.lum = (preFlux / (1.0 + 0.58 * preFlux)) * 1.24 + flare * innerEdge * bodyEdge * 0.58;
            lumOut.temp = clamp(0.06 + g * 0.50 + innerEdge * (1.0 - smoothstep(2.2, 4.2, r)) * 0.07 + flare * 0.18, 0.0, 0.94);
            return clamp(Math.max((0.20 + 0.80 * bodyFlux + flare * 0.46) * innerEdge * bodyEdge, streamerFlux * 0.65), 0.0, 0.92);
        }

        function buildFillStyle(stops, mode) {
            if (mode === 'horizontal') {
                var hg = ctx.createLinearGradient(0, 0, W, 0);
                stops.forEach(function (s, i) { hg.addColorStop(i / 2, s); });
                return hg;
            }
            if (mode === 'vertical') {
                var vg = ctx.createLinearGradient(0, 0, 0, H);
                stops.forEach(function (s, i) { vg.addColorStop(i / 2, s); });
                return vg;
            }
            return stops[0];
        }

        function drawFrame(t) {
            if (!ctx || !cols || !rows) return;
            ctx.clearRect(0, 0, W, H);
            var gMap = ensureGeodesicMap();
            var gw = gMap.w, gh = gMap.h;
            var impactB = gMap.impactB, captured = gMap.captured;
            var sheetHit = gMap.sheetHit, sheetX = gMap.sheetX, sheetY = gMap.sheetY;
            var sheetFw = gMap.sheetFw, sheetWrap = gMap.sheetWrap, lzArr = gMap.lz;
            var d0r = gMap.d0r, d0a = gMap.d0a, d0g = gMap.d0g, d0t = gMap.d0t;
            var d1r = gMap.d1r, d1a = gMap.d1a, d1g = gMap.d1g, d1t = gMap.d1t;

            var isLight = Boolean(currentMeta.isLight);
            var opacityVal = clamp((Number(currentSettings.bgOpacity) || 0) / 100, 0, 1);
            if (currentSettings.bgOpacity === undefined || currentSettings.bgOpacity === null) opacityVal = 0.9;
            if (opacityVal <= 0.005) return;

            var cCols = cols + 1, cRows = rows + 1;
            ensureBuffers(cCols * cRows);
            var sPhi = sheetBuf.phi, sElev = sheetBuf.elev, sVis = sheetBuf.vis, sArm = sheetBuf.arm, sTMod = sheetBuf.tMod;

            for (var gyC = 0; gyC < cRows; gyC++) {
                var scBy = Math.min(gh - 1, gyC * 4);
                var scRow = gyC * cCols;
                for (var gxC = 0; gxC < cCols; gxC++) {
                    var scBx = Math.min(gw - 1, gxC * 2);
                    var scGIdx = scBy * gw + scBx;
                    var scIdx = scRow + gxC;
                    if (!captured[scGIdx] && sheetHit[scGIdx]) {
                        var scV = sheetWrap[scGIdx] * (1.0 - smoothstep(0.62, 1.55, sheetFw[scGIdx]));
                        sVis[scIdx] = scV;
                        if (scV > 0.02) {
                            evalSheetPhi(sheetX[scGIdx], sheetY[scGIdx], t, phiScratch);
                            sPhi[scIdx] = phiScratch.phi;
                            sElev[scIdx] = phiScratch.elev;
                            sArm[scIdx] = phiScratch.arm;
                            sTMod[scIdx] = phiScratch.tMod;
                        } else {
                            sPhi[scIdx] = sElev[scIdx] = sArm[scIdx] = sTMod[scIdx] = 0;
                        }
                    } else {
                        sVis[scIdx] = sPhi[scIdx] = sElev[scIdx] = sArm[scIdx] = sTMod[scIdx] = 0;
                    }
                }
            }

            var sheetBuckets = [[], [], [], [], [], [], [], []];
            var bhBuckets = [[], [], [], [], [], []];
            var invCw = 1 / cw, invCh = 1 / ch;

            for (var cy = 0; cy < rows; cy++) {
                var py = cy * ch, by0 = cy * 4;
                var cRow0 = cy * cCols, cRow1 = (cy + 1) * cCols;
                for (var cx = 0; cx < cols; cx++) {
                    var px = cx * cw, bx0 = cx * 2;
                    var i00 = cRow0 + cx, i10 = i00 + 1, i01 = cRow1 + cx, i11 = i01 + 1;
                    var v00 = sVis[i00], v10 = sVis[i10], v01 = sVis[i01], v11 = sVis[i11];
                    var cellAll = v00 > 0.02 && v10 > 0.02 && v01 > 0.02 && v11 > 0.02;
                    var cellAny = cellAll || v00 > 0.02 || v10 > 0.02 || v01 > 0.02 || v11 > 0.02;
                    var gPxC = 0.024;
                    if (cellAll) {
                        var cdx = 0.5 * ((sPhi[i10] - sPhi[i00]) + (sPhi[i11] - sPhi[i01]));
                        var cdy = 0.5 * ((sPhi[i01] - sPhi[i00]) + (sPhi[i11] - sPhi[i10]));
                        gPxC = Math.hypot(cdx * invCw, cdy * invCh);
                    }

                    var dLumSum = 0, bhPeakLum = 0, sumTemp = 0, sumWeight = 0;
                    var hasCrispRing = false, cellTransSum = 0, cellSamples = 0;

                    for (var sy = 0; sy < 4; sy++) {
                        var by = by0 + sy;
                        if (by >= gh) continue;
                        var rBase = by * gw;
                        for (var sx = 0; sx < 2; sx++) {
                            var bx = bx0 + sx;
                            if (bx >= gw) continue;
                            var sIdx = rBase + bx;
                            var sCap = captured[sIdx], sTrans = 1.0;
                            var dLum = 0, dTempAcc = 0, dWeightAcc = 0, ringHit = 0;
                            if (d0r[sIdx] > 0) {
                                var da0 = evalDiskRelativistic(d0r[sIdx], d0a[sIdx], d0g[sIdx], d0t[sIdx], t, diskScratch);
                                dLum += sTrans * diskScratch.lum;
                                dTempAcc += sTrans * diskScratch.lum * diskScratch.temp;
                                dWeightAcc += sTrans * diskScratch.lum;
                                sTrans *= (1 - da0);
                            }
                            if (!sCap && d1r[sIdx] > 0 && d1r[sIdx] < 5.6 && sTrans > 0.04) {
                                var sd1Fade = smoothstep(5.6, 3.0, d1r[sIdx]) * 0.80;
                                var da1 = evalDiskRelativistic(d1r[sIdx], d1a[sIdx], d1g[sIdx], d1t[sIdx], t, diskScratch) * sd1Fade;
                                var dl1 = diskScratch.lum * sd1Fade;
                                dLum += sTrans * dl1;
                                dTempAcc += sTrans * dl1 * diskScratch.temp;
                                dWeightAcc += sTrans * dl1;
                                sTrans *= (1 - da1);
                            }
                            if (isLight && sCap) {
                                dLum = 0; ringHit = 0;
                            } else if (!sCap) {
                                var brRingW = isLight ? 0.42 : 0.29;
                                var sdB = impactB[sIdx] - BC;
                                if (sdB >= -0.04 && sdB < (isLight ? 0.85 : 0.64)) {
                                    var ringTrans = Math.max(sTrans, 0.55);
                                    var rDopp = clamp(0.92 - 0.14 * lzArr[sIdx], isLight ? 0.82 : 0.62, 1.28);
                                    ringHit = Math.exp(-Math.pow(Math.max(0, sdB) / brRingW, 1.6)) * rDopp;
                                    dLum += ringTrans * ringHit * 0.88;
                                    dTempAcc += ringTrans * ringHit * 0.84;
                                    dWeightAcc += ringTrans * ringHit * 0.88;
                                }
                            }
                            dLumSum += dLum;
                            if (dLum > bhPeakLum) bhPeakLum = dLum;
                            if (ringHit > (isLight ? 0.18 : 0.28)) hasCrispRing = true;
                            if (dLum > 0.05 && dWeightAcc > 0.01) {
                                sumTemp += dTempAcc / dWeightAcc;
                                sumWeight += 1.0;
                            }
                            cellTransSum += d0r[sIdx] > 0 ? Math.max(sTrans, smoothstep(4.2, 6.0, d0r[sIdx])) : sTrans;
                            cellSamples++;
                        }
                    }

                    var bhIdx = 0;
                    var cellBhLum = clamp((dLumSum * 0.125) * 0.42 + bhPeakLum * 0.68, 0, 1.35);
                    if (cellBhLum > 0.09 || hasCrispRing) {
                        bhIdx = hasCrispRing
                            ? Math.max(6, Math.min(8, Math.floor(Math.min(0.999, cellBhLum) * 8) + 1))
                            : Math.min(8, Math.max(1, Math.floor(Math.min(0.999, cellBhLum * 0.96) * 8) + 1));
                        var meanT = sumWeight > 0 ? (sumTemp / sumWeight) : 0.42;
                        var bhTier = (hasCrispRing && meanT > 0.66) || (bhPeakLum > 0.88 && meanT > 0.66) ? 5
                            : (bhPeakLum > 0.62 && meanT > 0.53) || (hasCrispRing && meanT > 0.50) ? 4
                            : bhPeakLum <= 0.24 ? 0
                            : (meanT <= 0.45 && bhPeakLum <= 0.54) ? 1
                            : meanT <= 0.51 ? 2 : 3;
                        bhBuckets[bhTier].push(px, py, RAMP_BH[bhIdx]);
                    }

                    var cellTrans = cellSamples > 0 ? (cellTransSum / cellSamples) : 1.0;
                    if (bhIdx === 0 && cellAny && cellTrans > 0.05) {
                        var cIdx = Math.min(gh - 1, by0 + 2) * gw + Math.min(gw - 1, bx0);
                        if (!captured[cIdx]) {
                            var cellVal = 0;
                            bandScratch.bandAlpha = 0;
                            if (cellAll) {
                                cellVal = evalContourLum(
                                    0.25 * (sPhi[i00] + sPhi[i10] + sPhi[i01] + sPhi[i11]),
                                    0.25 * (sElev[i00] + sElev[i10] + sElev[i01] + sElev[i11]),
                                    gPxC,
                                    0.25 * (v00 + v10 + v01 + v11),
                                    11.5, 14.5,
                                    0.25 * (sArm[i00] + sArm[i10] + sArm[i01] + sArm[i11]),
                                    bandScratch,
                                    0.25 * (sTMod[i00] + sTMod[i10] + sTMod[i01] + sTMod[i11])
                                ) * cellTrans;
                            } else if (sheetHit[cIdx]) {
                                var subVis = sheetWrap[cIdx] * (1.0 - smoothstep(0.62, 1.55, sheetFw[cIdx]));
                                if (subVis > 0.02) {
                                    evalSheetPhi(sheetX[cIdx], sheetY[cIdx], t, phiScratch);
                                    cellVal = evalContourLum(phiScratch.phi, phiScratch.elev, 0.032, subVis, 11.5, 14.5, phiScratch.arm, bandScratch, phiScratch.tMod) * cellTrans;
                                }
                            }
                            var eff = clamp(cellVal * (0.34 + 0.66 * bandScratch.bandAlpha) * 1.42, 0, 1);
                            if (eff > 0.055) {
                                var sBucket = Math.min(7, Math.max(1, Math.floor(Math.min(0.999, eff) * 7) + 1));
                                sheetBuckets[sBucket].push(px, py, RAMP[sBucket]);
                            }
                        }
                    }
                }
            }

            var stops = resolveInkStops(currentSettings);
            var gradModeStr = (currentSettings && currentSettings.brailleGradient) || 'solid';
            var mainStyle = buildFillStyle(stops, gradModeStr);
            ctx.textBaseline = 'top';
            ctx.font = "13px 'JetBrains Mono', 'Cascadia Code', ui-monospace, monospace";

            for (var k = 1; k < 8; k++) {
                var sList = sheetBuckets[k];
                if (!sList.length) continue;
                var frac = (k - 1) / 6;
                ctx.fillStyle = gradModeStr === 'intensity'
                    ? (window.StudioBrailleTools ? window.StudioBrailleTools.gradientColor(stops, frac) : stops[1])
                    : mainStyle;
                ctx.globalAlpha = clamp((0.18 + 0.78 * Math.pow(frac, 1.18)) * opacityVal, 0.05, 0.92);
                for (var bi = 0; bi < sList.length; bi += 3) {
                    ctx.fillText(sList[bi + 2], sList[bi], sList[bi + 1]);
                }
            }

            if (!currentMeta.hasWallpaper) {
                ctx.save();
                ctx.beginPath();
                ctx.arc(gMap.throatX, gMap.throatY, gMap.rShadowPx * (isLight ? 0.94 : 0.985), 0, TWO_PI);
                ctx.fillStyle = currentMeta.baseHex || (isLight ? '#eef4fb' : '#07060d');
                ctx.globalAlpha = 0.96 * opacityVal;
                ctx.fill();
                ctx.restore();
            }

            var r0 = hexToRgb255(stops[0]), r1 = hexToRgb255(stops[1]), r2 = hexToRgb255(stops[2]);
            var tierColors = [
                rgbToCss(r0),
                rgbToCss(r0),
                rgbToCss([r0[0] * 0.4 + r1[0] * 0.6, r0[1] * 0.4 + r1[1] * 0.6, r0[2] * 0.4 + r1[2] * 0.6]),
                rgbToCss(r1),
                rgbToCss(r2),
                isLight
                    ? rgbToCss([Math.min(255, r2[0] + 16), Math.min(255, r2[1] + 20), Math.min(255, r2[2] + 24)])
                    : rgbToCss([Math.min(255, r2[0] + 35), Math.min(255, r2[1] + 25), Math.min(255, r2[2] + 25)])
            ];
            var tierAlphas = [0.36, 0.62, 0.82, 0.88, 0.95, 1.0];

            for (var ti = 0; ti < 6; ti++) {
                var list = bhBuckets[ti];
                if (!list.length) continue;
                ctx.fillStyle = tierColors[ti];
                ctx.globalAlpha = tierAlphas[ti] * opacityVal;
                for (var i = 0; i < list.length; i += 3) {
                    ctx.fillText(list[i + 2], list[i], list[i + 1]);
                }
            }
            ctx.globalAlpha = 1;

            telemetry.ready = true;
            telemetry.mode = 'canvas2d';
            telemetry.webgl2 = false;
            telemetry.frames++;
            telemetry.timeScale = isMotionPaused(currentSettings) ? 0 : 0.42;
            telemetry.lightMode = isLight;
        }

        function stopLoop() {
            if (raf) {
                cancelAnimationFrame(raf);
                raf = 0;
            }
        }

        function tick(now) {
            raf = 0;
            if (!active) return;
            raf = requestAnimationFrame(tick);
            if (document.hidden) { lastT = now; return; }
            var fps = Number(currentSettings && currentSettings.fps) || 30;
            var interval = Math.max(20, Math.round(1000 / fps));
            if (now - lastDraw < interval) return;
            var dt = Math.min(0.08, Math.max(0.001, (now - lastT) * 0.001));
            lastT = now;
            lastDraw = now;
            simTime += dt * 0.42;
            drawFrame(simTime);
        }

        return {
            resize: function () {
                resize();
                if (active) drawFrame(simTime);
            },
            setMode: function (settings, meta) {
                currentSettings = settings || {};
                currentMeta = meta || {};
                active = true;
                resize();
                drawFrame(simTime);
                stopLoop();
                if (!isMotionPaused(currentSettings)) {
                    lastT = performance.now();
                    lastDraw = lastT;
                    raf = requestAnimationFrame(tick);
                }
            },
            stop: function () {
                active = false;
                stopLoop();
                if (ctx) ctx.clearRect(0, 0, W, H);
            }
        };
    }

    var webglRenderer = null;
    var webglCanvasEl = null;
    var fallbackRenderer = null;
    var fallbackCanvasEl = null;
    var activeMode = null;
    var deferredSync = null;
    var deferredListenerAttached = false;

    function scheduleDeferredSync() {
        if (deferredListenerAttached) return;
        deferredListenerAttached = true;
        document.addEventListener('DOMContentLoaded', function () {
            if (!deferredSync) return;
            var pending = deferredSync;
            deferredSync = null;
            sync(pending.settings, pending.meta);
        }, { once: true });
    }

    function sync(settings, meta) {
        var bhCanvas = ensureBhCanvas();
        if (!bhCanvas) {
            deferredSync = { settings: settings, meta: meta };
            scheduleDeferredSync();
            return null;
        }
        deferredSync = null;

        var canvas2d = document.getElementById('studio-braille-canvas');

        if (webglRenderer && webglCanvasEl !== bhCanvas) {
            if (webglRenderer.dispose) webglRenderer.dispose();
            else webglRenderer.stop();
            webglRenderer = null;
            webglCanvasEl = null;
        }
        if (fallbackRenderer && fallbackCanvasEl !== canvas2d) {
            fallbackRenderer.stop();
            fallbackRenderer = null;
            fallbackCanvasEl = null;
        }

        if (!webglRenderer && !fallbackRenderer) {
            webglRenderer = createWebGL2Renderer(bhCanvas);
            if (webglRenderer) {
                webglCanvasEl = bhCanvas;
            } else {
                fallbackRenderer = createCanvas2DFallback(canvas2d);
                fallbackCanvasEl = canvas2d;
            }
        }

        if (webglRenderer) {
            activeMode = 'webgl2';
            bhCanvas.classList.add('studio-bh-active');
            if (canvas2d) canvas2d.classList.add('studio-bh-hidden');
            webglRenderer.setMode(settings, meta);
            setStatusText('Orbit Schwarzschild ray tracing \u2192 Braille dots + lensed isolines (WebGL2).');
            return 'webgl2';
        }

        activeMode = 'canvas2d';
        bhCanvas.classList.remove('studio-bh-active');
        if (canvas2d) canvas2d.classList.remove('studio-bh-hidden');
        fallbackRenderer.setMode(settings, meta);
        setStatusText('Schwarzschild geodesic Braille + lensed isolines (2D fallback).');
        return 'canvas2d';
    }

    function stop() {
        deferredSync = null;
        activeMode = null;
        if (webglRenderer) webglRenderer.stop();
        if (fallbackRenderer) fallbackRenderer.stop();
        var bhCanvas = document.getElementById('studio-braille-bh-canvas');
        var canvas2d = document.getElementById('studio-braille-canvas');
        if (bhCanvas) bhCanvas.classList.remove('studio-bh-active');
        if (canvas2d) canvas2d.classList.remove('studio-bh-hidden');
    }

    function resize() {
        if (activeMode === 'webgl2' && webglRenderer) webglRenderer.resize();
        else if (activeMode === 'canvas2d' && fallbackRenderer) fallbackRenderer.resize();
    }

    window.StudioBrailleBH = {
        sync: sync,
        stop: stop,
        resize: resize,
        getMode: function () { return activeMode; }
    };
})();
