// #27 one-canvas viewer (DECISIONS T29): replaces OpenSeadragon. ONE WebGL2 canvas draws everything that moves (map
// tiles, soft edge, background picture + lines, street life, towers / light, transit lines); labels, cards and buttons
// stay DOM and are moved by transform only. Grown from web/lab/c.html (the only engine that was smooth on Safari AND
// Firefox in the owner's speed lab).
//   Tiles: DZI pyramid, level = finest with >= min_pixel_ratio device px per level px (OSD's rule), visible tiles only,
//   centre-first loads (fetch + createImageBitmap: decode off the main thread), a few uploads per frame, LRU texture
//   cache with a hard GPU-memory budget, coarser levels drawn under missing / fading tiles (no holes), context-loss restore.
//   Streaming (owner 2026-12-10, like an open-world game): once no tile on screen is waiting, a coarse copy of the WHOLE map
//   (render.whole_map_px; never evicted, drawn under holes) and then a ring around the view (prefetch_ring screens, coarse
//   level first, then the current one) load in the background: low fetch priority, own small download / upload limits, only
//   into free cache room (prefetch_mb, lower on phones), never evicting what is on screen. Fast zoom-out / pan = no paper.
//   View: s = CSS px per map px, (cx, cy) = map px at the screen centre. Same feel as before (config viewer.gestures):
//   OSD-style springs (animation_s, spring), wheel / trackpad pinch (ctrl+wheel) / Safari gesture* / touch pinch,
//   double-click / double-tap (+ drag) zoom, two-finger tap = out, drag + flick inertia, visibility_ratio bounds,
//   min / max zoom (max = max_zoom_pixel_ratio CSS px per map px), nearest sampling (pixel art).
//   Frame: one job in TF.frame (the page's one rAF): input -> animation -> "change" listeners (DOM labels) -> layers draw.
//   Layers: map.add({z, name, draw(R), update?(now) -> keep ticking}). R = small drawing kit (quads, sprites, stencil masks).
//   Adaptive quality (config viewer.render.quality): p95 frame time while moving vs the screen's frame interval; over
//   budget -> backing resolution steps down while moving (toward 1 device px per CSS px), then life frame rate / density;
//   sharp again at rest; steps back up when there is headroom. Backing size also capped by viewer.render.max_mp.
"use strict";
window.TinyMap = (() => {
  const VQ = `#version 300 es
in vec2 a_p; in vec2 a_uv;
uniform vec4 u_xf;
out vec2 v_uv; out vec2 v_m;
void main() { v_uv = a_uv; v_m = a_p; gl_Position = vec4(a_p * u_xf.xy + u_xf.zw, 0.0, 1.0); }`;
  // textured / solid / gradient quad; u_fade = (W, H, CSS px per map px / halo, 0): soft map edge (x ramp * y ramp) of the
  // content box whose top left is u_fo (#24 city mode: the box may start at negative map px; sub-maps shift it)
  const FQ = `#version 300 es
precision highp float;
in vec2 v_uv; in vec2 v_m;
uniform sampler2D u_t; uniform vec4 u_c; uniform vec4 u_c2; uniform vec4 u_g; uniform vec4 u_fade; uniform vec2 u_fo; uniform float u_a;
uniform int u_mode; uniform float u_ch; uniform sampler2D u_pal; uniform vec3 u_tint;
uniform vec4 u_lut[64]; uniform vec4 u_lut2[32]; uniform vec4 u_hp; uniform vec4 u_h2; uniform vec4 u_h3;
out vec4 o;
void main() {
  vec4 c; vec3 tn = u_tint;
  if (u_mode == 0) c = texture(u_t, v_uv);
  else if (u_mode == 1) c = u_c;
  else if (u_mode == 4) {   // #23 history slider (web/history.js). Code texture RG8: r = year bucket of the standing building
    // (0 none, 1 unknown, 2..), g = plot code (an earlier building here from then until the war; 0 none) + 128 if the year is
    // estimated. u_lut / u_lut2 = slider position per r / plot code; u_hp = (1, slider t, fade_t,
    // pop_t); u_h2 = (-, outline from this many screen px per code px, outline px, war t); u_h3 = (fade_t of
    // estimates, plot wash a); u_c = paper + veil a; u_c2 = ink + outline a; u_g = pin + glow a
    vec4 tx = texture(u_t, v_uv);
    float v = floor(tx.r * 255.0 + 0.5), g2 = floor(tx.g * 255.0 + 0.5);
    vec2 dx = dFdx(v_uv), dy = dFdy(v_uv);
    float tpx = 1.0 / max(length(dx * vec2(textureSize(u_t, 0))), 1e-4);   // screen px per code px
    if (v < 0.5) discard;
    bool est = g2 > 127.5;
    float pc = est ? g2 - 128.0 : g2;
    if (v < 1.5) c = u_c;                                           // year unknown: light paper veil
    else {
      int i = int(v);
      float ty = u_lut[i >> 2][i & 3], fw = est ? u_h3.x : u_hp.z;
      float now = smoothstep(ty - fw, ty, u_hp.y);                  // today's building: fades in up to its year
      float plot = 0.0;                                             // an earlier building on this plot (until the war)
      if (pc > 0.5) { int j = int(pc); float tp = u_lut2[j >> 2][j & 3];
        plot = smoothstep(tp - u_h3.x, tp, u_hp.y) * (1.0 - smoothstep(u_h2.w - 0.004, u_h2.w + 0.004, u_hp.y)); }
      float a = (1.0 - now) * mix(1.0, u_h3.y, plot);
      vec3 g = u_c.rgb;
      if (a > 0.004 && plot < 0.99 && tpx > u_h2.y * 0.6) {   // ghost outline: a neighbour u_h2.z screen px away has another code
        float w = u_h2.z, n = 0.0;
        n += float(floor(texture(u_t, v_uv + dx * w).r * 255.0 + 0.5) != v);
        n += float(floor(texture(u_t, v_uv - dx * w).r * 255.0 + 0.5) != v);
        n += float(floor(texture(u_t, v_uv + dy * w).r * 255.0 + 0.5) != v);
        n += float(floor(texture(u_t, v_uv - dy * w).r * 255.0 + 0.5) != v);
        g = mix(g, u_c2.rgb, min(1.0, n) * u_c2.a * (1.0 - plot) * smoothstep(u_h2.y * 0.6, u_h2.y, tpx));
      }
      float pop = !est && u_hp.y >= ty ? 1.0 - smoothstep(ty, ty + u_hp.w, u_hp.y) : 0.0;   // just built (real date only): short pin glow
      if (pop * u_g.a > a) { g = u_g.rgb; a = pop * u_g.a; }
      if (a < 0.004) discard;
      c = vec4(g, a);
    }
  }
  else if (u_mode == 5) {   // #27 palette picture (background, DECISIONS T38): R8 index -> u_pal (256 x 1 RGBA, straight alpha)
    c = texelFetch(u_pal, ivec2(int(floor(texture(u_t, v_uv).r * 255.0 + 0.5)), 0), 0);
  }
  else {
    vec2 d = vec2(gl_FragCoord.x, u_ch - gl_FragCoord.y);
    float t = u_mode == 2 ? dot(d, u_g.xy) * u_g.z : length(d - u_g.xy) * u_g.z;
    c = mix(u_c, u_c2, clamp(t, 0.0, 1.0));
  }
  float a = u_a;
  if (u_fade.z > 0.0) { vec2 m = v_m - u_fo; vec2 e = clamp(min(m, u_fade.xy - m) * u_fade.z, 0.0, 1.0); a *= e.x * e.y; }
  o = vec4(c.rgb * tn * c.a, c.a) * a;
}`;
  // instanced sprites / rects on an integer pixel grid (street life, light dots). Per instance: a_m = map px anchor
  // (snapped here: floor(a_m * k + 0.5)), a_r = offset + size (sprite px), a_t = atlas texel x, y, page, k it was made
  // for (scaled by k / a_t.w while the zoom moves), a_c = solid colour (alpha > 0) or 0 = atlas texel.
  const VS = `#version 300 es
in vec2 a_q; in vec2 a_m; in vec4 a_r; in vec4 a_t; in vec4 a_c;
uniform vec4 u_g; uniform vec2 u_cv;
out vec3 v_uv; out vec4 v_c; out vec2 v_l;
void main() {
  float f = u_g.w / a_t.w;
  vec2 L = floor(a_m * u_g.w + 0.5) + (a_r.xy + a_q * a_r.zw) * f;
  v_l = L; v_uv = vec3(a_t.xy + a_q * a_r.zw, a_t.z); v_c = a_c;
  vec2 d = u_g.xy + L * u_g.z;
  gl_Position = vec4(d.x / u_cv.x * 2.0 - 1.0, 1.0 - d.y / u_cv.y * 2.0, 0.0, 1.0);
}`;
  // u_f = (W, H, CSS px per map px / halo, 0 = no edge / map clip), u_a = alpha
  const FS = `#version 300 es
precision highp float; precision highp sampler2DArray;
in vec3 v_uv; in vec4 v_c; in vec2 v_l;
uniform sampler2DArray u_at; uniform vec4 u_g; uniform vec4 u_f; uniform vec2 u_fo; uniform float u_a; uniform vec3 u_tint;
out vec4 o;
void main() {
  vec4 c = v_c;
  if (c.a <= 0.0) { c = texelFetch(u_at, ivec3(floor(v_uv.xy), int(v_uv.z + 0.5)), 0); if (c.a < 0.5) discard; }
  float a = u_a;
  if (u_f.z > 0.0) {
    vec2 m = (floor(v_l) + 0.5) / u_g.w - u_fo;
    if (m.x < 0.0 || m.y < 0.0 || m.x > u_f.x || m.y > u_f.y) discard;
    vec2 e = clamp(min(m, u_f.xy - m) * u_f.z, 0.0, 1.0); a *= e.x * e.y;
  }
  o = vec4(c.rgb * u_tint * c.a, c.a) * a;
}`;
  // occlusion mask chunk -> stencil bit: sampled at the life px centre (same grid as the sprites)
  const FM = `#version 300 es
precision highp float;
in vec2 v_uv; in vec2 v_m;
uniform sampler2D u_t; uniform vec4 u_g; uniform vec4 u_box; uniform float u_ch;
out vec4 o;
void main() {
  vec2 d = vec2(gl_FragCoord.x, u_ch - gl_FragCoord.y);
  vec2 m = (floor((d - u_g.xy) / u_g.z) + 0.5) / u_g.w;
  vec2 uv = (m - u_box.xy) / u_box.zw;
  if (uv.x < 0.0 || uv.y < 0.0 || uv.x >= 1.0 || uv.y >= 1.0 || texture(u_t, uv).a < 0.5) discard;
  o = vec4(0.0);
}`;
  // dashed lines with a constant CSS width (background grid + city line): per vertex the segment end (map px), the other
  // end, side (-1 / 1), distance along the line (map px). Ends snap to the CSS pixel grid (crisp 1 px lines).
  const VD = `#version 300 es
in vec2 a_p; in vec2 a_o; in float a_s; in float a_d;
uniform vec4 u_v; uniform vec2 u_cv; uniform float u_w;
out float v_d;
void main() {
  vec2 p = (floor((a_p - u_v.xy) * u_v.z) + 0.5) * u_v.w, q = (floor((a_o - u_v.xy) * u_v.z) + 0.5) * u_v.w;
  vec2 t = q - p; float L = length(t); vec2 n = L > 0.0 ? vec2(-t.y, t.x) / L : vec2(0.0, 1.0);
  vec2 d = p + n * a_s * u_w * 0.5;
  v_d = a_d * u_v.z;
  gl_Position = vec4(d.x / u_cv.x * 2.0 - 1.0, 1.0 - d.y / u_cv.y * 2.0, 0.0, 1.0);
}`;
  const FD = `#version 300 es
precision highp float;
in float v_d; uniform vec4 u_c; uniform vec2 u_dash; uniform vec3 u_tint; out vec4 o;
void main() { if (u_dash.y > 0.0 && mod(v_d, u_dash.y) >= u_dash.x) discard; o = vec4(u_c.rgb * u_tint * u_c.a, u_c.a); }`;

  const hexRGB = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16) / 255);

  function create(el, o) {
    const cfg = o.cfg, G = cfg.gestures || {}, RC = cfg.render || {}, QC = RC.quality || {};
    // #24 city mode: content box (map px) = what home / bounds / soft edge use; the pyramid may be bigger (whole city
    // frame, o.pyr = {w, h, ox, oy}: its px (0, 0) is map px (ox, oy)), sparse (o.has(l, x, y): tile exists) and
    // versioned (o.url(l, x, y)). Without them: one district, pyramid = box = (0, 0, w, h) as before.
    const BX = o.box || [0, 0, o.w, o.h], BX0 = BX[0], BY0 = BX[1], W = BX[2] - BX[0], H = BX[3] - BX[1];
    const PY = o.pyr || { w: o.w, h: o.h, ox: 0, oy: 0 }, PW = PY.w, PH = PY.h, POX = PY.ox, POY = PY.oy;
    const TS = o.tile, OV = o.overlap || 0, FMT = o.fmt, BASE = o.base, HAS = o.has || null;
    const MAXL = Math.ceil(Math.log2(Math.max(PW, PH))), MPR = cfg.min_pixel_ratio || 0.5;
    const FR = (window.TF && TF.frame) || { request: f => requestAnimationFrame(f), cancel() {}, time() {} };
    const cv = document.createElement("canvas");
    cv.id = "gl";
    cv.style.cssText = "position:absolute;left:0;top:0;width:100%;height:100%;display:block;touch-action:none;outline:none";
    el.appendChild(cv);
    const clear = o.clear ? hexRGB(o.clear) : null;   // opaque page colour (canvas without alpha) or null = see-through
    const attrs = { alpha: !clear, antialias: false, depth: false, stencil: true, premultipliedAlpha: true,
                    preserveDrawingBuffer: false, powerPreference: "high-performance" };
    let gl = cv.getContext("webgl2", attrs);
    if (!gl) { cv.remove(); return null; }
    let gen = 0;   // GL context generation (+1 per restore): buffers / VAOs made for an older one are made again
    const ev = {};   // tiny emitter
    const on = (n, f) => { (ev[n] = ev[n] || []).push(f); };
    const off = (n, f) => { ev[n] = (ev[n] || []).filter(g => g !== f); };
    const emit = (n, a) => { for (const f of ev[n] || []) { try { f(a); } catch (e) { console.error(e); } } };

    // ---- GL setup (again after a lost context) -------------------------------------------------------------------
    let P = {}, VB = null, IB = null, QB = null, DB = null, lost = false, maxTex = 4096;
    const compile = (vs, fs, names) => {
      const sh = (t, src) => { const s = gl.createShader(t); gl.shaderSource(s, src); gl.compileShader(s);
        if (!gl.getShaderParameter(s, gl.COMPILE_STATUS) && !gl.isContextLost()) throw new Error(gl.getShaderInfoLog(s)); return s; };
      const p = gl.createProgram();
      gl.attachShader(p, sh(gl.VERTEX_SHADER, vs)); gl.attachShader(p, sh(gl.FRAGMENT_SHADER, fs)); gl.linkProgram(p);
      if (!gl.getProgramParameter(p, gl.LINK_STATUS) && !gl.isContextLost()) throw new Error(gl.getProgramInfoLog(p));
      const u = { p };
      for (const n of names) u[n] = gl.getUniformLocation(p, n);
      for (const a of ["a_p", "a_uv", "a_q", "a_m", "a_r", "a_t", "a_c", "a_o", "a_s", "a_d"]) u[a] = gl.getAttribLocation(p, a);
      return u;
    };
    function setup() {
      maxTex = Math.min(gl.getParameter(gl.MAX_TEXTURE_SIZE) || 4096, RC.max_texture_px || 4096);
      P.q = compile(VQ, FQ, ["u_xf", "u_t", "u_c", "u_c2", "u_g", "u_fade", "u_fo", "u_a", "u_mode", "u_ch", "u_lut", "u_lut2", "u_hp", "u_h2", "u_h3", "u_pal", "u_tint"]);
      P.s = compile(VS, FS, ["u_g", "u_cv", "u_at", "u_f", "u_fo", "u_a", "u_tint"]);
      P.m = compile(VQ, FM, ["u_xf", "u_t", "u_g", "u_box", "u_ch"]);
      P.d = compile(VD, FD, ["u_v", "u_cv", "u_w", "u_c", "u_dash", "u_tint"]);
      // quads: one stream buffer per frame (x, y, u, v per vertex, 6 vertices per quad)
      VB = gl.createBuffer(); P.q.vao = gl.createVertexArray(); P.m.vao = gl.createVertexArray();
      for (const pr of [P.q, P.m]) {
        gl.bindVertexArray(pr.vao); gl.bindBuffer(gl.ARRAY_BUFFER, VB);
        gl.enableVertexAttribArray(pr.a_p); gl.vertexAttribPointer(pr.a_p, 2, gl.FLOAT, false, 16, 0);
        if (pr.a_uv >= 0) { gl.enableVertexAttribArray(pr.a_uv); gl.vertexAttribPointer(pr.a_uv, 2, gl.FLOAT, false, 16, 8); }
      }
      // sprites: unit quad + instance buffer (10 floats + 4 colour bytes = 44 bytes)
      QB = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, QB);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([0, 0, 1, 0, 0, 1, 0, 1, 1, 0, 1, 1]), gl.STATIC_DRAW);
      IB = gl.createBuffer(); P.s.vao = gl.createVertexArray(); gl.bindVertexArray(P.s.vao);
      gl.bindBuffer(gl.ARRAY_BUFFER, QB); gl.enableVertexAttribArray(P.s.a_q); gl.vertexAttribPointer(P.s.a_q, 2, gl.FLOAT, false, 0, 0);
      gl.bindBuffer(gl.ARRAY_BUFFER, IB);
      for (const [a, n, off_] of [["a_m", 2, 0], ["a_r", 4, 8], ["a_t", 4, 24]]) {
        gl.enableVertexAttribArray(P.s[a]); gl.vertexAttribPointer(P.s[a], n, gl.FLOAT, false, 44, off_); gl.vertexAttribDivisor(P.s[a], 1); }
      gl.enableVertexAttribArray(P.s.a_c); gl.vertexAttribPointer(P.s.a_c, 4, gl.UNSIGNED_BYTE, true, 44, 40); gl.vertexAttribDivisor(P.s.a_c, 1);
      gl.bindVertexArray(null);
      if (look) makeLook();
      DB = null;   // dash buffers live with their owner (R.dashes)
      gl.disable(gl.DEPTH_TEST); gl.disable(gl.CULL_FACE); gl.enable(gl.BLEND);
      gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
    }
    // #19 tile look (night: web/time.js, sunset: web/sunset.js): a custom tile program that reads the colour tile (unit 0)
    // + the look's own tile of the same grid (unit 1); look = {fs, names, bind(gl, U, R), aux: {base, fmt}, fallback()}.
    // Same vertex shader + quad buffer as the plain tiles. Its program is compiled once per look (kept on the look).
    let look = null;
    function makeLook() {
      if (look.prog && look.prog.gl === gl && look.prog.gen === progGen) { P.t = look.prog; return; }
      P.t = compile(VQ, look.fs, ["u_xf", "u_t", "u_aux", "u_auv", "u_fade", "u_fo", "u_a", "u_lv", ...look.names]);
      P.t.gl = gl; P.t.gen = progGen; look.prog = P.t;
      P.t.vao = gl.createVertexArray(); gl.bindVertexArray(P.t.vao); gl.bindBuffer(gl.ARRAY_BUFFER, VB);
      gl.enableVertexAttribArray(P.t.a_p); gl.vertexAttribPointer(P.t.a_p, 2, gl.FLOAT, false, 16, 0);
      if (P.t.a_uv >= 0) { gl.enableVertexAttribArray(P.t.a_uv); gl.vertexAttribPointer(P.t.a_uv, 2, gl.FLOAT, false, 16, 8); }
      gl.bindVertexArray(null);
    }
    // #phone-first: a driver that cannot build the shaders (old / blocklisted mobile GPU) = no map, the page shows its
    // no-WebGL2 note instead of a loader that never ends
    try { setup(); } catch (e) { console.error("map: WebGL2 setup failed", e); cv.remove(); return null; }

    // ---- view ----------------------------------------------------------------------------------------------------
    let vw = 1, vh = 1, dpr = 1, full = 1, bs = 1, cw = 1, ch = 1, qScale = 1;
    let s = 1, cx = BX0 + W / 2, cy = BY0 + H / 2, anim = null, changed = true, dirty = true, frameNo = 0, lastMove = -1e9;
    const homeS = () => Math.min(vw / W, vh / H);
    const minS = () => (G.min_zoom_ratio ?? 0.55) * homeS();
    const maxS = () => o.maxS || 4;
    const clampS = v => Math.min(maxS(), Math.max(minS(), v));
    // OSD's visibility_ratio rule: at least that share of the view stays over the map (or the map is centred)
    function constrain(sv, x, y) {
      const r = G.visibility_ratio ?? 0.5, out = [x, y];
      for (const [i, B0, Wd, bw] of [[0, BX0, W, vw / sv], [1, BY0, H, vh / sv]]) {
        let a = out[i] - bw / 2; const th = r * bw;
        const rightDx = B0 + Wd - a - th, leftDx = B0 + th - (a + bw);
        if (th > Wd) a += (leftDx + rightDx) / 2; else if (rightDx < 0) a += rightDx; else if (leftDx > 0) a += leftDx;
        out[i] = a + bw / 2;
      }
      return out;
    }
    const toMap = (x, y) => [cx + (x - vw / 2) / s, cy + (y - vh / 2) / s];
    const toScreen = (mx, my) => [(mx - cx) * s + vw / 2, (my - cy) * s + vh / 2];
    const mark = () => { changed = dirty = true; request(); };
    const redraw = () => { dirty = true; request(); };   // a layer's picture changed (the view did not)
    // immediate view (no spring): constrained unless free (fly / pinch in progress)
    function set(sv, x, y, free) {
      anim = null;
      s = free ? sv : clampS(sv);
      [cx, cy] = free ? [x, y] : constrain(s, x, y);
      mark();
    }
    // spring move (OSD: start = now, target, value = start + (target - start) * (1 - e^(-k u)) / (1 - e^(-k)), zoom in log)
    // anchor = screen point that keeps its map point while zooming (wheel at the cursor); the bounds correction is
    // eased in on top, so the move ends on the constrained target
    function animTo(s1, x1, y1, anchor) {
      s1 = clampS(s1);
      let a = null;
      if (anchor) { const m = toMap(anchor[0], anchor[1]); x1 = m[0] - (anchor[0] - vw / 2) / s1; y1 = m[1] - (anchor[1] - vh / 2) / s1; a = [anchor[0], anchor[1], m[0], m[1]]; }
      const c = constrain(s1, x1, y1);
      anim = { t0: performance.now(), s0: s, x0: cx, y0: cy, s1, x1: c[0], y1: c[1], a, dx: c[0] - x1, dy: c[1] - y1 };
      request();
    }
    const target = () => anim ? { s: anim.s1, cx: anim.x1, cy: anim.y1 } : { s, cx, cy };
    function step(now) {
      if (!anim) return;
      const A = anim, u = Math.min(1, (now - A.t0) / ((G.animation_s ?? 0.6) * 1000)), k = G.spring ?? 7;
      const p = (1 - Math.exp(-k * u)) / (1 - Math.exp(-k));
      s = A.s0 * (A.s1 / A.s0) ** p;
      if (A.a) { cx = A.a[2] - (A.a[0] - vw / 2) / s + A.dx * p; cy = A.a[3] - (A.a[1] - vh / 2) / s + A.dy * p; }
      else { cx = A.x0 + (A.x1 - A.x0) * p; cy = A.y0 + (A.y1 - A.y0) * p; }
      if (u >= 1) { s = A.s1; cx = A.x1; cy = A.y1; anim = null; }
      changed = dirty = true;
    }
    // zoom by f around screen point (x, y); immediate = follow the fingers / trackpad (no spring)
    function zoomAt(f, x, y, immediate) {
      const t = target(), z = clampS(t.s * f);
      if (Math.abs(z / t.s - 1) < 1e-4) return;
      if (immediate) { const m = toMap(x, y); set(z, m[0] - (x - vw / 2) / z, m[1] - (y - vh / 2) / z); }
      else animTo(z, 0, 0, [x, y]);
    }
    // camera move by (dx, dy) CSS px
    function moveBy(dx, dy, immediate) {
      if (immediate) { set(s, cx + dx / s, cy + dy / s); return; }
      const t = target(); animTo(t.s, t.cx + dx / t.s, t.cy + dy / t.s);
    }
    const settle = () => animTo(s, cx, cy);   // back inside the bounds (after a pinch past min zoom)

    // ---- backing size (one budget) + adaptive quality ------------------------------------------------------------
    const QS = (QC.steps && QC.steps.length ? QC.steps : [{ scale: 1 }]);
    let qLevel = 0, qBad = 0, qGood = 0, sharp = true;
    const dts = [];
    let lastT = 0, vsync = 1000 / 60;
    function backing(scale) {
      const maxMp = (RC.max_mp || 9) * 1e6;
      full = Math.min(dpr, Math.sqrt(maxMp / Math.max(1, vw * vh)));
      const b = scale >= 1 ? full : Math.max(Math.min(full, 1), full * scale);
      if (b === bs && cv.width === Math.round(vw * b) && cv.height === Math.round(vh * b)) return;
      bs = b; cw = cv.width = Math.max(1, Math.round(vw * bs)); ch = cv.height = Math.max(1, Math.round(vh * bs));
      cv.style.imageRendering = bs === dpr ? "pixelated" : "auto";
      dirty = true;
    }
    function resize() {
      const nw = el.clientWidth || innerWidth, nh = el.clientHeight || innerHeight, ow = vw;
      dpr = window.devicePixelRatio || 1;
      if (nw !== vw || nh !== vh) {
        vw = nw; vh = nh;
        if (ow > 1) s *= vw / ow;   // like OSD: the same map part stays in view
        s = clampS(s); [cx, cy] = constrain(s, cx, cy);
        changed = true;
      }
      backing(sharp ? 1 : qScale);
      mark();
    }
    function quality(now, moved) {
      if (moved) lastMove = now;
      const dt = lastT ? now - lastT : 0; lastT = now;
      if (moved && dt > 0 && dt < 1000) {
        dts.push(dt);
        const N = QC.window_frames || 60;
        if (dts.length >= N) {
          const so = [...dts].sort((a, b) => a - b); dts.length = 0;
          vsync = Math.min(vsync * 1.02, so[Math.floor(so.length * 0.1)]);   // the screen's frame interval (slowly forgets)
          const p95 = so[Math.floor(so.length * 0.95)];
          const bad = p95 > Math.max(QC.min_budget_ms || 12, vsync * (QC.over || 1.6)), good = p95 < vsync * (QC.under || 1.2);
          if (bad && qLevel < QS.length - 1) { qLevel++; qGood = 0; emit("quality", qLevel); }
          else if (good && qLevel > 0 && ++qGood >= (QC.up_windows || 3)) { qLevel--; qGood = 0; emit("quality", qLevel); }
          else if (!good) qGood = 0;
          qBad = bad ? qBad + 1 : 0;
        }
      }
      // moving: the level's backing scale; at rest (rest_ms without movement): full resolution again (sharp)
      const rest = now - lastMove > (QC.rest_ms ?? 200);
      const want = rest ? 1 : (QS[qLevel].scale ?? 1);
      if (rest !== sharp || want !== qScale) { sharp = rest; qScale = want; backing(want); }
    }

    // ---- tiles ---------------------------------------------------------------------------------------------------
    const cache = new Map(), loading = new Set(), failed = new Map(), decoded = [], queued = new Set();   // queued: decoded, not yet a texture
    const preLoading = new Set(), decodedPre = [];   // streaming (background) loads + their decoded tiles (uploaded after the visible ones)
    let bytes = 0, pin = null, pinBase = null, blendMs = 0, holes = false, complete = false, lastLevel = -1;
    const isPhone = !!o.phone;
    const hidpi = (window.devicePixelRatio || 1) >= (RC.tile_cache_hidpi_dpr || 2);   // GPU headroom: overlays are bigger there too
    let budget = ((isPhone ? RC.tile_cache_mb_phone : hidpi ? RC.tile_cache_mb_hidpi : RC.tile_cache_mb) || 192) * 1048576, drawNo = 0;   // drawNo: drawTiles calls
    const unchecked = [];   // tiles made since the last GPU out-of-memory check (oomAt)
    let oomAt = 0, ooms = 0;
    // whole-map coarse level: the finest whose longer side fits render.whole_map_px (0 = off)
    const WL = (RC.whole_map_px ?? 1024) > 0 ? Math.max(0, MAXL - Math.max(0, Math.ceil(Math.log2(Math.max(PW, PH) / (RC.whole_map_px ?? 1024))))) : null;
    const saveData = !!(navigator.connection && navigator.connection.saveData);   // the browser asks for less data: no ring
    let lastWant = 0, preMore = false, preT = 0;
    const levelFor = sDev => pin ?? Math.max(0, Math.min(MAXL, Math.floor(MAXL + Math.log2(sDev / MPR) + 1e-9)));
    function range(l, margin = 0, marginY = margin) {   // visible tile range of level l (current view) + margin CSS px (x, y)
      const f = 2 ** (MAXL - l), lw = Math.ceil(PW / f), lh = Math.ceil(PH / f), m = margin / s, my = marginY / s;
      const x0 = cx - POX - vw / 2 / s - m, x1 = cx - POX + vw / 2 / s + m, y0 = cy - POY - vh / 2 / s - my, y1 = cy - POY + vh / 2 / s + my;
      return { l, f, a: Math.max(0, Math.floor(x0 / f / TS)), b: Math.min(Math.ceil(lw / TS) - 1, Math.floor(x1 / f / TS)),
               c: Math.max(0, Math.floor(y0 / f / TS)), d: Math.min(Math.ceil(lh / TS) - 1, Math.floor(y1 / f / TS)) };
    }
    const url = o.url || ((l, x, y) => `${BASE}${l}/${x}_${y}.${FMT}`);
    const has = HAS || (() => true);
    // #19 aux light-data pyramid (same grid, pipeline/19_aux.py): fetched ONLY while a time look is on (map.useLook),
    // only for the tiles drawn (by view, T37), counted in the same tile budget, all freed when the look goes off
    let AUX = null, auxGen = 0, progGen = 0;
    const UV1 = [0, 0, 1, 1];
    const auxLoading = new Set(), auxFailed = new Map(), auxDecoded = [], auxQueued = new Set();
    let auxOn = false, auxMissing = 0, auxMissingC = 0, auxMissingCD = 0;   // C: of the coarse look levels (whole-map copy + fallback level)
    const auxUrl = (l, x, y) => `${AUX.base}${l}/${x}_${y}.${AUX.fmt || FMT}${AUX.q || ""}`;   // q = content version (cached forever)
    const decodeRaw = async blob => createImageBitmap(blob, { premultiplyAlpha: "none", colorSpaceConversion: "none" });
    const fetchOpts = o.crossOrigin ? { mode: "cors", credentials: "omit" } : {};
    async function blobOf(u, low) {
      const pre = window.TF && TF.pre && TF.pre.get(u);   // started by TF in <head> (first view, preview)
      if (pre) { TF.pre.delete(u); try { return await pre; } catch (e) { /* fetch again */ } }
      const r = await fetch(u, low ? { ...fetchOpts, priority: "low" } : fetchOpts);   // low: streaming (never ahead of the screen)
      if (!r.ok) throw new Error(r.status);
      return r.blob();
    }
    const decode = async blob => {
      if (window.createImageBitmap) return createImageBitmap(blob);
      const i = new Image(); i.src = URL.createObjectURL(blob); await i.decode(); return i;
    };
    // #24 (DECISIONS T34): tiles are decoded (+ cut into sp px parts) in a worker, never on the main thread
    const DW = RC.decode_worker && window.Worker && window.createImageBitmap ? (() => {
      try {
        const src = `onmessage = async e => { const { id, blob, sp } = e.data; try {
          const bm = await createImageBitmap(blob), parts = [];
          if (sp && (bm.width > sp || bm.height > sp)) {
            for (let oy = 0; oy < bm.height; oy += sp) for (let ox = 0; ox < bm.width; ox += sp) {
              const w = Math.min(sp, bm.width - ox), h = Math.min(sp, bm.height - oy);
              let pb;
              if (self.OffscreenCanvas) { const c = new OffscreenCanvas(w, h), g = c.getContext("2d"); g.drawImage(bm, ox, oy, w, h, 0, 0, w, h); pb = c.transferToImageBitmap(); }
              else pb = await createImageBitmap(bm, ox, oy, w, h);
              parts.push({ bm: pb, ox, oy, w, h }); }
            bm.close();
          } else parts.push({ bm, ox: 0, oy: 0, w: bm.width, h: bm.height });
          postMessage({ id, parts }, parts.map(q => q.bm));
        } catch (err) { postMessage({ id, err: String(err) }); } };`;
        const w = new Worker(URL.createObjectURL(new Blob([src], { type: "text/javascript" })));
        const pend = new Map(); let n = 0;
        w.onmessage = e => { const p = pend.get(e.data.id); pend.delete(e.data.id); if (e.data.err) p[1](new Error(e.data.err)); else p[0](e.data.parts); };
        return (blob, sp) => new Promise((res, rej) => { const id = ++n; pend.set(id, [res, rej]); w.postMessage({ id, blob, sp }); });
      } catch (e) { return null; }
    })() : null;
    // #24 (T34): decode_img = <img>.decode() (async, off the main thread in every engine; Firefox's createImageBitmap(blob)
    // decoded on the main thread inside the refresh tick) and upload each part straight from the image (UNPACK_SKIP_*)
    // decode_img: true = every engine, "firefox" = Firefox only (Chromium: texImage2D from an <img> converts the picture
    // on the main thread, ~6x the cost of an ImageBitmap from the decode worker: qa_perf js/frame 8 -> 2 ms)
    const IMG = RC.decode_img === true || (RC.decode_img === "firefox" && /firefox/i.test(navigator.userAgent));
    async function imgParts(blob, sp) {
      const img = new Image(), u = URL.createObjectURL(blob);
      img.src = u;
      try { await img.decode(); } finally { URL.revokeObjectURL(u); }
      return shared(img, sp);
    }
    // #24 perf (T42): grid parts of one decoded file (<img> or ImageBitmap) = uv rects of ONE shared texture (upload)
    function shared(img, sp) {
      const W2 = img.naturalWidth || img.width, H2 = img.naturalHeight || img.height, s2 = sp || Math.max(W2, H2), parts = [];
      for (let oy = 0; oy < H2; oy += s2) for (let ox = 0; ox < W2; ox += s2) {
        const w = Math.min(s2, W2 - ox), h = Math.min(s2, H2 - oy);
        parts.push({ bm: { img, sx: ox, sy: oy }, ox, oy, w, h });
      }
      return parts;
    }
    async function partsOf(blob, sp) {
      if (IMG) return imgParts(blob, sp);
      if (DW) return sp ? shared((await DW(blob, 0))[0].bm, sp) : DW(blob, sp);   // T42: no per-part bitmaps (GPU-backed OffscreenCanvas parts uploaded slowly: 30-40 ms frames)
      const bm = await decode(blob);
      if (!sp || !bm.close || (bm.width <= sp && bm.height <= sp)) return [{ bm, ox: 0, oy: 0, w: bm.width, h: bm.height }];
      const parts = [];
      for (let oy = 0; oy < bm.height; oy += sp) for (let ox = 0; ox < bm.width; ox += sp) {
        const w = Math.min(sp, bm.width - ox), h = Math.min(sp, bm.height - oy);
        parts.push({ bm: await createImageBitmap(bm, ox, oy, w, h), ox, oy, w, h });
      }
      bm.close();
      return parts;
    }
    // #24 (DECISIONS T34): city files are FSPLIT x FSPLIT grid tiles (512 px files, 256 px viewer grid: Firefox drew 30 fps with a
    // 512 px grid - twice the frames with holes, so coarser fallback layers under most frames). One fetch + decode per
    // file, shared by its grid tiles (kept file_keep_ms for the ones not asked for yet).
    const FSPLIT = o.fileSplit || 1, files = new Map();
    async function bitmapOf(l, x, y, again, low) {
      const u = url(l, x, y);
      if (FSPLIT === 1) return (await partsOf(await blobOf(u, low), 0))[0];
      let f = files.get(u);
      const fresh = !f;
      if (!f) {
        f = { p: blobOf(u, low).then(b => partsOf(b, TS)), left: FSPLIT * FSPLIT };
        files.set(u, f);
        f.timer = setTimeout(() => { if (files.get(u) === f) files.delete(u); f.p.then(ps => ps.forEach(q => q && q.bm.close && q.bm.close()), () => 0); }, RC.file_keep_ms || 10000);
      }
      const drop = () => { clearTimeout(f.timer); if (files.get(u) === f) files.delete(u); };
      let ps;
      try { ps = await f.p; } catch (e) { drop(); throw e; }
      const i = ps.findIndex(q => q && q.ox === (x % FSPLIT) * TS && q.oy === (y % FSPLIT) * TS);
      if (i < 0) { drop(); if (!fresh && !again) return bitmapOf(l, x, y, true, low); throw new Error("no part"); }   // taken before: fetch again
      const q = ps[i]; ps[i] = null;
      if (--f.left <= 0) { drop(); ps.forEach(v => v && v.bm.close && v.bm.close()); }
      return q;
    }
    async function load(key, l, x, y, pre) {   // pre: streaming load (preLoading; taken over by the screen = deleted from it)
      loading.add(key); if (pre) preLoading.add(key);
      try {
        const q = await bitmapOf(l, x, y, false, pre);
        (preLoading.has(key) ? decodedPre : decoded).push({ key, l, x, y, w: q.w, h: q.h, parts: [{ bm: q.bm, ox: 0, oy: 0, w: q.w, h: q.h }], ps: [] });
        queued.add(key); failed.delete(key);
      }
      catch (e) {
        const n = (failed.get(key) || { n: 0 }).n + 1;
        failed.set(key, { n, at: performance.now() + (RC.retry_ms || 1500) });
        if (n <= (RC.retry_max ?? 4)) setTimeout(request, (RC.retry_ms || 1500) + 10); else console.warn("tile", key, e);
      }
      loading.delete(key); preLoading.delete(key); request();
    }
    // #24 perf: a decoded <img> (city 512 px file) becomes ONE texture shared by its grid tiles (uv rect each); it was 4
    // uploads of the whole image with UNPACK_SKIP_* (texImage2D from an <img> converts the whole picture every call:
    // ~6 ms JS per frame while zooming). Freed when its last grid tile is.
    let texGen = 0;
    const freeTile = e => { for (const p of e.ps) {
      if (!p.img) { gl.deleteTexture(p.t); continue; }
      if (p.img.__g === texGen && --p.img.__r <= 0) { gl.deleteTexture(p.t); p.img.__t = null; }
    } };
    // prefetched (o.lookPre: url -> Blob, kept in memory: Safari / WebKit did not reuse the HTTP-cache prefetch)
    async function auxBlob(u) {
      const pb = o.lookPre && o.lookPre.get(u);
      if (pb) return pb;
      const r = await fetch(u, { ...fetchOpts, priority: "high" });   // the look was just asked for
      if (!r.ok) throw new Error(r.status);
      return r.blob();
    }
    // #19 city: a look file holds FSPLIT x FSPLIT grid tiles like the map files: fetched once (kept file_keep_ms), each
    // grid tile decodes its own part straight from the file (Firefox uploads a cropped ImageBitmap with the wrong px)
    const auxFiles = new Map();
    async function auxBitmap(l, x, y, w, h) {
      if (FSPLIT === 1) return decodeRaw(await auxBlob(auxUrl(l, x, y)));
      const u = auxUrl(l, Math.floor(x / FSPLIT), Math.floor(y / FSPLIT));
      let f = auxFiles.get(u);
      if (!f) {
        f = { p: auxBlob(u) };
        auxFiles.set(u, f);
        f.timer = setTimeout(() => { if (auxFiles.get(u) === f) auxFiles.delete(u); }, RC.file_keep_ms || 10000);
      }
      try {
        return await createImageBitmap(await f.p, (x % FSPLIT) * TS, (y % FSPLIT) * TS, w, h, { premultiplyAlpha: "none", colorSpaceConversion: "none" });
      } catch (e) { if (auxFiles.get(u) === f) { auxFiles.delete(u); clearTimeout(f.timer); } throw e; }   // a retry fetches again
    }
    async function loadAux(key, l, x, y, w, h) {
      auxLoading.add(key); const g = auxGen;
      try {
        const abm = await auxBitmap(l, x, y, w, h);
        if (g !== auxGen) { if (abm.close) abm.close(); } else { auxDecoded.push({ key, abm }); auxQueued.add(key); auxFailed.delete(key); }
      } catch (e) { auxFailed.set(key, (auxFailed.get(key) || 0) + 1); }
      auxLoading.delete(key); request();
    }
    function auxFree() {
      for (const e of cache.values()) if (e.a) { gl.deleteTexture(e.a); e.a = null; bytes -= e.w * e.h * 4; e.n = 1; }
      for (const d of auxDecoded) if (d.abm.close) d.abm.close();
      for (const f of auxFiles.values()) clearTimeout(f.timer);
      auxFiles.clear();
      auxDecoded.length = 0; auxQueued.clear(); auxMissing = 0; auxFailed.clear(); auxGen++;
    }
    function upload(now) {   // a few decoded tiles per frame -> textures
      const t0 = performance.now(), ms = RC.upload_ms || 2;   // and at most upload_ms (slow phones), but >= 1 per frame
      const made = [];
      // visible tiles first; streamed ones only when none waits (own limit, always within upload_ms; not drawn: no redraw)
      for (const Q of [decoded, decodedPre]) {
      const pre = Q === decodedPre, n0 = pre ? (RC.prefetch_uploads_per_frame ?? 2) : (RC.uploads_per_frame || 4);
      if (pre && decoded.length) break;
      let n = n0;
      while (Q.length && n-- > 0 && ((!pre && n === n0 - 1) || performance.now() - t0 < ms)) {
        const d = Q[0];
        if (lost) { Q.shift(); queued.delete(d.key); for (const q of d.parts) if (q.bm.close) q.bm.close(); continue; }
        const q = d.parts[d.ps.length];   // one texture per upload slot
        let t;
        let sh = null;
        if (q.bm.img) {   // a part of a decoded <img>: the image's shared texture + this part's uv rect
          const im = q.bm.img, W2 = im.naturalWidth || im.width, H2 = im.naturalHeight || im.height;
          if (!im.__t || im.__g !== texGen) { im.__t = texture(im, gl.NEAREST); im.__g = texGen; im.__r = 0; }
          t = im.__t; im.__r++;
          sh = { img: im, uv: [q.bm.sx / W2, q.bm.sy / H2, (q.bm.sx + q.w) / W2, (q.bm.sy + q.h) / H2] };
        } else t = texture(q.bm, gl.NEAREST);
        d.ps.push({ t, ox: q.ox, oy: q.oy, w: q.w, h: q.h, ...sh });
        if (q.bm.close) q.bm.close();
        if (d.ps.length < d.parts.length) continue;
        Q.shift(); queued.delete(d.key);
        const e = { ps: d.ps, w: d.w, h: d.h, l: d.l, x: d.x, y: d.y, born: blendMs ? 0 : -1, used: pre ? drawNo - 2 : drawNo, n: 1, a: null };   // streamed: not on screen (evictable)
        const old = cache.get(d.key); if (old) drop(old);
        cache.set(d.key, e); bytes += e.w * e.h * 4 * e.n; made.push(d.key);
        if (!pre) { dirty = true; emit("tile", d.l); }
      }
      }
      let na = RC.look_uploads_per_frame || 8;
      while (auxDecoded.length && na-- > 0) {   // look tiles: own per-frame upload limit (a tap waits on them)
        const d = auxDecoded.shift(), e = cache.get(d.key); auxQueued.delete(d.key);
        if (lost || !auxOn || !e || e.a) { if (d.abm.close) d.abm.close(); continue; }
        e.a = texture(d.abm, gl.NEAREST); e.n = 2; bytes += e.w * e.h * 4; if (d.abm.close) d.abm.close(); dirty = true;
      }
      if (auxDecoded.length) request();
      // hotfix 2026-11-13: GPU out of memory (Firefox on a Mac) -> a failed texture samples black. Checked at rest only
      // (getError waits for the GPU: a stall per frame in Firefox): the tiles made since the last check are dropped
      // (fetched again; coarser levels draw meanwhile) and the cache budget shrinks to what fits
      unchecked.push(...made);
      const rest = !anim && now - lastMove > 500, check = unchecked.length && rest && now - oomAt > 2000 && ooms < 3;   // every 2 s, 3 times max (never a drop loop)
      if (check) oomAt = now;
      if (check && gl.getError() === gl.OUT_OF_MEMORY) {
        for (const k of unchecked) { const e = cache.get(k); if (e) { drop(e); cache.delete(k); } }
        budget = Math.max(16 * 1048576, Math.min(budget, bytes) * 0.75); ooms++;
        console.warn("map: GPU out of memory, tile cache now", Math.round(budget / 1048576), "MB");
        schedule();
      }
      if (check) unchecked.length = 0;
      if (decoded.length || decodedPre.length) request();
      // evict least recently used (never what the last two tile draws used, never the pinned base level / whole-map copy)
      // #19 while a look is on its tiles count too (2 textures per tile): the cache shrinks to look_tile_cache_mb
      const bud = auxOn && RC.look_tile_cache_mb ? Math.min(budget, RC.look_tile_cache_mb * 1048576) : budget;
      if (bytes > bud) for (const [k, e] of cache) {
        if (bytes <= bud) break;
        if (e.used >= drawNo - 1 || e.l === pinBase || e.l === WL) continue;
        drop(e); cache.delete(k);
      }
    }
    function drop(e) { freeTile(e); if (e.a) gl.deleteTexture(e.a); bytes -= e.w * e.h * 4 * (e.n || 1); }
    function schedule() {   // centre first; one coarse level first so a fast move never shows paper
      const l = levelFor(s * bs), want = [];
      const add = (r, first) => {
        const list = [];
        for (let y = r.c; y <= r.d; y++) for (let x = r.a; x <= r.b; x++) {
          const k = `${r.l}/${x}_${y}`;
          if (preLoading.has(k)) preLoading.delete(k);   // a streaming load the screen now needs: it becomes a visible one
          else if (queued.has(k)) { const i = decodedPre.findIndex(d => d.key === k); if (i >= 0) decoded.push(...decodedPre.splice(i, 1)); }
          if (cache.has(k) || loading.has(k) || queued.has(k) || !has(r.l, x, y)) continue;   // #24: queued = decoded, not uploaded (was fetched again and again with cached tiles)
          const fl = failed.get(k); if (fl && (fl.n > (RC.retry_max ?? 4) || fl.at > performance.now())) continue;
          const mx = ((x + 0.5) * TS) * r.f + POX - cx, my = ((y + 0.5) * TS) * r.f + POY - cy;
          list.push([mx * mx + my * my, k, r.l, x, y]);
        }
        list.sort((p, q) => p[0] - q[0]);
        if (first) want.unshift(...list); else want.push(...list);
      };
      if (pinBase != null) add(range(pinBase), true);
      add(range(Math.max(pinBase ?? 0, l - 2)), false);
      add(range(l), false);
      const par = RC.parallel_loads || 6, now = performance.now();
      for (const w of want) { if (loading.size >= par) break; if (!loading.has(w[1])) load(w[1], w[2], w[3], w[4]); }   // a key can be in two lists (base level = l - 2)
      if (want.length || loading.size > preLoading.size || decoded.length) lastWant = now;
      preMore = false;
      if (!want.length && !lost) stream(l, now, par);
    }
    // streaming (header): whole-map coarse copy, then the ring around the view (coarse level, then l), nearest first
    function stream(l, now, par) {
      const idle = RC.prefetch_idle_ms ?? 150;
      if (now - lastWant < idle) { preMore = true; clearTimeout(preT); preT = setTimeout(request, idle - (now - lastWant) + 5); return; }
      const ppar = RC.prefetch_parallel ?? 2, TB = TS * TS * 4;
      if (preLoading.size >= ppar || loading.size >= par) { preMore = true; return; }
      const list = [];
      let ringB = 0;
      const cand = (r, ring) => {
        const c = [];
        for (let y = r.c; y <= r.d; y++) for (let x = r.a; x <= r.b; x++) {
          const k = `${r.l}/${x}_${y}`, e = cache.get(k);
          if (e) { if (ring && e.used < drawNo - 1) { ringB += e.w * e.h * 4 * (e.n || 1); cache.delete(k); cache.set(k, e); } continue; }   // ring tiles stay newest in the LRU order (evicted last)
          if (loading.has(k) || queued.has(k)) { if (ring) ringB += TB; continue; }
          if (!has(r.l, x, y)) continue;
          const fl = failed.get(k); if (fl && (fl.n > (RC.retry_max ?? 4) || fl.at > now)) continue;
          const mx = ((x + 0.5) * TS) * r.f + POX - cx, my = ((y + 0.5) * TS) * r.f + POY - cy;
          c.push([mx * mx + my * my, k, r.l, x, y, ring]);
        }
        c.sort((p, q) => p[0] - q[0]);
        list.push(...c);
      };
      if (WL != null) cand(range(WL, 1e9), false);
      // ring: not while the first view is pinned (loader), a look is on (2 textures per tile) or the browser saves data
      const ringOn = pin == null && !auxOn && !saveData && (RC.prefetch_ring ?? 0.5) > 0;
      if (ringOn) {
        const rg = RC.prefetch_ring ?? 0.5;
        for (const rl of l - 2 > (WL ?? -1) ? [l - 2, l] : [l]) cand(range(rl, vw * rg, vh * rg), true);
      }
      if (!list.length) return;
      // ring room: what the screen + whole-map copy hold + the ring must fit the cache budget (nothing on screen is evicted;
      // ring tiles are never evicted for other ring tiles: no download loop) and the ring at most prefetch_mb
      let keep = 0;
      for (const e of cache.values()) if (e.used >= drawNo - 1 || e.l === WL || e.l === pinBase) keep += e.w * e.h * 4 * (e.n || 1);
      const bud = auxOn && RC.look_tile_cache_mb ? Math.min(budget, RC.look_tile_cache_mb * 1048576) : budget;
      const cap = ((isPhone ? RC.prefetch_mb_phone : RC.prefetch_mb) ?? 64) * 1048576;
      for (const w of list) {
        if (preLoading.size >= ppar || loading.size >= par) { preMore = true; break; }
        if (w[5]) { if (ringB + TB > cap || keep + ringB + TB > bud) break; ringB += TB; }
        load(w[1], w[2], w[3], w[4], true);
      }
    }
    // tile quads (map px) -> one buffer per frame, one draw per texture
    let qf = new Float32Array(24 * 512), qn = 0;
    const qPush = (x0, y0, x1, y1, u0 = 0, v0 = 0, u1 = 1, v1 = 1) => {
      if ((qn + 1) * 24 > qf.length) { const n = new Float32Array(qf.length * 2); n.set(qf); qf = n; }
      qf.set([x0, y0, u0, v0, x1, y0, u1, v0, x0, y1, u0, v1, x0, y1, u0, v1, x1, y0, u1, v0, x1, y1, u1, v1], qn * 24);
      return qn++;
    };
    const qUpload = () => { gl.bindBuffer(gl.ARRAY_BUFFER, VB); gl.bufferData(gl.ARRAY_BUFFER, qf.subarray(0, qn * 24), gl.STREAM_DRAW); };
    function underLevels(l) {   // levels drawn under missing / fading tiles of level l, coarse first
      const lo = Math.min(l - 1, Math.max(0, l - (RC.fallback_levels || 4))), levels = [];
      for (const b of new Set([pinBase, WL])) if (b != null && b < lo) levels.push(b);   // + whole-map copy (fast zoom-out: soft, never paper)
      levels.sort((a, b) => a - b);
      for (let fl = Math.max(0, lo); fl < l; fl++) levels.push(fl);
      return levels;
    }
    // #32 the look is showing (k > 0; looks without strength(): always while on) / a tile can draw under it: its look tile
    // is in, or there is none (district without one: plain is its look)
    const lookStrict = () => !!(P.t && auxOn && look && (!look.strength || look.strength() > 0.004));
    const lookOk = e => !!e.a || (auxFailed.get(`${e.l}/${e.x}_${e.y}`) || 0) >= 2;
    // levels that get look tiles while it is on: the whole-map copy, the fallback level (schedule's l - 2), l. pl = the
    // coarsest of the fallbacks = the only level that may draw plain under a strict look (before its look tile is in)
    function lookLevels(l) {
      const lb = Math.max(pinBase ?? 0, l - 2), lvs = [...new Set([WL != null && WL < l ? WL : null, lb < l ? lb : null, l])].filter(v => v != null).sort((a, b) => a - b);
      return { lb, lvs, pl: lvs.length > 1 ? lvs[0] : null };
    }
    function drawTiles(R, now) {
      const l = levelFor(s * bs);
      drawNo++;
      if (l !== lastLevel) { lastLevel = l; complete = false; }
      const r = range(l), draws = [];   // [entry, alpha]
      let hole = false;
      // #32 a look on (k > 0): a tile whose look tile is not in yet is a hole (a coarser tile WITH its look tile shows), never
      // a plain day tile beside look tiles (half the screen sunset, half not). k = 0 (waiting for the tap's tiles): as before
      const strict = lookStrict(), LL = lookLevels(l);
      for (let y = r.c; y <= r.d; y++) for (let x = r.a; x <= r.b; x++) {
        const e = cache.get(`${l}/${x}_${y}`);
        if (!e) { if (has(l, x, y)) hole = true; continue; }   // #24: no tile there (outside every district) = no hole
        if (strict && !lookOk(e)) { hole = true; continue; }
        if (e.born === 0) e.born = now;
        const a = e.born > 0 && blendMs ? Math.min(1, (now - e.born) / blendMs) : 1;
        if (a < 1) { hole = true; dirty = true; request(); }   // fading in: draw again next frame
        draws.push([e, a]);
      }
      const under = [];
      if (hole) {   // coarser loaded levels underneath (coarse first): no holes while the sharp level loads
        const ul = underLevels(l), pl = LL.pl ?? ul[0];   // #32 strict look: only pl may draw plain (never paper), the rest need their look tile
        for (const fl of ul) { const rr = range(fl);
          for (let y = rr.c; y <= rr.d; y++) for (let x = rr.a; x <= rr.b; x++) { const e = cache.get(`${fl}/${x}_${y}`); if (e && (!strict || fl === pl || lookOk(e))) under.push([e, 1]); } }
      }
      holes = hole; complete = !hole;
      qn = 0;
      const all = under.concat(draws);
      for (const [e] of all) {
        const f = 2 ** (MAXL - e.l), px = (e.x * TS - (e.x ? OV : 0)) * f, py = (e.y * TS - (e.y ? OV : 0)) * f;
        e.q = e.ps.map(p => qPush(px + p.ox * f + POX, py + p.oy * f + POY, Math.min(PW, px + (p.ox + p.w) * f) + POX, Math.min(PH, py + (p.oy + p.h) * f) + POY, ...(p.uv || [])));
        e.used = drawNo; cache.delete(`${e.l}/${e.x}_${e.y}`); cache.set(`${e.l}/${e.x}_${e.y}`, e);   // LRU order
      }
      if (P.t && auxOn) {
        // #32 look on only: the view's fallback level (l - 2) counts as on screen (its look tiles stay for the next pan)
        const lb = LL.lb;
        if (lb < l) { const rb = range(lb);
          for (let y = rb.c; y <= rb.d; y++) for (let x = rb.a; x <= rb.b; x++) {
            const k = `${lb}/${x}_${y}`, e = cache.get(k);
            if (e && e.used !== drawNo) { e.used = drawNo; cache.delete(k); cache.set(k, e); }
          } }
        // look tiles for the view's tiles of the level wanted now + (#32) its fallback level (l - 2) and the whole-map copy:
        // those show while a sharp tile's look tile loads (pan / zoom with the look on), so they are look tiles too. GPU:
        // the view at one level + ~1/16 + the whole map at whole_map_px (DECISIONS T38). Fallbacks first (few, coarse).
        auxMissing = 0; auxMissingC = LL.lvs.length > 1 ? 0 : 1; auxMissingCD = 0;   // only l: no coarse look to start with
        const par = RC.look_parallel_loads || 10, todo = [];
        for (const al of LL.lvs) { const ra = range(al, al === WL ? 1e9 : 0), rv = al === WL ? range(al) : ra;   // the whole-map copy: all of it (a pan never meets a plain one)
          for (let y = ra.c; y <= ra.d; y++) for (let x = ra.a; x <= ra.b; x++) {
            const k = `${al}/${x}_${y}`, e = cache.get(k);
            // #32 skyline: the coarse look waits only for look tiles ON SCREEN, and never for whole-map day tiles not in yet
            // (they stream in after the view's: a phone waited ~7 s for them; the fallback level covers the screen); the
            // rest still gets its look tiles as it comes
            const cv = al !== l && x >= rv.a && x <= rv.b && y >= rv.c && y <= rv.d;
            if (!e) { if (cv && (al !== WL || al === LL.lb) && has(al, x, y)) { auxMissingC++; auxMissingCD++; } continue; }   // a fallback map tile not in yet: no coarse look there
            if (e.a) continue;
            if ((auxFailed.get(k) || 0) >= 2) continue;   // no look tile there (a district without one yet): drawn plain, never holds the look back
            auxMissing++; if (cv) auxMissingC++;
            if (!auxLoading.has(k) && !auxQueued.has(k)) todo.push(e);
          } }
        // #32 faster tap: coarse levels first (they show first), then the view's tiles nearest the screen centre first; a grid
        // tile whose file is already on its way takes no slot (city: one file = FSPLIT^2 grid tiles, one fetch)
        if (todo.length) {
          const d2 = e => { const f = 2 ** (MAXL - e.l), dx = (e.x + 0.5) * TS * f - cx + POX, dy = (e.y + 0.5) * TS * f - cy + POY; return dx * dx + dy * dy; };
          todo.sort((a, b) => (a.l === l) - (b.l === l) || d2(a) - d2(b));
          // while a coarse look tile waits or is on its way, at most look_parallel_sharp of the sharp level's at once: most
          // of the bandwidth to the coarse ones (they show first), a few sharp ones still start (warm cache: no wait)
          let cw = todo[0].l !== l, ns = 0;
          for (const k of auxLoading) if (+k.slice(0, k.indexOf("/")) !== l) cw = true; else ns++;
          const sp = RC.look_parallel_sharp ?? 8;
          for (const e of todo) {
            if (cw && e.l === l && ns++ >= sp) break;
            if (auxLoading.size >= par && (FSPLIT === 1 || !auxFiles.has(auxUrl(e.l, Math.floor(e.x / FSPLIT), Math.floor(e.y / FSPLIT))))) continue;
            loadAux(`${e.l}/${e.x}_${e.y}`, e.l, e.x, e.y, e.w, e.h);
          }
        }
      }
      if (!qn) return;
      qUpload();
      if (P.t && auxOn) {   // #19 look (sunset): tiles with their aux tile use the look program, the rest plain (in order)
        const U = P.t;
        let cur = 0, la = -1, ll = -1;   // 1 = look program bound, 2 = plain
        for (const [e, a] of all) {
          if (e.a) {
            if (cur !== 1) { cur = 1; la = -1; ll = -1;
              gl.useProgram(U.p); gl.bindVertexArray(U.vao); gl.uniform1i(U.u_t, 0); gl.uniform1i(U.u_aux, 1);
              gl.uniform4fv(U.u_xf, R.xf); gl.uniform4f(U.u_fade, W, H, o.halo ? s / o.halo : 0, 0); gl.uniform2f(U.u_fo, BX0, BY0); R.blend(); look.bind(gl, U, R); }
            if (a !== la) { gl.uniform1f(U.u_a, a); la = a; }
            gl.uniform4fv(U.u_auv, e.ps[0].uv || UV1);   // the look tile = this grid tile only; the map part may be a uv rect of its file
            if (e.l !== ll) { ll = e.l; gl.uniform4f(U.u_lv, 2 ** (MAXL - e.l), e.l === MAXL ? 1 : 0, R.view.sDev, MAXL - e.l); }
            gl.activeTexture(gl.TEXTURE1); gl.bindTexture(gl.TEXTURE_2D, e.a);
            gl.activeTexture(gl.TEXTURE0);
          } else {   // its look tile not in yet: the look's flat stand-in tint (night: dark blue), never a bright day tile
            if (cur !== 2) { cur = 2; la = -1; const t = R.tint; R.tint = (look.fallback && look.fallback()) || [1, 1, 1]; R.quadState(R.xf, { fade: true }); R.tint = t; }
            if (a !== la) { gl.uniform1f(P.q.u_a, a); la = a; }
          }
          // #24: a tile = its parts (city: uv rects of a shared file texture; one district: one part)
          for (let i = 0; i < e.ps.length; i++) { gl.bindTexture(gl.TEXTURE_2D, e.ps[i].t); gl.drawArrays(gl.TRIANGLES, e.q[i] * 6, 6); }
        }
        return;
      }
      const t = R.tint; R.tint = [1, 1, 1]; R.quadState(R.xf, { fade: true }); R.tint = t;   // tiles: never the overlay tint
      let la = -1;
      for (const [e, a] of all) { if (a !== la) { gl.uniform1f(P.q.u_a, a); la = a; }
        for (let i = 0; i < e.ps.length; i++) { gl.bindTexture(gl.TEXTURE_2D, e.ps[i].t); gl.drawArrays(gl.TRIANGLES, e.q[i] * 6, 6); } }
    }

    // ---- textures + drawing kit for layers -------------------------------------------------------------------------
    function texture(src, filter = gl.NEAREST, w, h, data, fmt) {
      const t = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, t);
      for (const [p, v] of [[gl.TEXTURE_MIN_FILTER, filter], [gl.TEXTURE_MAG_FILTER, filter], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]])
        gl.texParameteri(gl.TEXTURE_2D, p, v);
      // fmt with a source (#27, DECISIONS T38): gl.ALPHA (1-bit life masks) / gl.R8 (palette index: red channel) = 1 byte per px
      if (src) {
        const f = fmt === gl.R8 ? gl.RED : fmt || gl.RGBA;
        if (fmt === gl.R8) gl.pixelStorei(gl.UNPACK_COLORSPACE_CONVERSION_WEBGL, gl.NONE);
        gl.texImage2D(gl.TEXTURE_2D, 0, fmt || gl.RGBA, f, gl.UNSIGNED_BYTE, src);
        if (fmt === gl.R8) gl.pixelStorei(gl.UNPACK_COLORSPACE_CONVERSION_WEBGL, gl.BROWSER_DEFAULT_WEBGL);
      }
      else {
        if (data) gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);   // R8 / RG8 rows are not 4-byte aligned
        gl.texImage2D(gl.TEXTURE_2D, 0, fmt || gl.RGBA, w, h, 0, fmt === gl.R8 ? gl.RED : fmt === gl.RG8 ? gl.RG : gl.RGBA, gl.UNSIGNED_BYTE, data || null);
        if (data) gl.pixelStorei(gl.UNPACK_ALIGNMENT, 4);
      }
      return t;
    }
    // a picture of any size as GL textures: cut into pieces of <= maxTex px. Returns { w, h, pieces: [{t, x, y, w, h}] }.
    // occ (optional) = {size, on: [[bx, by]], m}: only blocks of size x size px (of the full-size image, this is its mip m)
    // that have visible px become textures (hotfix 2026-11-13: a mostly transparent city-wide overlay cost 260 MB of GPU
    // memory and pushed Firefox on a Mac out of memory -> later map tiles drew black)
    async function picture(src, filter = gl.NEAREST, occ = null) {
      const w = src.width, h = src.height, pieces = [];
      if (occ) {
        const f = 2 ** (occ.m || 0), b = occ.size, on = new Set(occ.on.map(([x, y]) => Math.floor(x / f) + "_" + Math.floor(y / f)));
        for (const key of on) {
          const [bx, by] = key.split("_").map(Number), x = bx * b, y = by * b, pw = Math.min(b, w - x), ph = Math.min(b, h - y);
          if (pw <= 0 || ph <= 0) continue;
          // cut with the 2D scratch canvas (TF.bake, like the light mips): Firefox's createImageBitmap crop of a big
          // image gave striped garbage
          const bm = window.TF && TF.bake ? TF.bake(pw, ph, g => g.drawImage(src, x, y, pw, ph, 0, 0, pw, ph))
            : await createImageBitmap(src, x, y, pw, ph, { premultiplyAlpha: "none" });
          pieces.push({ t: texture(bm, filter), x, y, w: pw, h: ph }); if (bm.close) bm.close();
        }
        return { w, h, pieces, free() { for (const p of pieces) gl.deleteTexture(p.t); pieces.length = 0; } };
      }
      if (w <= maxTex && h <= maxTex) pieces.push({ t: texture(src, filter), x: 0, y: 0, w, h });
      else for (let y = 0; y < h; y += maxTex) for (let x = 0; x < w; x += maxTex) {
        const pw = Math.min(maxTex, w - x), ph = Math.min(maxTex, h - y);
        const bm = await createImageBitmap(src, x, y, pw, ph, { premultiplyAlpha: "none" });
        pieces.push({ t: texture(bm, filter), x, y, w: pw, h: ph }); if (bm.close) bm.close();
      }
      return { w, h, pieces, free() { for (const p of pieces) gl.deleteTexture(p.t); pieces.length = 0; } };
    }
    // fetch + decode (straight alpha, off the main thread where possible)
    async function image(u) {
      const r = await fetch(u); if (!r.ok) throw new Error(r.status);
      const b = await r.blob();
      try { return await createImageBitmap(b, { premultiplyAlpha: "none" }); }
      catch (e) { const i = new Image(); i.src = URL.createObjectURL(b); await i.decode(); return i; }
    }

    let curXf = null, curFade = false, mode = -1;
    let clipBits = 0, layerClip = 0;   // clip: stencil bits that mean "inside the map"; layerClip: of the layer drawing now
    // R: what layers draw with. All coordinates: map px unless the name says Dev (backing / device px).
    const R = {
      get gl() { return gl; }, P: () => P,
      W, H,
      view: {},
      tint: [1, 1, 1],   // #19: overlays, life, lines, background x this colour (the tiles use their look)
      xf: [0, 0, 0, 0], xfDev: [0, 0, 0, 0],
      blend(b) {   // premultiplied: normal, multiply, screen (soft-light: approximated by a half-strength normal blend)
        if (b === "multiply") gl.blendFunc(gl.DST_COLOR, gl.ONE_MINUS_SRC_ALPHA);
        else if (b === "screen") gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_COLOR);
        else gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      },
      quadState(xf, opt = {}) {
        gl.useProgram(P.q.p); gl.bindVertexArray(P.q.vao); gl.activeTexture(gl.TEXTURE0); gl.uniform1i(P.q.u_t, 0);
        gl.uniform4fv(P.q.u_xf, xf);
        gl.uniform4f(P.q.u_fade, W, H, opt.fade && o.halo ? s / o.halo : 0, 0); gl.uniform2f(P.q.u_fo, ...(opt.fo || [BX0, BY0]));
        gl.uniform1i(P.q.u_mode, opt.mode || 0); gl.uniform1f(P.q.u_a, opt.alpha ?? 1); gl.uniform1f(P.q.u_ch, ch); gl.uniform3fv(P.q.u_tint, R.tint);
        R.blend(opt.blend);
      },
      // pictures (R.picture) in a map-px box: [x0, y0, x1, y1]; opt: alpha, blend, fade, snap (whole device px)
      image(pic, box, opt = {}) {
        if (!pic || !pic.pieces.length) return;
        const sx = (box[2] - box[0]) / pic.w, sy = (box[3] - box[1]) / pic.h;
        let ox = 0, oy = 0;
        if (opt.snap) { const d = (box[0] - R.view.mx0) * R.view.sDev, e = (box[1] - R.view.my0) * R.view.sDev;
          ox = (Math.round(d) - d) / R.view.sDev; oy = (Math.round(e) - e) / R.view.sDev; }
        // visible pieces only
        const v = R.view, vx0 = v.mx0, vy0 = v.my0, vx1 = v.mx0 + cw / v.sDev, vy1 = v.my0 + ch / v.sDev;
        qn = 0; const list = [];
        for (const p of pic.pieces) {
          const x0 = box[0] + p.x * sx + ox, y0 = box[1] + p.y * sy + oy, x1 = x0 + p.w * sx, y1 = y0 + p.h * sy;
          if (!opt.dev && (x1 < vx0 || y1 < vy0 || x0 > vx1 || y0 > vy1)) continue;
          list.push([p, qPush(x0, y0, x1, y1)]);
        }
        if (!list.length) return;
        qUpload();
        R.quadState(opt.dev ? R.xfDev : R.xf, opt);
        if (opt.uni) opt.uni(gl, P.q);   // extra uniforms for a mode (#23 history)
        for (const [p, i] of list) { gl.bindTexture(gl.TEXTURE_2D, p.t); gl.drawArrays(gl.TRIANGLES, i * 6, 6); }
        R.blend();
      },
      // many textured quads, one draw per texture (#27 atlas pages, DECISIONS T38): groups = [[tex, flat, count]], flat = 8
      // numbers per quad (x0, y0, x1, y1 map px, u0, v0, u1, v1); callers cull; opt as R.image (alpha, blend, fade). No allocation.
      quads(groups, opt = {}) {
        qn = 0; const runs = [];
        for (const [t, b, k] of groups) {
          if (!k) continue;
          if ((qn + k) * 24 > qf.length) { const nf = new Float32Array(Math.max(qf.length * 2, (qn + k) * 24)); nf.set(qf); qf = nf; }
          for (let j = 0; j < k; j++) {
            const i = j * 8, o = (qn + j) * 24, x0 = b[i], y0 = b[i + 1], x1 = b[i + 2], y1 = b[i + 3], u0 = b[i + 4], v0 = b[i + 5], u1 = b[i + 6], v1 = b[i + 7];
            qf[o] = x0; qf[o + 1] = y0; qf[o + 2] = u0; qf[o + 3] = v0; qf[o + 4] = x1; qf[o + 5] = y0; qf[o + 6] = u1; qf[o + 7] = v0;
            qf[o + 8] = x0; qf[o + 9] = y1; qf[o + 10] = u0; qf[o + 11] = v1; qf[o + 12] = x0; qf[o + 13] = y1; qf[o + 14] = u0; qf[o + 15] = v1;
            qf[o + 16] = x1; qf[o + 17] = y0; qf[o + 18] = u1; qf[o + 19] = v0; qf[o + 20] = x1; qf[o + 21] = y1; qf[o + 22] = u1; qf[o + 23] = v1;
          }
          runs.push([t, qn, k]); qn += k;
        }
        if (!runs.length) return;
        qUpload();
        R.quadState(opt.xf || R.xf, opt);   // #24: a city sub-map passes its shifted xf (quads in its district px)
        if (opt.uni) opt.uni(gl, P.q);   // extra uniforms for a mode (#30 history lo picture per block)
        for (const [t, a, n] of runs) { gl.bindTexture(gl.TEXTURE_2D, t); gl.drawArrays(gl.TRIANGLES, a * 6, n * 6); }
        R.blend();
      },
      // solid / gradient fill of a map-px box; opt.mode 1 = u_c, 2 = linear (g = [gx, gy, 1 / len^2]), 3 = radial (g = [x, y, 1 / r])
      fill(box, c, opt = {}) {
        qn = 0; const i = qPush(...box); qUpload();
        R.quadState(opt.dev ? R.xfDev : R.xf, { mode: opt.mode || 1, alpha: opt.alpha, blend: opt.blend, fade: opt.fade, fo: opt.fo });
        gl.uniform4fv(P.q.u_c, c); gl.uniform4fv(P.q.u_c2, opt.c2 || c); gl.uniform4fv(P.q.u_g, opt.g || [0, 0, 0, 0]);
        gl.drawArrays(gl.TRIANGLES, i * 6, 6); R.blend();
      },
      texture, picture, load: image,
      // sprite batch (life, dots): Batch = makeBatch(); batch.push(...) per instance; R.sprites(batch, atlasTex, grid, opt)
      sprites(b, atlas, g, opt = {}) {
        if (!b.n) return;
        gl.useProgram(P.s.p); gl.bindVertexArray(P.s.vao);
        if (!b.gb || b.ctx !== gen) { b.gb = gl.createBuffer(); b.ctx = gen; b.up = -1; }
        gl.bindBuffer(gl.ARRAY_BUFFER, b.gb);
        if (b.up !== b.ver) { gl.bufferData(gl.ARRAY_BUFFER, b.buf.subarray(0, b.n * 44), gl.DYNAMIC_DRAW); b.up = b.ver; }
        for (const [a, n, off_] of [["a_m", 2, 0], ["a_r", 4, 8], ["a_t", 4, 24]]) gl.vertexAttribPointer(P.s[a], n, gl.FLOAT, false, 44, off_);
        gl.vertexAttribPointer(P.s.a_c, 4, gl.UNSIGNED_BYTE, true, 44, 40);
        if (!atlas && (!P.dummy || P.dummyCtx !== gl)) {   // solid rects only: a 1x1 array keeps the sampler complete
          P.dummy = gl.createTexture(); P.dummyCtx = gl; gl.bindTexture(gl.TEXTURE_2D_ARRAY, P.dummy);
          gl.texImage3D(gl.TEXTURE_2D_ARRAY, 0, gl.RGBA8, 1, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array(4));
          gl.texParameteri(gl.TEXTURE_2D_ARRAY, gl.TEXTURE_MIN_FILTER, gl.NEAREST); gl.texParameteri(gl.TEXTURE_2D_ARRAY, gl.TEXTURE_MAG_FILTER, gl.NEAREST); }
        gl.activeTexture(gl.TEXTURE1); gl.bindTexture(gl.TEXTURE_2D_ARRAY, atlas || P.dummy); gl.uniform1i(P.s.u_at, 1);
        gl.uniform4fv(P.s.u_g, g); gl.uniform2f(P.s.u_cv, cw, ch);
        gl.uniform4f(P.s.u_f, W, H, opt.fade ? (o.halo ? s / o.halo : 1e6) : 0, 0); gl.uniform2f(P.s.u_fo, ...(opt.fo || [BX0, BY0]));
        gl.uniform1f(P.s.u_a, opt.alpha ?? 1); gl.uniform3fv(P.s.u_tint, R.tint);
        R.blend();
        gl.drawArraysInstanced(gl.TRIANGLES, 0, 6, b.n);
        gl.activeTexture(gl.TEXTURE0);
      },
      makeBatch() {
        const b = { n: 0, ver: 0, up: -1, gb: null, ctx: null, buf: new Uint8Array(44 * 1024), f: null, u: null };
        const views = () => { b.f = new Float32Array(b.buf.buffer); };
        views();
        b.clear = () => { b.n = 0; b.ver++; };
        // mx, my: map px anchor (or 0, 0); ox, oy, w, h: sprite px; u, v, page; kb: k it was made for; col: [r, g, b, a] 0..255 or null
        b.push = (mx, my, ox, oy, w, h, u, v, page, kb, col) => {
          if ((b.n + 1) * 44 > b.buf.length) { const n = new Uint8Array(b.buf.length * 2); n.set(b.buf); b.buf = n; views(); }
          const i = b.n * 11, F = b.f;
          F[i] = mx; F[i + 1] = my; F[i + 2] = ox; F[i + 3] = oy; F[i + 4] = w; F[i + 5] = h; F[i + 6] = u; F[i + 7] = v; F[i + 8] = page; F[i + 9] = kb;
          const c = b.n * 44 + 40, B = b.buf;
          if (col) { B[c] = col[0]; B[c + 1] = col[1]; B[c + 2] = col[2]; B[c + 3] = col[3]; } else B[c] = B[c + 1] = B[c + 2] = B[c + 3] = 0;
          b.n++; b.ver++;
        };
        return b;
      },
      // stencil masks: chunks = [{t, box: [x0, y0, w, h] map px}] -> stencil |= bit where the mask is set (life grid g)
      stencilMask(chunks, bit, g, xf = R.xf) {
        if (!chunks.length) return;
        gl.enable(gl.STENCIL_TEST); gl.stencilMask(bit); gl.stencilFunc(gl.ALWAYS, bit, bit); gl.stencilOp(gl.KEEP, gl.KEEP, gl.REPLACE);
        gl.colorMask(false, false, false, false);
        qn = 0; const list = chunks.map(c => [c, qPush(c.box[0], c.box[1], c.box[0] + c.box[2], c.box[1] + c.box[3])]); qUpload();
        gl.useProgram(P.m.p); gl.bindVertexArray(P.m.vao); gl.activeTexture(gl.TEXTURE0); gl.uniform1i(P.m.u_t, 0);
        gl.uniform4fv(P.m.u_xf, xf); gl.uniform4fv(P.m.u_g, g); gl.uniform1f(P.m.u_ch, ch);
        for (const [c, i] of list) { gl.uniform4fv(P.m.u_box, c.box); gl.bindTexture(gl.TEXTURE_2D, c.t); gl.drawArrays(gl.TRIANGLES, i * 6, 6); }
        gl.colorMask(true, true, true, true); R.stencilTest(0);
      },
      // pass where the given bits are 0 (and, in a clipped layer, the clip bits are set: inside the map outline)
      stencilTest(bits) { const m = bits | layerClip; if (!m) { gl.disable(gl.STENCIL_TEST); return; }
        gl.enable(gl.STENCIL_TEST); gl.stencilMask(0); gl.stencilFunc(gl.EQUAL, layerClip, m); gl.stencilOp(gl.KEEP, gl.KEEP, gl.KEEP); },
      // clip bits for layers added with clip: true (set each frame by a layer drawn before them: edge.js, bit 128)
      clip(bits) { clipBits = bits; },
      stencilClear() { gl.stencilMask(0xff); gl.clearStencil(0); gl.clear(gl.STENCIL_BUFFER_BIT); },
      // dashed lines: lines = [[x0, y0, x1, y1, ...], ...] map px (closed: repeat the first point). Static buffer.
      dashes(lines) {
        const v = [];
        for (const L of lines) {
          let d = 0;
          for (let i = 0; i + 3 < L.length; i += 2) {
            const ax = L[i], ay = L[i + 1], bx = L[i + 2], by = L[i + 3], len = Math.hypot(bx - ax, by - ay);
            // quad: a(-1) a(+1) b(-1) / b(-1) a(+1) b(+1); per vertex: p, other end (direction), side, distance
            const A = sd => v.push(ax, ay, bx, by, sd, d);
            const B = sd => v.push(bx, by, 2 * bx - ax, 2 * by - ay, sd, d + len);
            A(-1); A(1); B(-1); B(-1); A(1); B(1);
            d += len;
          }
        }
        const D = { n: v.length / 6, data: new Float32Array(v), vao: null, vb: null };
        D.make = () => {
          D.vb = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, D.vb); gl.bufferData(gl.ARRAY_BUFFER, D.data, gl.STATIC_DRAW);
          D.vao = gl.createVertexArray(); gl.bindVertexArray(D.vao);
          for (const [a, n, off_] of [["a_p", 2, 0], ["a_o", 2, 8], ["a_s", 1, 16], ["a_d", 1, 20]]) {
            gl.enableVertexAttribArray(P.d[a]); gl.vertexAttribPointer(P.d[a], n, gl.FLOAT, false, 24, off_); }
          gl.bindVertexArray(null);
        };
        return D;
      },
      // width in CSS px, dash = [on, off] CSS px (or null), colour [r, g, b, a] 0..1
      drawDashes(D, width, dash, colour) {
        if (!D.n) return;
        if (!D.vao || D.ctx !== gen) { D.make(); D.ctx = gen; }
        gl.useProgram(P.d.p); gl.bindVertexArray(D.vao);
        gl.uniform4f(P.d.u_v, R.view.mx0 * 1, R.view.my0 * 1, s, bs);
        gl.uniform2f(P.d.u_cv, cw, ch); gl.uniform1f(P.d.u_w, width * bs); gl.uniform4fv(P.d.u_c, colour);
        gl.uniform2f(P.d.u_dash, dash ? dash[0] : 0, dash ? dash[0] + dash[1] : 0); gl.uniform3fv(P.d.u_tint, R.tint);
        R.blend(); gl.drawArrays(gl.TRIANGLES, 0, D.n);
      },
    };

    // ---- layers + frame --------------------------------------------------------------------------------------------
    const layers = [{ z: 10, name: "tiles", draw: drawTiles }];
    const add = L => { layers.push(L); layers.sort((a, b) => a.z - b.z); mark(); return L; };
    const remove = L => { const i = layers.indexOf(L); if (i >= 0) layers.splice(i, 1); mark(); };
    let req = false;
    const pre = new Set();
    function request() { if (!req) { req = true; FR.request(frame, "map"); } }
    const stats = { level: 0, tiles: 0, mb: 0, draws: 0, quality: 0, bs: 1 };
    let frameT0 = 0;   // performance.now() at the start of this map frame (layers: map.frameMs())
    function frame(now) {
      frameT0 = performance.now();
      req = false;
      if (lost) return;
      frameNo++;
      if (pre.size) { const fs = [...pre]; pre.clear(); for (const f of fs) { try { f(now); } catch (e) { console.error(e); } } }   // map.next (camera flights)
      step(now);
      const moved = changed;
      quality(now, moved);
      if (changed) {
        changed = false;
        const v = R.view;
        v.s = s; v.cx = cx; v.cy = cy; v.vw = vw; v.vh = vh;
        emit("change", v);
      }
      // layers say when they next need a frame (true = next frame, a time = then). Frames are only asked for when
      // something will be drawn: Firefox paces frames badly when rAF callbacks run without painting (measured: p95
      // 17 -> 31 ms just from idle ticking), so waits go through one timer, not empty frames.
      let wake = sharp ? Infinity : lastMove + (QC.rest_ms ?? 200) + 1;
      for (const L of layers) if (L.update && L.on !== false) {
        const t = performance.now(), r = L.update(now, R);
        if (r === true) wake = now; else if (r) wake = Math.min(wake, r);
        FR.time("map:" + L.name, performance.now() - t);
      }
      upload(now);
      if (moved || decoded.length || holes || preMore || decodedPre.length) schedule();
      if (dirty) {
        dirty = false;
        const v = R.view, sDev = s * bs;
        v.s = s; v.cx = cx; v.cy = cy; v.vw = vw; v.vh = vh; v.bs = bs; v.dpr = dpr; v.sDev = sDev; v.cw = cw; v.ch = ch;
        v.mx0 = cx - vw / 2 / s; v.my0 = cy - vh / 2 / s; v.hs = homeS(); v.now = now;
        R.xf = [2 * sDev / cw, -2 * sDev / ch, -1 - 2 * v.mx0 * sDev / cw, 1 + 2 * v.my0 * sDev / ch];
        R.xfDev = [2 / cw, -2 / ch, -1, 1];
        gl.viewport(0, 0, cw, ch);
        if (clear) gl.clearColor(clear[0] * R.tint[0], clear[1] * R.tint[1], clear[2] * R.tint[2], 1); else gl.clearColor(0, 0, 0, 0);
        gl.stencilMask(0xff); gl.clearStencil(0);
        gl.clear(gl.COLOR_BUFFER_BIT | gl.STENCIL_BUFFER_BIT);
        clipBits = 0;
        for (const L of layers) {
          if (L.on === false) continue;
          const t = performance.now();
          // clip: true = nothing of this layer outside the map outline (street life, lights, history: edge.js bit 128)
          layerClip = L.clip ? clipBits : 0; R.stencilTest(0);
          try { L.draw(R, now); } catch (e) { console.error(L.name, e); }
          if (layerClip) { layerClip = 0; R.stencilTest(0); }
          FR.time("map:" + L.name, performance.now() - t);
        }
        stats.draws++;
      }
      stats.level = lastLevel; stats.tiles = cache.size; stats.mb = Math.round(bytes / 1048576); stats.quality = qLevel; stats.bs = +bs.toFixed(2);
      if (anim || decoded.length || decodedPre.length || wake <= now + 4) request();
      else if (wake < Infinity) { clearTimeout(wakeT); wakeT = setTimeout(request, wake - now - 4); }
    }
    let wakeT = 0;

    // ---- input (pointer events for mouse, pen and touch; wheel; Safari gesture*) ----------------------------------
    const pts = new Map();
    let lastType = "mouse", lastTypeAt = 0, drag = null, pinch = null, gestureAt = 0, gs = 1, tap = null, lastTap = null, dblDrag = null, two = null, pinchEnd = 0;
    const local = e => { const r = el.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
    const onWheel = e => {
      e.preventDefault();
      const [x, y] = local(e), dy = e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? innerHeight : 1);
      if (e.ctrlKey) { if (performance.now() - gestureAt > 500) zoomAt(Math.exp(-dy * (G.pinch_per_px ?? 0.012)), x, y, true); return; }
      const smooth = e.deltaMode === 0 && Math.abs(dy) < 50;   // trackpad two-finger scroll: many small steps, direct
      zoomAt(Math.exp(-dy / 100 * Math.log(G.wheel_per_100px ?? 1.6)), x, y, smooth);
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    // owner 2026-11-18: wheel / trackpad zoom must work almost everywhere, also over things on top of the map (labels,
    // district names, line badges, pins, buttons, boxes). Only exception: a panel that can still scroll in that
    // direction (a long card, the in-view list) scrolls itself; once it is at its end the map zooms again.
    // Pinch (ctrlKey wheel) always zooms the map, never the page.
    const canScroll = (t, dy) => {
      for (let n = t; n && n !== document.body && n !== document.documentElement; n = n.parentElement) {
        if (n.scrollHeight <= n.clientHeight + 1) continue;
        const oy = getComputedStyle(n).overflowY;
        if (oy !== "auto" && oy !== "scroll") continue;
        if (dy < 0 ? n.scrollTop > 0 : n.scrollTop + n.clientHeight < n.scrollHeight - 1) return true;
      }
      return false;
    };
    addEventListener("wheel", e => {
      const t = e.target;
      if (!t || el.contains(t) || e.defaultPrevented) return;
      if (!e.ctrlKey && (canScroll(t, e.deltaY) || (t.closest && t.closest("input, textarea, select")))) return;
      onWheel(e);
    }, { passive: false });
    el.addEventListener("gesturestart", e => { e.preventDefault(); gs = 1; gestureAt = performance.now(); });
    el.addEventListener("gesturechange", e => {
      e.preventDefault(); gestureAt = performance.now();
      if ([...pts.values()].some(p => p.type === "touch")) return;   // iOS touch pinch: pointer handler
      const [x, y] = local(e); zoomAt(e.scale / gs, x, y, true); gs = e.scale;
    });
    el.addEventListener("gestureend", e => e.preventDefault());
    const twoOf = () => { const [a, b] = [...pts.values()]; return { d: Math.max(1, Math.hypot(a.x - b.x, a.y - b.y)), x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }; };
    // owner 2026-11-19: a drag / pinch that starts on a map overlay (landmark label, district name, line badge) must pan /
    // zoom the map like anywhere else; a tap on it still opens its card (its own click). over = started on an overlay.
    const OVER = "#labels .lb, #distw .dc, .bd";
    let noClickTill = 0;
    const down = (e, over) => {
      if (e.button > 0) return;
      if (!over) try { cv.setPointerCapture(e.pointerId); } catch (x) { /* synthetic */ }
      lastType = e.pointerType; lastTypeAt = performance.now();
      const [x, y] = local(e), now = performance.now();
      pts.set(e.pointerId, { x, y, x0: x, y0: y, t0: now, type: e.pointerType, over });
      anim = null;   // a touch stops the spring (Google Maps)
      if (pts.size === 1) {
        drag = { last: [x, y], hist: [[now, x, y]], moved: false };
        tap = { x, y, t: now, type: e.pointerType };
        // touch: second tap down near the first one quickly = double-tap (+ drag = zoom)
        if (e.pointerType !== "mouse" && lastTap && now - lastTap.t < (G.dbl_tap_ms ?? 300) && Math.hypot(x - lastTap.x, y - lastTap.y) < (G.dbl_tap_px ?? 20))
          dblDrag = { x, y, y0: y, s0: s, m: toMap(x, y), moved: false };
        two = null;
      } else if (pts.size === 2) {
        drag = null; dblDrag = null; tap = null;
        const g = twoOf(); pinch = { d0: g.d, s0: s, m: toMap(g.x, g.y) };
        two = { t: now, moved: false };
      }
    };
    cv.addEventListener("pointerdown", e => down(e, false));
    addEventListener("pointerdown", e => { const t = e.target; if (t && t !== cv && t.closest && t.closest(OVER)) down(e, true); }, true);
    // after a drag that began on an overlay, its click must not open the card
    addEventListener("click", e => { if (performance.now() < noClickTill && e.target.closest && e.target.closest(OVER)) { e.stopPropagation(); e.preventDefault(); } }, true);
    addEventListener("pointermove", e => {
      const p = pts.get(e.pointerId); if (!p) return;
      const [x, y] = local(e);
      if (Math.hypot(x - p.x0, y - p.y0) > (G.tap_move_px ?? 12) && two) two.moved = true;
      p.x = x; p.y = y;
      if (dblDrag) {   // double-tap + drag: down = zoom in, up = out (around the tap)
        if (Math.abs(y - dblDrag.y0) > (G.click_px ?? 5)) dblDrag.moved = true;
        if (dblDrag.moved) { const z = clampS(dblDrag.s0 * (G.dbl_drag_per_50px ?? 1.2) ** ((y - dblDrag.y0) / 50));
          set(z, dblDrag.m[0] - (dblDrag.x - vw / 2) / z, dblDrag.m[1] - (dblDrag.y - vh / 2) / z); }
        return;
      }
      if (pts.size === 2 && pinch) {   // pinch + two-finger pan: the map point under the midpoint stays under it
        if (two && !two.moved) return;
        const g = twoOf(), z = Math.min(maxS(), Math.max(minS() * 0.9, pinch.s0 * g.d / pinch.d0));
        set(z, pinch.m[0] - (g.x - vw / 2) / z, pinch.m[1] - (g.y - vh / 2) / z, true);
        return;
      }
      if (!drag || pts.size !== 1 || performance.now() - pinchEnd < 250) return;
      const dx = x - drag.last[0], dy = y - drag.last[1];
      if (!drag.moved && Math.hypot(x - p.x0, y - p.y0) <= (G.click_px ?? 5)) return;
      drag.moved = true; drag.last = [x, y];
      const now = performance.now(); drag.hist.push([now, x, y]);
      while (drag.hist.length > 2 && now - drag.hist[0][0] > (G.flick_window_ms ?? 100)) drag.hist.shift();
      moveBy(-dx, -dy, true);
    });
    function up(e) {
      const p = pts.get(e.pointerId); if (!p) return;
      pts.delete(e.pointerId);
      const now = performance.now(), [x, y] = local(e);
      if (pinch && pts.size < 2) {
        pinch = null; pinchEnd = now;
        if (two && !two.moved && now - two.t < (G.two_finger_tap_ms ?? 300) && e.type === "pointerup") { const g = [(p.x + ([...pts.values()][0] || p).x) / 2, (p.y + ([...pts.values()][0] || p).y) / 2]; zoomAt(1 / (G.zoom_per_click ?? 2), g[0], g[1], false); }
        else settle();
        two = null; drag = null; tap = null;
        if (pts.size === 1) { const q = [...pts.values()][0]; drag = { last: [q.x, q.y], hist: [[now, q.x, q.y]], moved: true }; }
        return;
      }
      if (pts.size) return;
      if (dblDrag) {
        const d = dblDrag; dblDrag = null; lastTap = null;
        if (!d.moved && e.type === "pointerup") zoomAt(G.zoom_per_click ?? 2, d.x, d.y, false);   // double tap
        else settle();
        drag = null; tap = null; return;
      }
      const t = tap; tap = null;
      if (p.over && drag && drag.moved) noClickTill = now + 400;
      if (t && !p.over && e.type === "pointerup" && (!drag || !drag.moved) && now - t.t < (G.click_ms ?? 300)) {
        emit("click", { x, y, quick: true, pointerType: t.type, shift: e.shiftKey });
        lastTap = t.type !== "mouse" ? { x, y, t: now } : null;
      }
      if (drag && drag.moved) {   // flick: OSD's gentle inertia (momentum x speed, spring)
        const h = drag.hist, a = h[0], b = h[h.length - 1], dt = Math.max(16, b[0] - a[0]);   // >= 1 frame: no absurd speed from bunched events
        const vx = (b[1] - a[1]) / dt * 1000, vy = (b[2] - a[2]) / dt * 1000, sp = Math.hypot(vx, vy);
        if (now - b[0] < 60 && sp >= (G.flick_min_speed ?? 120)) moveBy(-vx * (G.flick_momentum ?? 0.2), -vy * (G.flick_momentum ?? 0.2), false);
      }
      drag = null;
    }
    addEventListener("pointerup", up); addEventListener("pointercancel", up);   // window: also pointers that began on an overlay
    cv.addEventListener("dblclick", e => {   // mouse double-click = zoom in at the pointer, shift = out (touch: pointer handler)
      if (lastType !== "mouse" && performance.now() - lastTypeAt < 1500) return;
      const [x, y] = local(e); zoomAt(e.shiftKey ? 1 / (G.zoom_per_click ?? 2) : G.zoom_per_click ?? 2, x, y, false);
    });
    cv.addEventListener("contextmenu", e => { if (pts.size) e.preventDefault(); });
    addEventListener("resize", resize); addEventListener("pageshow", resize);   // #29 fix: back from the bfcache = maybe new size
    if (window.visualViewport) visualViewport.addEventListener("resize", resize);

    // ---- context loss -----------------------------------------------------------------------------------------------
    const restores = [];
    // #phone-first: iOS / Android may drop the context (low memory, app in background) and sometimes never give it back:
    // still lost after render.context_reload_s while the page is visible -> reload once (sessionStorage guard: no loop)
    let lostT = 0;
    const giveUp = () => {
      if (!lost || document.hidden) return;
      try { const k = "tf_ctx_reload", t = +sessionStorage.getItem(k) || 0; if (Date.now() - t < 60000) return; sessionStorage.setItem(k, Date.now()); } catch (e) { return; }
      location.reload();
    };
    const armGiveUp = () => { clearTimeout(lostT); if (lost && RC.context_reload_s) lostT = setTimeout(giveUp, RC.context_reload_s * 1000); };
    document.addEventListener("visibilitychange", () => { if (!document.hidden) armGiveUp(); });
    cv.addEventListener("webglcontextlost", e => { e.preventDefault(); lost = true; armGiveUp(); });
    cv.addEventListener("webglcontextrestored", () => {
      clearTimeout(lostT); gen++;
      for (const d of decoded.concat(decodedPre)) for (const q of d.parts) if (q.bm.close) q.bm.close();
      lost = false; texGen++; P = {}; progGen++; cache.clear(); bytes = 0; decoded.length = 0; decodedPre.length = 0; queued.clear(); auxDecoded.length = 0; auxQueued.clear(); auxGen++; setup();
      for (const f of restores) { try { f(); } catch (e) { console.error(e); } }
      mark();
    });

    resize();
    const api = {
      W, H, canvas: cv, el, R, stats, on, off, request, mark, redraw, add, remove,
      // #33 things street life hides behind that are not in its mask (tower sprites, web/towers.js): {t: 1-byte alpha
      // texture, box: [x0, y0, w, h] map px}; shared by every sub (life of any district reads them)
      occluders: new Set(),
      get gl() { return gl; },
      get s() { return s; }, get cx() { return cx; }, get cy() { return cy; }, get vw() { return vw; }, get vh() { return vh; },
      get bs() { return bs; }, get dpr() { return dpr; }, get quality() { return qLevel; }, get qstep() { return QS[qLevel]; },
      get moving() { return !!anim || performance.now() - lastMove < 120; }, get animating() { return !!anim; },
      homeS, minS, maxS, toMap, toScreen, target, set, animTo, zoomAt, moveBy, settle, constrain,
      home(immediate) { if (immediate) set(homeS(), BX0 + W / 2, BY0 + H / 2); else animTo(homeS(), BX0 + W / 2, BY0 + H / 2); },
      box: [BX0, BY0, BX0 + W, BY0 + H],   // #24 content box (map px)
      // first view: only this level (prefetched by TF in <head>); base = always kept (drawn under holes)
      pin(l, base) { pin = l; pinBase = base ?? pinBase; mark(); },
      unpin(blend) { pin = null; blendMs = blend || 0; mark(); },
      wholeLevel: WL,   // the whole-map copy's level (null = off)
      get fullyLoaded() { return complete && !decoded.length; },
      // QA (pipeline/qa_prefetch.py): grid tiles of the view that draw no tile at any level now (empty paper)
      blank() {
        const l = levelFor(s * bs), r = range(l), lv = underLevels(l);
        let n = 0;
        for (let y = r.c; y <= r.d; y++) for (let x = r.a; x <= r.b; x++)
          if (has(l, x, y) && !cache.has(`${l}/${x}_${y}`) && !lv.some(fl => cache.has(`${fl}/${x >> (l - fl)}_${y >> (l - fl)}`))) n++;
        return n;
      },
      onRestore(f) { restores.push(f); },
      // #19 tile look (L.aux = its tile set {base, fmt, q}): setLook(L) compiles it once (null = none); useLook(on) draws with it
      // + fetches the aux tiles of the view (off: aux textures freed, plain tiles again). auxReady = every drawn tile has its aux.
      setLook(L) {
        if (L === look) return;
        if (auxOn) { auxOn = false; auxFree(); }
        look = L; AUX = L && L.aux || null; P.t = null; if (L) makeLook(); mark();
      },
      get look() { return look; },
      useLook(on) { on = !!(on && AUX && look); if (on === auxOn) return; auxOn = on; if (!on) auxFree(); else auxMissing = auxMissingC = 1; redraw(); },
      get lookOn() { return auxOn; },
      // #19 sunset prefetch: URLs of the look tiles for the tiles drawn now at the wanted level (with a look tile set lk),
      // nearest the screen centre first
      // #32 + the view's fallback level and the whole-map copy (look tiles too), those first (they show first on the tap);
      // coarse = only those (phones: a few small files)
      // #32 skyline: v = {s, cx, cy} = another view (the start view the tap glides to; this screen size) instead of now
      lookUrls(lk, coarse, v) {
        const out = [], V = v || { s, cx, cy }, l = v ? levelFor(v.s * full) : lastLevel, LL = lookLevels(l);   // full = the backing scale at rest
        const rv = (al, m) => {   // = range(al, m) for the view V (range itself reads the current view: the day loader's, untouched)
          const f = 2 ** (MAXL - al), lw = Math.ceil(PW / f), lh = Math.ceil(PH / f), mm = m / V.s;
          const x0 = V.cx - POX - vw / 2 / V.s - mm, x1 = V.cx - POX + vw / 2 / V.s + mm, y0 = V.cy - POY - vh / 2 / V.s - mm, y1 = V.cy - POY + vh / 2 / V.s + mm;
          return { a: Math.max(0, Math.floor(x0 / f / TS)), b: Math.min(Math.ceil(lw / TS) - 1, Math.floor(x1 / f / TS)),
                   c: Math.max(0, Math.floor(y0 / f / TS)), d: Math.min(Math.ceil(lh / TS) - 1, Math.floor(y1 / f / TS)) };
        };
        for (const al of LL.lvs) { if (coarse && al === l) continue;
          const ra = rv(al, al === WL ? 1e9 : 0), f = 2 ** (MAXL - al);
          for (let y = ra.c; y <= ra.d; y++) for (let x = ra.a; x <= ra.b; x++) if (has(al, x, y)) {
            const dx = (x + 0.5) * TS * f - V.cx + POX, dy = (y + 0.5) * TS * f - V.cy + POY;
            out.push([al === l ? 1 : 0, dx * dx + dy * dy, `${lk.base}${al}/${Math.floor(x / FSPLIT)}_${Math.floor(y / FSPLIT)}.${lk.fmt || FMT}${lk.q || ""}`]);   // city: one file per FSPLIT^2 grid tiles
          } }
        return [...new Set(out.sort((a, b) => a[0] - b[0] || a[1] - b[1]).map(o => o[2]))];
      },
      get auxReady() { return auxOn && complete && !decoded.length && auxMissing === 0 && !auxDecoded.length; },
      // #32 the coarse look levels (whole-map copy + the view's fallback level: map + look tiles) are all in: a strict look
      // shows a softer sunset everywhere (never a day tile) while the sharp tiles load (sharp day tiles still loading too)
      get auxCoarseReady() { return auxOn && auxMissingC === 0; },
      auxDbg: () => ({   // QA: look tile loading state
        missing: auxMissing, coarse: auxMissingC, coarseDay: auxMissingCD, loading: auxLoading.size, decoded: auxDecoded.length, failed: auxFailed.size, budget: Math.round(budget / 1048576) }),
      compile: (vs, fs, names) => compile(vs, fs, names), VQ,
      // fn(now) runs once at the start of the next map frame, before the view is drawn (camera flights: same frame)
      next(fn) { pre.add(fn); request(); }, cancelNext(fn) { pre.delete(fn); },
      level: () => levelFor(s * bs), MAXL,
      frameMs: () => performance.now() - frameT0,   // ms this map frame has used so far (a heavy layer step can wait a frame)
    };
    // #24 city mode: a district's overlay (life, light, towers, lines) works in its own mosaic px. sub(dx, dy, w, h) = the
    // same map API seen from there (its px + (dx, dy) = map px): view, xf, toScreen, set, ..., layers and the drawing kit
    // are shifted, so the overlay code stays as it was. destroy() takes its layers out again.
    api.sub = (dx, dy, w, h) => {
      const fo = [BX0 - dx, BY0 - dy], sh = b => [b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy];
      let vSrc = null, xSrc = null, xS = null;
      const view = {};
      const sview = v => { const c = Object.assign({}, v); c.mx0 = v.mx0 - dx; c.my0 = v.my0 - dy; c.cx = v.cx - dx; c.cy = v.cy - dy; return c; };
      const RS = Object.create(R, {
        view: { get() { if (vSrc !== R.xf) { vSrc = R.xf; Object.assign(view, sview(R.view)); } return view; } },
        xf: { get() { if (xSrc !== R.xf) { const x = xSrc = R.xf; xS = [x[0], x[1], x[2] + dx * x[0], x[3] + dy * x[1]]; } return xS; } },
        W: { value: w }, H: { value: h },
      });
      RS.image = (pic, box, opt = {}) => R.image(pic, opt.dev ? box : sh(box), opt);
      RS.fill = (box, c, opt = {}) => R.fill(opt.dev ? box : sh(box), c, opt);
      RS.sprites = (b, atlas, g, opt = {}) => R.sprites(b, atlas, g, { ...opt, fo });
      RS.stencilMask = (chunks, bit, g) => R.stencilMask(chunks, bit, g, RS.xf);
      RS.quadState = (xf, opt = {}) => R.quadState(xf, { ...opt, fo: opt.fo || fo });
      RS.quads = (groups, opt = {}) => R.quads(groups, { ...opt, xf: RS.xf, fo });
      const wraps = new Map(), ons = [];
      const m = Object.create(api, {
        W: { value: w }, H: { value: h }, R: { value: RS }, box: { value: [BX0 - dx, BY0 - dy, BX0 + W - dx, BY0 + H - dy] },
        cx: { get: () => cx - dx }, cy: { get: () => cy - dy },
      });
      Object.assign(m, {
        toMap: (x, y) => { const p = toMap(x, y); return [p[0] - dx, p[1] - dy]; },
        toScreen: (mx, my) => toScreen(mx + dx, my + dy),
        target: () => { const t = target(); return { s: t.s, cx: t.cx - dx, cy: t.cy - dy }; },
        set: (sv, x, y, free) => set(sv, x + dx, y + dy, free),
        animTo: (s1, x1, y1, a) => animTo(s1, x1 + dx, y1 + dy, a),
        constrain: (sv, x, y) => { const c = constrain(sv, x + dx, y + dy); return [c[0] - dx, c[1] - dy]; },
        on: (n, f) => { const g = n === "change" ? v => f(sview(v)) : f; ons.push([n, g]); on(n, g); },
        add: L => {
          const w2 = { z: L.z, name: L.name, clip: L.clip, get on() { return L.on; }, draw: (_, now) => L.draw(RS, now),
                       update: L.update ? now => L.update(now, RS) : undefined };
          wraps.set(L, w2); add(w2); return L;
        },
        remove: L => { const w2 = wraps.get(L); if (w2) { wraps.delete(L); remove(w2); } },
        destroy: () => { for (const w2 of wraps.values()) remove(w2); wraps.clear(); for (const [n, g] of ons) off(n, g); ons.length = 0; },
        offset: [dx, dy],
      });
      return m;
    };
    return api;
  }
  return { create };
})();
