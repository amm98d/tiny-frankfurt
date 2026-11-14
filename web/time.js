// #19 time of day in the map's one GL canvas (docs/plans/19_time_weather.md, DECISIONS T38).
// Data: tiles/<d>_aux/ (pipeline/19_aux.py): an aux tile per colour tile (normal, height, class, window / lamp light) +
// heights.png (top-down building heights) + aux.json (settings: config time.runtime).
//   Tile look (map.setLook / map.useLook): the tile shader reads colour + aux: sun relight with cast shadows, then night.
//   Shadows: a "horizon height" texture over the height grid (one GPU pass per sun change, at a grid level matching the
//   zoom, only the part in view): hs = max over the march toward the sun of (height - distance x tan(sun elevation));
//   a px of height h is in shadow when h < hs. The same pass for the render sun (240 / 40 deg) says where the AI art has
//   its painted shadows: lifted where the new sun reaches, colour ratio (1 + k new light) / (1 + k old light) relights.
// Ambient time (owner 2026-11-14, no buttons / sliders; config time.ambient):
//   intro = once per visit the sun sweeps from morning to the afternoon light of the map, then the plain map again;
//   idle  = after idle.after_s without input one day flows (afternoon, golden hour, night D2, dawn) in a loop; any input
//           fades back to the plain map. Everything (aux tiles, height textures) exists only while one of them runs.
// Debug URL: ?time=night|HH:MM[&date=MM-DD] (fixed look) | ?v=d|d2 | ?shadows=0 | ?shadowdebug=1 | ?gputime=1 |
//            ?idle=<s> (idle after this many s) | ?intro=1 (intro again in this tab) | ?ambient=0 (off)
"use strict";
window.TinyTime = (() => {
  const RAD = Math.PI / 180;
  const hex = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16) / 255);
  const mix3 = (a, b, t) => a.map((v, i) => v + (b[i] - v) * t);
  const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
  const smooth = (a, b, x) => { const t = clamp((x - a) / (b - a), 0, 1); return t * t * (3 - 2 * t); };
  const ease = t => t < 0.5 ? 2 * t * t : 1 - (-2 * t + 2) ** 2 / 2;
  const dir = (az, el) => [Math.sin(az * RAD) * Math.cos(el * RAD), Math.cos(az * RAD) * Math.cos(el * RAD), Math.sin(el * RAD)];
  // sun azimuth (deg from north, clockwise) + elevation (deg) at a UTC time (ms), simple ephemeris (~0.1 deg)
  function sunPos(ms, lat, lon) {
    const d = (ms - 946728000000) / 864e5;
    const g = (357.529 + 0.98560028 * d) * RAD, q = 280.459 + 0.98564736 * d;
    const L = (q + 1.915 * Math.sin(g) + 0.020 * Math.sin(2 * g)) * RAD, e = (23.439 - 0.00000036 * d) * RAD;
    const ra = Math.atan2(Math.cos(e) * Math.sin(L), Math.cos(L)), dec = Math.asin(Math.sin(e) * Math.sin(L));
    const gmst = (18.697374558 + 24.06570982441908 * d) % 24;
    const H = (gmst * 15 + lon) * RAD - ra, la = lat * RAD;
    const el = Math.asin(Math.sin(la) * Math.sin(dec) + Math.cos(la) * Math.cos(dec) * Math.cos(H));
    const az = Math.atan2(-Math.sin(H) * Math.cos(dec), Math.sin(dec) * Math.cos(la) - Math.cos(dec) * Math.sin(la) * Math.cos(H));
    return { az: (az / RAD + 360) % 360, el: el / RAD };
  }
  // Frankfurt wall clock (y, mo, d, minute of day) -> UTC ms
  function zoned(y, mo, d, min, tz) {
    const guess = Date.UTC(y, mo - 1, d, 0, min);
    const p = {};
    for (const x of new Intl.DateTimeFormat("en-US", { timeZone: tz, hourCycle: "h23", year: "numeric", month: "numeric", day: "numeric",
      hour: "numeric", minute: "numeric" }).formatToParts(new Date(guess))) p[x.type] = +x.value;
    const off = Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute) - guess;
    return guess - off;
  }
  function today(tz) {
    const p = {};
    for (const x of new Intl.DateTimeFormat("en-US", { timeZone: tz, hourCycle: "h23", year: "numeric", month: "numeric", day: "numeric",
      hour: "numeric", minute: "numeric" }).formatToParts(new Date())) p[x.type] = +x.value;
    return p;
  }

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

  // o: { aux (aux tiles wired into the map), base, q, params, ambient (config time.ambient), reduced, track, introAfter
  // (promise: the opening glide is over), blocked() (true = no idle mode now, e.g. the history slider is open) }
  async function init(map, o) {
    const P = o.params, A = o.ambient || {};
    const timer = (() => {   // ?gputime=1: GPU ms of the tile draw + the shadow pass (EXT_disjoint_timer_query_webgl2)
      const ext = P.get("gputime") === "1" && map.gl.getExtension("EXT_disjoint_timer_query_webgl2");
      const st = window.__tgpu = { tiles: [], horizon: [], ext: !!ext };
      if (!ext) return null;
      const open = []; let cur = null;
      return {
        begin(name) { const gl = map.gl; if (cur) return; cur = { q: gl.createQuery(), name }; gl.beginQuery(ext.TIME_ELAPSED_EXT, cur.q); },
        end() { const gl = map.gl; if (!cur) return; gl.endQuery(ext.TIME_ELAPSED_EXT); open.push(cur); cur = null; },
        poll() { const gl = map.gl;
          for (let i = open.length - 1; i >= 0; i--) { const x = open[i];
            if (gl.getQueryParameter(x.q, gl.QUERY_RESULT_AVAILABLE)) {
              if (!gl.getParameter(ext.GPU_DISJOINT_EXT)) { const a = st[x.name]; a.push(gl.getQueryParameter(x.q, gl.QUERY_RESULT) / 1e6); if (a.length > 300) a.shift(); }
              gl.deleteQuery(x.q); open.splice(i, 1); } } },
      };
    })();
    if (timer) {
      map.add({ z: 9.99, name: "gpu-t0", draw() { timer.poll(); timer.begin("tiles"); } });
      map.add({ z: 10.01, name: "gpu-t1", draw() { timer.end(); } });
    }
    if (!o.aux) return { timer };

    const D = await (await fetch(`${o.base}/aux.json${o.q}`)).json();
    const RT = D.runtime, GR = D.grid, SH = RT.shadow, RS = D.render_sun;
    const AS = A.shadow || {}, ZS = A.zoom_soft || {}, IN = A.intro || {}, ID = A.idle || {}, GO = A.golden || {}, TN = A.tower_night || {};
    const norm = h => { const c = hex(h), l = 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]; return c.map(v => v / l); };   // colour, luminance 1

    // --- state ------------------------------------------------------------------------------------------------------
    // mode: "night" / "clock" = fixed debug look (?time=); "path" = ambient (sun from the day path at st.p, strength st.k)
    const tp = P.get("time") || "";
    const look = RT.looks[P.get("v")] ? P.get("v") : (tp === "night" ? "d" : A.look || "d2");
    const cast = P.get("shadows") !== "0";
    const T = (() => { const p = {};
      for (const x of new Intl.DateTimeFormat("en-US", { timeZone: RT.tz, hourCycle: "h23", year: "numeric", month: "numeric", day: "numeric",
        hour: "numeric", minute: "numeric" }).formatToParts(new Date())) p[x.type] = +x.value;
      return p; })();
    const dm = /^(\d{1,2})-(\d{1,2})$/.exec(P.get("date") || "");
    const st = { mode: tp === "night" ? "night" : /^\d{1,2}:\d{2}$/.test(tp) ? "clock" : "path",
      min: 13 * 60, y: T.year, mo: dm ? +dm[1] : T.month, d: dm ? +dm[2] : T.day, p: 0, k: 1 };
    if (st.mode === "clock") { const [h, m] = tp.split(":").map(Number); st.min = h * 60 + m; }
    const fixed = st.mode !== "path";

    // ambient day path: keyframes [p, az, el] (p 0 = 1 = the render sun = the plain map)
    const KF = A.day || [[0, RS.az, RS.el], [1, RS.az, RS.el]];
    function pathSun(p) {
      p = ((p % 1) + 1) % 1;
      let i = 0; while (i < KF.length - 2 && KF[i + 1][0] <= p) i++;
      const a = KF[i], b = KF[i + 1], t = clamp((p - a[0]) / Math.max(1e-6, b[0] - a[0]), 0, 1);
      return { az: a[1] + (b[1] - a[1]) * t, el: a[2] + (b[2] - a[2]) * t };
    }

    // --- GL resources: programs once; textures only while the look is on --------------------------------------------
    let G = null, prog = null, prepP = null;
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
    function makeGL(bm) {   // heights level 0 (+ max levels 1..max_level), horizon targets made per level on demand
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
      G = { lv, k: -1, ho: null, hn: null, fo: null, fn: null, oKey: "", nKey: "", nAt: 0, same: true };
    }
    function freeTargets() { const gl = map.gl; for (const x of ["ho", "hn"]) if (G[x]) gl.deleteTexture(G[x]); for (const x of ["fo", "fn"]) if (G[x]) gl.deleteFramebuffer(G[x]);
      G.ho = G.hn = G.fo = G.fn = null; G.k = -1; G.oKey = G.nKey = ""; }
    function release() { if (!G) return; freeTargets(); for (const l of G.lv) map.gl.deleteTexture(l.t); G = null; }
    function prepare() {   // heights.png -> GPU (browser cache after the first time)
      if (G) return Promise.resolve(G);
      if (!prepP) prepP = fetch(`${o.base}/heights.png${o.q}`).then(r => r.blob())
        .then(b => createImageBitmap(b, { premultiplyAlpha: "none", colorSpaceConversion: "none" }))
        .then(bm => { if (wantGL && !G) makeGL(bm); if (bm.close) bm.close(); prepP = null; map.redraw(); return G; })
        .catch(e => { prepP = null; console.warn("time: no heights", e); return null; });
      return prepP;
    }
    let wantGL = false;
    const on = () => { wantGL = true; map.useLook(true); prepare(); };
    const off = () => { wantGL = false; map.useLook(false); release(); map.R.tint = [1, 1, 1]; map.R.towerNight = null; map.redraw(); };

    // grid level for the zoom: coarser cells while one cell is smaller than shadow.cell_dev_px device px
    function levelFor(v) {
      const cellDev = v.sDev * GR.cell_m * (D.screen_up_px_per_m || 2.5);
      let k = 0; while (k < G.lv.length - 1 && cellDev * 2 ** (k + 1) <= (AS.cell_dev_px ?? 2)) k++;
      return k;
    }
    function rectFor(v, k) {   // level-k grid px that the screen can show (+ pad): the shadow pass draws only these
      const x0 = v.mx0, y0 = v.my0, x1 = x0 + v.cw / v.sDev, y1 = y0 + v.ch / v.sDev, g0 = GR.to_cell[0], g1 = GR.to_cell[1];
      let a = Infinity, b = Infinity, c = -Infinity, d = -Infinity;
      for (const x of [x0, x1]) for (const y of [y0, y1]) for (const h of [0, 255]) {
        const gx = g0[0] * x + g0[1] * y + g0[2] * h + g0[3], gy = g1[0] * x + g1[1] * y + g1[2] * h + g1[3];
        a = Math.min(a, gx); b = Math.min(b, gy); c = Math.max(c, gx); d = Math.max(d, gy);
      }
      const pad = 4 + SH.wall_push_m / GR.cell_m, f = 2 ** k, L = G.lv[k];
      const rx = clamp(Math.floor((a - pad) / f), 0, L.w), ry = clamp(Math.floor((b - pad) / f), 0, L.h);
      return [rx, ry, clamp(Math.ceil((c + pad) / f), 0, L.w) - rx, clamp(Math.ceil((d + pad) / f), 0, L.h) - ry];
    }
    function horizon(fb, sun, k, rect) {   // one pass over (a part of) the level-k height grid
      const gl = map.gl, L = G.lv[k], cell = GR.cell_m * 2 ** k, el = Math.max(sun.el, 0.5);
      const maxCells = Math.min(SH.max_m, 255 / Math.tan(el * RAD)) / cell;
      const n = SH.steps, step = Math.max(1, maxCells / n);
      if (timer) timer.begin("horizon");
      gl.bindFramebuffer(gl.FRAMEBUFFER, fb); gl.viewport(0, 0, L.w, L.h); gl.disable(gl.BLEND);
      if (rect) { gl.enable(gl.SCISSOR_TEST); gl.scissor(rect[0], rect[1], Math.max(1, rect[2]), Math.max(1, rect[3])); }
      gl.useProgram(prog.hor.p); gl.bindVertexArray(prog.vao);
      gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, L.t); gl.uniform1i(prog.hor.u_h, 0);
      gl.uniform2f(prog.hor.u_gpx, L.w, L.h);
      gl.uniform2f(prog.hor.u_dir, Math.sin(sun.az * RAD), -Math.cos(sun.az * RAD));
      gl.uniform1f(prog.hor.u_rise, cell * Math.tan(el * RAD)); gl.uniform1f(prog.hor.u_step, step); gl.uniform1i(prog.hor.u_n, Math.ceil(Math.min(maxCells, n * step) / step));
      gl.drawArrays(gl.TRIANGLES, 0, 3);
      if (rect) gl.disable(gl.SCISSOR_TEST);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null); gl.enable(gl.BLEND);
      if (timer) timer.end();
    }

    // --- look values -----------------------------------------------------------------------------------------------
    let U = null, sun = { az: RS.az, el: RS.el };
    function compute() {
      let night = 0, day = 1;
      if (st.mode === "night") { night = 1; day = 0; sun = { az: RS.az, el: RS.el }; }
      else {
        sun = st.mode === "clock" ? sunPos(zoned(st.y, st.mo, st.d, st.min, RT.tz), RT.lat, RT.lon) : pathSun(st.p);
        night = 1 - smooth(RT.blue_hour_el[0], RT.blue_hour_el[1], sun.el);
      }
      const N = RT.looks[look], el = sun.el;
      const low = clamp(1 - el / 30, 0, 1);
      const warm = mix3(hex(SH.warm), hex(SH.warm_low), clamp(1 - el / 15, 0, 1));
      // golden hour strength: 0 below el[0], 1 from el[1] to el[2], 0 above el[3] (config time.ambient.golden)
      const ge = GO.el || [-4, 2, 10, 24], gold = day && GO.el ? smooth(ge[0], ge[1], el) * (1 - smooth(ge[2], ge[3], el)) : 0;
      let grade = day ? mix3([1, 1, 1], [1, 0.86, 0.78], 0.35 * clamp(1 - el / 20, 0, 1) * (el > 0 ? 1 : 0)) : [1, 1, 1];
      if (gold > 0) grade = grade.map((v, i) => v * (1 + (norm(GO.grade)[i] - 1) * gold * GO.grade_a));
      U = {
        u_g0: GR.to_cell[0], u_g1: GR.to_cell[1], u_gpx: [GR.w, GR.h],
        u_sn: dir(sun.az, sun.el), u_so: dir(RS.az, RS.el),
        u_day: [day, cast ? 1 : 0, SH.gain, SH.wall_push_m / GR.cell_m], u_sh: [SH.bias_m, SH.ratio_min, SH.ratio_max, SH.cool_a],
        u_cool: hex(SH.cool), u_warm: warm, u_warmA: 0.6 * low, u_grade: grade,
        u_night: night, u_n0: [N.amb, N.moon, N.desat, N.unbake], u_mo: dir(N.moon_az, N.moon_el), u_nt: hex(N.tint),
        u_win: [N.win_share, N.win_cool_share, N.win_glow, N.lamp], u_n1: [N.far_gain, N.street_lift || 0, N.water_sheen || 0, N.water_keep],
        u_wc: N.water, u_eref: D.glow_ref_share, u_dbg: P.get("shadowdebug") === "1" ? 1 : 0, u_str: st.k,
        u_gl: GO.lit ? norm(GO.lit) : [1, 1, 1], u_gs: GO.shade ? norm(GO.shade) : [1, 1, 1], u_ga: [gold * (GO.lit_a || 0), gold * (GO.shade_a || 0)],
      };
      // tower overlays (web/light.js, web/towers.js) at night: quad shader mode 5 (lifted tint + lit windows)
      const tk = night * st.k;
      map.R.towerNight = tk > 0.01 && TN.cell_m ? towerNight(tk) : null;
      // overlays (life, lines, background, towers) follow: darker + bluer at night, warmer at a low sun; x strength
      let tint = mix3([1, 1, 1], hex(N.ui_tint), night);
      if (day) tint = tint.map((v, i) => v * grade[i]);
      map.R.tint = mix3([1, 1, 1], tint, st.k);
    }
    // window cell in map px (bay x storey), doubled while one cell is under min_dev_px device px (zoomed out: no shimmer)
    function towerNight(tk) {
      const up = D.screen_up_px_per_m || 2.5, wc = hex(TN.warm), cc = hex(TN.cool);
      return (gl, Pq) => {
        const sDev = map.R.view.sDev || 1; let cx = TN.cell_m[0] * up, cy = TN.cell_m[1] * up;
        while (cy * sDev < (TN.min_dev_px || 2)) { cx *= 2; cy *= 2; }
        gl.uniform4f(Pq.u_c, wc[0], wc[1], wc[2], TN.strength * tk);
        gl.uniform4f(Pq.u_c2, cc[0], cc[1], cc[2], TN.lift * tk);
        gl.uniform4f(Pq.u_g, cx, cy, TN.lit_share, TN.cool_share);
        gl.uniform4f(Pq.u_hp, TN.window[0], TN.window[1], TN.glass_lum[0], TN.glass_lum[1]);
      };
    }
    const set = (gl, Up, k, v) => { const l = Up[k]; if (l == null) return;
      if (typeof v === "number") gl.uniform1f(l, v); else if (v.length === 2) gl.uniform2fv(l, v); else if (v.length === 3) gl.uniform3fv(l, v); else gl.uniform4fv(l, v); };
    const LOOK = { fs: FLOOK, names: NAMES, bind(gl, Up) {
      for (const k in U) set(gl, Up, k, U[k]);
      // zoomed in the night is softened toward dusk (owner: D2 good zoomed out, too dark zoomed in)
      gl.uniform1f(Up.u_nsoft, 1 - (1 - (ZS.keep ?? 1)) * smooth(ZS.from_css_px ?? 1, ZS.to_css_px ?? 2, map.s));
      const ok = G && G.ho;
      if (!ok) gl.uniform4f(Up.u_day, 0, 0, 0, 0);   // heights not in yet: no relight (colour + night only)
      gl.activeTexture(gl.TEXTURE2); gl.bindTexture(gl.TEXTURE_2D, ok ? (G.same ? G.ho : G.hn) : null); gl.uniform1i(Up.u_hn, 2);
      gl.activeTexture(gl.TEXTURE3); gl.bindTexture(gl.TEXTURE_2D, ok ? G.ho : null); gl.uniform1i(Up.u_ho, 3);
      gl.activeTexture(gl.TEXTURE0);
    } };

    // shadow passes before the tiles: the render sun's when the level / view part changes, the current sun's when it
    // moved (at most shadow.fps per second while time flows). Fixed debug looks: whole grid (the view may move).
    map.add({ z: 9.9, name: "time-shadow", draw(R, now) {
      if (!G || !map.lookOn) return;
      const gl = map.gl, v = R.view, k = levelFor(v), rect = fixed ? null : rectFor(v, k);
      if (k !== G.k) { freeTargets(); const L = G.lv[k]; G.k = k; G.ho = r8(L.w, L.h, null, gl.NEAREST); G.hn = r8(L.w, L.h, null, gl.NEAREST); G.fo = fbo(G.ho); G.fn = fbo(G.hn); }
      const okey = `${k}|${rect}`;
      if (okey !== G.oKey) { horizon(G.fo, RS, k, rect); G.oKey = okey; G.nKey = ""; }
      const atRender = Math.abs(sun.az - RS.az) < 0.01 && Math.abs(sun.el - RS.el) < 0.01;
      G.same = atRender || !cast || sun.el <= 0;   // below the horizon: no direct light anyway
      if (!G.same) {
        const key = `${okey}|${sun.az.toFixed(2)}|${sun.el.toFixed(2)}`;
        if (key !== G.nKey && (!G.nKey || fixed || now - G.nAt >= 1000 / (AS.fps || 12) - 4)) { horizon(G.fn, sun, k, rect); G.nKey = key; G.nAt = now; }
        else if (!G.nKey) G.same = true;
      }
      gl.viewport(0, 0, v.cw, v.ch);
    } });

    // mast lights (tower tops) blink at night
    const M = RT.mast, red = hex(M.hex).map(v => Math.round(v * 255)), dots = map.R.makeBatch();
    const lit = () => map.lookOn && U && U.u_night * st.k > 0.5;
    map.add({ z: 26, name: "time-mast",
      update(now) { if (!lit()) return false; const ph = now % M.period_ms, on_ = ph < M.on_ms;
        if (on_ !== this.on) { this.on = on_; map.redraw(); } return now - ph + (on_ ? M.on_ms : M.period_ms); },
      draw(R, now) {
        if (!lit() || now % M.period_ms >= M.on_ms) return;
        dots.clear(); const v = R.view, k = v.sDev, s = Math.max(1, Math.round(Math.max(M.css_px * v.bs, M.map_px * k)));
        for (const [mx, my] of D.lights) {
          const x = Math.round((mx + 0.5 - v.mx0) * k - s / 2), y = Math.round((my - v.my0) * k - s);
          dots.push(0, 0, x - s, y - s, 3 * s, 3 * s, 0, 0, 0, 1, [...red, 89]); dots.push(0, 0, x, y, s, s, 0, 0, 0, 1, [...red, 255]);
        }
        const t = R.tint; R.tint = [1, 1, 1]; R.sprites(dots, null, [0, 0, 1, 1]); R.tint = t;
      } });

    map.onRestore(() => { makeProgs(); const was = !!G; G = null; map.setLook(LOOK); if (was && wantGL) prepare(); });
    compute();
    map.setLook(LOOK);
    const api = { st, compute, sunPos, pathSun, get sun() { return sun; }, get U() { return U; }, timer, get G() { return G; } };
    if (fixed) { on(); return api; }

    // --- ambient: intro + idle ----------------------------------------------------------------------------------------
    // state: off | intro_wait | intro | idle_wait | idle | back (fading to the plain map). One clock layer drives it at
    // idle.fps (no frames at all when off; the waits only poll, they draw nothing).
    const qn = P.get("idle"), idleMs = (qn && +qn > 0 ? +qn : ID.after_s ?? 30) * 1000;
    const fps = ID.fps || 24, track = o.track || (() => {});
    let state = "off", t = 0, waitT = 0, backS = 1, lastInput = performance.now(), idleT = 0, lastT = 0, nextT = 0;
    const view0 = { s: map.s, cx: map.cx, cy: map.cy };
    const clock = map.add({ z: 9.8, name: "time-clock", draw() {},
      update(now) {
        if (state === "off") return false;
        if (now < nextT - 2) return nextT;
        const dt = Math.min(0.1, lastT ? (now - lastT) / 1000 : 0); lastT = now; nextT = now + 1000 / fps;   // hidden tab: no frames = paused
        tick(dt);
        return state === "off" ? false : nextT;
      } });
    const wake = () => { lastT = 0; nextT = 0; map.redraw(); };
    function tick(dt) {
      if (state === "intro_wait" || state === "idle_wait") {
        waitT += dt;
        const ready = G && G.ho && map.auxReady;
        if (state === "intro_wait" && !ready && waitT > (IN.wait_s ?? 4)) { finish(); return; }   // too slow: no intro
        if (!ready) return;
        state = state === "intro_wait" ? "intro" : "idle"; t = 0;
        if (state === "idle") track("ambient", { state: "idle_start" });
      }
      if (state === "intro") {
        t += dt;
        const u = clamp(t / (IN.s || 5), 0, 1);
        st.p = (IN.from ?? 0.85) + (1 - (IN.from ?? 0.85)) * ease(u);
        st.k = clamp(t / (IN.fade_in_s || 0.6), 0, 1);
        if (u >= 1) { st.p = 0; finish(); track("ambient", { state: "intro_done" }); return; }
      } else if (state === "idle") {
        st.p = (st.p + dt / (ID.day_s || 75)) % 1; st.k = 1;
      } else if (state === "back") {
        st.k = Math.max(0, st.k - dt / backS);
        if (st.k <= 0) { finish(); return; }
      }
      compute(); map.redraw();
    }
    function finish() { state = "off"; st.k = 1; off(); armIdle(); }
    function back(s) { if (state === "intro" || state === "idle") { state = "back"; backS = s; } else if (state !== "back") finish(); }
    // input: anything ends idle (fade back); the intro is skipped by a real action (click, wheel, touch, key), not a mouse jiggle
    const input = e => {
      lastInput = performance.now();
      if (state === "off") return;
      const soft = e && (e.type === "pointermove" || e.type === "mousemove");
      if (state === "intro" || state === "intro_wait") { if (!soft) back(IN.skip_fade_s ?? 0.5); }
      else if (state === "idle" || state === "idle_wait") back(ID.return_s ?? 1);
    };
    for (const ty of ["pointermove", "pointerdown", "wheel", "touchstart", "keydown"]) addEventListener(ty, input, { capture: true, passive: true });
    map.on("change", v => {   // camera moved by something else (flight, script): counts as input
      if (v.s === view0.s && v.cx === view0.cx && v.cy === view0.cy) return;
      view0.s = v.s; view0.cx = v.cx; view0.cy = v.cy; input(null);
    });
    document.addEventListener("visibilitychange", () => { if (!document.hidden) lastInput = performance.now(); });
    const allowed = !o.reduced && A.enabled !== false && P.get("ambient") !== "0";
    function armIdle() { if (!idleT && allowed) idleT = setTimeout(checkIdle, Math.max(50, lastInput + idleMs - performance.now() + 20)); }
    function checkIdle() {
      idleT = 0;
      if (performance.now() - lastInput < idleMs) { armIdle(); return; }
      if (state !== "off") return;   // the intro / its fade re-arms when done
      if (document.hidden || map.animating || (o.blocked && o.blocked())) { lastInput = performance.now(); armIdle(); return; }
      startIdle();
    }
    function startIdle() { state = "idle_wait"; waitT = 0; st.p = 0; st.k = 1; on(); wake(); }
    api.idleNow = () => { lastInput = -1e9; if (state === "off") startIdle(); };
    api.stop = () => back(0.05);
    Object.defineProperty(api, "state", { get: () => state });

    // intro: once per visit (sessionStorage; ?intro=1 again), not with reduced motion; after the opening glide
    let seen = false;
    try { seen = sessionStorage.getItem("tf_sun_intro") === "1"; sessionStorage.setItem("tf_sun_intro", "1"); } catch (e) { /* private mode */ }
    const introOk = allowed && IN.enabled !== false && P.get("intro") !== "0" && (!seen || P.get("intro") === "1");
    if (introOk) Promise.resolve(o.introAfter).then(() => {
      // a real action since the page opened (glide skipped by a click / wheel / key) = no intro
      if (state !== "off" || o.interacted && o.interacted()) { armIdle(); return; }
      view0.s = map.s; view0.cx = map.cx; view0.cy = map.cy;   // the glide's own moves are not input
      state = "intro_wait"; waitT = 0; st.p = IN.from ?? 0.85; st.k = 0; on(); compute(); wake();
    });
    armIdle();
    void clock;
    return api;
  }
  return { init, sunPos };
})();
