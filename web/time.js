// #19 night (owner 2026-11-16, DECISIONS T40): the "night" button. Drawn in the map's one GL canvas (web/map.js look).
// Data: tiles/<d>_aux/ (pipeline/19_aux.py): an aux tile per colour tile (normal, height, class, window / lamp light) +
// heights.png (top-down building heights, for the painted-shadow unbake) + aux.json (settings: config time.runtime).
//   Tile look (map.setLook / map.useLook): the tile shader reads colour + aux -> night (look: time.toggles.night.look).
//   The render sun's shadow mask = a "horizon height" texture over the height grid: one GPU pass per grid level + view
//   part (the part is padded, so panning reuses it). Overlays (life, lines, background) follow via R.tint, tower
//   overlays get lit windows (quad shader mode 6), tower tops blink red.
// Everything (aux tiles, height textures) exists only while the look is on; index.html drives the fade (apply(k)).
"use strict";
window.TinyTime = (() => {
  const RAD = Math.PI / 180;
  const hex = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16) / 255);
  const mix3 = (a, b, t) => a.map((v, i) => v + (b[i] - v) * t);
  const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
  const smooth = (a, b, x) => { const t = clamp((x - a) / (b - a), 0, 1); return t * t * (3 - 2 * t); };
  const dir = (az, el) => [Math.sin(az * RAD) * Math.cos(el * RAD), Math.cos(az * RAD) * Math.cos(el * RAD), Math.sin(el * RAD)];

  const VFULL = `#version 300 es
void main() { vec2 p = vec2(float((gl_VertexID << 1) & 2), float(gl_VertexID & 2)); gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0); }`;
  // horizon height over the height grid for one sun (R8, m / 255)
  const FHOR = `#version 300 es
precision highp float;
uniform sampler2D u_h; uniform vec2 u_gpx; uniform vec2 u_dir; uniform float u_rise; uniform float u_step; uniform int u_n;
out vec4 o;
void main() {
  vec2 p = gl_FragCoord.xy; float best = 0.0;
  for (int i = 1; i <= 512; i++) {
    if (i > u_n) break;
    float d = float(i) * u_step; vec2 q = p + u_dir * d;
    if (q.x < 0.0 || q.y < 0.0 || q.x > u_gpx.x || q.y > u_gpx.y) break;
    best = max(best, texture(u_h, q / u_gpx).r * 255.0 - d * u_rise);
  }
  o = vec4(best / 255.0, 0.0, 0.0, 1.0);
}`;
  // height grid level k + 1 = max of 2 x 2 cells of level k (coarse shadows never lose a tower)
  const FMAX = `#version 300 es
precision highp float;
uniform sampler2D u_h; out vec4 o;
void main() {
  ivec2 p = ivec2(gl_FragCoord.xy) * 2, m = textureSize(u_h, 0) - 1;
  float a = max(max(texelFetch(u_h, min(p, m), 0).r, texelFetch(u_h, min(p + ivec2(1, 0), m), 0).r),
                max(texelFetch(u_h, min(p + ivec2(0, 1), m), 0).r, texelFetch(u_h, min(p + ivec2(1, 1), m), 0).r));
  o = vec4(a, 0.0, 0.0, 1.0);
}`;
  // the tile look (map.js draws every tile with it: u_t colour, u_aux light data, u_lv = level f, full, sDev, steps)
  const FLOOK = `#version 300 es
precision highp float; precision highp int;
in vec2 v_uv; in vec2 v_m;
uniform sampler2D u_t; uniform sampler2D u_aux; uniform sampler2D u_hn; uniform sampler2D u_ho;
uniform vec4 u_fade; uniform float u_a; uniform vec4 u_lv;
uniform vec4 u_g0; uniform vec4 u_g1; uniform vec2 u_gpx;
uniform vec3 u_sn; uniform vec3 u_so;
uniform vec4 u_day; uniform vec4 u_sh; uniform vec3 u_cool; uniform vec3 u_warm; uniform float u_warmA; uniform vec3 u_grade;
uniform float u_night; uniform vec4 u_n0; uniform vec3 u_mo; uniform vec3 u_nt; uniform vec4 u_win; uniform vec4 u_n1; uniform vec3 u_wc;
uniform float u_eref;
uniform float u_dbg; uniform float u_str; uniform float u_nsoft; uniform vec3 u_gl; uniform vec3 u_gs; uniform vec2 u_ga;
out vec4 o;
const vec3 LUM = vec3(0.2126, 0.7152, 0.0722);
const vec3 WARM = vec3(1.0, 0.812, 0.439);
const vec3 COOLW = vec3(0.812, 0.886, 1.0);
const vec3 LAMP = vec3(1.0, 0.702, 0.353);
float hash(vec2 p) { vec3 q = fract(vec3(p.xyx) * 0.1031); q += dot(q, q.yzx + 33.33); return fract((q.x + q.y) * q.z); }
vec3 octd(vec2 e) {
  e = e * 2.0 - 1.0; vec3 n = vec3(e, 1.0 - abs(e.x) - abs(e.y));
  if (n.z < 0.0) n.xy = (1.0 - abs(n.yx)) * vec2(n.x >= 0.0 ? 1.0 : -1.0, n.y >= 0.0 ? 1.0 : -1.0);
  return normalize(n);
}
void main() {
  ivec2 ts = textureSize(u_aux, 0);
  ivec2 ti = clamp(ivec2(v_uv * vec2(ts)), ivec2(0), ts - 1);
  vec4 c = texelFetch(u_t, ti, 0), ax = texelFetch(u_aux, ti, 0);
  int A = int(ax.a * 255.0 + 0.5), cls = A & 7, L = A >> 3;
  vec3 n = octd(ax.rg); float h = ax.b * 255.0, f = u_lv.x;
  vec2 mp = (floor(v_m / f) + 0.5) * f;
  bool bld = cls == 5 || cls == 6;
  float isRoad = float(cls == 1), isWalk = float(cls == 2), isGreen = float(cls == 3), isWater = float(cls == 4), isTree = float(cls == 7);
  vec3 col = c.rgb;
  vec4 P4 = vec4(mp, h, 1.0);
  vec2 g = vec2(dot(u_g0, P4), dot(u_g1, P4));
  if (cls == 6) g += vec2(n.x, -n.y) * u_day.w;
  vec2 guv = g / u_gpx;
  float lo = max(dot(n, u_so), 0.0);
  float so = step(h + u_sh.x, texture(u_ho, guv).r * 255.0);
  float dold = lo * (1.0 - so);
  if (u_day.x > 0.5) {   // sun relight + cast shadows (+ unbake of the painted ones)
    float ln = max(dot(n, u_sn), 0.0) * step(0.0, u_sn.z);
    float sn = u_day.y > 0.5 ? step(h + u_sh.x, texture(u_hn, guv).r * 255.0) : so;
    float dnew = ln * (1.0 - sn);
    col *= clamp((1.0 + u_day.z * dnew) / (1.0 + u_day.z * dold), u_sh.y, u_sh.z);
    col *= pow(u_cool / dot(u_cool, LUM), vec3(clamp(dold - dnew, -1.0, 1.0) * u_sh.w));
    col *= mix(vec3(1.0), u_warm / dot(u_warm, LUM), u_warmA * dnew);
    // golden hour (u_ga: strength by sun elevation): px the low sun reaches (not in cast shadow, facing it even a little)
    // go warm, the long shadows go cool - reads at default zoom because low-sun shadows are long
    float sl = (1.0 - sn) * smoothstep(0.0, 0.1, ln);
    col *= mix(vec3(1.0), u_gl, u_ga.x * sl) * mix(vec3(1.0), u_gs, u_ga.y * (1.0 - sl));
    col *= u_grade;
    if (u_dbg > 0.5) col = mix(vec3(dot(c.rgb, LUM)), vec3(sn, 0.2, so), 0.6);
  }
  if (u_night > 0.0) {   // u_nsoft: darkening kept (zoomed in the night is softened toward dusk); lights stay full
    float nd = u_night * u_nsoft;
    vec3 c0 = col / (1.0 + u_n0.w * (clamp(dold / 0.8, 0.0, 1.0) - 0.5));
    c0 = mix(c0, vec3(dot(c0, LUM)), u_n0.z);
    vec3 nc = c0 * u_nt * (u_n0.x + u_n0.y * max(dot(n, u_mo), 0.0));
    nc = nc * (1.0 - u_n1.w * isWater) + isWater * u_wc;
    col = mix(col, nc, nd);
    vec3 add = LAMP * u_n1.y * (isRoad + 0.4 * isWalk) + LAMP * u_n1.z * isWater * step(0.82, hash(floor(mp / vec2(5.0, 1.0))));
    float far = 1.0 + (u_n1.x - 1.0) * clamp(u_lv.w / 2.0, 0.0, 1.0);
    if (u_lv.y > 0.5) {
      if (L >= 1 && L <= 15) {
        float rk = float(L - 1) / 15.0;
        if (rk < u_win.x) col = mix(col, rk < u_win.x * u_win.y ? COOLW : WARM, u_night);
      } else if (L >= 16) add += LAMP * u_win.w * 0.4 * pow(float(L - 16) / 15.0, 1.6) * (bld ? 0.3 : 1.0);
    } else {
      float e = pow(float(L) / 31.0, 2.0);
      add += WARM * e * far * 0.35 * (u_win.z * u_win.x / u_eref + 0.25 * u_win.w);
    }
    col += add * u_night;
  }
  col = mix(c.rgb, col, u_str);
  float a = u_a;
  if (u_fade.z > 0.0) { vec2 e = clamp(min(v_m, u_fade.xy - v_m) * u_fade.z, 0.0, 1.0); a *= e.x * e.y; }
  o = vec4(clamp(col, 0.0, 1.0) * c.a, c.a) * a;
}`;
  const NAMES = ["u_hn", "u_ho", "u_g0", "u_g1", "u_gpx", "u_sn", "u_so", "u_day", "u_sh", "u_cool", "u_warm", "u_warmA", "u_grade",
    "u_night", "u_n0", "u_mo", "u_nt", "u_win", "u_n1", "u_wc", "u_eref", "u_dbg", "u_str", "u_nsoft", "u_gl", "u_gs", "u_ga"];

  // o: { base (tiles/<d>_aux), q (cache key), cfg (config time.toggles.night) }
  async function init(map, o) {
    const C = o.cfg || {};
    const D = await (await fetch(`${o.base}/aux.json${o.q}`)).json();
    const RT = D.runtime, GR = D.grid, SH = RT.shadow, RS = D.render_sun, N = RT.looks[C.look] || RT.looks.d2;
    const AS = C.shadow || {}, ZS = C.zoom_soft || {}, TN = C.tower_night || {};
    const dist = D.district;

    // --- GL resources: programs once; textures only while the look is on --------------------------------------------
    let G = null, prog = null, prepP = null, wantGL = false;
    const makeProgs = () => { prog = { vao: map.gl.createVertexArray(),
      hor: map.compile(VFULL, FHOR, ["u_h", "u_gpx", "u_dir", "u_rise", "u_step", "u_n"]), max: map.compile(VFULL, FMAX, ["u_h"]) }; };
    makeProgs();
    const r8 = (w, h, src, filt) => {
      const gl = map.gl, t = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, t);
      for (const [p, v] of [[gl.TEXTURE_MIN_FILTER, filt], [gl.TEXTURE_MAG_FILTER, filt], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]])
        gl.texParameteri(gl.TEXTURE_2D, p, v);
      if (src) gl.texImage2D(gl.TEXTURE_2D, 0, gl.R8, gl.RED, gl.UNSIGNED_BYTE, src);
      else gl.texImage2D(gl.TEXTURE_2D, 0, gl.R8, w, h, 0, gl.RED, gl.UNSIGNED_BYTE, null);
      return t;
    };
    const fbo = t => { const gl = map.gl, f = gl.createFramebuffer(); gl.bindFramebuffer(gl.FRAMEBUFFER, f);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, t, 0); gl.bindFramebuffer(gl.FRAMEBUFFER, null); return f; };
    function makeGL(bm) {   // heights level 0 (+ max levels 1..max_level), the horizon target made per level on demand
      const gl = map.gl, lv = [{ w: GR.w, h: GR.h, t: r8(0, 0, bm, gl.LINEAR) }];
      for (let k = 1; k <= (AS.max_level ?? 3); k++) {
        const pr = lv[k - 1], w = Math.ceil(pr.w / 2), h = Math.ceil(pr.h / 2), t = r8(w, h, null, gl.LINEAR), f = fbo(t);
        gl.bindFramebuffer(gl.FRAMEBUFFER, f); gl.viewport(0, 0, w, h); gl.disable(gl.BLEND);
        gl.useProgram(prog.max.p); gl.bindVertexArray(prog.vao);
        gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, pr.t); gl.uniform1i(prog.max.u_h, 0);
        gl.drawArrays(gl.TRIANGLES, 0, 3);
        gl.bindFramebuffer(gl.FRAMEBUFFER, null); gl.deleteFramebuffer(f); gl.enable(gl.BLEND);
        lv.push({ w, h, t });
      }
      G = { lv, k: -1, ho: null, fo: null, rect: null };
    }
    function freeTargets() { const gl = map.gl; if (G.ho) gl.deleteTexture(G.ho); if (G.fo) gl.deleteFramebuffer(G.fo); G.ho = G.fo = null; G.k = -1; G.rect = null; }
    function release() { if (!G) return; freeTargets(); for (const l of G.lv) map.gl.deleteTexture(l.t); G = null; }
    function prepare() {   // heights.png -> GPU (browser cache after the first time)
      if (G) return Promise.resolve(G);
      if (!prepP) prepP = fetch(`${o.base}/heights.png${o.q}`).then(r => r.blob())
        .then(b => createImageBitmap(b, { premultiplyAlpha: "none", colorSpaceConversion: "none" }))
        .then(bm => { if (wantGL && !G) makeGL(bm); if (bm.close) bm.close(); prepP = null; map.redraw(); return G; })
        .catch(e => { prepP = null; console.warn("night: no heights", e); return null; });
      return prepP;
    }

    // grid level for the zoom: coarser cells while one cell is smaller than shadow.cell_dev_px device px
    function levelFor(v) {
      const cellDev = v.sDev * GR.cell_m * (D.screen_up_px_per_m || 2.5);
      let k = 0; while (k < G.lv.length - 1 && cellDev * 2 ** (k + 1) <= (AS.cell_dev_px ?? 2)) k++;
      return k;
    }
    function rectFor(v, k, grow) {   // level-k grid px the screen can show (+ pad, + grow x its size on each side)
      const x0 = v.mx0, y0 = v.my0, x1 = x0 + v.cw / v.sDev, y1 = y0 + v.ch / v.sDev, g0 = GR.to_cell[0], g1 = GR.to_cell[1];
      let a = Infinity, b = Infinity, c = -Infinity, d = -Infinity;
      for (const x of [x0, x1]) for (const y of [y0, y1]) for (const h of [0, 255]) {
        const gx = g0[0] * x + g0[1] * y + g0[2] * h + g0[3], gy = g1[0] * x + g1[1] * y + g1[2] * h + g1[3];
        a = Math.min(a, gx); b = Math.min(b, gy); c = Math.max(c, gx); d = Math.max(d, gy);
      }
      const ex = (c - a) * grow, ey = (d - b) * grow;
      const pad = 4 + SH.wall_push_m / GR.cell_m, f = 2 ** k, L = G.lv[k];
      const rx = clamp(Math.floor((a - ex - pad) / f), 0, L.w), ry = clamp(Math.floor((b - ey - pad) / f), 0, L.h);
      return [rx, ry, clamp(Math.ceil((c + ex + pad) / f), 0, L.w) - rx, clamp(Math.ceil((d + ey + pad) / f), 0, L.h) - ry];
    }
    const inside = (r, q) => r && q[0] >= r[0] && q[1] >= r[1] && q[0] + q[2] <= r[0] + r[2] && q[1] + q[3] <= r[1] + r[3];
    function horizon(fb, sun, k, rect) {   // one pass over a part of the level-k height grid
      const gl = map.gl, L = G.lv[k], cell = GR.cell_m * 2 ** k, el = Math.max(sun.el, 0.5);
      const maxCells = Math.min(SH.max_m, 255 / Math.tan(el * RAD)) / cell;
      const n = SH.steps, step = Math.max(1, maxCells / n);
      gl.bindFramebuffer(gl.FRAMEBUFFER, fb); gl.viewport(0, 0, L.w, L.h); gl.disable(gl.BLEND);
      gl.enable(gl.SCISSOR_TEST); gl.scissor(rect[0], rect[1], Math.max(1, rect[2]), Math.max(1, rect[3]));
      gl.useProgram(prog.hor.p); gl.bindVertexArray(prog.vao);
      gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, L.t); gl.uniform1i(prog.hor.u_h, 0);
      gl.uniform2f(prog.hor.u_gpx, L.w, L.h);
      gl.uniform2f(prog.hor.u_dir, Math.sin(sun.az * RAD), -Math.cos(sun.az * RAD));
      gl.uniform1f(prog.hor.u_rise, cell * Math.tan(el * RAD)); gl.uniform1f(prog.hor.u_step, step); gl.uniform1i(prog.hor.u_n, Math.ceil(Math.min(maxCells, n * step) / step));
      gl.drawArrays(gl.TRIANGLES, 0, 3);
      gl.disable(gl.SCISSOR_TEST);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null); gl.enable(gl.BLEND);
    }

    // --- look values (strength k: 0 = plain map, 1 = full night) -------------------------------------------------------
    let k = 0, U = null;
    const towerNight = () => {   // window cell in map px (bay x storey), doubled while under min_dev_px device px (no shimmer)
      const up = D.screen_up_px_per_m || 2.5, wc = hex(TN.warm), cc = hex(TN.cool);
      return (gl, Pq) => {
        const sDev = map.R.view.sDev || 1; let cx = TN.cell_m[0] * up, cy = TN.cell_m[1] * up;
        while (cy * sDev < (TN.min_dev_px || 2)) { cx *= 2; cy *= 2; }
        gl.uniform4f(Pq.u_c, wc[0], wc[1], wc[2], TN.strength * k);
        gl.uniform4f(Pq.u_c2, cc[0], cc[1], cc[2], TN.lift * k);
        gl.uniform4f(Pq.u_g, cx, cy, TN.lit_share, TN.cool_share);
        gl.uniform4f(Pq.u_hp, TN.window[0], TN.window[1], TN.glass_lum[0], TN.glass_lum[1]);
      };
    };
    const tn = TN.cell_m ? towerNight() : null, uiTint = hex(N.ui_tint);
    function compute() {
      U = {
        u_g0: GR.to_cell[0], u_g1: GR.to_cell[1], u_gpx: [GR.w, GR.h],
        u_sn: dir(RS.az, RS.el), u_so: dir(RS.az, RS.el),
        u_day: [0, 0, SH.gain, SH.wall_push_m / GR.cell_m], u_sh: [SH.bias_m, SH.ratio_min, SH.ratio_max, SH.cool_a],
        u_cool: hex(SH.cool), u_warm: [1, 1, 1], u_warmA: 0, u_grade: [1, 1, 1],
        u_night: 1, u_n0: [N.amb, N.moon, N.desat, N.unbake], u_mo: dir(N.moon_az, N.moon_el), u_nt: hex(N.tint),
        u_win: [N.win_share, N.win_cool_share, N.win_glow, N.lamp], u_n1: [N.far_gain, N.street_lift || 0, N.water_sheen || 0, N.water_keep],
        u_wc: N.water, u_eref: D.glow_ref_share, u_dbg: 0, u_str: k, u_gl: [1, 1, 1], u_gs: [1, 1, 1], u_ga: [0, 0],
      };
    }
    // zoomed in the night is softened toward dusk (owner: night good zoomed out, too dark zoomed in): darkening x keep
    const soft = () => 1 - (1 - (ZS.keep ?? 1)) * smooth(ZS.from_css_px ?? 1, ZS.to_css_px ?? 2, map.s);
    const set = (gl, Up, n, v) => { const l = Up[n]; if (l == null) return;
      if (typeof v === "number") gl.uniform1f(l, v); else if (v.length === 2) gl.uniform2fv(l, v); else if (v.length === 3) gl.uniform3fv(l, v); else gl.uniform4fv(l, v); };
    const LOOK = { fs: FLOOK, names: NAMES, aux: { base: `${o.base}/${dist}_aux_files/`, fmt: "webp" },
      fallback: () => mix3([1, 1, 1], uiTint, k),   // a tile whose aux is not in yet: flat night tint (never a bright day tile)
      bind(gl, Up) {
        for (const n in U) set(gl, Up, n, U[n]);
        gl.uniform1f(Up.u_nsoft, soft());
        const ok = G && G.ho;
        gl.activeTexture(gl.TEXTURE2); gl.bindTexture(gl.TEXTURE_2D, ok ? G.ho : null); gl.uniform1i(Up.u_hn, 2);
        gl.activeTexture(gl.TEXTURE3); gl.bindTexture(gl.TEXTURE_2D, ok ? G.ho : null); gl.uniform1i(Up.u_ho, 3);
        gl.activeTexture(gl.TEXTURE0);
      } };

    // render-sun shadow pass before the tiles: when the grid level changes or the view leaves the (padded) part done
    map.add({ z: 9.9, name: "time-shadow", draw(R) {
      if (!G || !map.lookOn || map.look !== LOOK) return;
      const gl = map.gl, v = R.view, lv = levelFor(v);
      if (lv !== G.k) { freeTargets(); const L = G.lv[lv]; G.k = lv; G.ho = r8(L.w, L.h, null, gl.NEAREST); G.fo = fbo(G.ho); }
      if (!inside(G.rect, rectFor(v, lv, 0))) { G.rect = rectFor(v, lv, AS.grow ?? 0.5); horizon(G.fo, RS, lv, G.rect); }
      gl.viewport(0, 0, v.cw, v.ch);
    } });

    // mast lights (tower tops) blink at night
    const M = RT.mast, red = hex(M.hex).map(v => Math.round(v * 255)), dots = map.R.makeBatch();
    const lit = () => map.lookOn && map.look === LOOK && k > 0.5;
    map.add({ z: 26, name: "time-mast",
      update(now) { if (!lit()) return false; const ph = now % M.period_ms, on_ = ph < M.on_ms;
        if (on_ !== this.on) { this.on = on_; map.redraw(); } return now - ph + (on_ ? M.on_ms : M.period_ms); },
      draw(R, now) {
        if (!lit() || now % M.period_ms >= M.on_ms) return;
        dots.clear(); const v = R.view, kk = v.sDev, s = Math.max(1, Math.round(Math.max(M.css_px * v.bs, M.map_px * kk)));
        for (const [mx, my] of D.lights) {
          const x = Math.round((mx + 0.5 - v.mx0) * kk - s / 2), y = Math.round((my - v.my0) * kk - s);
          dots.push(0, 0, x - s, y - s, 3 * s, 3 * s, 0, 0, 0, 1, [...red, 89]); dots.push(0, 0, x, y, s, s, 0, 0, 0, 1, [...red, 255]);
        }
        const t = R.tint; R.tint = [1, 1, 1]; R.sprites(dots, null, [0, 0, 1, 1]); R.tint = t;
      } });
    map.onRestore(() => { makeProgs(); const was = !!G; G = null; if (was && wantGL) prepare(); });
    compute();

    // driven by index.html: on() = start fetching (look tiles of the view + heights), ready = all in, apply(k) = strength,
    // off() = plain map again, everything freed
    return {
      on() { wantGL = true; map.setLook(LOOK); map.useLook(true); prepare(); },
      get ready() { return !!(G && G.ho && map.auxReady); },
      apply(v) {
        k = v; compute();
        map.R.towerNight = k > 0.01 && tn ? tn : null;
        map.R.tint = mix3([1, 1, 1], uiTint, k);   // overlays (life, lines, background, towers) darker + bluer
        map.redraw();
      },
      off() {
        wantGL = false; k = 0; if (map.look === LOOK) { map.useLook(false); map.setLook(null); } release();
        map.R.tint = [1, 1, 1]; map.R.towerNight = null; map.redraw();
      },
      get k() { return k; },
    };
  }
  return { init };
})();
