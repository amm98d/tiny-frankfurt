// Map edge outline (owner 2026-12-10, DECISIONS T51): the sketch stays around the map; a drawn outline along the map's
// edge makes it look finished. Outline: tiles/<city>_ui/edge.json (pipeline/24_edge.py, traced from the city pyramid,
// a bit inside the drawn edge: follows every cover / city.trim_px change). Styles: config ui.edge.styles (?edge=<name>).
// A map layer in the one WebGL canvas, drawn straight from the outline each frame (no baked textures, no 2D canvas):
//   1 stencil bit 128 = inside the outline (triangle fans, even-odd by INVERT: holes work too)
//   2 the map tiles' own ragged fringe just outside the outline (a band of fringe_px map px, stencil bit 64) is painted
//     over with the page colour + the background picture again (TinyBackground.drawPicture): the sketch runs right up
//     to the outline
//   3 distance field (only when the style has line strokes): an RG8 texture at canvas size; R = distance (device px /
//     reach) to the outline, from one quad per segment with MIN blending (exact rounded offsets: no folds where the
//     outline has steps smaller than the offset), G = inside (fans, toggled by blending)
//   4 the style's strokes: line strokes = colour by signed distance (outward +, CSS px: same width at every zoom; drop
//     shadows read the field shifted), cut to outside / inside by the field's inside flag; each run of line strokes is
//     ONE full-screen pass (phones: fill rate); wall strokes = a ribbon hanging straight
//     down the screen from the outline (cake-slice side: shows under front-facing edges, the map covers the rest)
// Skipped when no outline is near the view (zoomed into the city: no cost). Nothing animates (reduced motion: same).
"use strict";
window.TinyEdge = (() => {
  // ---- ribbon along the outline (wall strokes, fringe band): 2 vertices per point (t = 0 / 1) ----------------------
  const VS = `#version 300 es
in vec2 a_p; in vec2 a_m; in vec2 a_n; in float a_t;
uniform vec4 u_v;     // map px at the screen's top left (x, y), device px per map px, device px per CSS px
uniform vec2 u_cv;    // canvas size (device px)
uniform vec2 u_off;   // offset (CSS px) of the t = 0 / t = 1 side: along the miter (outward +), or down the screen (wall)
uniform float u_down; // 1 = wall (offset straight down)
out float v_t; out float v_n;
void main() {
  vec2 dir = u_down > 0.5 ? vec2(0.0, 1.0) : a_m;
  vec2 d = (a_p - u_v.xy) * u_v.z + dir * mix(u_off.x, u_off.y, a_t) * u_v.w;
  gl_Position = vec4(d.x / u_cv.x * 2.0 - 1.0, 1.0 - d.y / u_cv.y * 2.0, 0.0, 1.0);
  v_t = a_t; v_n = a_n.x;
}`;
  const FS = `#version 300 es
precision highp float;
in float v_t; in float v_n;
uniform vec4 u_c0; uniform vec4 u_c1;   // straight-alpha colour at t = 0 / t = 1 (smooth ramp between)
uniform int u_nb; uniform vec4 u_bc[8]; uniform float u_bt[8];   // bands: colour u_bc[i] from t >= u_bt[i]
uniform vec2 u_sh;    // shade gain: left-facing .. right-facing (outward normal x)
uniform vec2 u_aa;    // antialiased line: (1, line width in device px); the ribbon is 1 device px wider on each side
uniform vec3 u_tint;
out vec4 o;
void main() {
  vec4 c;
  if (u_nb > 0) { c = u_bc[0]; for (int i = 1; i < 8; i++) if (i < u_nb && v_t >= u_bt[i]) c = u_bc[i]; }
  else c = mix(u_c0, u_c1, v_t * v_t * (3.0 - 2.0 * v_t));
  c.rgb *= mix(u_sh.x, u_sh.y, clamp(v_n * 0.5 + 0.5, 0.0, 1.0));
  if (u_aa.x > 0.0) { float T = u_aa.y + 2.0, x = v_t * T; c.a *= clamp(x - 0.5, 0.0, 1.0) * clamp(T - x - 0.5, 0.0, 1.0) * min(1.0, u_aa.y); }
  o = vec4(c.rgb * u_tint * c.a, c.a);
}`;
  // ---- distance field: one quad per segment (corner = a_e: along / across, -1 .. 1), distance to the segment -------
  const VC = `#version 300 es
in vec4 a_s; in vec2 a_e;
uniform vec4 u_v; uniform vec2 u_cv; uniform float u_r;   // reach (device px)
flat out vec4 v_s;   // segment ends in window px (y up)
void main() {
  vec2 a = (a_s.xy - u_v.xy) * u_v.z, b = (a_s.zw - u_v.xy) * u_v.z, d = b - a;
  float L = length(d); vec2 t = L > 1e-3 ? d / L : vec2(1.0, 0.0), n = vec2(-t.y, t.x);
  vec2 p = (a_e.x < 0.0 ? a - t * u_r : b + t * u_r) + n * a_e.y * u_r;
  v_s = vec4(a.x, u_cv.y - a.y, b.x, u_cv.y - b.y);
  gl_Position = vec4(p.x / u_cv.x * 2.0 - 1.0, 1.0 - p.y / u_cv.y * 2.0, 0.0, 1.0);
}`;
  const FC = `#version 300 es
precision highp float;
flat in vec4 v_s; uniform float u_r; out vec4 o;
void main() {
  vec2 p = gl_FragCoord.xy, a = v_s.xy, d = v_s.zw - a;
  float t = clamp(dot(p - a, d) / max(dot(d, d), 1e-6), 0.0, 1.0);
  o = vec4(min(length(p - a - d * t) / u_r, 1.0), 0.0, 0.0, 0.0);
}`;
  // inside flag (G): fans drawn with blend (1 - dst) = a toggle per covering triangle -> even-odd
  const FI = `#version 300 es
precision highp float; out vec4 o; void main() { o = vec4(1.0); }`;
  // ---- one line stroke: colour by signed distance (full-screen triangle) --------------------------------------------
  const VK = `#version 300 es
void main() { vec2 p = vec2(gl_VertexID == 1 ? 3.0 : -1.0, gl_VertexID == 2 ? 3.0 : -1.0); gl_Position = vec4(p, 0.0, 1.0); }`;
  const FK = `#version 300 es
precision highp float;
#define N 6
uniform sampler2D u_d; uniform float u_r;   // field, reach (device px)
uniform vec4 u_v; uniform float u_ch;       // view (as VS), canvas height
uniform int u_n;                            // strokes in this pass (<= N), composited in order
uniform vec4 u_a[N];   // signed distance range (device px, outward +), shift (device px, y down)
uniform vec4 u_b[N];   // open (1: no lower cut: shadows, margins), clip (1 out, -1 in, 0 both), grain, -
uniform vec4 u_c0[N]; uniform vec4 u_c1[N]; uniform vec4 u_w[N];   // colours at the range ends, wobble
uniform vec3 u_tint;
out vec4 o;
float h2(vec2 p) { return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }
float vn(vec2 p) {   // smooth value noise, -1 .. 1
  vec2 i = floor(p), f = fract(p), u = f * f * (3.0 - 2.0 * f);
  return 2.0 * mix(mix(h2(i), h2(i + vec2(1.0, 0.0)), u.x), mix(h2(i + vec2(0.0, 1.0)), h2(i + vec2(1.0, 1.0)), u.x), u.y) - 1.0;
}
vec2 at(vec2 sh) { return texelFetch(u_d, clamp(ivec2(gl_FragCoord.xy - vec2(sh.x, -sh.y)), ivec2(0), textureSize(u_d, 0) - 1), 0).rg; }
void main() {
  vec2 f0 = at(vec2(0.0));
  bool inside = f0.g > 0.5;
  vec4 acc = vec4(0.0);
  vec2 m = u_v.xy + vec2(gl_FragCoord.x, u_ch - gl_FragCoord.y) / u_v.z;   // map px (wobble noise: stable while zooming)
  float gr = fract(sin(dot(floor(gl_FragCoord.xy), vec2(12.9898, 78.233))) * 43758.5453);
  for (int i = 0; i < N; i++) {
    if (i >= u_n) break;
    vec4 A = u_a[i], B = u_b[i], W = u_w[i];
    if ((B.y > 0.5 && inside) || (B.y < -0.5 && !inside)) continue;
    vec2 f = (A.z == 0.0 && A.w == 0.0) ? f0 : at(A.zw);
    if (f.r > 0.996 && f.g < 0.5) continue;   // outside, beyond the reach
    float d = f.r * u_r * (f.g > 0.5 ? -1.0 : 1.0);
    if (W.x > 0.0) d += W.x * (0.65 * smoothstep(16.0, 48.0, W.y * u_v.z) * vn(m / W.y + W.w) + 0.35 * smoothstep(16.0, 48.0, W.z * u_v.z) * vn(m / W.z - W.w * 3.1));
    float a = clamp(A.y - d + 0.5, 0.0, 1.0) * (B.x > 0.5 ? 1.0 : clamp(d - A.x + 0.5, 0.0, 1.0));
    if (a <= 0.0) continue;
    float t = clamp((d - A.x) / max(A.y - A.x, 1e-3), 0.0, 1.0);
    vec4 c = mix(u_c0[i], u_c1[i], t * t * (3.0 - 2.0 * t));
    c.a *= a * (1.0 - B.z * gr);
    acc = vec4(c.rgb * u_tint * c.a, c.a) + acc * (1.0 - c.a);
  }
  if (acc.a <= 0.0) discard;
  o = acc;
}`;
  const LOC = { a_p: 0, a_m: 1, a_n: 2, a_t: 3, a_s: 0, a_e: 1 };   // attribute locations (a_s / a_e: field program only)
  // "#rrggbb" / "rgba(r, g, b, a)" -> [r, g, b, a] 0..1
  const col = c => { if (c[0] === "#") return [1, 3, 5].map(i => parseInt(c.slice(i, i + 2), 16) / 255).concat(1);
    const v = c.match(/[\d.]+/g).map(Number); return [v[0] / 255, v[1] / 255, v[2] / 255, v.length > 3 ? v[3] : 1]; };

  // ---- outline geometry (map px) ----------------------------------------------------------------------------------
  // strip: per point 2 x [x, y, miter x, y (outward, 1 / cos(half angle), capped), outward normal x, y, t] (7 floats)
  // fan: [x, y] per vertex; caps: per segment 6 x [ax, ay, bx, by, along, across]
  function geometry(D, step, miterMax) {
    const rings = D.rings.map(r => Float64Array.from(r)), segs = [];
    for (const r of rings) for (let i = 0, n = r.length / 2; i < n; i++) { const j = (i + 1) % n; segs.push([r[2 * i], r[2 * i + 1], r[2 * j], r[2 * j + 1]]); }
    const inside = (x, y) => { let c = false;
      for (const s of segs) if ((s[1] > y) !== (s[3] > y) && x < s[0] + (y - s[1]) * (s[2] - s[0]) / (s[3] - s[1])) c = !c;
      return c; };
    const strip = [], fan = [], runs = [], caps = [];
    for (const s of segs) for (const [u, w] of [[-1, -1], [1, -1], [-1, 1], [-1, 1], [1, -1], [1, 1]]) caps.push(s[0], s[1], s[2], s[3], u, w);
    for (const r of rings) {
      const n = r.length / 2, P = [];
      let li = 0, lb = -1, sg = 1;   // outward side of this ring: tested beside its longest segment
      for (let i = 0; i < n; i++) { const j = (i + 1) % n, L = Math.hypot(r[2 * j] - r[2 * i], r[2 * j + 1] - r[2 * i + 1]); if (L > lb) { lb = L; li = i; } }
      { const j = (li + 1) % n, tx = (r[2 * j] - r[2 * li]) / lb, ty = (r[2 * j + 1] - r[2 * li + 1]) / lb;
        sg = inside((r[2 * li] + r[2 * j]) / 2 + ty * 2, (r[2 * li + 1] + r[2 * j + 1]) / 2 - tx * 2) ? -1 : 1; }
      for (let i = 0; i < n; i++) {   // points every <= step map px
        const j = (i + 1) % n, x0 = r[2 * i], y0 = r[2 * i + 1], dx = r[2 * j] - x0, dy = r[2 * j + 1] - y0, k = Math.max(1, Math.ceil(Math.hypot(dx, dy) / step));
        for (let q = 0; q < k; q++) P.push([x0 + dx * q / k, y0 + dy * q / k]);
      }
      const m = P.length, nrm = [];
      for (let i = 0; i < m; i++) { const a = P[i], b = P[(i + 1) % m], L = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1;
        nrm.push([sg * (b[1] - a[1]) / L, -sg * (b[0] - a[0]) / L]); }
      const first = strip.length / 7;
      for (let i = 0; i <= m; i++) {
        const p = P[i % m], n0 = nrm[(i - 1 + m) % m], n1 = nrm[i % m];
        let ax = n0[0] + n1[0], ay = n0[1] + n1[1]; const al = Math.hypot(ax, ay) || 1; ax /= al; ay /= al;
        const c = Math.max(1 / miterMax, ax * n1[0] + ay * n1[1]);
        for (const t of [0, 1]) strip.push(p[0], p[1], ax / c, ay / c, ax, ay, t);
      }
      runs.push([first, (m + 1) * 2]);
      for (let i = 1; i + 1 < n; i++) for (const k of [0, i, i + 1]) fan.push(r[2 * k], r[2 * k + 1]);
    }
    return { segs, strip: new Float32Array(strip), fan: new Float32Array(fan), caps: new Float32Array(caps), runs };
  }

  // map: TinyMap; E: config ui_edge; D: edge.json; name: style; o.bg: TinyBackground (or null), o.clear: page colour
  // (opaque canvas) or null (see-through canvas)
  function init(map, E, D, name, o = {}) {
    const ST = E.styles[name], G = geometry(D, E.step_px, E.miter_max), FR = E.fringe_px;
    const strokes = ST.strokes.map(k => ({ ...k, c0: col(Array.isArray(k.c) ? k.c[0] : k.c || "#000"), c1: col(Array.isArray(k.c) ? k.c[1] : k.c || "#000"),
      bands: k.bands || null, bc: new Float32Array(32), bt: new Float32Array(8) }));
    for (const k of strokes) if (k.bands) k.bands.forEach(([t, c], i) => { k.bt[i] = t; k.bc.set(col(c), i * 4); });   // wall bands as uniforms
    const DP = ST.depth || [0, 0, 0];   // wall depth: map px, clamped to [min, max] CSS px
    // field reach (CSS px): the furthest a line stroke reads; views further from the outline than this (+ the fringe, the wall) skip
    const lines = strokes.filter(k => !k.wall);
    const groups = [];   // runs of line strokes (one pass each, at most 6) and single wall strokes, in order
    for (const k of strokes) { const g = groups[groups.length - 1];
      if (k.wall) groups.push({ wall: true, k }); else if (g && !g.wall && g.list.length < 6) g.list.push(k); else groups.push({ wall: false, list: [k], A: new Float32Array(24), B: new Float32Array(24), C0: new Float32Array(24), C1: new Float32Array(24), W: new Float32Array(24) }); }
    const reach = Math.max(2, ...lines.map(k => Math.max(...k.at.map(Math.abs)) + Math.hypot(...(k.shift || [0, 0])) + (k.wob ? k.wob[0] : 0) + 2));
    const far = Math.max(reach, DP[2] + Math.max(0, ...strokes.filter(k => k.wall).map(k => (k.px || [0, 0])[1])) + 2);
    const segBox = G.segs.map(s => [Math.min(s[0], s[2]), Math.min(s[1], s[3]), Math.max(s[0], s[2]), Math.max(s[1], s[3])]);
    let P = null, C = null, I = null, K = null, vStrip = null, vFan = null, vCaps = null, vNone = null, fb = null, ftex = null, fw = 0, fh = 0, ok = false;
    function make() {   // programs, buffers (again after a lost context)
      const gl = map.gl;
      const prog = (vs, fs, us) => {
        const sh = (t, src) => { const s = gl.createShader(t); gl.shaderSource(s, src); gl.compileShader(s);
          if (!gl.getShaderParameter(s, gl.COMPILE_STATUS) && !gl.isContextLost()) throw new Error(gl.getShaderInfoLog(s)); return s; };
        const p = gl.createProgram(); gl.attachShader(p, sh(gl.VERTEX_SHADER, vs)); gl.attachShader(p, sh(gl.FRAGMENT_SHADER, fs));
        for (const [n, l] of Object.entries(LOC)) gl.bindAttribLocation(p, l, n);   // fixed: one VAO serves every program
        gl.linkProgram(p);
        if (!gl.getProgramParameter(p, gl.LINK_STATUS) && !gl.isContextLost()) throw new Error(gl.getProgramInfoLog(p));
        const u = { p }; for (const n of us) u[n] = gl.getUniformLocation(p, n); return u;
      };
      P = prog(VS, FS, ["u_v", "u_cv", "u_off", "u_down", "u_c0", "u_c1", "u_nb", "u_bc", "u_bt", "u_sh", "u_aa", "u_tint"]);
      C = prog(VC, FC, ["u_v", "u_cv", "u_r"]);
      I = prog(VS, FI, ["u_v", "u_cv", "u_off", "u_down"]);
      K = prog(VK, FK, ["u_d", "u_r", "u_v", "u_ch", "u_n", "u_a", "u_b", "u_c0", "u_c1", "u_w", "u_tint"]);
      const vao = (data, attrs) => {
        const b = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b); gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
        const v = gl.createVertexArray(); gl.bindVertexArray(v);
        const stride = attrs.reduce((a, x) => a + x[1], 0) * 4; let off = 0;
        for (const [a, n] of attrs) { gl.enableVertexAttribArray(LOC[a]); gl.vertexAttribPointer(LOC[a], n, gl.FLOAT, false, stride, off); off += n * 4; }
        gl.bindVertexArray(null); return v;
      };
      vStrip = vao(G.strip, [["a_p", 2], ["a_m", 2], ["a_n", 2], ["a_t", 1]]);
      vFan = vao(G.fan, [["a_p", 2]]);
      vCaps = vao(G.caps, [["a_s", 4], ["a_e", 2]]);
      vNone = gl.createVertexArray();
      fb = gl.createFramebuffer(); ftex = null; fw = fh = 0;
      ok = true;
    }
    function field(gl, v) {   // (re)size the field texture to the canvas
      if (ftex && fw === v.cw && fh === v.ch) return;
      if (ftex) gl.deleteTexture(ftex);
      fw = v.cw; fh = v.ch; ftex = map.R.texture(null, gl.NEAREST, fw, fh, null, gl.RG8);
      gl.bindFramebuffer(gl.FRAMEBUFFER, fb); gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, ftex, 0);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    }
    map.onRestore(() => { ok = false; });
    const clearC = o.clear ? col(o.clear) : [0, 0, 0, 0];
    const st = { draws: 0, skipped: 0 };

    const L = map.add({ z: 28, name: "edge", draw(R, now) {
      const v = R.view, s = v.sDev / v.bs, x0 = v.mx0, y0 = v.my0, x1 = x0 + v.cw / v.sDev, y1 = y0 + v.ch / v.sDev;
      const m = FR + far / s;
      let near = false;
      for (const b of segBox) if (b[0] < x1 + m && b[2] > x0 - m && b[1] < y1 + m && b[3] > y0 - m) { near = true; break; }
      if (!near) { st.skipped++; return; }
      st.draws++;
      const gl = map.gl;
      if (!ok) make();
      const view = p => { gl.useProgram(p.p); gl.uniform4f(p.u_v, x0, y0, v.sDev, v.bs); gl.uniform2f(p.u_cv, v.cw, v.ch); };
      const runs = () => { for (const [a, n] of G.runs) gl.drawArrays(gl.TRIANGLE_STRIP, a, n); };
      const fanN = G.fan.length / 2;
      // 1 stencil bit 128 = inside the outline
      view(P); gl.uniform2f(P.u_off, 0, 0); gl.uniform1f(P.u_down, 0); gl.uniform3fv(P.u_tint, R.tint);
      gl.enable(gl.STENCIL_TEST); gl.colorMask(false, false, false, false);
      gl.stencilMask(128); gl.stencilFunc(gl.ALWAYS, 0, 0xff); gl.stencilOp(gl.KEEP, gl.KEEP, gl.INVERT);
      gl.bindVertexArray(vFan); gl.drawArrays(gl.TRIANGLES, 0, fanN);
      // 2 bit 64 = the fringe band outside the outline (ribbon 0 .. fringe_px map px)
      gl.bindVertexArray(vStrip);
      gl.stencilMask(64); gl.stencilFunc(gl.EQUAL, 64, 128); gl.stencilOp(gl.KEEP, gl.KEEP, gl.REPLACE);
      gl.uniform2f(P.u_off, 0, FR * s); runs();
      gl.colorMask(true, true, true, true); gl.stencilMask(0);
      // ... painted over: page colour, then the background picture again
      gl.stencilFunc(gl.EQUAL, 64, 192);
      gl.uniform4fv(P.u_c0, clearC); gl.uniform4fv(P.u_c1, clearC); gl.uniform1i(P.u_nb, 0); gl.uniform2f(P.u_sh, 1, 1); gl.uniform2f(P.u_aa, 0, 0);
      if (!o.clear) gl.disable(gl.BLEND);
      runs();
      if (!o.clear) gl.enable(gl.BLEND);
      if (o.bg) o.bg.drawPicture(R, now);
      // 3 distance field (line strokes)
      const rDev = reach * v.bs;
      if (lines.length) {
        gl.disable(gl.STENCIL_TEST);
        field(gl, v);
        gl.bindFramebuffer(gl.FRAMEBUFFER, fb); gl.viewport(0, 0, fw, fh);
        gl.clearColor(1, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT);
        view(I); gl.uniform2f(I.u_off, 0, 0); gl.uniform1f(I.u_down, 0);   // inside: G toggled per covering fan triangle
        gl.colorMask(false, true, false, false); gl.blendFunc(gl.ONE_MINUS_DST_COLOR, gl.ZERO);
        gl.bindVertexArray(vFan); gl.drawArrays(gl.TRIANGLES, 0, fanN);
        view(C); gl.uniform1f(C.u_r, rDev);   // distance: MIN over the segments
        gl.colorMask(true, false, false, false); gl.blendEquation(gl.MIN);
        gl.bindVertexArray(vCaps); gl.drawArrays(gl.TRIANGLES, 0, G.caps.length / 6);
        gl.blendEquation(gl.FUNC_ADD); gl.colorMask(true, true, true, true); R.blend();
        gl.bindFramebuffer(gl.FRAMEBUFFER, null); gl.viewport(0, 0, v.cw, v.ch);
        gl.enable(gl.STENCIL_TEST);
      }
      // 4 the style's strokes, in order: wall strokes one by one, each run of line strokes in one full-screen pass
      for (const g of groups) {
        if (!g.wall) {
          const n = g.list.length, { A, B, C0, C1, W } = g;
          g.list.forEach((k, i) => {
            const sh = k.shift || [0, 0];
            A.set([k.at[0] * v.bs, k.at[1] * v.bs, sh[0] * v.bs, sh[1] * v.bs], i * 4);
            B.set([k.open ? 1 : 0, k.clip === "out" ? 1 : k.clip === "in" ? -1 : 0, k.grain || 0, 0], i * 4);
            C0.set(k.c0, i * 4); C1.set(k.c1, i * 4); W.set(k.wob ? [k.wob[0] * v.bs, k.wob[1], k.wob[2], k.wob[3]] : [0, 1, 1, 0], i * 4);
          });
          gl.disable(gl.STENCIL_TEST);
          gl.useProgram(K.p); gl.bindVertexArray(vNone);
          gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, ftex); gl.uniform1i(K.u_d, 0);
          gl.uniform1f(K.u_r, rDev); gl.uniform4f(K.u_v, x0, y0, v.sDev, v.bs); gl.uniform1f(K.u_ch, v.ch); gl.uniform1i(K.u_n, n);
          gl.uniform4fv(K.u_a, A); gl.uniform4fv(K.u_b, B); gl.uniform4fv(K.u_c0, C0); gl.uniform4fv(K.u_c1, C1); gl.uniform4fv(K.u_w, W); gl.uniform3fv(K.u_tint, R.tint);
          gl.drawArrays(gl.TRIANGLES, 0, 3);
          continue;
        }
        const k = g.k;
        if (k.clip === "out") { gl.enable(gl.STENCIL_TEST); gl.stencilFunc(gl.EQUAL, 0, 128); }
        else if (k.clip === "in") { gl.enable(gl.STENCIL_TEST); gl.stencilFunc(gl.EQUAL, 128, 128); }
        else gl.disable(gl.STENCIL_TEST);
        const Dp = Math.min(DP[2], Math.max(DP[1], DP[0] * s)), px = k.px || [0, 0], e = k.aa ? 1 / v.bs : 0, d0 = k.at[0] * Dp + px[0] - e, d1 = k.at[1] * Dp + px[1] + e;
        view(P); gl.bindVertexArray(vStrip); gl.uniform3fv(P.u_tint, R.tint);
        gl.uniform2f(P.u_off, d0, d1); gl.uniform1f(P.u_down, 1);
        gl.uniform4fv(P.u_c0, k.c0); gl.uniform4fv(P.u_c1, k.c1); gl.uniform1i(P.u_nb, k.bands ? k.bands.length : 0);
        if (k.bands) { gl.uniform4fv(P.u_bc, k.bc); gl.uniform1fv(P.u_bt, k.bt); }
        gl.uniform2fv(P.u_sh, k.shade || [1, 1]); gl.uniform2f(P.u_aa, k.aa ? 1 : 0, k.aa ? (d1 - d0 - 2 * e) * v.bs : 0);
        runs();
      }
      gl.disable(gl.STENCIL_TEST); gl.stencilMask(0xff); gl.bindVertexArray(null);
      R.blend();
    } });
    map.redraw();
    return { layer: L, style: name, stats: st };
  }
  return { init };
})();
