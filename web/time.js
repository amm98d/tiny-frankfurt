// #19 PROTOTYPE (not shipped): time of day + snow in the map's one GL canvas (docs/plans/19_time_weather.md).
// Data: tiles/<d>_aux/ (pipeline/19_aux.py): an aux tile per colour tile (normal, height, class, window / lamp light) +
// heights.png (top-down building heights) + aux.json (settings: config time.runtime).
//   Tile look: map.setLook(): the tile shader reads colour + aux and applies (in this order) sun relight with cast
//   shadows, snow, night. Shadows: a "horizon height" texture over the height grid (one GPU pass per sun change):
//   hs = max over the march toward the sun of (height - distance x tan(sun elevation)); a px of height h is in shadow when
//   h < hs. The same pass for the render sun (240 deg / 40 deg) says where the AI art has its painted shadows, so those are
//   lifted where the new sun reaches (unbake) and the colour ratio (1 + k x new light) / (1 + k x old light) relights.
//   Snow (own mode, owner 2026-11-13: no rain, no weather system): snow cover in the tile shader + one screen pass of
//   pixel flakes (the map redraws at snow fps while it falls).
// URL: ?time=night&v=d|d2 | ?time=HH:MM[&date=MM-DD] | ?timeslider=1 | ?snow=1 | ?shadows=0 | ?shadowdebug=1 | ?gputime=1
"use strict";
window.TinyTime = (() => {
  const RAD = Math.PI / 180;
  const hex = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16) / 255);
  const mix3 = (a, b, t) => a.map((v, i) => v + (b[i] - v) * t);
  const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
  const smooth = (a, b, x) => { const t = clamp((x - a) / (b - a), 0, 1); return t * t * (3 - 2 * t); };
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
  // snow flakes on the CSS px grid (crisp), screen space
  const FPART = `#version 300 es
precision highp float;
uniform vec2 u_cv; uniform float u_bs; uniform float u_t; uniform vec4 u_p; uniform vec4 u_c;
out vec4 o;
float hash(vec2 p) { vec3 q = fract(vec3(p.xyx) * 0.1031); q += dot(q, q.yzx + 33.33); return fract((q.x + q.y) * q.z); }
void main() {
  vec2 p = floor(vec2(gl_FragCoord.x, u_cv.y - gl_FragCoord.y) / u_bs);
  float a = 0.0;
  for (int k = 0; k < 2; k++) {
    float fk = float(k), w = k == 0 ? 1.0 : 0.6;
    {
      float sp = u_p.w * (k == 0 ? 1.0 : 0.6);
      vec2 cell = vec2(18.0), q = vec2(p.x + fk * 9.0, p.y - floor(u_t * sp));
      vec2 ci = floor(q / cell), fq = q - ci * cell; float r = hash(ci + fk * 31.0);
      if (r < u_p.x * w) {
        vec2 c0 = floor(vec2(hash(ci + 3.0) * (cell.x - 6.0) + 3.0 + sin(u_t * 1.3 + r * 40.0) * 2.5, hash(ci + 7.0) * (cell.y - 2.0)));
        float sz = (k == 0 && r < u_p.x * 0.3) ? 2.0 : 1.0;
        if (fq.x >= c0.x && fq.x < c0.x + sz && fq.y >= c0.y && fq.y < c0.y + sz) a = max(a, w);
      }
    }
  }
  if (a <= 0.0) discard;
  o = vec4(u_c.rgb * u_c.a * a, u_c.a * a);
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
uniform vec4 u_snow; uniform vec4 u_snow2; uniform float u_dbg;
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
    col *= u_grade;
    if (u_dbg > 0.5) col = mix(vec3(dot(c.rgb, LUM)), vec3(sn, 0.2, so), 0.6);
  }
  if (u_snow.x > 0.5) {
    float l = dot(col, LUM);
    col = mix(col, vec3(l) * vec3(0.659, 0.604, 0.533) * 1.3, u_snow2.w * isTree);
    vec3 sn = vec3(0.957, 0.969, 1.0) * (0.72 + 0.28 * lo);
    float gsh = clamp(l / 0.75, 0.55, 1.0), fl = clamp((n.z - 0.45) / 0.35, 0.0, 1.0);
    float nz = hash(floor(mp / vec2(3.0, 2.0)));
    float cover = u_snow.y * float(cls == 5) * fl + u_snow.z * isGreen + u_snow.w * isWalk + u_snow2.y * isTree * step(nz, 0.6);
    col = mix(col, bld ? sn : vec3(0.945, 0.957, 0.984) * gsh, clamp(cover, 0.0, 1.0));
    col = mix(col, col * 0.6 + vec3(0.765, 0.776, 0.8) * 0.4, u_snow2.x * isRoad);
    col = mix(col, col * vec3(0.784, 0.839, 1.0) / 0.85, u_snow2.z);
  }
  if (u_night > 0.0) {
    vec3 c0 = col / (1.0 + u_n0.w * (clamp(dold / 0.8, 0.0, 1.0) - 0.5));
    c0 = mix(c0, vec3(dot(c0, LUM)), u_n0.z);
    vec3 nc = c0 * u_nt * (u_n0.x + u_n0.y * max(dot(n, u_mo), 0.0));
    nc = nc * (1.0 - u_n1.w * isWater) + isWater * u_wc;
    nc += LAMP * u_n1.y * (isRoad + 0.4 * isWalk);
    nc += LAMP * u_n1.z * isWater * step(0.82, hash(floor(mp / vec2(5.0, 1.0))));
    float far = 1.0 + (u_n1.x - 1.0) * clamp(u_lv.w / 2.0, 0.0, 1.0);
    if (u_lv.y > 0.5) {
      if (L >= 1 && L <= 15) {
        float rk = float(L - 1) / 15.0;
        if (rk < u_win.x) nc = rk < u_win.x * u_win.y ? COOLW : WARM;
      } else if (L >= 16) nc += LAMP * u_win.w * 0.4 * pow(float(L - 16) / 15.0, 1.6) * (bld ? 0.3 : 1.0);
    } else {
      float e = pow(float(L) / 31.0, 2.0);
      nc += WARM * e * far * 0.35 * (u_win.z * u_win.x / u_eref + 0.25 * u_win.w);
    }
    col = mix(col, nc, u_night);
  }
  float a = u_a;
  if (u_fade.z > 0.0) { vec2 e = clamp(min(v_m, u_fade.xy - v_m) * u_fade.z, 0.0, 1.0); a *= e.x * e.y; }
  o = vec4(clamp(col, 0.0, 1.0) * c.a, c.a) * a;
}`;
  const NAMES = ["u_hn", "u_ho", "u_g0", "u_g1", "u_gpx", "u_sn", "u_so", "u_day", "u_sh", "u_cool", "u_warm", "u_warmA", "u_grade",
    "u_night", "u_n0", "u_mo", "u_nt", "u_win", "u_n1", "u_wc", "u_eref", "u_snow", "u_snow2", "u_dbg"];

  async function init(map, o) {
    const P = o.params, gl0 = map.gl;
    const timer = (() => {   // ?gputime=1: GPU ms of the tile draw + the shadow pass (EXT_disjoint_timer_query_webgl2)
      const ext = P.get("gputime") === "1" && gl0.getExtension("EXT_disjoint_timer_query_webgl2");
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
    const RT = D.runtime, GR = D.grid, SH = RT.shadow;
    const hb = await (await fetch(`${o.base}/heights.png${o.q}`)).blob();
    const hbm = await createImageBitmap(hb, { premultiplyAlpha: "none", colorSpaceConversion: "none" });

    // --- state from the URL -------------------------------------------------------------------------------------
    const tp = P.get("time") || "", snow = P.get("snow") === "1", slider = P.get("timeslider") === "1";
    const look = RT.looks[P.get("v")] ? P.get("v") : (tp === "night" ? "d" : "d2");
    const cast = P.get("shadows") !== "0";
    const T = today(RT.tz);
    const dm = /^(\d{1,2})-(\d{1,2})$/.exec(P.get("date") || "");
    const st = { mode: tp === "night" ? "night" : /^\d{1,2}:\d{2}$/.test(tp) || slider ? "clock" : "none",
      min: 13 * 60, y: T.year, mo: dm ? +dm[1] : T.month, d: dm ? +dm[2] : T.day, snow };
    if (/^\d{1,2}:\d{2}$/.test(tp)) { const [h, m] = tp.split(":").map(Number); st.min = h * 60 + m; }
    else if (slider && st.mode === "clock" && !tp) st.min = T.hour * 60 + T.minute;

    // --- GL resources ---------------------------------------------------------------------------------------------
    let G = null;
    function makeGL() {
      const gl = map.gl;
      const tex = (w, h, src, filt = gl.NEAREST) => {   // horizon maps nearest: no bleed of a tower's own height across its wall
        const t = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, t);
        for (const [p, v] of [[gl.TEXTURE_MIN_FILTER, filt], [gl.TEXTURE_MAG_FILTER, filt], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]])
          gl.texParameteri(gl.TEXTURE_2D, p, v);
        if (src) gl.texImage2D(gl.TEXTURE_2D, 0, gl.R8, gl.RED, gl.UNSIGNED_BYTE, src);
        else gl.texImage2D(gl.TEXTURE_2D, 0, gl.R8, w, h, 0, gl.RED, gl.UNSIGNED_BYTE, null);
        return t;
      };
      const fbo = t => { const f = gl.createFramebuffer(); gl.bindFramebuffer(gl.FRAMEBUFFER, f);
        gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, t, 0); gl.bindFramebuffer(gl.FRAMEBUFFER, null); return f; };
      const hn = tex(GR.w, GR.h), ho = tex(GR.w, GR.h);
      G = { heights: tex(0, 0, hbm, gl.LINEAR), hn, ho, fn: fbo(hn), fo: fbo(ho), vao: gl.createVertexArray(),
            hor: map.compile(VFULL, FHOR, ["u_h", "u_gpx", "u_dir", "u_rise", "u_step", "u_n"]),
            part: map.compile(VFULL, FPART, ["u_cv", "u_bs", "u_t", "u_p", "u_c"]), oldDone: false, newKey: "" };
    }
    makeGL();
    map.onRestore(() => { makeGL(); map.setLook(LOOK); });

    function horizon(fb, sun) {   // one pass over the height grid
      const gl = map.gl, el = Math.max(sun.el, 0.5);
      const maxCells = Math.min(SH.max_m, 255 / Math.tan(el * RAD)) / GR.cell_m;
      const n = SH.steps, step = Math.max(1, maxCells / n);
      if (timer) timer.begin("horizon");
      gl.bindFramebuffer(gl.FRAMEBUFFER, fb); gl.viewport(0, 0, GR.w, GR.h); gl.disable(gl.BLEND);
      gl.useProgram(G.hor.p); gl.bindVertexArray(G.vao);
      gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, G.heights); gl.uniform1i(G.hor.u_h, 0);
      gl.uniform2f(G.hor.u_gpx, GR.w, GR.h);
      gl.uniform2f(G.hor.u_dir, Math.sin(sun.az * RAD), -Math.cos(sun.az * RAD));
      gl.uniform1f(G.hor.u_rise, GR.cell_m * Math.tan(el * RAD)); gl.uniform1f(G.hor.u_step, step); gl.uniform1i(G.hor.u_n, Math.ceil(Math.min(maxCells, n * step) / step));
      gl.drawArrays(gl.TRIANGLES, 0, 3);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null); gl.enable(gl.BLEND);
      if (timer) timer.end();
    }

    // --- look values -----------------------------------------------------------------------------------------------
    const RS = D.render_sun;
    let U = null, sun = { az: RS.az, el: RS.el };
    function compute() {
      let night = 0, day = 0;
      if (st.mode === "night") night = 1;
      if (st.mode === "clock") {
        sun = sunPos(zoned(st.y, st.mo, st.d, st.min, RT.tz), RT.lat, RT.lon);
        night = 1 - smooth(RT.blue_hour_el[0], RT.blue_hour_el[1], sun.el);
        day = 1;
      }
      const N = RT.looks[look], el = sun.el;
      const low = clamp(1 - el / 30, 0, 1);
      const warm = mix3(hex(SH.warm), hex(SH.warm_low), clamp(1 - el / 15, 0, 1));
      const grade = day ? mix3([1, 1, 1], [1, 0.86, 0.78], 0.35 * clamp(1 - el / 20, 0, 1) * (el > 0 ? 1 : 0)) : [1, 1, 1];
      const S = RT.snow;
      U = {
        u_g0: GR.to_cell[0], u_g1: GR.to_cell[1], u_gpx: [GR.w, GR.h],
        u_sn: dir(sun.az, sun.el), u_so: dir(RS.az, RS.el),
        u_day: [day, cast ? 1 : 0, SH.gain, SH.wall_push_m / GR.cell_m], u_sh: [SH.bias_m, SH.ratio_min, SH.ratio_max, SH.cool_a],
        u_cool: hex(SH.cool), u_warm: warm, u_warmA: 0.6 * low, u_grade: grade,
        u_night: night, u_n0: [N.amb, N.moon, N.desat, N.unbake], u_mo: dir(N.moon_az, N.moon_el), u_nt: hex(N.tint),
        u_win: [N.win_share, N.win_cool_share, N.win_glow, N.lamp], u_n1: [N.far_gain, N.street_lift || 0, N.water_sheen || 0, N.water_keep],
        u_wc: N.water, u_eref: D.glow_ref_share,
        u_dbg: P.get("shadowdebug") === "1" ? 1 : 0,
        u_snow: [st.snow ? 1 : 0, S.roof, S.green, S.walk], u_snow2: [S.road, S.tree, S.cool, S.leafless],
      };
      // overlays (life, lines, background) follow: darker + bluer at night
      let tint = mix3([1, 1, 1], hex(N.ui_tint), night);
      if (day) tint = tint.map((v, i) => v * grade[i]);
      map.R.tint = tint;
      if (label) label.textContent = st.mode === "clock" ? `${String(Math.floor(st.min / 60)).padStart(2, "0")}:${String(st.min % 60).padStart(2, "0")}  ` +
        `${String(st.d).padStart(2, "0")}.${String(st.mo).padStart(2, "0")}.  sun ${sun.az.toFixed(0)}° / ${sun.el.toFixed(1)}°` + (cast ? "" : " (no cast shadows)") : "";
    }
    const set = (gl, Up, k, v) => { const l = Up[k]; if (l == null) return;
      if (typeof v === "number") gl.uniform1f(l, v); else if (v.length === 2) gl.uniform2fv(l, v); else if (v.length === 3) gl.uniform3fv(l, v); else gl.uniform4fv(l, v); };
    const LOOK = { fs: FLOOK, names: NAMES, bind(gl, Up) {
      for (const k in U) set(gl, Up, k, U[k]);
      gl.activeTexture(gl.TEXTURE2); gl.bindTexture(gl.TEXTURE_2D, G.hn); gl.uniform1i(Up.u_hn, 2);
      gl.activeTexture(gl.TEXTURE3); gl.bindTexture(gl.TEXTURE_2D, G.ho); gl.uniform1i(Up.u_ho, 3);
      gl.activeTexture(gl.TEXTURE0);
    } };

    // shadow passes: before the tiles (render sun once, current sun when it moved)
    map.add({ z: 9.9, name: "time-shadow", draw(R) {
      const gl = map.gl;
      if (!G.oldDone) { horizon(G.fo, RS); horizon(G.fn, RS); G.oldDone = true; }
      const key = st.mode === "clock" && cast ? `${sun.az.toFixed(2)}|${sun.el.toFixed(2)}` : "";
      if (key && key !== G.newKey) { horizon(G.fn, sun); G.newKey = key; }
      gl.viewport(0, 0, R.view.cw, R.view.ch);
    } });

    // snow flakes: one screen pass, redrawn at snow fps
    const WX = st.snow ? RT.snow : null;
    if (WX) map.add({ z: 40, name: "time-snow",
      update(now) { const dt = 1000 / WX.fps; return Math.ceil((now + 1) / dt) * dt; },
      draw(R, now) {
        const gl = map.gl, v = R.view;
        gl.useProgram(G.part.p); gl.bindVertexArray(G.vao);
        gl.uniform2f(G.part.u_cv, v.cw, v.ch); gl.uniform1f(G.part.u_bs, v.bs); gl.uniform1f(G.part.u_t, now / 1000);
        gl.uniform4f(G.part.u_p, WX.flakes * 18 * 18 / 1e6, 0, 0, WX.speed_px_s);
        const c = hex(WX.hex), k = 1 - 0.5 * (U ? U.u_night : 0);
        gl.uniform4f(G.part.u_c, c[0] * k, c[1] * k, c[2] * k, WX.a);
        R.blend(); gl.drawArrays(gl.TRIANGLES, 0, 3);
      } });

    // mast lights (tower tops) blink at night
    const M = RT.mast, red = hex(M.hex).map(v => Math.round(v * 255)), dots = map.R.makeBatch();
    const lit = () => U && U.u_night > 0.5;
    map.add({ z: 26, name: "time-mast",
      update(now) { if (!lit()) return false; const ph = now % M.period_ms, on = ph < M.on_ms;
        if (on !== this.on) { this.on = on; map.redraw(); } return now - ph + (on ? M.on_ms : M.period_ms); },
      draw(R, now) {
        if (!lit() || now % M.period_ms >= M.on_ms) return;
        dots.clear(); const v = R.view, k = v.sDev, s = Math.max(1, Math.round(Math.max(M.css_px * v.bs, M.map_px * k)));
        for (const [mx, my] of D.lights) {
          const x = Math.round((mx + 0.5 - v.mx0) * k - s / 2), y = Math.round((my - v.my0) * k - s);
          dots.push(0, 0, x - s, y - s, 3 * s, 3 * s, 0, 0, 0, 1, [...red, 89]); dots.push(0, 0, x, y, s, s, 0, 0, 0, 1, [...red, 255]);
        }
        const t = R.tint; R.tint = [1, 1, 1]; R.sprites(dots, null, [0, 0, 1, 1]); R.tint = t;
      } });

    // dev slider (DOM, moved by nothing: fixed box)
    let label = null;
    if (slider || st.mode !== "none") {
      const box = document.createElement("div");
      box.style.cssText = "position:fixed;left:50%;top:10px;transform:translateX(-50%);z-index:50;background:rgba(20,24,40,.82);color:#eef;" +
        "font:13px/1.3 system-ui,sans-serif;padding:6px 10px;border-radius:8px;display:flex;gap:8px;align-items:center;max-width:calc(100vw - 32px);flex-wrap:wrap";
      label = document.createElement("span"); label.style.cssText = "font-variant-numeric:tabular-nums;white-space:pre";
      box.append(Object.assign(document.createElement("b"), { textContent: "#19 prototype" }));
      if (slider) {
        const r = Object.assign(document.createElement("input"), { type: "range", min: 0, max: 1439, step: 5, value: st.min });
        r.style.width = "min(320px, 60vw)";
        r.oninput = () => { st.min = +r.value; compute(); map.redraw(); };
        const sel = document.createElement("select");
        for (const [t, m, d] of [["today", T.month, T.day], ["21 Mar", 3, 21], ["21 Jun", 6, 21], ["21 Dec", 12, 21]]) sel.append(new Option(t, `${m}-${d}`));
        sel.value = `${st.mo}-${st.d}`; if (!sel.value) sel.selectedIndex = 0;
        sel.onchange = () => { const [m, d] = sel.value.split("-").map(Number); st.mo = m; st.d = d; compute(); map.redraw(); };
        for (const el of [r, sel]) for (const t of ["pointerdown", "wheel", "touchstart", "keydown"]) el.addEventListener(t, e => e.stopPropagation());
        box.append(r, sel);
      } else if (st.mode === "night") label.textContent = `night, look ${look}`;
      box.append(label);
      if (st.snow) box.append(Object.assign(document.createElement("span"), { textContent: "snow" }));
      document.body.append(box);
    }
    if (st.mode === "night") label.textContent = `night, look ${look}`;
    compute();
    map.setLook(LOOK);
    const api = { st, compute, sunPos, get sun() { return sun; }, get U() { return U; }, timer,
      setTime(min) { st.mode = "clock"; st.min = min; compute(); map.redraw(); } };
    if (st.mode === "night") compute();
    return api;
  }
  return { init, sunPos };
})();
