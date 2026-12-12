// Map edge outline (owner 2026-12-10, DECISIONS T51): the sketch stays around the map; a drawn outline along the map's
// edge makes it look finished. Outline: tiles/<city>_ui/edge.json (pipeline/24_edge.py, traced from the city pyramid,
// a bit inside the drawn edge: follows every cover / city.trim_px change). Styles: config ui.edge.styles (?edge=<name>).
// A map layer in the one WebGL canvas, drawn straight from the outline each frame (no baked textures, no 2D canvas):
//   1 stencil bit 128 = inside the outline (triangle fans, even-odd by INVERT: holes work too), in its own layer right
//     after the tiles: layers added with clip: true (street life, lights, history) draw only inside it (map.R.clip)
//   2 the map tiles' own ragged fringe just outside the outline (a band of fringe_px map px, stencil bit 64) is painted
//     over with the page colour + the background picture again (TinyBackground.drawPicture): the sketch runs right up
//     to the outline
//   3 distance field (only when the style has line strokes): an RG8 texture at canvas size; R = distance (device px /
//     reach) to the outline, from one quad per segment with MIN blending (exact rounded offsets: no folds where the
//     outline has steps smaller than the offset), G = inside (fans, toggled by blending)
//   4 the style's strokes = colour by signed distance (outward +, CSS px: same width at every zoom; drop shadows read
//     the field shifted), cut to outside / inside by the field's inside flag; each run of <= 6 strokes is ONE
//     full-screen pass (phones: fill rate). Only style: cut (owner 2026-12-10); sticker / pencil / wall: git bd7ba55.
// Skipped when no outline is near the view (zoomed into the city: no cost). Nothing animates (reduced motion: same).
"use strict";
window.TinyEdge = (() => {
  // ---- ribbon along the outline (fringe band): 2 vertices per point (t = 0 / 1) --------------------------------------
  const VS = `#version 300 es
in vec2 a_p; in vec2 a_m; in float a_t;
uniform vec4 u_v;     // map px at the screen's top left (x, y), device px per map px, device px per CSS px
uniform vec2 u_cv;    // canvas size (device px)
uniform vec2 u_off;   // offset (CSS px) of the t = 0 / t = 1 side along the miter (outward +)
void main() {
  vec2 d = (a_p - u_v.xy) * u_v.z + a_m * mix(u_off.x, u_off.y, a_t) * u_v.w;
  gl_Position = vec4(d.x / u_cv.x * 2.0 - 1.0, 1.0 - d.y / u_cv.y * 2.0, 0.0, 1.0);
}`;
  const FS = `#version 300 es
precision highp float;
uniform vec4 u_c0;    // straight-alpha colour
uniform vec3 u_tint;
out vec4 o;
void main() { o = vec4(u_c0.rgb * u_tint * u_c0.a, u_c0.a); }`;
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
uniform int u_n;                            // strokes in this pass (<= N), composited in order
uniform vec4 u_a[N];   // signed distance range (device px, outward +), shift (device px, y down)
uniform vec4 u_b[N];   // open (1: no lower cut: shadows, margins), clip (1 out, -1 in, 0 both), -, -
uniform vec4 u_c0[N]; uniform vec4 u_c1[N];   // colours at the range ends
uniform vec3 u_tint;
out vec4 o;
vec2 at(vec2 sh) { return texelFetch(u_d, clamp(ivec2(gl_FragCoord.xy - vec2(sh.x, -sh.y)), ivec2(0), textureSize(u_d, 0) - 1), 0).rg; }
void main() {
  vec2 f0 = at(vec2(0.0));
  bool inside = f0.g > 0.5;
  vec4 acc = vec4(0.0);
  for (int i = 0; i < N; i++) {
    if (i >= u_n) break;
    vec4 A = u_a[i], B = u_b[i];
    if ((B.y > 0.5 && inside) || (B.y < -0.5 && !inside)) continue;
    vec2 f = (A.z == 0.0 && A.w == 0.0) ? f0 : at(A.zw);
    if (f.r > 0.996 && f.g < 0.5) continue;   // outside, beyond the reach
    float d = f.r * u_r * (f.g > 0.5 ? -1.0 : 1.0);
    float a = clamp(A.y - d + 0.5, 0.0, 1.0) * (B.x > 0.5 ? 1.0 : clamp(d - A.x + 0.5, 0.0, 1.0));
    if (a <= 0.0) continue;
    float t = clamp((d - A.x) / max(A.y - A.x, 1e-3), 0.0, 1.0);
    vec4 c = mix(u_c0[i], u_c1[i], t * t * (3.0 - 2.0 * t));
    c.a *= a;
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
    return { segs, inside, strip: new Float32Array(strip), fan: new Float32Array(fan), caps: new Float32Array(caps), runs };
  }

  // map: TinyMap; E: config ui_edge; D: edge.json; name: style; o.bg: TinyBackground (or null), o.clear: page colour
  // (opaque canvas) or null (see-through canvas)
  function init(map, E, D, name, o = {}) {
    const ST = E.styles[name], G = geometry(D, E.step_px, E.miter_max), FR = E.fringe_px;
    const lines = ST.strokes.map(k => ({ ...k, c0: col(Array.isArray(k.c) ? k.c[0] : k.c || "#000"), c1: col(Array.isArray(k.c) ? k.c[1] : k.c || "#000") }));
    const groups = [];   // runs of strokes, one full-screen pass each (at most 6), in order
    for (const k of lines) { const g = groups[groups.length - 1];
      if (g && g.list.length < 6) g.list.push(k); else groups.push({ list: [k], A: new Float32Array(24), B: new Float32Array(24), C0: new Float32Array(24), C1: new Float32Array(24) }); }
    // field reach (CSS px): the furthest a stroke reads; views further from the outline than this (+ the fringe) skip
    const reach = Math.max(2, ...lines.map(k => Math.max(...k.at.map(Math.abs)) + Math.hypot(...(k.shift || [0, 0])) + 2));
    const far = reach;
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
      P = prog(VS, FS, ["u_v", "u_cv", "u_off", "u_c0", "u_tint"]);
      C = prog(VC, FC, ["u_v", "u_cv", "u_r"]);
      I = prog(VS, FI, ["u_v", "u_cv", "u_off"]);
      K = prog(VK, FK, ["u_d", "u_r", "u_n", "u_a", "u_b", "u_c0", "u_c1", "u_tint"]);
      const vao = (data, attrs) => {
        const b = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b); gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
        const v = gl.createVertexArray(); gl.bindVertexArray(v);
        const stride = attrs.reduce((a, x) => a + x[1], 0) * 4; let off = 0;
        for (const [a, n] of attrs) { gl.enableVertexAttribArray(LOC[a]); gl.vertexAttribPointer(LOC[a], n, gl.FLOAT, false, stride, off); off += n * 4; }
        gl.bindVertexArray(null); return v;
      };
      vStrip = vao(G.strip, [["a_p", 2], ["a_m", 2], ["a_n", 2], ["a_t", 1]]);   // a_n: in the layout, no shader reads it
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

    let near = false;   // this frame: outline near the view (set by the mask layer, read by the edge layer)
    const view = (gl, p, v) => { gl.useProgram(p.p); gl.uniform4f(p.u_v, v.mx0, v.my0, v.sDev, v.bs); gl.uniform2f(p.u_cv, v.cw, v.ch); };
    // 1 stencil bit 128 = inside the outline, before every clip: true layer. View far from the outline: no stencil
    // work; inside = no clip, outside = clip everything (bit 128 never set)
    const mask = map.add({ z: 10.5, name: "edge-mask", draw(R) {
      const v = R.view, s = v.sDev / v.bs, x0 = v.mx0, y0 = v.my0, x1 = x0 + v.cw / v.sDev, y1 = y0 + v.ch / v.sDev;
      const m = FR + far / s;
      near = false;
      for (const b of segBox) if (b[0] < x1 + m && b[2] > x0 - m && b[1] < y1 + m && b[3] > y0 - m) { near = true; break; }
      if (!near) { R.clip(G.inside((x0 + x1) / 2, (y0 + y1) / 2) ? 0 : 128); return; }
      const gl = map.gl;
      if (!ok) make();
      view(gl, P, v); gl.uniform2f(P.u_off, 0, 0);
      gl.enable(gl.STENCIL_TEST); gl.colorMask(false, false, false, false);
      gl.stencilMask(128); gl.stencilFunc(gl.ALWAYS, 0, 0xff); gl.stencilOp(gl.KEEP, gl.KEEP, gl.INVERT);
      gl.bindVertexArray(vFan); gl.drawArrays(gl.TRIANGLES, 0, G.fan.length / 2);
      gl.colorMask(true, true, true, true); gl.stencilMask(0xff); gl.disable(gl.STENCIL_TEST); gl.bindVertexArray(null);
      R.clip(128);
    } });

    const L = map.add({ z: 28, name: "edge", draw(R, now) {
      const v = R.view, s = v.sDev / v.bs;
      if (!near || mask.on === false) { st.skipped++; return; }
      st.draws++;
      const gl = map.gl;
      if (!ok) make();
      const runs = () => { for (const [a, n] of G.runs) gl.drawArrays(gl.TRIANGLE_STRIP, a, n); };
      const fanN = G.fan.length / 2;
      view(gl, P, v); gl.uniform2f(P.u_off, 0, 0); gl.uniform3fv(P.u_tint, R.tint);
      gl.enable(gl.STENCIL_TEST);
      // 2 bit 64 = the fringe band outside the outline (ribbon 0 .. fringe_px map px)
      gl.bindVertexArray(vStrip);
      gl.stencilMask(64); gl.stencilFunc(gl.EQUAL, 64, 128); gl.stencilOp(gl.KEEP, gl.KEEP, gl.REPLACE);
      gl.uniform2f(P.u_off, 0, FR * s); runs();
      gl.colorMask(true, true, true, true); gl.stencilMask(0);
      // ... painted over: page colour, then the background picture again
      gl.stencilFunc(gl.EQUAL, 64, 192);
      gl.uniform4fv(P.u_c0, clearC);
      if (!o.clear) gl.disable(gl.BLEND);
      runs();
      if (!o.clear) gl.enable(gl.BLEND);
      if (o.bg) o.bg.drawPicture(R, now);
      // 3 distance field
      const rDev = reach * v.bs;
      if (lines.length) {
        gl.disable(gl.STENCIL_TEST);
        field(gl, v);
        gl.bindFramebuffer(gl.FRAMEBUFFER, fb); gl.viewport(0, 0, fw, fh);
        gl.clearColor(1, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT);
        view(gl, I, v); gl.uniform2f(I.u_off, 0, 0);   // inside: G toggled per covering fan triangle
        gl.colorMask(false, true, false, false); gl.blendFunc(gl.ONE_MINUS_DST_COLOR, gl.ZERO);
        gl.bindVertexArray(vFan); gl.drawArrays(gl.TRIANGLES, 0, fanN);
        view(gl, C, v); gl.uniform1f(C.u_r, rDev);   // distance: MIN over the segments
        gl.colorMask(true, false, false, false); gl.blendEquation(gl.MIN);
        gl.bindVertexArray(vCaps); gl.drawArrays(gl.TRIANGLES, 0, G.caps.length / 6);
        gl.blendEquation(gl.FUNC_ADD); gl.colorMask(true, true, true, true); R.blend();
        gl.bindFramebuffer(gl.FRAMEBUFFER, null); gl.viewport(0, 0, v.cw, v.ch);
        gl.enable(gl.STENCIL_TEST);
      }
      // 4 the style's strokes, in order: each run of strokes in one full-screen pass
      gl.disable(gl.STENCIL_TEST);
      for (const g of groups) {
        const n = g.list.length, { A, B, C0, C1 } = g;
        g.list.forEach((k, i) => {
          const sh = k.shift || [0, 0];
          A.set([k.at[0] * v.bs, k.at[1] * v.bs, sh[0] * v.bs, sh[1] * v.bs], i * 4);
          B.set([k.open ? 1 : 0, k.clip === "out" ? 1 : k.clip === "in" ? -1 : 0, 0, 0], i * 4);
          C0.set(k.c0, i * 4); C1.set(k.c1, i * 4);
        });
        gl.useProgram(K.p); gl.bindVertexArray(vNone);
        gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, ftex); gl.uniform1i(K.u_d, 0);
        gl.uniform1f(K.u_r, rDev); gl.uniform1i(K.u_n, n);
        gl.uniform4fv(K.u_a, A); gl.uniform4fv(K.u_b, B); gl.uniform4fv(K.u_c0, C0); gl.uniform4fv(K.u_c1, C1); gl.uniform3fv(K.u_tint, R.tint);
        gl.drawArrays(gl.TRIANGLES, 0, 3);
      }
      gl.disable(gl.STENCIL_TEST); gl.stencilMask(0xff); gl.bindVertexArray(null);
      R.blend();
    } });
    map.redraw();
    return { layer: L, mask, style: name, stats: st };
  }
  return { init };
})();
