// #26 ?sunset=1: golden sun2 as a living thing. Real time: Frankfurt's sunset from a small solar formula (NOAA, no API);
// the look follows light.sunset.timeline (minutes vs sunset -> warm, sun = shadow state, shade, dusk) and is re-checked
// every realtime_every_s (redraw only when it changed). Toggle: plays the timeline anim.from_min..to_min in anim.seconds
// (redraws capped at anim.fps), then holds at dusk; tap again = short fade back to real time. Tower mast lights
// (towers.js, light.js) ask TF.towerLights(): on only at dusk / night. ?now=HH:MM (Frankfurt time) or ?now=s-30 /
// s+10 (minutes vs sunset) = test clock, ticking from there.
// Layers (pipeline/15_light.py, lazy: loaded only near sunset or on the first tap): ss_cool (walls + roofs, multiply),
// ss_shadow_<state> (ground + river shadows per sun height, cross-faded), sun2 warm + river sheen, sun2 sprite light.
// Drawn into the map canvas after each OSD draw (TF.postDraw) like light.js; the dusk grade = one multiply fill.
"use strict";
window.TinySunset = (() => {
  const R = Math.PI / 180;
  // sunrise / sunset of day-of-year n in UTC minutes (NOAA approximation, ~1 min)
  function sunUTC(n, lat, lon, zen) {
    const g = 2 * Math.PI / 365 * (n - 1), c = Math.cos, s = Math.sin;
    const eq = 229.18 * (0.000075 + 0.001868 * c(g) - 0.032077 * s(g) - 0.014615 * c(2 * g) - 0.040849 * s(2 * g));
    const de = 0.006918 - 0.399912 * c(g) + 0.070257 * s(g) - 0.006758 * c(2 * g) + 0.000907 * s(2 * g) - 0.002697 * c(3 * g) + 0.00148 * s(3 * g);
    const ha = Math.acos(Math.max(-1, Math.min(1, c(zen * R) / (c(lat * R) * c(de)) - Math.tan(lat * R) * Math.tan(de)))) / R;
    return { rise: 720 - 4 * (lon + ha) - eq, set: 720 - 4 * (lon - ha) - eq };
  }
  // local clock in tz: minute of day, UTC offset (min), day of year
  function local(date, tz) {
    const p = {};
    for (const x of new Intl.DateTimeFormat("en-US", { timeZone: tz, hourCycle: "h23", year: "numeric", month: "numeric", day: "numeric",
      hour: "numeric", minute: "numeric", second: "numeric" }).formatToParts(date)) p[x.type] = +x.value;
    const utc = Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second);
    return { min: p.hour * 60 + p.minute + p.second / 60, off: Math.round((utc - date.getTime()) / 60000),
             doy: (Date.UTC(p.year, p.month - 1, p.day) - Date.UTC(p.year, 0, 1)) / 864e5 + 1 };
  }
  const KEYS = ["warm", "sun", "shade", "dusk"];
  const lerp = (a, b, f) => a + (b - a) * f;

  function init(data, viewer, o) {
    const S = data.sunset, TL = S.timeline, A = S.anim, W = data.size[0];
    // clock: minutes vs today's sunset / sunrise (Frankfurt). ?now= shifts it, then it ticks in real time.
    const nw = o.now || "";
    const sun = () => { const L = local(new Date(), S.tz), u = sunUTC(L.doy, S.lat, S.lon, S.zenith_deg); return { L, set: u.set + L.off, rise: u.rise + L.off }; };
    let shift = 0;   // minutes added to the real local clock
    { const { L, set } = sun(), hm = /^(\d{1,2}):(\d{2})$/.exec(nw), rel = /^s([+ -]\d+)$/.exec(nw);   // "s+10" in a URL arrives as "s 10"
      if (hm) shift = +hm[1] * 60 + +hm[2] - L.min; else if (rel) shift = set + +rel[1].replace(" ", "+") - L.min; }
    const clock = () => {
      const { L, set, rise } = sun(), m = L.min + shift;
      return { rel: m - set, relRise: m - rise, local: m };
    };
    const at = m => {   // timeline -> look (before the first key / after the last: their values)
      if (m <= TL[0].t) return { ...TL[0] };
      for (let i = 1; i < TL.length; i++) if (m <= TL[i].t) {
        const a = TL[i - 1], b = TL[i], f = (m - a.t) / (b.t - a.t), r = {};
        for (const k of KEYS) r[k] = lerp(a[k], b[k], f);
        return r;
      }
      return { ...TL[TL.length - 1] };
    };
    const realLights = c => c.rel >= S.lights.on_after_min || c.relRise <= -S.lights.off_before_sunrise_min;
    const real = () => { const c = clock(); return { ...at(c.rel), lights: realLights(c), rel: c.rel }; };

    // --- layers (lazy) ----------------------------------------------------------------------------------------------
    const names = [S.cool, ...S.shadows, S.warm, S.water, ...S.spr_cool, ...S.spr_warm].filter(n => data.layers[n]);
    let L = null, loading = null;
    const ensure = () => loading || (loading = Promise.all(names.map(async n => {
      const D = data.layers[n], im = await TinyLight.load(`${o.base}/${D.file}${o.q}`);
      const r = { ...D, lv: TinyLight.mips(im), alpha: 0 };
      TinyLight.chunk(r);   // perf: zoomed in, only the visible pieces are drawn (DECISIONS T28)
      return [n, r];
    })).then(e => { L = Object.fromEntries(e); setAlphas(); viewer.forceRedraw(); }));
    const base = () => [S.cool, ...S.shadows, S.warm, S.water].filter(n => L[n]).map(n => L[n]);
    const spr = () => [...S.spr_cool, ...S.spr_warm].filter(n => L[n]).map(n => L[n]);
    let cur = { warm: 0, sun: 0, shade: 0, dusk: 0, lights: false };
    const setAlphas = () => {
      if (!L) return;
      const n = S.shadows.length - 1, s = Math.max(0, Math.min(n, cur.sun)), i = Math.min(n - 1, Math.floor(s)), f = s - i;
      S.shadows.forEach((k, j) => { if (L[k]) L[k].alpha = cur.shade * (j === i ? 1 - f : j === i + 1 ? f : 0); });
      if (L[S.cool]) L[S.cool].alpha = cur.shade;
      for (const k of [S.warm, S.water, ...S.spr_warm]) if (L[k]) L[k].alpha = cur.warm;
      for (const k of S.spr_cool) if (L[k]) L[k].alpha = cur.shade;
    };
    const P = OpenSeadragon.Point, dk = S.dusk;
    const post = (g, ti, pd) => { if (L && (cur.warm > 0.004 || cur.shade > 0.004)) TinyLight.drawMap(g, ti, pd, base(), W); };
    post.z = 0.5;   // after light.js (towers mix), before the sprites (1)
    const post2 = (g, ti, pd) => {   // light on the sprites + the dusk grade over the map rect
      if (L) TinyLight.drawMap(g, ti, pd, spr(), W);
      if (cur.dusk < 0.004) return;
      const a = ti.imageToViewerElementCoordinates(new P(0, 0)), b = ti.imageToViewerElementCoordinates(ti.source.dimensions);
      const cw = g.canvas.width, ch = g.canvas.height, x = Math.max(0, a.x * pd), y = Math.max(0, a.y * pd);
      const w = Math.min(cw, b.x * pd) - x, h = Math.min(ch, b.y * pd) - y;
      if (w <= 0 || h <= 0) return;
      g.save(); g.setTransform(1, 0, 0, 1, 0, 0);
      g.globalCompositeOperation = dk.blend; g.globalAlpha = dk.a * cur.dusk; g.fillStyle = dk.hex; g.fillRect(x, y, w, h);
      g.restore();
    };
    post2.z = 2.5;   // after the sprites (1) and light.js sprite light (2)
    (TF.postDraw = TF.postDraw || []).push(post, post2);
    TF.postDraw.sort((p, q) => (p.z || 0) - (q.z || 0));
    TF.towerLights = () => cur.lights;

    let last = "", draws = 0;
    const apply = st => {   // redraw the map only when the look moved by a step (redraw_step: few redraws, CPU phones)
      const key = KEYS.map(k => Math.round(st[k] / S.redraw_step)).join("|") + (L ? "L" : "");
      cur.lights = st.lights;
      if (key === last) return;
      last = key; cur = st; setAlphas(); viewer.forceRedraw(); draws++;
    };

    // --- real time ----------------------------------------------------------------------------------------------
    let mode = "real";   // real | anim | hold | back
    const tick = () => {
      if (mode !== "real") return;
      const st = real();
      if (st.rel >= TL[0].t - S.preload_min && st.rel <= TL[TL.length - 1].t) ensure();
      apply(st);
    };
    setInterval(tick, S.realtime_every_s * 1000);
    tick();

    // --- the 60 s toggle ------------------------------------------------------------------------------------------
    let raf = 0, tA = 0, lastF = 0, from = null, tB = 0;
    const frame = now => {
      raf = 0;
      if (mode !== "anim" && mode !== "back") return;
      if (now - lastF >= 1000 / A.fps - 2) {
        lastF = now;
        if (mode === "anim") {
          const u = Math.min(1, (now - tA) / (A.seconds * 1000)), m = lerp(A.from_min, A.to_min, u);
          apply({ ...at(m), lights: m >= S.lights.on_after_min });
          if (u >= 1) { mode = "hold"; return; }
        } else {
          const u = Math.min(1, (now - tB) / (A.back_s * 1000)), to = real(), st = {};
          for (const k of KEYS) st[k] = lerp(from[k], to[k], u);
          apply({ ...st, lights: u < 1 ? from.lights && to.lights : to.lights });
          if (u >= 1) { mode = "real"; return; }
        }
      }
      raf = 1; TF.frame.request(frame, "sunset");   // one shared frame loop (DECISIONS T28)
    };
    const set = async on => {
      if (on) {
        await ensure();
        mode = "anim"; tA = performance.now(); lastF = 0;
      } else {
        if (mode === "real") return;
        mode = "back"; from = { ...cur }; tB = performance.now(); lastF = 0;
      }
      if (!raf) { raf = 1; TF.frame.request(frame, "sunset"); }
    };
    return { set, ensure, clock, real, get mode() { return mode; }, get state() { return { ...cur }; }, get ready() { return !!L; }, get draws() { return draws; } };
  }
  return { init, sunUTC, local };
})();
