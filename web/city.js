// #24 city mode (DECISIONS T34): the overlays of each district (street life, towers / light) are loaded by what is on
// screen. config.json city.districts = [{name, box (map px), offset (its px -> map px), size, data: {life, light,
// towers}}]. A district's data load when its box comes within view.load_margin screens of the view and are freed
// (GPU memory) after view.unload_after_s out of that range; street life for at most view.max_life districts at once
// (the one under the screen centre first). Each district's overlays run on map.sub(offset): their code and data stay as for one
// district. Per-frame work: none here (a throttled check on view change); the overlays cull by view as before (T30).
// T69: entries with piece: true are street-life pieces of the fill / seam areas (life only; cover = where their streets are).
"use strict";
window.TinyCity = (() => {
  function init(map, C, o) {
    const V = C.view || {}, margin = V.load_margin ?? 0.5, unloadMs = (V.unload_after_s ?? 30) * 1000, maxLife = V.max_life ?? 2;
    const ds = C.districts.map(d => ({ ...d, sub: null, life: null, lifeP: null, light: null, towers: null, out: 0 }));
    let lifeWant = false, tm = 0, ut = 0, lastCheck = 0;   // tm: the next view check, ut: the next unload check (own timers)
    const subOf = d => d.sub || (d.sub = map.sub(d.offset[0], d.offset[1], d.size[0], d.size[1]));
    const dist = (b, x, y) => Math.hypot(Math.max(b[0] - x, 0, x - b[2]), Math.max(b[1] - y, 0, y - b[3]));
    // T69: distance (map px) of the view centre to the district's cover (its own px; a life piece's streets), 0 inside.
    // Was the bounding box: a union-crop district's box holds whole other districts, so the fallback picked the wrong one
    const near = d => d.cover.reduce((m, c) => Math.min(m, dist(c, map.cx, map.cy)), Infinity);
    const under = d => d.cover.some(c => c[0] <= map.cx && map.cx < c[2] && c[1] <= map.cy && map.cy < c[3]);
    const inRange = d => {
      const mw = map.vw / map.s * (0.5 + margin), mh = map.vh / map.s * (0.5 + margin), b = d.box;
      return b[0] < map.cx + mw && map.cx - mw < b[2] && b[1] < map.cy + mh && map.cy - mh < b[3];
    };
    const freePics = inst => { for (const L of (inst && inst.layers) || []) for (const p of L.lv || []) if (p && p.free) p.free(); if (inst && inst.free) inst.free(); };   // #33 towers: + occluders
    function unload(d) {
      if (d.life) { d.life.destroy(); d.life = null; }
      d.lifeP = null;
      freePics(d.light); freePics(d.towers); d.light = d.towers = null;
      if (d.sub) { d.sub.destroy(); d.sub = null; }
      d.loaded = false; o.onChange && o.onChange();
    }
    function startLife(d) {
      if (d.lifeP || !d.data.life) return;
      const sub = subOf(d);
      d.lifeP = o.life(d, sub).then(L => {
        if (d.lifeP === null || d.sub !== sub) { L.destroy(); return; }   // unloaded meanwhile
        d.life = L; L.set(lifeWant); o.onChange && o.onChange();
      }).catch(e => console.warn("no street life:", d.name, e));
    }
    function stopLife(d) { if (d.life) { d.life.destroy(); d.life = null; } d.lifeP = null; }
    function load(d) {
      d.loaded = true;
      const sub = subOf(d);
      if (d.data.light || d.data.towers) o.extras(d, sub).then(r => { if (d.sub !== sub) { freePics(r.light); freePics(r.towers); return; } d.light = r.light; d.towers = r.towers; })
        .catch(e => console.warn("no light / towers:", d.name, e));
    }
    function check() {
      clearTimeout(tm); tm = 0;
      // #24 perf: never while the view moves (deep zoom / pan): starting a district's life (parse + populate) or its
      // light / towers in the middle of a zoom gave 30-50 ms frames at DPR 2. The move's end runs the check.
      if (map.moving) { later(300); return; }
      lastCheck = performance.now();
      const now = performance.now(), want = [];
      for (const d of ds) {
        if (inRange(d)) { d.out = 0; if (!d.loaded) load(d); want.push(d); }
        else if (d.loaded) { if (!d.out) d.out = now; else if (now - d.out > unloadMs) unload(d); }
      }
      // street life: the max_life in-range districts, the one under the screen centre first (a running one keeps its
      // place while the centre stays on it: no flip-flop where districts overlap), then the nearest; others stop at once
      // (GPU memory: one district's life ~40 MB of the 48 MB budget, T38)
      // T69: 0 = its px under the centre, 1 = its streets under the centre (a main district's life covers its whole
      // mosaic frame, also where another district's px show; a life piece only its cover), 2 = neither; then running
      // first, then the nearest cover
      const streets = d => !d.piece && d.offset[0] <= map.cx && map.cx < d.offset[0] + d.size[0] && d.offset[1] <= map.cy && map.cy < d.offset[1] + d.size[1];
      const key = d => (under(d) ? 0 : streets(d) ? 1 : 2) * 1e10 + (d.life || d.lifeP ? 0 : 1) * 1e9 + near(d);
      const lifeOn = lifeWant ? want.filter(d => d.data.life).sort((a, b) => key(a) - key(b)).slice(0, maxLife) : [];
      for (const d of ds) if (!lifeOn.includes(d) && (d.life || d.lifeP)) stopLife(d);
      for (const d of lifeOn) startLife(d);
      const main = lifeOn[0];
      window.tinyLife = main && main.life ? main.life : null;   // headless checks (qa_perf: sprite scale)
      // T69: the unload check has its own timer. It used to sit in tm, and later() ignores every view change while tm
      // is set: after a pan, life stayed on the old district for up to unload_after_s (30 s)
      if (ds.some(d => d.loaded && d.out) && !ut) ut = setTimeout(() => { ut = 0; check(); }, unloadMs + 50);
    }
    const later = (ms = 250) => { if (!tm) tm = setTimeout(check, Math.max(0, ms - (performance.now() - lastCheck))); };
    map.on("change", () => later());
    check();
    return {
      districts: ds,
      // street life on / off for every district (the button): a district's life is made when it is first wanted
      setLife(v) { lifeWant = v; for (const d of ds) if (d.life) d.life.set(v); check(); },
      get lifeOn() { return lifeWant; },
      get lifeReady() { return ds.some(d => d.life); },
      check,
    };
  }
  return { init };
})();
