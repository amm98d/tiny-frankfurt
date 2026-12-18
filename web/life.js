// #9 street life: cars, trams, bikes, boats, people + river glints. #27: a GL layer of the map's one canvas (web/map.js).
// Data: tiles/<district>_life/life.json (pipeline/09_life.py): paths in map (mosaic) pixels + occlusion / deck mask chunks.
// #16 sharp pixel art: everything is drawn on an integer pixel grid (1 life px = S device px, S integer). #6 mobile perf:
// the canvas itself is that grid (S x fewer px per side than a devicePixelRatio canvas, no second full-screen blit); the
// browser scales it x S with nearest neighbour (CSS size + translate in whole device px, so still crisp). Sprites are
// pre-made direction frames (cars/trams/boats: rendered once per zoom step from small box models, 16 headings; people +
// bikes: hand-made pixel grids, 4 directions with mirroring), drawn at integer positions, no rotation, no alpha, solid
// 1-px outline. #15 "game scale": zoomed out, sprites grow (gain G, config life.view.game) so life reads at the default view.
// Deterministic: seeded PRNG, fixed time step per frame.
// #6 mobile perf v2 (A34 still not smooth): all sprites live in one atlas canvas (one texture, batched draws); the building
// mask + edge fade are one cached canvas per view (idle frame = 1 cut instead of N chunks + 4 gradients); an idle view is
// drawn only as often as the fastest visible sprite can move ui.perf.life_redraw_px life px (default phone view ~15 fps,
// zoomed in = every frame; same look: positions are whole life px anyway); paths outside the view are skipped.
// Two canvases: water (shimmer, glints, wakes, boats; redrawn whole, cheap) under street (cars, trams, bikes, people):
// the street layer is redrawn only in 16 px tiles where a sprite moved / changed frame (most sprites at the default view
// move ~2 px per second, so most of the street layer stays as it is from frame to frame).
"use strict";
window.TinyLife = (() => {
  const bake = (w, h, paint) => window.TF.bake(w, h, paint);   // helper images (DECISIONS T28): ImageBitmaps, not canvases
  const KINDS = ["shimmer", "glint", "boat", "tram", "car", "bike", "walk", "crowd", "train"];   // train: #28 (?trains=0 = off)

  function rng(seed) {  // mulberry32
    let a = seed >>> 0;
    return () => {
      a = (a + 0x6d2b79f5) | 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }
  const hex = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16));
  const css = c => `rgb(${c.join(",")})`;
  const lerp = (a, b, t) => a + (b - a) * Math.max(0, Math.min(1, t));

  // A path in map px; cum = metres along it (map px -> ground metres with the inverse projection).
  // Per segment: perp = map px per metre across, (tx,ty) / (nx,ny) = map px of 1 m along / to the left, hd = ground heading (rad).
  function makePath(flat, Ainv, A) {
    const n = flat.length / 2, xs = new Float32Array(n), ys = new Float32Array(n), cum = new Float32Array(n);
    const perp = new Float32Array(n), nx = new Float32Array(n), ny = new Float32Array(n);
    const tx = new Float32Array(n), ty = new Float32Array(n), hd = new Float32Array(n);
    for (let i = 0; i < n; i++) { xs[i] = flat[2 * i]; ys[i] = flat[2 * i + 1]; }
    for (let i = 1; i < n; i++) {
      const dx = xs[i] - xs[i - 1], dy = ys[i] - ys[i - 1];
      const wx = Ainv[0] * dx + Ainv[1] * dy, wy = Ainv[2] * dx + Ainv[3] * dy;
      const m = Math.hypot(wx, wy) || 1e-6;
      cum[i] = cum[i - 1] + m;
      tx[i - 1] = dx / m; ty[i - 1] = dy / m;
      hd[i - 1] = Math.atan2(wy, wx);
      const px = A[0] * -wy / m + A[1] * wx / m, py = A[2] * -wy / m + A[3] * wx / m;
      perp[i - 1] = Math.hypot(px, py);
      nx[i - 1] = px; ny[i - 1] = py;
    }
    if (n > 1) { tx[n - 1] = tx[n - 2]; ty[n - 1] = ty[n - 2]; hd[n - 1] = hd[n - 2]; perp[n - 1] = perp[n - 2]; nx[n - 1] = nx[n - 2]; ny[n - 1] = ny[n - 2]; }
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (let i = 0; i < n; i++) { x0 = Math.min(x0, xs[i]); x1 = Math.max(x1, xs[i]); y0 = Math.min(y0, ys[i]); y1 = Math.max(y1, ys[i]); }
    return { xs, ys, cum, perp, nx, ny, tx, ty, hd, len: cum[n - 1], n, box: [x0, y0, x1, y1], agents: [] };
  }

  // segment index i with cum[i] <= d < cum[i+1], starting from a hint
  function seg(p, d, i) {
    i = Math.max(0, Math.min(p.n - 2, i | 0));
    while (i > 0 && d < p.cum[i]) i--;
    while (i < p.n - 2 && d >= p.cum[i + 1]) i++;
    return i;
  }

  // hand-made pixel grids (#16). h skin, s shirt, l legs, b bike frame, w wheel, d ground shadow; anchor = bottom centre.
  const PERSON = {
    walk: [["hh.", "ss.", "ss.", "ll.", "l.d"], ["hh.", "ss.", "ss.", "ll.", ".ld"]],
    still: [["hh.", "ss.", "ss.", "ll.", "lld"]],
  };
  const BIKE = {
    E: [["...h..", "..ss..", "..slb.", "wwlbww", "ww..ww"], ["...h..", "..ss..", "..sb..", "ww.bww", "wwl.ww"]],
    N: [[".h.", "sss", ".s.", ".l.", ".w.", ".w."], [".h.", "sss", ".s.", "l..", ".w.", ".w."]],
    S: [[".h.", "sss", "bsb", ".l.", ".w.", ".w."], [".h.", "sss", "bsb", "..l", ".w.", ".w."]],
  };

  // #28 trains at the Hauptbahnhof (data: tiles/<d>_trains/trains.json from pipeline/21_trains.py, config trains; ?trains=0 = off).
  // Routes run from a platform's stop point out to the map edge (metres d along them grow outwards). A timetable is made
  // here at one constant daytime-peak rate (owner: no time of day; arrivals per hour by class, dwell, directions),
  // deterministic per seed; page load = a moment with trains moving and standing (config first_look): every train
  // arrives (cruise, then brakes to the stop point), waits, and reverses out (terminus). Platform + switch occupancy is
  // booked per train (switch ids + metres on each route), so two trains never use one switch / platform at once.
  // A train body spans [e, e + len] on its route (e = east end, the hall side): arriving e = front, departing e = tail.
  function trainsSetup(TD, data, V, Ainv, A) {
    if (!TD || !TD.routes || !TD.routes.length) return null;
    const C = TD.cfg, MV = C.move, R = rng(data.seed * 131 + 28);
    V.min_scale.train = C.view.min_scale; V.full_scale.train = C.view.min_scale;
    V.gain = { ...(V.gain || {}), train: C.view.gain };
    const routes = TD.routes.map(r => ({ ...r, p: makePath(r.pts, Ainv, A) }));
    // per platform + direction: arrival route (i) and departure route (o); they differ where OSM marks the running direction
    const plats = TD.platforms.map(pf => {
      const by = {};
      for (const i of pf.routes) { const r = routes[i], k = TD.dirs[r.dir].key; (by[k] || (by[k] = {}))[r.way ? "i" : "o"] = r; }
      for (const k in by) { by[k].i = by[k].i || by[k].o; by[k].o = by[k].o || by[k].i; }
      return { ...pf, book: [], by };
    });
    const pfOf = Object.fromEntries(plats.map((p, i) => [p.ref, i]));
    // ---- car models (metres; x along, cab / nose at +x; y left; z up) ----
    const box = (x0, x1, y0, y1, z0, z1, col) => ({ x0, x1, y0, y1, z0, z1, col });
    const models = [], modelIx = {};
    function model(car, kind) {
      const k = `${car}|${kind}`;
      if (k in modelIx) return modelIx[k];
      const cd = C.cars[car], lv = C.liveries[cd.livery], [len, ht] = cd[kind], L = (len - (C.view.gap_m || 0)) / 2, w = C.wid_m / 2;   // gap: dark gangway between cars
      const col = Object.fromEntries(["body", "stripe", "glass", "roof", "skirt", "front"].map(c => [c, hex(lv[c])]));
      const cab = kind !== "M", nose = kind === "E" || kind === "L" ? cd.nose_m || 0 : 0, loco = kind === "L";
      const side = z => {
        const u = z / ht;
        if (u < 0.07) return col.skirt;
        if (u >= lv.band[0] && u < lv.band[1]) return col.stripe;
        if (!loco) for (const [a, b] of lv.win) if (u >= a && u < b) return col.glass;
        return col.body;
      };
      const xe = L - nose;   // end of the full-height body
      const bodyCol = (f, x, y, z) => {
        if (f === "top") return cab && !nose && x > L - 1.5 ? col.front : col.roof;
        if (f === "back") return col.skirt;
        if (f === "front") {
          if (!cab) return col.skirt;
          const u = z / ht;
          return !nose && u > 0.55 && u < 0.82 ? col.glass : u < 0.07 ? col.skirt : col.front;
        }
        if (cab && !nose && x > L - 1.5) { const u = z / ht; return u > 0.55 && u < 0.82 ? col.glass : u < 0.07 ? col.skirt : col.front; }
        if (loco && x > xe - 2.2 && z / ht > 0.5 && z / ht < 0.78) return col.glass;   // cab side window
        return side(z);
      };
      const boxes = [box(-L, xe, -w, w, 0, ht, bodyCol)];
      if (nose > 0) {   // tapered cab: windscreen step, then the low nose
        const xm = L - nose * 0.5;
        boxes.push(box(xe, xm, -0.94 * w, 0.94 * w, 0, 0.82 * ht, (f, x, y, z) => f === "top" ? col.glass : z / ht > 0.5 ? col.glass : f === "front" ? col.front : side(z)));
        boxes.push(box(xm, L, -0.72 * w, 0.72 * w, 0, 0.5 * ht, (f, x, y, z) => f === "top" ? col.front : z / ht < 0.07 ? col.skirt : col.front));
      }
      models.push(boxes);
      return (modelIx[k] = models.length - 1);
    }
    // consist (east -> west): {m, len, east: nose / cab faces east}
    function consist(t) {
      const n = t.n[Math.floor(R() * t.n.length)], units = t.units[Math.floor(R() * t.units.length)], cd = C.cars[t.car], out = [];
      for (let u = 0; u < units; u++) {
        const seq = [];
        t.consist.forEach((kd, i) => {
          if (kd === "M") { for (let j = 0; j < n; j++) seq.push({ kd, east: false }); }
          else seq.push({ kd, east: i === 0 });
        });
        for (const c of seq) out.push({ m: model(t.car, c.kd), len: cd[c.kd][0], east: c.east });
      }
      let off = 0;
      for (const c of out) { c.off = off; off += c.len; }
      return { cars: out, len: off };
    }
    for (const [name, t] of Object.entries(C.types)) for (const kd of t.consist) model(t.car, kd);   // all models up front (sprites in prep)
    // ---- kinematics: arrival from the map edge (cruise, brake to 0 at d = 0); departure from rest (accelerate, cruise) ----
    const v1 = MV.v_in_kmh / 3.6, bk = MV.brake_ms2, Db = v1 * v1 / (2 * bk), v2 = MV.v_out_kmh / 3.6, ac = MV.accel_ms2, Da = v2 * v2 / (2 * ac);
    const tIn = (D, x) => x >= Db ? (D - Math.max(x, 0)) / v1 : (D - Db) / v1 + (v1 - Math.sqrt(2 * bk * Math.max(x, 0))) / bk;   // front reaches x
    const fIn = (D, tau) => { const tc = (D - Db) / v1; return tau < tc ? D - v1 * tau : Math.max(0, (v1 - bk * (tau - tc)) ** 2 / (2 * bk)); };
    const tOut = x => x <= Da ? Math.sqrt(2 * Math.max(x, 0) / ac) : v2 / ac + (x - Da) / v2;   // east end reaches x
    const eOut = tau => tau < v2 / ac ? ac * tau * tau / 2 : Da + v2 * (tau - v2 / ac);
    // ---- timetable ----
    const pickW = obj => { const e = Object.entries(obj); let r = R() * e.reduce((s, x) => s + x[1], 0); for (const [k, w] of e) if ((r -= w) <= 0) return k; return e[e.length - 1][0]; };
    const sw = new Map();   // switch id -> [[from, to], ...]
    const mov = [];          // booked trains, sorted by tA (arrival start)
    const free = (list, a, b, gap) => !list.some(([x, y]) => a < y + gap && b > x - gap);
    const tally = { asked: 0, booked: 0, len: 0, pf: 0, sw: 0 };   // QA: why trains were not booked
    function tryBook(ev, t0) {
      const cl = C.classes[ev.cls], seen = new Set(), order = cl.platforms.slice();
      for (let i = order.length - 1; i > 0; i--) { const j = Math.floor(R() * (i + 1)); [order[i], order[j]] = [order[j], order[i]]; }
      for (const ref of order) {
        if (seen.has(ref)) continue;
        seen.add(ref);
        const pi = pfOf[ref], pf = plats[pi];
        if (pi === undefined || pf.use_m < ev.tr.len) { tally.len++; continue; }
        const ok = Object.fromEntries(Object.entries(cl.dirs).filter(([k]) => pf.by[k]));
        if (!Object.keys(ok).length) continue;
        const din = pickW(ok);
        let dout = din;
        if (R() < (cl.through || 0)) { const o = { ...ok }; if (Object.keys(o).length > 1) delete o[din]; dout = pickW(o); }
        const ri = pf.by[din].i, ro = pf.by[dout].o, Dn = ri.p.len, Do = ro.p.len, len = ev.tr.len;
        const tS = t0 + tIn(Dn, 0), tD = tS + ev.dwell, tE = tD + tOut(Do);
        const near = Math.min(450, Dn, Do), pA = t0 + tIn(Dn, near), pB = tD + tOut(near);
        if (!free(pf.book, pA, pB, C.platform_gap_s)) { tally.pf++; continue; }
        const need = [];
        for (let i = 0; i < ri.sw.length; i += 2) { const id = ri.sw[i], x = ri.sw[i + 1]; need.push([id, t0 + tIn(Dn, x), x - len > 0 ? t0 + tIn(Dn, x - len) : tD + tOut(x)]); }
        for (let i = 0; i < ro.sw.length; i += 2) { const id = ro.sw[i], x = ro.sw[i + 1]; need.push([id, x - len > 0 ? tD + tOut(x - len) : tD, tD + tOut(x)]); }
        if (!need.every(([id, a, b]) => free(sw.get(id) || [], a, b, C.gap_s))) { tally.sw++; continue; }
        for (const [id, a, b] of need) { let l = sw.get(id); if (!l) sw.set(id, l = []); l.push([a, b]); }
        pf.book.push([pA, pB]);
        return { ...ev, pf: pi, ri, ro, tA: t0, tS, tD, tE };
      }
      return null;
    }
    let planned = null;
    function plan(t0, t1) {
      const evs = [];
      for (const [cls, ph] of Object.entries(C.per_hour)) {
        let t = t0 + R() * 3600 / Math.max(ph, 1e-3);
        for (let guard = 0; t < t1 && guard < 2000; guard++) {
          const rate = ph;
          evs.push({ t, cls });
          t += 3600 / rate * (0.55 + 0.9 * R());   // roughly even, like a timetable
        }
      }
      evs.sort((a, b) => a.t - b.t);
      for (const e of evs) {
        const cl = C.classes[e.cls];
        const types = Object.entries(C.types).filter(([, t]) => t.class === e.cls);
        if (!types.length) continue;
        const tn = pickW(Object.fromEntries(types.map(([k, t]) => [k, t.share])));
        const tr = consist(C.types[tn]);
        const dm = cl.stay && R() < cl.stay ? cl.stay_s : cl.dwell_s;   // compressed clock: short waits, some trains stand longer
        const ev = { cls: e.cls, type: tn, tr, dwell: dm[0] + R() * (dm[1] - dm[0]) };
        tally.asked++;
        for (const d of C.retry_s) { const b = tryBook(ev, e.t + d); if (b) { mov.push(b); tally.booked++; break; } }
      }
      mov.sort((a, b) => a.tA - b.tA);
      // forget what is long gone (bookings + trains)
      const old = t0 - (C.keep_s || 1800);
      for (const l of sw.values()) for (let i = l.length - 1; i >= 0; i--) if (l[i][1] < old) l.splice(i, 1);
      for (const pf of plats) pf.book = pf.book.filter(b => b[1] >= old);
      while (mov.length && mov[0].tE < old) mov.shift();
      planned = t1;
    }
    function ensure(t) {
      const ch = C.plan_chunk_s || 600;   // small chunks: planning never takes one long frame
      if (planned === null) plan(t - C.plan_back_s, t + ch);
      while (planned < t + ch / 2) plan(planned, planned + ch);
    }
    // trains on the map at time t: [{m (movement), r (route), e (east end, m)}]
    const act = [];
    function active(t) {
      ensure(t);
      act.length = 0;
      for (const m of mov) {
        if (m.tA > t) break;
        if (m.tE <= t) continue;
        if (t < m.tS) act.push({ m, r: m.ri, e: fIn(m.ri.p.len, t - m.tA) });
        else if (t < m.tD) act.push({ m, r: m.ri, e: 0 });
        else act.push({ m, r: m.ro, e: eOut(t - m.tD) });
      }
      return act;
    }
    // page load (t = 0 of the timetable): the first moment within first_look.search_s with enough trains moving + standing
    function firstLook() {
      const F = C.first_look || {};
      let best = 0, score = -1;
      for (let t = 0; t <= (F.search_s || 0); t += F.step_s || 5) {
        const a = active(t), m = a.filter(x => t < x.m.tS || t >= x.m.tD), mv = m.length, st = a.length - mv;
        const nr = m.filter(x => x.e < (F.near_m || 700)).length;   // moving close to the platforms / hall (seen in a close-up too)
        if (mv >= (F.moving || 0) && nr >= (F.near || 0) && st >= (F.standing || 0)) return t;
        const sc = Math.min(nr, F.near || 0) * 1e4 + Math.min(mv, F.moving || 0) * 100 + Math.min(st, F.standing || 0);
        if (sc > score) { score = sc; best = t; }
      }
      return best;
    }
    const routeBox = routes.reduce((b, r) => [Math.min(b[0], r.p.box[0]), Math.min(b[1], r.p.box[1]), Math.max(b[2], r.p.box[2]), Math.max(b[3], r.p.box[3])], [1e9, 1e9, -1e9, -1e9]);
    return { models, active, box: routeBox, vmax: Math.max(v1, v2), fade: C.view.fade_m, dirs_n: C.view.dirs || 256, mov, plats, dirs: TD.dirs, tally, firstLook };
  }

  function init(data, map, opts) {
    const V = data.view, W = data.size[0], H = data.size[1];
    const A = [data.A[0][0], data.A[0][1], data.A[1][0], data.A[1][1]];
    const det = A[0] * A[3] - A[1] * A[2];
    const Ainv = [A[3] / det, -A[1] / det, -A[2] / det, A[0] / det];
    const UP = data.up_px_per_m;
    const pxmMax = Math.max(Math.hypot(A[0], A[2]), Math.hypot(A[1], A[3]));  // most map px per ground metre
    const bh = (() => { const x = Ainv[1], y = Ainv[3], m = Math.hypot(x, y); return [x / m, y / m]; })();  // ground dir that runs down-screen (to the camera)
    const R = rng(data.seed * 7919 + 1);
    const T = Object.fromEntries(KINDS.map(kd => [kd, []]));      // agents by kind
    const paths = Object.fromEntries(KINDS.map(kd => [kd, []]));
    const pick = a => a[Math.floor(R() * a.length) % a.length];
    const vis = data.vis || {};
    const sv = V.spawn_vis ?? 1;
    const seen = (list, i) => sv + (1 - sv) * (list ? list[i] ?? 1 : 1);   // spawn weight: visible share of the path
    const SP = V.sprite, ND = SP.dirs, OUTL = hex(SP.outline), PP = V.people;
    const dirOf = h => ((Math.round(h / (2 * Math.PI / ND)) % ND) + ND) % ND;

    // ---- build paths + agents (counts from density per km, capped; deterministic) ----
    // outside the centre (it.z = share outside, 09_life zone) density x view.outside_boost; the cap scale comes from the
    // plain densities, so the centre keeps its numbers and the neighbourhoods get busier
    const OB = opts.outside === false ? {} : V.outside_boost || {};
    // fixed(it): a path with its own exact density (motorways / trunk roads): outside the cap total, no cap scale, no boost
    function populate(kind, list, perKm, make, minLen = 0, fixed = () => false) {
      list = list.filter(it => it.p.len >= minLen);
      const total = list.reduce((s, it) => s + (fixed(it) ? 0 : it.p.len / 1000 * perKm(it)), 0);
      const totalF = list.reduce((s, it) => s + (fixed(it) ? it.p.len / 1000 * perKm(it) : 0), 0);
      const scale = Math.min(1, V.caps[kind] / Math.max(total, 1e-6));
      const scaleF = Math.min(1, (V.caps[kind + "_main"] ?? Infinity) / Math.max(totalF, 1e-6));   // own cap (safety for huge districts)
      const ob = (OB[kind] ?? 1) - 1;
      let acc = R();
      for (const it of list) {
        acc += it.p.len / 1000 * perKm(it) * (fixed(it) ? scaleF : scale * (1 + ob * (it.z || 0)));
        const n = Math.floor(acc);
        acc -= n;
        for (let j = 0; j < n; j++) {
          const a = make(it, ((j + 0.15 + 0.7 * R()) / n) * it.p.len);
          a.p = it.p; a.rank = R(); a.si = 0; a.id = T[kind].length + 1e5 * KINDS.indexOf(kind);
          it.p.agents.push(a);
          T[kind].push(a);
        }
        it.p.agents.sort((a, b) => a.d - b.d);
      }
      paths[kind] = paths[kind].concat(list.map(it => it.p));
    }
    const car = V.car, zn = data.zone || {};
    populate("car", data.roads.map((r, i) => ({ p: makePath(r.slice(1), Ainv, A), c: data.road_classes[r[0]], w: seen(vis.roads, i), z: (zn.roads || [])[i] })),
      it => it.c.per_km * (it.c.fixed ? 1 : it.w),
      (it, d) => ({ d, v0: it.c.kmh / 3.6 * (1 + (it.c.jitter ?? car.speed_jitter) * (2 * R() - 1)), ph: R() * 6.28, ci: Math.floor(R() * car.colours.length), len: car.len_m }),
      0, it => !!it.c.fixed);
    const tram = V.tram;
    populate("tram", data.trams.map((t, i) => ({ p: makePath(t, Ainv, A), w: seen(vis.trams, i) })), it => data.trams_cfg.per_km * it.w,
      (it, d) => ({ d, v0: data.trams_cfg.kmh / 3.6 * (0.9 + 0.2 * R()), ph: R() * 6.28, li: Math.floor(R() * tram.liveries.length), len: tram.len_m }), tram.min_path_m || 0);
    const wk = V.walk;
    const person = () => ({ skin: pick(wk.skin), shirt: pick(wk.shirt), legs: pick(wk.legs), ph: R() * 6.28 });
    const flags = data.walk_flags || [];
    const walkers = data.walks.map((t, i) => ({ p: makePath(t, Ainv, A), w: seen(vis.walks, i), crowd: flags[i] >= 1, z: (zn.walks || [])[i] }));
    populate("walk", walkers, it => data.walk_cfg.per_km * it.w,
      (it, d) => ({ d, v0: (wk.speed_ms[0] + R() * (wk.speed_ms[1] - wk.speed_ms[0])) * (R() < 0.5 ? -1 : 1), ...person(), len: 0 }));
    const cr = data.walk_cfg.crowd;
    if (cr) {  // groups strolling / standing on plazas + the river promenade (own path objects: no queueing with walkers)
      const cw = walkers.filter(it => it.crowd).map(it => ({ p: makePath(data.walks[walkers.indexOf(it)], Ainv, A), w: it.w, z: it.z }));
      populate("crowd", cw, it => cr.per_km * it.w, (it, d) => {
        const n = cr.size[0] + Math.floor(R() * (cr.size[1] - cr.size[0] + 1)), m = [];
        for (let j = 0; j < n; j++) {
          const r = cr.spread_m * Math.sqrt(R()), t = R() * 6.283;
          m.push({ ...person(), da: r * Math.cos(t), dn: r * Math.sin(t) });
        }
        m.sort((p, q) => p.dn - q.dn);
        const still = R() < cr.still;
        return { d, v0: still ? 0 : (cr.speed_ms[0] + R() * (cr.speed_ms[1] - cr.speed_ms[0])) * (R() < 0.5 ? -1 : 1), m, len: 0 };
      });
    }
    // #16 cyclists: OSM cycleways, bike lanes, promenade (one direction per path, no queueing)
    const bcl = (data.bikes_cfg || {}).classes || [];
    populate("bike", (data.bikes || []).map((b, i) => ({ p: makePath(b.slice(1), Ainv, A), c: bcl[b[0]], w: seen(vis.bikes, i), z: (zn.bikes || [])[i] })),
      it => it.c.per_km * it.w, (it, d) => ({ d, v0: it.c.kmh / 3.6 * (0.8 + 0.4 * R()), ...person(), bike: pick(PP.bike), len: 0 }));
    const btypes = Object.entries(V.boat.types).map(([k, t]) => ({ k, ...t }));
    const bshare = btypes.reduce((s, t) => s + t.share, 0);
    populate("boat", data.boats.map(b => ({ p: makePath(b.slice(1), Ainv, A) })), () => data.river_cfg.boats_per_km, (it, d) => {
      let r = R() * bshare, t = btypes[0];
      for (const bt of btypes) { if ((r -= bt.share) <= 0) { t = bt; break; } }
      return { d, v0: t.kmh / 3.6 * (0.85 + 0.3 * R()), ph: R() * 6.28, bt: t, len: t.len_m };
    });
    // glints + shimmer bands: short-lived marks drifting with the flow on the glint lanes
    paths.glint = data.glints.map(g => makePath(g, Ainv, A));
    const water = paths.glint.reduce((s, p) => s + p.len, 0) / 1000;
    function spawner(kind, c, perKm) {
      const re = (a, fresh) => {
        a.p = pick(paths.glint); a.d = R() * a.p.len; a.si = 0;
        a.L = c.len_m[0] + R() * (c.len_m[1] - c.len_m[0]);
        a.life = c.life_s[0] + R() * (c.life_s[1] - c.life_s[0]);
        a.age = fresh ? R() * a.life : 0;
        a.v0 = c.kmh / 3.6 * (0.7 + 0.6 * R());
      };
      if (paths.glint.length) for (let i = 0; i < Math.min(V.caps[kind], Math.round(water * perKm)); i++) { const a = { rank: R() }; re(a, true); T[kind].push(a); }
      return re;
    }
    const gl_ = V.glint, sh = V.shimmer || null;
    const reGlint = spawner("glint", gl_, data.river_cfg.glints_per_km);
    const reShim = sh ? spawner("shimmer", sh, data.river_cfg.shimmer_per_km || 0) : null;
    const wake = V.wake;
    const TRN = trainsSetup(opts.trains, data, V, Ainv, A);

    // ---- #16 sprite models (metres; x along, front +; y to the left; z up) -> colour per face + point ----
    const box = (x0, x1, y0, y1, z0, z1, col) => ({ x0, x1, y0, y1, z0, z1, col });
    const MODELS = {
      car: car.colours.map(h => {
        const C = hex(h), G = hex(car.glass), Wh = hex(car.wheel), HL = hex(car.light), TL = hex(car.tail);
        const L = car.len_m / 2, w = car.wid_m / 2, ht = car.hgt_m;
        return [
          box(-0.75 * L, -0.4 * L, -1.03 * w, 1.03 * w, 0, 0.3 * ht, () => Wh),
          box(0.4 * L, 0.75 * L, -1.03 * w, 1.03 * w, 0, 0.3 * ht, () => Wh),
          box(-L, L, -w, w, 0.22 * ht, 0.58 * ht, (f, x, y, z) =>
            (f === "front" || f === "back") && Math.abs(y) > 0.5 * w && z > 0.38 * ht ? (f === "front" ? HL : TL) : C),
          box(-0.5 * L, 0.42 * L, -0.88 * w, 0.88 * w, 0.58 * ht, ht, f => f === "top" ? C : G),
        ];
      }),
      // tram segment: "end" has the cab at the front (+x); the rear segment = end model turned by half a circle
      tram: tram.liveries.flatMap(lv => [true, false].map(end => {
        const body = hex(lv.body), band = hex(lv.band), ends = hex(lv.ends), roof = hex(tram.roof), gls = hex(tram.glass);
        const jt = hex(tram.joint), sk = hex(tram.skirt), Ls = tram.len_m / tram.segments / 2, w = tram.wid_m / 2, ht = tram.hgt_m;
        const zb = z => z < 0.09 * ht ? sk : z < 0.26 * ht ? band : z > 0.44 * ht && z < 0.77 * ht ? gls : null;
        return [box(-Ls, Ls, -w, w, 0, ht, (f, x, y, z) => {
          const cab = end && x > Ls - 1.6, joint = x < -Ls + 0.3 || (!end && x > Ls - 0.3);
          if (f === "top") return joint ? jt : cab ? ends : roof;
          if (f === "back" || (f === "front" && !end)) return jt;
          if (joint) return jt;
          const b = zb(z);
          if (b === gls || b === sk) return b;
          return cab || f === "front" ? ends : b || body;
        })];
      })),
      train: TRN ? TRN.models : [],
      boat: btypes.map(t => t.boxes.map(([f0, f1, wd, z0, z1, side, top, win]) => {
        const S = hex(side), Tp = hex(top), Wn = win ? hex(win) : null, hz = z1 - z0;
        return box(t.len_m / 2 - f1, t.len_m / 2 - f0, -wd / 2, wd / 2, z0, z1, (f, x, y, z) =>
          f === "top" ? Tp : Wn && z > z0 + 0.35 * hz && z < z0 + 0.8 * hz ? Wn : S);
      })),
    };

    // rasterise a model for heading dir at life px per map px kL (along) / kW (across + up): point-sampled faces (crisp),
    // painter's order (low first, then back to front), top = highlight, right-facing sides = shade, solid 1-px outline
    function render(boxes, dir, kL, kW, nd = ND) {
      const ph = dir * 2 * Math.PI / nd, c = Math.cos(ph), s = Math.sin(ph);
      const P = (x, y, z) => { const e = x * kL * c - y * kW * s, n = x * kL * s + y * kW * c; return [A[0] * e + A[1] * n, A[2] * e + A[3] * n - UP * z * kW]; };
      let x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
      for (const b of boxes) for (const x of [b.x0, b.x1]) for (const y of [b.y0, b.y1]) for (const z of [b.z0, b.z1]) {
        const q = P(x, y, z);
        x0 = Math.min(x0, q[0]); x1 = Math.max(x1, q[0]); y0 = Math.min(y0, q[1]); y1 = Math.max(y1, q[1]);
      }
      const ox0 = Math.floor(x0) - 1, oy0 = Math.floor(y0) - 1, w = Math.ceil(x1) - ox0 + 1, h = Math.ceil(y1) - oy0 + 1;
      const buf = new Uint8ClampedArray(w * h * 4);
      const depth = b => { const cx = (b.x0 + b.x1) / 2 * kL, cy = (b.y0 + b.y1) / 2 * kW; return (cx * c - cy * s) * bh[0] + (cx * s + cy * c) * bh[1]; };
      const order = boxes.slice().sort((p, q) => p.z0 - q.z0 || depth(p) - depth(q));
      for (const b of order) {
        const dx = b.x1 - b.x0, dy = b.y1 - b.y0, dz = b.z1 - b.z0;
        const faces = [
          ["back", [b.x0, b.y0, b.z0], [0, dy, 0], [0, 0, dz], -1, 0], ["front", [b.x1, b.y0, b.z0], [0, dy, 0], [0, 0, dz], 1, 0],
          ["right", [b.x0, b.y0, b.z0], [dx, 0, 0], [0, 0, dz], 0, -1], ["left", [b.x0, b.y1, b.z0], [dx, 0, 0], [0, 0, dz], 0, 1],
          ["top", [b.x0, b.y0, b.z1], [dx, 0, 0], [0, dy, 0], 0, 0]];
        for (const [f, O, U, Q, nx, ny] of faces) {
          let tone = SP.top;
          if (f !== "top") {
            const gx = nx * c - ny * s, gy = nx * s + ny * c;
            if (gx * bh[0] + gy * bh[1] <= 1e-3) continue;  // faces away from the camera
            const sx = A[0] * gx + A[1] * gy, sy = A[2] * gx + A[3] * gy;
            tone = sx / Math.hypot(sx, sy) > SP.shade_dot ? SP.shade : SP.lit;
          }
          const o = P(...O), u = P(...U), v = P(...Q), dt = u[0] * v[1] - u[1] * v[0];
          if (Math.abs(dt) < 1e-6) continue;
          const xs = [o[0], o[0] + u[0], o[0] + v[0], o[0] + u[0] + v[0]], ys = [o[1], o[1] + u[1], o[1] + v[1], o[1] + u[1] + v[1]];
          const i0 = Math.max(0, Math.floor(Math.min(...xs) - ox0 - 0.5)), i1 = Math.min(w - 1, Math.ceil(Math.max(...xs) - ox0));
          const j0 = Math.max(0, Math.floor(Math.min(...ys) - oy0 - 0.5)), j1 = Math.min(h - 1, Math.ceil(Math.max(...ys) - oy0));
          for (let j = j0; j <= j1; j++) for (let i = i0; i <= i1; i++) {
            const px = ox0 + i + 0.5 - o[0], py = oy0 + j + 0.5 - o[1];
            const a = (px * v[1] - py * v[0]) / dt, bb = (u[0] * py - u[1] * px) / dt;
            if (a < 0 || a >= 1 || bb < 0 || bb >= 1) continue;
            const col = b.col(f, O[0] + a * U[0] + bb * Q[0], O[1] + a * U[1] + bb * Q[1], O[2] + a * U[2] + bb * Q[2]);
            if (!col) continue;
            const q = 4 * (j * w + i);
            buf[q] = col[0] * tone; buf[q + 1] = col[1] * tone; buf[q + 2] = col[2] * tone; buf[q + 3] = 255;
          }
        }
      }
      outline(buf, w, h);
      return { buf, w, h, ax: -ox0, ay: -oy0 };
    }
    function outline(buf, w, h) {
      const on = new Uint8Array(w * h);
      for (let p = 0; p < w * h; p++) on[p] = buf[4 * p + 3] ? 1 : 0;
      for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) {
        const p = j * w + i;
        if (on[p]) continue;
        if ((i > 0 && on[p - 1]) || (i < w - 1 && on[p + 1]) || (j > 0 && on[p - w]) || (j < h - 1 && on[p + w])) {
          buf[4 * p] = OUTL[0]; buf[4 * p + 1] = OUTL[1]; buf[4 * p + 2] = OUTL[2]; buf[4 * p + 3] = 255;
        }
      }
    }
    function toCanvas(buf, w, h) {
      return bake(w, h, g => g.putImageData(new ImageData(buf, w, h), 0, 0));
    }
    // hand-made grid -> canvas (pal: char -> hex), mirrored for W; anchor bottom centre
    // m = integer pixel scale baked in (no scaled drawImage per frame)
    function grid(rows, pal, mirror, m = 1) {
      const h = rows.length * m, w = rows[0].length * m, buf = new Uint8ClampedArray(w * h * 4);
      for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) {
        const gi = Math.floor(i / m), ch = rows[Math.floor(j / m)][mirror ? rows[0].length - 1 - gi : gi], col = pal[ch];
        if (!col) continue;
        const q = 4 * (j * w + i), c = hex(col);
        buf[q] = c[0]; buf[q + 1] = c[1]; buf[q + 2] = c[2]; buf[q + 3] = 255;
      }
      return { buf, w, h, ax: Math.floor(rows[0].length / 2) * m, ay: h, fixed: true };   // size set by m, not by the zoom
    }
    // #27 (DECISIONS T29): life is a GL layer of the map (web/map.js). Sprites are pixel buffers (box models rendered per
    // zoom step, hand-made grids) packed into ONE atlas texture array (shelf packing, pages = layers; all pages full ->
    // cleared and refilled, gen++). Every visible agent = one instance (map px anchor, snapped to the integer life grid in
    // the vertex shader); glints, wakes, shimmer = solid rect instances. Buildings / trees in front (occlusion mask
    // chunks) and bridge decks (water layer only) are stencil bits; the soft map edge is in the fragment shader.
    // While the zoom moves, sprites of the last zoom step are scaled by the GPU (like the old CSS scaling, but positions
    // stay live); the new step's sprites are made once the zoom holds (time-sliced).
    const gl = map.gl, RK = map.R;
    const ATS = opts.atlas || 1024, ATP = opts.atlasPages || 4, AT = { t: null, page: 0, x: 0, y: 0, h: 0, gen: 0, cpu: [], dirty: [] };
    function atlasTex() {
      AT.t = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D_ARRAY, AT.t);
      gl.texStorage3D(gl.TEXTURE_2D_ARRAY, 1, gl.RGBA8, ATS, ATS, ATP);
      for (const [p, v] of [[gl.TEXTURE_MIN_FILTER, gl.NEAREST], [gl.TEXTURE_MAG_FILTER, gl.NEAREST], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]])
        gl.texParameteri(gl.TEXTURE_2D_ARRAY, p, v);
    }
    atlasTex();
    const cache = new Map(), latest = new Map();   // key -> sprite; fallback key (any zoom) -> last sprite made
    function resetAtlas() { AT.page = 0; AT.x = AT.y = AT.h = 0; AT.gen++; cache.clear(); latest.clear(); for (const c of AT.cpu) if (c) c.fill(0); }
    function flush() {   // changed rows of each page -> texture (once per frame, before drawing)
      AT.dirty.forEach((d, pg) => {
        if (!d || d[3] <= d[1]) return;
        gl.bindTexture(gl.TEXTURE_2D_ARRAY, AT.t);
        gl.texSubImage3D(gl.TEXTURE_2D_ARRAY, 0, 0, d[1], pg, ATS, d[3] - d[1], 1, gl.RGBA, gl.UNSIGNED_BYTE, AT.cpu[pg].subarray(d[1] * ATS * 4, d[3] * ATS * 4));
        d[1] = ATS; d[3] = 0;
      });
    }
    function pack(s) {   // s = {buf, w, h, ax, ay} -> slot {page, sx, sy, w, h, ax, ay, kb}
      const w = s.w, h = s.h;
      if (w + 1 > ATS || h + 1 > ATS) return null;   // never at our sizes
      if (AT.x + w + 1 > ATS) { AT.x = 0; AT.y += AT.h + 1; AT.h = 0; }
      if (AT.y + h + 1 > ATS) { if (AT.page < ATP - 1) { AT.page++; AT.x = AT.y = AT.h = 0; } else resetAtlas(); }
      // into the page's CPU copy; the changed rows go up once per frame (flush): many small uploads into a texture the
      // GPU is still drawing from can stall it
      const P = AT.cpu[AT.page] || (AT.cpu[AT.page] = new Uint8Array(ATS * ATS * 4)), src = s.buf;
      for (let j = 0; j < h; j++) P.set(src.subarray(j * w * 4, (j + 1) * w * 4), ((AT.y + j) * ATS + AT.x) * 4);
      const d = AT.dirty[AT.page] || (AT.dirty[AT.page] = [ATS, ATS, 0, 0]);
      d[1] = Math.min(d[1], AT.y); d[3] = Math.max(d[3], AT.y + h);
      const r = { page: AT.page, sx: AT.x, sy: AT.y, w, h, ax: s.ax, ay: s.ay, kb: s.fixed ? 0 : k };   // kb 0: never scaled (blit)
      AT.x += w + 1; AT.h = Math.max(AT.h, h);
      return r;
    }
    // sprite cache (zoom step x variant x direction). Missing + the zoom still moving (or this frame's build time used
    // up) -> the last sprite of that variant / direction from another zoom step, scaled (made later, `owed`)
    const Q = v => Math.round(Math.log2(v) * 16);   // ~4 % zoom steps
    let steady = true, buildT = 0, owed = false, mkMs = 0, dry = false;   // mkMs: sprite making time in this build
    const BUILD_MS = opts.buildMs || 6;
    function get(key, fb, make) {
      let s = cache.get(key);
      if (s) return s;
      const f = latest.get(fb);
      if (f && (!steady || performance.now() - buildT > BUILD_MS)) { owed = true; return f; }
      // #27 phone hitch: a kind seen for the first time (e.g. cars once the zoom crosses life.min_scale) has no fallback;
      // making all of its sprites in one build cost ~50 ms on a 4x slower CPU (centre). So a sprite without a fallback
      // is made only while the build is inside BUILD_MS (at least one per build); the rest are skipped (owed -> next builds)
      if (!f && !dry && mkMs > 0 && performance.now() - buildT > BUILD_MS) { owed = true; return null; }
      if (cache.size > SP.cache) resetAtlas();
      const t0 = performance.now();
      s = pack(make()); mkMs += performance.now() - t0; TF.frame.time("life:sprite", performance.now() - t0);
      if (!s) return f || null;
      cache.set(key, s); latest.set(fb, s);
      return s;
    }
    // #27 phone budget: a build asks for ~300 sprites, nearly all the same as last build. memo(o, slot, n) = the sprite
    // o got last time for the same number n (variant / direction / zoom step / frame packed into one number) while the
    // atlas is unchanged (AT.gen) and it was an exact cache hit (never a stand-in): no key strings, closures or Map
    // lookups per sprite. Always the sprite get() would return.
    function memo(o, slot, n) { const m = o && o.mm; return m && m[slot] === n && m[slot + 1] === AT.gen ? m[slot + 2] : undefined; }
    function remember(o, slot, n, key, s) {
      if (!o || !s || cache.get(key) !== s) return s;
      const m = o.mm || (o.mm = []);
      m[slot] = n; m[slot + 1] = AT.gen; m[slot + 2] = s;
      return s;
    }
    function sprite(kind, v, dir, gL, gW, o, slot = 0) {
      const qL = Q(k * gL), qW = Q(k * gW), n = ((v * 64 + dir) * 1024 + qL + 512) * 1024 + qW + 512;
      const hit = memo(o, slot, n);
      if (hit) return hit;
      const key = `${kind}${v}|${dir}|${qL}|${qW}`;
      return remember(o, slot, n, key, get(key, `${kind}${v}|${dir}`, () => render(MODELS[kind][v], dir, 2 ** (qL / 16), 2 ** (qW / 16), kind === "train" ? NDT : ND)));
    }

    // occlusion (buildings / trees in front) + bridge deck masks: 1-bit PNG chunks (alpha = cut), fetched once (low
    // priority, kept as Blobs), textures per zoom level L (power of two <= 1, nearest copies made off the main thread).
    // #27 GPU memory (DECISIONS T38): alpha-only textures (1 byte per px, was RGBA = 4); a chunk keeps one zoom level
    // (a new level replaces the others once it is in); budget opts.maskMb for both masks together.
    function Mask(info, prefix, base = opts.base, q = opts.q || "") {
      const MC = info ? info.chunk : 1024, chunks = new Map(), tex = new Map();   // key -> {blob|promise}; key|L -> {t, bytes, used}
      if (info) for (const [cx, cy] of info.chunks) chunks.set(cx + "_" + cy, { cx, cy, blob: null, p: null });
      let bytes = 0, use = 0;
      const upq = [];
      const budget = (opts.maskMb || 48) * 1048576 / 2;
      function blob(c) {
        if (!c.p) c.p = fetch(`${base}/${prefix}_${c.cx}_${c.cy}.png${q}`, { priority: "low" })
          .then(r => r.ok ? r.blob() : Promise.reject(r.status)).then(b => { c.blob = b; return b; }, e => { console.warn("life mask", e); c.p = null; });
        return c.p;
      }
      const lvOf = kk => Math.max(1 / 64, Math.min(1, 2 ** Math.ceil(Math.log2(Math.max(kk, 1e-3)))));
      function make(c, L) {
        const key = `${c.cx}_${c.cy}|${L}`;
        if (tex.has(key)) return;
        const nw = Math.min(MC, W - c.cx * MC), nh = Math.min(MC, H - c.cy * MC), e = { t: null, bytes: 0, used: use, L, ck: `${c.cx}_${c.cy}` };
        tex.set(key, e);
        blob(c).then(b => b && (L < 1 ? createImageBitmap(b, { resizeWidth: Math.max(1, Math.round(nw * L)), resizeHeight: Math.max(1, Math.round(nh * L)), resizeQuality: "pixelated" })
          .catch(() => createImageBitmap(b)) : createImageBitmap(b))).then(bm => {
          if (!bm || tex.get(key) !== e) return;
          e.bm = bm; upq.push(e); map.redraw();   // uploaded in the frame, a few per frame (big uploads stall the GPU)
        }).catch(() => tex.delete(key));
      }
      let evictAt = 0;
      function uploads() {
        let n = opts.maskUploads || 2, up = false;
        while (upq.length && n-- > 0) {
          const e = upq.shift(); if (!e.bm) continue;
          const t0 = performance.now();
          e.t = RK.texture(e.bm, gl.NEAREST, 0, 0, null, gl.ALPHA); TF.frame.time("life:mask-upload", performance.now() - t0); e.bytes = e.bm.width * e.bm.height; bytes += e.bytes; if (e.bm.close) e.bm.close(); e.bm = null;
          up = true;
          for (let l = 1; l >= 1 / 64; l /= 2) {   // this chunk's other zoom levels go (no per-zoom duplicates)
            const k2 = `${e.ck}|${l}`, x = l === e.L ? null : tex.get(k2);
            if (x && x.t) { gl.deleteTexture(x.t); bytes -= x.bytes; tex.delete(k2); }
          }
        }
        if (upq.length) map.redraw();
          // #27 phone budget: over budget with nothing old enough to drop, the sort ran every frame. Now after an upload,
          // else at most every 30 draws (a chunk only becomes droppable once it has been out of view for a draw)
          if (bytes > budget && (up || use - evictAt >= 30) && (evictAt = use)) for (const [k2, x] of [...tex].sort((a, b) => a[1].used - b[1].used)) {
            if (bytes <= budget) break;
            if (x.used >= use - 1 || !x.t) continue;
            gl.deleteTexture(x.t); bytes -= x.bytes; tex.delete(k2);
          }
      }
      function anyLevel(cx, cy) { for (let l = 1; l >= 1 / 64; l /= 2) { const x = tex.get(`${cx}_${cy}|${l}`); if (x && x.t) return x; } return null; }
      // chunks over the map rect [x0, y0, x1, y1] for life px per map px kk -> [{t, box}] (other levels while loading)
      function visible(x0, y0, x1, y1, kk) {
        const out = [], L = lvOf(kk);
        use++; uploads();
        for (let cy = Math.max(0, Math.floor(y0 / MC)); cy * MC < y1; cy++) for (let cx = Math.max(0, Math.floor(x0 / MC)); cx * MC < x1; cx++) {
          const c = chunks.get(cx + "_" + cy);
          if (!c) continue;
          let e = tex.get(`${cx}_${cy}|${L}`);
          if (!e || !e.t) {   // this level not there (yet): any level that is (#27: looked up once, no closure per chunk)
            const a = anyLevel(cx, cy);
            if (!e && (steady || !a)) make(c, L);
            e = a;
          }
          if (!e || !e.t) continue;
          e.used = use;
          out.push({ t: e.t, box: [cx * MC, cy * MC, Math.min(MC, W - cx * MC), Math.min(MC, H - cy * MC)] });
        }
        return out;
      }
      function restore() { tex.clear(); bytes = 0; upq.length = 0; }
      function free() { for (const e of tex.values()) { if (e.t) gl.deleteTexture(e.t); if (e.bm && e.bm.close) e.bm.close(); } restore(); }   // #24
      return { visible, restore, free, any: chunks.size > 0, ready: (x0, y0, x1, y1, kk) => visible(x0, y0, x1, y1, kk).length };
    }
    const occl = Mask(data.mask, "mask"), decks = Mask(data.decks, "deck");
    const tmask = Mask(TRN && opts.trains.tmask, "tmask", opts.trainsBase, opts.trainsQ || "");   // #28: trains hide only behind things taller than a train
    map.onRestore(() => { atlasTex(); AT.cpu.forEach((c, pg) => { AT.dirty[pg] = [0, 0, 0, 0]; }); resetAtlas(); occl.restore(); decks.restore(); tmask.restore(); built = null; map.redraw(); });

    // ---- instances ----
    const wat = RK.makeBatch(), street = RK.makeBatch(), trainB = RK.makeBatch();   // trainB: #28 trains (own mask)
    let batch = wat, FILL = [0, 0, 0, 255];
    const rgb = h => hex(h);
    const fillOf = (c, a = 1) => { FILL = [c[0], c[1], c[2], Math.max(1, Math.round(255 * a))]; };
    let k = 1, S = 1, ox = 0, oy = 0, ex = W, ey = H;   // life px per map px, device px per life px, culled map rect
    const halo = opts.halo || 0;
    // current game gain per kind: [length, width/height]; G = 1 is true size
    const GN = Object.fromEntries(KINDS.map(kd => [kd, [1, 1]]));
    function setGain(sCss) {
      const g = V.game, G = g ? Math.max(1, Math.min(g.max, Math.pow(g.ref_scale / sCss, g.power))) : 1;
      for (const kd of KINDS) {
        const f = (V.gain || {})[kd === "crowd" ? "walk" : kd] || [0, 0];
        GN[kd][0] = 1 + (G - 1) * f[0]; GN[kd][1] = 1 + (G - 1) * f[1];
      }
      return G;
    }
    function frac(kind, s) {
      const a = V.min_scale[kind], b = V.full_scale[kind];
      return s < a ? 0 : Math.min(1, (s - a) / Math.max(b - a, 1e-6) * 0.85 + 0.15);
    }
    const fade = (p, d) => Math.max(0, Math.min(1, d / V.fade_m, (p.len - d) / V.fade_m));

    let SKIP = new Set();   // kinds a build leaves out (bench, prep's dry run)
    const shown = { walk: true, crowd: true, bike: true }, LAZY = ["walk", "crowd", "bike"], clk = { walk: 0, crowd: 0, bike: 0 };
    function lazy(a, kind) {   // advance a walker / crowd / bike to its kind's clock
      const t = clk[kind] - (a.t || 0);
      if (!t) return;
      a.t = clk[kind]; a.d += a.v0 * t;
      if (a.d >= a.p.len || a.d < 0) a.d = ((a.d % a.p.len) + a.p.len) % a.p.len;
    }
    let simT = 0;
    const busy = {};   // paths that carry agents (most lanes of a big district carry none)
    const STEP_M = V.step_pad_px ?? 0;   // T68: map px around the last build's area in which cars / trams / boats move
    function step(dt) {
      simT += dt;
      for (const kind of ["car", "tram", "boat"]) {
        const gL = GN[kind][0];
        for (const p of busy[kind] || (busy[kind] = paths[kind].filter(q => q.agents.length))) {
          // T68: paths far from the last build's area (view + half a view each side) wait: nobody sees them move
          // (a district has ~3-5k cars, most of them off screen); they go on from where they were once near the view
          if (built && (p.box[2] < built.x0 - STEP_M || p.box[0] > built.x1 + STEP_M || p.box[3] < built.y0 - STEP_M || p.box[1] > built.y1 + STEP_M)) continue;
          const ag = p.agents, n = ag.length;
          for (let i = 0; i < n; i++) {
            const a = ag[i];
            let v = a.v0;
            if (kind === "car") v *= 0.8 + 0.2 * Math.sin(simT * 0.35 + a.ph) + 0.08 * Math.sin(simT * 1.3 + 2 * a.ph);
            let mv = v * dt;
            if (n > 1) {
              const b = ag[(i + 1) % n];
              let gap = b.d - a.d;
              if (gap < 0) gap += p.len;
              mv = Math.min(mv, Math.max(0, gap - b.len * gL - V.gap_m));
            }
            a.d += mv;
            if (a.d >= p.len) a.d -= p.len;
          }
        }
      }
      // walkers, crowds, bikes move on their own (no gaps): only their clock ticks here; each agent catches up when a
      // build looks at it (lazy(), #27: per-build work scales with the view, not the district; #6 v2 hidden kinds the same)
      for (const kind of LAZY) clk[kind] += dt;
      for (const a of T.glint) { a.age += dt; a.d += a.v0 * dt; if (a.age >= a.life || a.d >= a.p.len) reGlint(a, false); }
      for (const a of T.shimmer) { a.age += dt; a.d += a.v0 * dt; if (a.age >= a.life || a.d >= a.p.len) reShim(a, false); }
    }

    // point at distance d along path p -> PX, PY (map px), PI (segment)
    let PX = 0, PY = 0, PI = 0;
    function at(p, d, hint) {
      d = Math.max(0, Math.min(p.len, d));
      const i = PI = seg(p, d, hint);
      const t = (d - p.cum[i]) / Math.max(p.cum[i + 1] - p.cum[i], 1e-6);
      PX = p.xs[i] + (p.xs[i + 1] - p.xs[i]) * t; PY = p.ys[i] + (p.ys[i + 1] - p.ys[i]) * t;
    }
    function headXY(a) { at(a.p, a.d, a.si); a.si = PI; }
    // solid rect in life px (map origin = life px 0)
    function rect(x, y, w, h) { batch.push(0, 0, x, y, w, h, 0, 0, 0, k, FILL); }
    // sprite at map px (x, y): anchor snapped to the life grid in the shader
    // s.kb = life px per map px the sprite was made for: the shader scales it by k / kb (a model sprite of another zoom
    // step while the zoom moves). Pixel grids (people, bikes: size = whole life px x m) have kb 0 = drawn as made: scaled
    // by k / kb they turned into huge blocks after zooming in from far out (a person made at k 0.07 drawn 14x)
    function blit(s, x, y) {
      if (!s) return;
      if (s.kb && k / s.kb > stats.maxScale) stats.maxScale = k / s.kb;   // QA (qa_perf rules.life_max_scale): at rest ~1
      batch.push(x, y, -s.ax, -s.ay, s.w, s.h, s.sx, s.sy, s.page, s.kb || k, null);
    }

    // stamps of the path behind the head (glints, wakes): map px centres -> life px. px = stamp spacing (life px)
    const SX = new Float32Array(4096), SY = new Float32Array(4096);
    function trace(a, f0, f1, px = 0.9) {
      const p = a.p, ds = px / (pxmMax * k);
      let i = seg(p, a.d, a.si), n = 0;
      a.si = i;
      for (let d = a.d - f0; d >= a.d - f1 && n < 4096; d -= ds) {
        if (d < 0) break;
        while (i > 0 && d < p.cum[i]) i--;
        const t = (d - p.cum[i]) / Math.max(p.cum[i + 1] - p.cum[i], 1e-6);
        SX[n] = (p.xs[i] + (p.xs[i + 1] - p.xs[i]) * t) * k;
        SY[n] = (p.ys[i] + (p.ys[i + 1] - p.ys[i]) * t) * k;
        n++;
      }
      return n;
    }
    // straight pixel line of w x w squares from (x0,y0) to (x1,y1) (life px), merged into runs: few rects
    function line(x0, y0, x1, y1, w) {
      const dx = x1 - x0, dy = y1 - y0, h = w / 2;
      if (Math.abs(dx) >= Math.abs(dy)) {
        const n = Math.max(1, Math.ceil(Math.abs(dy) / Math.max(1, h))), sx = dx / n, sy = dy / n;
        for (let j = 0; j < n; j++) {
          const xa = x0 + sx * j, xb = xa + sx;
          rect(Math.floor(Math.min(xa, xb) - h), Math.floor(y0 + sy * (j + 0.5) - h), Math.ceil(Math.abs(sx)) + w, w);
        }
      } else {
        const n = Math.max(1, Math.ceil(Math.abs(dx) / Math.max(1, h))), sx = dx / n, sy = dy / n;
        for (let j = 0; j < n; j++) {
          const ya = y0 + sy * j, yb = ya + sy;
          rect(Math.floor(x0 + sx * (j + 0.5) - h), Math.floor(Math.min(ya, yb) - h), w, Math.ceil(Math.abs(sy)) + w);
        }
      }
    }
    function mark(a, L, w) {
      const n = trace(a, 0, L, Math.max(8, 4 * w));
      if (n === 1) rect(Math.floor(SX[0] - w / 2), Math.floor(SY[0] - w / 2), w, w);
      for (let j = 1; j < n; j++) line(SX[j - 1], SY[j - 1], SX[j], SY[j], w);
    }
    // solid V wake + stern foam behind a boat (near half colour, far half colour2); 4 straight pieces per arm
    const wakeRGB = wake ? [rgb(wake.colour), rgb(wake.colour2 || wake.colour)] : null;
    function drawWake(a) {
      const g = GN.boat, p = a.p, L0 = a.bt.len_m * g[0], Lw = wake.len_m * g[0], N = 4;
      const n = trace(a, L0, L0 + Lw, Lw / N * pxmMax * k), i = a.si;
      if (n < 2) return;
      const nx = p.nx[i], ny = p.ny[i], half = a.bt.boxes[0][2] * g[1] / 2;
      const px = Math.max(1, Math.round(wake.line_m * g[1] * k * p.perp[i])), fw = Math.max(1, Math.round(1.2 * half * p.perp[i] * k));
      const X = SX.slice(0, n), Y = SY.slice(0, n), sg = Lw / (n - 1);
      fillOf(wakeRGB[0]);
      const fx = X[0] + (X[1] - X[0]) * Math.min(1, wake.foam_m / sg), fy = Y[0] + (Y[1] - Y[0]) * Math.min(1, wake.foam_m / sg);
      line(X[0], Y[0], fx, fy, fw);
      for (let j = 1; j < n; j++) {
        fillOf(wakeRGB[j <= (n - 1) / 2 ? 0 : 1]);
        const o0 = (half * 0.7 + (j - 1) * sg * wake.spread) * k, o1 = (half * 0.7 + j * sg * wake.spread) * k;
        line(X[j - 1] + nx * o0, Y[j - 1] + ny * o0, X[j] + nx * o1, Y[j] + ny * o1, px);
        line(X[j - 1] - nx * o0, Y[j - 1] - ny * o0, X[j] - nx * o1, Y[j] - ny * o1, px);
      }
    }

    // people + bikes: hand-made grids, integer scale m (life px per grid px) from the game gain
    const pm = () => Math.max(1, Math.round(k * GN.walk[1]));
    const raw = new Map();
    function personGrid(c, still, m) {
      const fr = still ? 0 : (Math.floor(simT * 4 + c.ph) & 1), key = `p${c.skin}${c.shirt}${c.legs}${still ? 2 : fr}${m}`;
      let r = raw.get(key);
      if (!r) {
        if (raw.size > 4000) raw.clear();
        r = grid((still ? PERSON.still : PERSON.walk)[fr], { h: c.skin, s: c.shirt, l: c.legs, d: PP.shadow }, false, m);
        raw.set(key, r);
      }
      return [key, r, `p${c.skin}${c.shirt}${c.legs}${still ? 2 : fr}`];
    }
    function personSprite(c, still, m) {
      const n = (still ? 2 : Math.floor(simT * 4 + c.ph) & 1) * 4096 + m, hit = memo(c, 0, n);
      if (hit) return hit;
      const [key, r, fb] = personGrid(c, still, m);
      return remember(c, 0, n, key, get(key, fb, () => r));
    }
    // zoomed out: a crowd baked into one sprite per heading / zoom step (members standing; saves ~1 draw per person)
    function groupSprite(a, dir, m, s) {
      const key = `${dir}|${m}|${Q(k * s)}`;
      if (a.gg === AT.gen && (a.gk === key || (!steady && a.gs))) { if (a.gk !== key) owed = true; return a.gs; }
      if (!dry && mkMs > 0 && performance.now() - buildT > BUILD_MS) { owed = true; return a.gg === AT.gen ? a.gs : null; }   // same budget as get()
      const t0 = performance.now();
      const ph = dir * 2 * Math.PI / ND, c = Math.cos(ph), sn = Math.sin(ph), f = s * k;
      const tx = A[0] * c + A[1] * sn, ty = A[2] * c + A[3] * sn, nx = A[0] * -sn + A[1] * c, ny = A[2] * -sn + A[3] * c;
      const pts = a.m.map(q => [Math.round((tx * q.da + nx * q.dn) * f), Math.round((ty * q.da + ny * q.dn) * f), personGrid(q, true, m)[1]]).sort((u, v) => u[1] - v[1]);
      let x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
      for (const [x, y, sp] of pts) { x0 = Math.min(x0, x - sp.ax); y0 = Math.min(y0, y - sp.ay); x1 = Math.max(x1, x - sp.ax + sp.w); y1 = Math.max(y1, y - sp.ay + sp.h); }
      const w = x1 - x0, h = y1 - y0, buf = new Uint8ClampedArray(w * h * 4);
      for (const [x, y, sp] of pts) {   // later members over earlier ones (opaque px only)
        const bx = x - sp.ax - x0, by = y - sp.ay - y0, sb = sp.buf;
        for (let j = 0; j < sp.h; j++) for (let i = 0; i < sp.w; i++) {
          const q = 4 * (j * sp.w + i);
          if (!sb[q + 3]) continue;
          const o = 4 * ((by + j) * w + bx + i);
          buf[o] = sb[q]; buf[o + 1] = sb[q + 1]; buf[o + 2] = sb[q + 2]; buf[o + 3] = sb[q + 3];
        }
      }
      if (cache.size > SP.cache) resetAtlas();
      a.gs = pack({ buf, w, h, ax: -x0, ay: -y0 }); a.gk = key; a.gg = AT.gen;
      mkMs += performance.now() - t0;
      return a.gs;
    }
    const drawers = {
      car(a) {
        const [gL, gW] = GN.car;
        at(a.p, a.d - car.len_m * gL / 2, a.si);
        blit(sprite("car", a.ci, dirOf(a.p.hd[PI]), gL, gW, a), PX, PY);
      },
      tram(a) {  // articulated: each segment its own sprite + heading (follows curves)
        const [gL, gW] = GN.tram, n = tram.segments, Ls = tram.len_m / n * gL, segs = [];
        for (let j = 0; j < n; j++) {
          at(a.p, a.d - Ls * (j + 0.5), a.si);
          const d0 = dirOf(a.p.hd[PI]), end = j === 0 || j === n - 1;
          segs.push([PY, PX, end ? 2 * a.li : 2 * a.li + 1, j === n - 1 && n > 1 ? (d0 + ND / 2) % ND : d0, j * 3]);
        }
        segs.sort((p, q) => p[0] - q[0]);
        for (const [y, x, v, d, slot] of segs) blit(sprite("tram", v, d, gL, gW, a, slot), x, y);
      },
      boat(a) {
        const [gL, gW] = GN.boat, ti = btypes.indexOf(a.bt);
        at(a.p, a.d - a.bt.len_m * gL / 2, a.si);
        blit(sprite("boat", ti, dirOf(a.p.hd[PI]), gL, gW, a), PX, PY);
      },
      walk(a) { headXY(a); blit(personSprite(a, false, pm()), PX, PY); },
      crowd(a) {
        headXY(a);
        const x = PX, y = PY, p = a.p, i = a.si, s = GN.crowd[1], m = pm(), still = a.v0 === 0;
        if (S > 1 && k < 1) { blit(groupSprite(a, dirOf(p.hd[i]), m, s), x, y); return; }  // zoomed out: whole group = 1 cached sprite
        for (const c of a.m) blit(personSprite(c, still, m), x + (p.tx[i] * c.da + p.nx[i] * c.dn) * s, y + (p.ty[i] * c.da + p.ny[i] * c.dn) * s);
      },
      bike(a) {
        headXY(a);
        const x = PX, y = PY, p = a.p, i = a.si, tx = p.tx[i], ty = p.ty[i];
        const d = Math.abs(tx) >= Math.abs(ty) ? (tx >= 0 ? "E" : "W") : (ty < 0 ? "N" : "S");
        const fr = Math.floor(simT * 5 + a.ph) & 1, m = pm(), n = ("EWNS".indexOf(d) * 2 + fr) * 4096 + m, hit = memo(a, 0, n);
        if (hit) { blit(hit, x, y); return; }
        const b = `b${d}${a.skin}${a.shirt}${a.legs}${a.bike}${fr}`;
        blit(remember(a, 0, n, b + m, get(b + m, b, () => grid(BIKE[d === "W" ? "E" : d][fr], { h: a.skin, s: a.shirt, l: a.legs, b: a.bike, w: PP.wheel }, d === "W", m))), x, y);
      },
    };

    // #28 trains: positions from the timetable on life's clock (t = 0 at the first-look moment); drawn
    // first in the street layer (ground level: road bridges + their traffic stay on top), back to front per car
    // minus the warm-up (life's first 40 steps of 0.75 s), so the first frame is the first-look moment
    const TT0 = TRN ? TRN.firstLook() - 30 : 0;
    const TCAR = [];
    // round 2 (owner: cars looked like a staircase): a car = the chord between its two ends on the track (neighbours share
    // their end points, curves bend like coupled coaches), drawn at that chord's own heading in trains.view.dirs steps
    // (16 steps = up to 11 deg off: every car stood askew to the line). Sprites per heading are made lazily + cached.
    const NDT = TRN ? TRN.dirs_n : ND;
    function drawTrains() {
      const [gL, gW] = GN.train, mg = 60, bx = TRN.box;
      if (bx[2] < ox - mg || bx[0] > ex + mg || bx[3] < oy - mg || bx[1] > ey + mg) return 0;
      TCAR.length = 0;
      for (const a of TRN.active(TT0 + simT)) {
        const p = a.r.p, lim = p.len - TRN.fade;
        let hint = 0;
        for (const c of a.m.tr.cars) {
          const d1 = a.e + c.off + c.len;
          if (d1 > lim) break;
          at(p, a.e + c.off, hint); hint = PI;
          const x0 = PX, y0 = PY;
          at(p, d1, hint);
          const x = (x0 + PX) / 2, y = (y0 + PY) / 2;
          if (x < ox - mg || x > ex + mg || y < oy - mg || y > ey + mg) continue;
          const dx = PX - x0, dy = PY - y0, hd = Math.atan2(Ainv[2] * dx + Ainv[3] * dy, Ainv[0] * dx + Ainv[1] * dy);
          const d0 = ((Math.round(hd / (2 * Math.PI / NDT)) % NDT) + NDT) % NDT;
          TCAR.push([y, x, c.m, c.east ? (d0 + NDT / 2) % NDT : d0]);
        }
      }
      TCAR.sort((p, q) => p[0] - q[0]);
      for (const [y, x, v, d] of TCAR) blit(sprite("train", v, d, gL, gW), x, y);
      return TCAR.length;
    }
    const stats = { ms: 0, drawn: 0, frames: 0, gain: 1, scale: 0, S: 1, fps: 0, kinds: null, maxScale: 1 };
    // fastest agent per kind (m/s; cars: + the speed wobble in step()) for the redraw rate
    const VMAX = Object.fromEntries(KINDS.map(kd => [kd, T[kd].reduce((m, a) => Math.max(m, Math.abs(a.v0 || 0)), 0) * (kd === "car" ? 1.1 : 1)]));
    if (TRN) VMAX.train = TRN.vmax;
    const glintRGB = [rgb(gl_.colour), rgb(gl_.colour2 || gl_.colour)], shimRGB = sh ? rgb(sh.colour) : null;
    const VS = [];
    // the life grid for the current view: S device (backing) px per life px (integer), k life px per map px
    function grid0(sCss = map.s) {
      const bs = map.bs, sDev = sCss * bs;
      const SS = sCss < (V.grid_css_below ?? 0) ? Math.max(1, Math.round(bs)) : Math.max(1, Math.round(sDev));
      return { sCss, SS, kk: sDev / SS, sDev };
    }
    // #27 centre: a grid of the paths that carry agents (PG map px cells), so a build only visits paths near the view
    // (looping over every path of a city-size district each build was the biggest part of its cost)
    const PG = 512, grids = {};
    function pathGrid(kind) {
      if (grids[kind]) return grids[kind];
      const nx = Math.max(1, Math.ceil(W / PG)), ny = Math.max(1, Math.ceil(H / PG)), cells = Array.from({ length: nx * ny }, () => []);
      const cl = (v, n) => Math.max(0, Math.min(n - 1, Math.floor(v / PG)));
      for (const p of paths[kind]) {
        if (!p.agents.length) continue;
        p.byRank = [...p.agents].sort((u, v) => u.rank - v.rank);   // collect() stops at the first agent over the kind's share
        for (let r = cl(p.box[1], ny); r <= cl(p.box[3], ny); r++) for (let c = cl(p.box[0], nx); c <= cl(p.box[2], nx); c++) cells[r * nx + c].push(p);
      }
      return (grids[kind] = { nx, ny, cells, stamp: 0 });
    }
    // build every instance for the current state (water + street), culled to the view + half a view each side
    let built = null;
    function build(sAt) {   // sAt: build as if at this zoom (prep's dry run), else the map's
      const t0 = performance.now();
      const g = grid0(sAt), sCss = g.sCss;
      k = g.kk; S = g.SS; buildT = t0; owed = false; mkMs = 0; stats.maxScale = 1;
      stats.scale = sCss; stats.S = S; stats.gain = setGain(sCss);
      const vw = map.vw / sCss, vh = map.vh / sCss, mx0 = map.cx - vw / 2, my0 = map.cy - vh / 2;
      ox = Math.max(0, mx0 - vw / 2); oy = Math.max(0, my0 - vh / 2); ex = Math.min(W, mx0 + vw * 1.5); ey = Math.min(H, my0 + vh * 1.5);
      const dens = (map.qstep && map.qstep.life_density) || 1;
      const M = 260 * GN.boat[0] + (wake ? wake.len_m * 4 : 0);  // map px margin (long boats + wakes)
      const inView = (x, y, m) => x > ox - m && x < ex + m && y > oy - m && y < ey + m;
      const fr = {}; for (const kd of KINDS) fr[kd] = V.min_scale[kd] === undefined || SKIP.has(kd) ? 0 : frac(kd, sCss) * dens;
      let vmax = 0;
      for (const kd of KINDS) if (fr[kd] > 0) vmax = Math.max(vmax, VMAX[kd]);
      for (const kd in shown) { const was = shown[kd]; shown[kd] = fr[kd] > 0; if (shown[kd] && !was) step(0); }
      const redrawPx = opts.redrawPx || 0;
      stats.fps = Math.min(60, Math.max(opts.fpsMin || 15, vmax * pxmMax * k / Math.max(redrawPx, 1e-6)));
      // water: shimmer bands (faint tint), glints (solid 2-tone blink), wakes, boats
      wat.clear(); street.clear(); trainB.clear(); batch = wat;
      if (sh && fr.shimmer > 0) {
        const gg = GN.shimmer;
        for (const a of T.shimmer) {
          if (a.rank >= fr.shimmer) continue;
          headXY(a);
          if (!inView(PX, PY, a.L * pxmMax * gg[0])) continue;
          const e = Math.sin(Math.PI * a.age / a.life);
          fillOf(shimRGB, sh.alpha * e * e * fade(a.p, a.d));
          mark(a, a.L * gg[0], Math.max(1, Math.round(sh.wid_m * a.p.perp[a.si] * k * gg[1])));
        }
      }
      if (fr.glint > 0) {
        const gg = GN.glint, show = gl_.show || [0.5, 0.2];
        for (const core of [false, true]) {
          fillOf(glintRGB[core ? 0 : 1]);
          for (const a of T.glint) {
            if (a.rank >= fr.glint) continue;
            const e = Math.sin(Math.PI * a.age / a.life) * fade(a.p, a.d);
            if (e <= show[1] || (e > show[0]) !== core) continue;
            headXY(a);
            if (!inView(PX, PY, a.L * pxmMax * gg[0])) continue;
            mark(a, a.L * gg[0], Math.max(1, Math.round(gl_.wid_m * a.p.perp[a.si] * k * gg[1])));
          }
        }
      }
      const vs = VS; vs.length = 0;
      const collect = kind => {   // paths whose box is off screen are skipped whole
        if (!(fr[kind] > 0)) return;
        const f = fr[kind], m = kind === "boat" ? M : 40 * GN[kind][0];
        const G = pathGrid(kind), st = ++G.stamp, lz = kind in clk;
        const c0 = Math.max(0, Math.floor((ox - m) / PG)), c1 = Math.min(G.nx - 1, Math.floor((ex + m) / PG));
        const r0 = Math.max(0, Math.floor((oy - m) / PG)), r1 = Math.min(G.ny - 1, Math.floor((ey + m) / PG));
        for (let r = r0; r <= r1; r++) for (let c = c0; c <= c1; c++) for (const p of G.cells[r * G.nx + c]) {
          if (p.gst === st) continue;
          p.gst = st;
          const bx = p.box;
          if (bx[2] < ox - m || bx[0] > ex + m || bx[3] < oy - m || bx[1] > ey + m) continue;
          for (const a of p.byRank) {
            if (a.rank >= f) break;
            if (lz) lazy(a, kind);
            headXY(a);
            if (inView(PX, PY, m)) { a.y = PY; a.kq = Math.round(PY * k); a.kind = kind; vs.push(a); }
          }
        }
      };
      // back to front by whole life px row, ties by a fixed id
      const byY = (p, q) => p.kq - q.kq || p.id - q.id;
      collect("boat"); vs.sort(byY);
      for (const a of vs) if (fade(a.p, a.d) > 0.35) { if (wake) drawWake(a); drawers.boat(a); }
      let drawn = vs.length;
      // street: trams, cars, bikes, people, groups, back to front (no alpha: pop in/out at path ends)
      batch = street; vs.length = 0;
      if (TRN && fr.train > 0) { batch = trainB; drawn += drawTrains(); batch = street; }
      collect("tram"); collect("car"); collect("bike"); collect("walk"); collect("crowd");
      vs.sort(byY);
      stats.drawn = drawn + vs.length;
      if (opts.stats) { const n = stats.kinds = { boat: drawn }; for (const a of vs) n[a.kind] = (n[a.kind] || 0) + 1; }
      const gen = AT.gen;
      for (const a of vs) {
        const ppl = a.kind === "walk" || a.kind === "crowd" || a.kind === "bike";
        const f = fade(a.p, a.d), tail = ppl ? 1 : fade(a.p, Math.max(0, a.d - a.len * GN[a.kind][0]));
        if (Math.min(f, tail) > 0.5) drawers[a.kind](a);
      }
      vs.length = 0;
      if (gen !== AT.gen && !build.again) { build.again = true; build(sAt); build.again = false; return; }   // atlas refilled meanwhile: once more
      built = { s: sCss, x0: ox, y0: oy, x1: ex, y1: ey, kb: k };
      stats.frames++;
      stats.ms += (performance.now() - t0 - stats.ms) * (stats.frames < 20 ? 0.3 : 0.05);
    }

    // ---- frame (map layer) ----
    const steadyPaint = opts.paintEveryFrame ?? true;
    const fpsCap = opts.fps || 0, fadeMs = opts.fadeMs ?? 300;
    const MINS = Math.min(...Object.values(V.min_scale));
    let on = false, alpha = 0, fadeFrom = 0, fadeAt = 0, last = 0, kPrev = 0, kAt = 0, deferred = false;
    function update(now) {
      if (!on && alpha <= 0) return false;
      if (fadeAt) {   // #18 g: fade in / out
        const u = fadeMs ? Math.min(1, (now - fadeAt) / fadeMs) : 1;
        alpha = on ? fadeFrom + (1 - fadeFrom) * u : fadeFrom * (1 - u);
        if (u >= 1) fadeAt = 0;
        map.redraw();
        if (!on && alpha <= 0) { wat.clear(); street.clear(); trainB.clear(); return false; }
        if (!on) return true;
      }
      const g = grid0();
      // steady = the zoom has held for steady_ms: only then sprites / mask copies of a new zoom step are made (during a
      // gesture the last step's sprites are scaled by the GPU; each atlas upload can stall the GPU, esp. Firefox)
      if (Math.abs(g.kk / (kPrev || g.kk) - 1) > 1e-6 || map.animating) kAt = now;
      kPrev = g.kk; steady = now - kAt >= (opts.steadyMs ?? 150);
      if (g.sCss < MINS) { if (wat.n || street.n || trainB.n) { wat.clear(); street.clear(); trainB.clear(); map.redraw(); } built = null; return false; }
      // due: the fastest visible sprite may have moved redraw_px life px (>= fps_min), phone / quality / zoomed-out caps
      let gap = 1000 / (stats.fps || 60);
      if (fpsCap) gap = Math.max(gap, 1000 / fpsCap);
      const qf = map.qstep && map.qstep.life_fps; if (qf) gap = Math.max(gap, 1000 / qf);
      if (V.fps_zoomed_out && g.sCss < 0.5) gap = Math.max(gap, 1000 / V.fps_zoomed_out);
      const b = built, vw = map.vw / g.sCss, vh = map.vh / g.sCss, mx0 = map.cx - vw / 2, my0 = map.cy - vh / 2;
      const left = !b || mx0 < b.x0 && b.x0 > 0 || my0 < b.y0 && b.y0 > 0 || mx0 + vw > b.x1 && b.x1 < W || my0 + vh > b.y1 && b.y1 < H;
      const zoomed = b && Math.abs(Math.log(g.sCss / b.s)) > Math.log(1.25);
      // while the zoom moves: rebuilt at most zoomFps (the GPU scales the last build in between; the old viewer froze life)
      if (!steady) gap = Math.max(gap, 1000 / (opts.zoomFps || 20));
      const due = !last || now - last >= gap - 4 || (left || zoomed) && (steady || now - last >= gap - 4) || (owed && steady);
      if (!due) {   // nothing new: still one paint per frame while life runs. Firefox paces rAF to the paint cadence: painting
        // only at life's own rate (~30 fps) made every frame there ~33 ms (measured p95 31.7 vs 17.3 painting every frame)
        if (steadyPaint) { map.redraw(); return true; }
        return fadeAt ? true : last + gap - 4;
      }
      // the frame already did heavy work (e.g. the canvas was resized by adaptive quality): build next frame, once
      if (!deferred && map.frameMs && map.frameMs() > (opts.frameBusyMs || 6)) { deferred = true; map.redraw(); return true; }
      deferred = false;
      const dt = Math.min(0.25, last ? (now - last) / 1000 : 0);
      last = now;
      step(dt); build();
      map.redraw();
      return owed || fadeAt || steadyPaint ? true : now + gap - 4;
    }
    const [OX, OY] = map.offset || [0, 0], occ = [];   // #33 tower occluders in view (reused list)
    function draw(R2) {
      if (alpha <= 0 || (!wat.n && !street.n && !trainB.n)) return;
      flush();
      const v = R2.view, g = grid0();
      const u = [Math.round(-v.mx0 * v.sDev), Math.round(-v.my0 * v.sDev), g.SS, g.kk];
      const x0 = v.mx0, y0 = v.my0, x1 = v.mx0 + v.vw / v.s, y1 = v.my0 + v.vh / v.s;
      // #33 tower sprites (map.occluders, map px) in view, in this district's px: they hide life like its mask
      occ.length = 0;
      for (const e of map.occluders || []) {
        const b = e.box, bx = b[0] - OX, by = b[1] - OY;
        if (e.t && bx < x1 && bx + b[2] > x0 && by < y1 && by + b[3] > y0) occ.push({ t: e.t, box: [bx, by, b[2], b[3]] });
      }
      const front = () => { const c = occl.visible(x0, y0, x1, y1, g.kk); for (const e of occ) c.push(e); return c; };
      if (wat.n) {
        R2.stencilMask(front(), 1, u);
        R2.stencilMask(decks.visible(x0, y0, x1, y1, g.kk), 2, u);
        R2.stencilTest(3); R2.sprites(wat, AT.t, u, { fade: true, alpha });
      }
      if (trainB.n) {   // #28 trains under the street layer (road bridges + their traffic on top), own mask bit
        R2.stencilMask(tmask.visible(x0, y0, x1, y1, g.kk).concat(occ), 4, u);
        R2.stencilTest(4); R2.sprites(trainB, AT.t, u, { fade: true, alpha });
      }
      if (street.n) {
        if (!wat.n) R2.stencilMask(front(), 1, u);
        R2.stencilTest(1); R2.sprites(street, AT.t, u, { fade: true, alpha });
      }
      R2.stencilTest(0);
    }
    const layer = map.add({ z: 20, name: "life", clip: true, update, draw });   // clip: only inside the map outline (edge.js)
    // #24 city mode: a district's life is freed when its district leaves the view (GPU memory: atlas + mask chunks)
    let dead = false;
    function destroy() {
      if (dead) return;
      dead = true; on = false; map.remove(layer);
      if (AT.t) gl.deleteTexture(AT.t); AT.t = null;
      occl.free(); decks.free(); tmask.free();
      for (const b of [wat, street, trainB]) if (b.gb) { gl.deleteBuffer(b.gb); b.gb = null; }
      map.redraw();
    }

    function set(v) {
      if (on === v || dead) return;
      on = v; fadeFrom = alpha; fadeAt = performance.now(); last = 0;
      if (on) warm(Infinity);
      map.redraw();
    }
    // fixed warm-up so the first view is already "in motion" and the same every load (#18 g: done in slices by prep())
    let warmed = 0;
    function warm(budget) {
      const t0 = performance.now();
      while (warmed < 40 && performance.now() - t0 < budget) { step(0.75); warmed++; }
      return warmed >= 40;
    }
    // #18 g: setup before the first frame, in slices of ui.perf.life_slice_ms (the map stays smooth meanwhile): warm-up
    // steps; then (once the view holds: intro glide over, at most stillMs) the masks of the view and the sprites of this
    // zoom step
    async function prep(slice = 6, stillMs = 3000) {
      const idle = () => new Promise(r => setTimeout(r, 0));
      for (const kd of KINDS) { pathGrid(kd); await idle(); }   // #27: one-time path grids here, not in the first build
      while (!warm(slice)) await idle();
      // #27: segment hints of every agent (the first build otherwise searches each path from its start: ~10 ms on a slow
      // phone the first time a big district's life comes into view)
      let t1 = performance.now();
      for (const kd of ["car", "tram", "boat", "bike", "walk", "crowd"]) for (const a of T[kd]) {
        if (kd in clk) lazy(a, kd);
        headXY(a);
        if (performance.now() - t1 > slice) { await idle(); t1 = performance.now(); }
      }
      const t0 = performance.now();
      while (map.animating && performance.now() - t0 < stillMs) await idle();
      const g = grid0(); k = g.kk; S = g.SS; setGain(g.sCss);
      const vw = map.vw / g.sCss, vh = map.vh / g.sCss;
      occl.visible(map.cx - vw / 2, map.cy - vh / 2, map.cx + vw / 2, map.cy + vh / 2, k);
      decks.visible(map.cx - vw / 2, map.cy - vh / 2, map.cx + vw / 2, map.cy + vh / 2, k);
      if (TRN) tmask.visible(map.cx - vw / 2, map.cy - vh / 2, map.cx + vw / 2, map.cy + vh / 2, k);
      let t = performance.now();
      // sprites of this zoom step; #27: kinds hidden at this zoom get theirs at the zoom they first show at (life
      // min_scale), so their first build finds fallbacks instead of making every sprite at once
      for (const kind of ["car", "tram", "boat"]) {
        const sk = frac(kind, g.sCss) > 0 ? g.sCss : V.min_scale[kind];
        for (let v = 0; v < MODELS[kind].length; v++) for (let d = 0; d < ND; d++) {
          steady = true; buildT = performance.now(); mkMs = 0; k = grid0(sk).kk; setGain(sk);
          sprite(kind, v, d, GN[kind][0], GN[kind][1]);
          if (performance.now() - t > slice) { await idle(); t = performance.now(); }
        }
      }
      // #27: life hidden at this zoom (big district, phone): one dry build per kind at the zoom life first shows at, in
      // slices, then thrown away. Its sprites (bikes, crowds) become fallbacks and its code is warm, so the first real
      // build is not a long frame (was ~30 ms on a 4x slower CPU)
      if (grid0().sCss < MINS) {
        for (const grp of [["glint", "shimmer", "boat"], ["tram"], ["car"], ["bike"], ["crowd"]]) {
          if (map.animating || grid0().sCss >= MINS) break;   // the user moved: real builds take over
          SKIP = new Set(KINDS.filter(kd => !grp.includes(kd))); steady = dry = true;
          try { build(MINS); } finally { SKIP = new Set(); dry = false; }
          wat.clear(); street.clear(); trainB.clear(); built = null;
          await idle();
        }
      }
      const g2 = grid0(); k = g2.kk; S = g2.SS; setGain(g2.sCss);
    }
    // headless perf check (?life=stats): time n simulation steps + instance builds of the current view
    function bench(n = 60, skip = []) {
      SKIP = new Set(skip); warm(Infinity);
      const t0 = performance.now();
      for (let i = 0; i < n; i++) { step(1 / 60); build(); }
      SKIP = new Set();
      map.redraw();
      return (performance.now() - t0) / n;
    }
    const counts = Object.fromEntries(KINDS.map(kd => [kd, T[kd].length]));
    function probe(x, y, r = 40) {   // debugging: agents whose head is within r map px of (x, y)
      const out = [];
      for (const kd of KINDS) for (const a of T[kd]) {
        if (kd in clk) lazy(a, kd);
        headXY(a);
        if (Math.hypot(PX - x, PY - y) < r) out.push([kd, Math.round(PX), Math.round(PY), Math.round(a.p.xs[0]), Math.round(a.p.ys[0]), Math.round(a.p.len)]);
      }
      return out;
    }
    // QA: sprite sheet of every model / design at life px per map px kk (zoom) and gain G (#16 sprite close-up)
    function sheet(kk = 1, G = 1, scale = 4, kinds = ["car", "tram", "boat"]) {
      const kOld = k; k = kk;
      setGain(V.game.ref_scale / Math.pow(G, 1 / V.game.power));
      const rows = [];
      for (const kind of kinds) for (let v = 0; v < MODELS[kind].length; v++) {
        if (kind === "car" && v > 3) break;
        rows.push(Array.from({ length: ND }, (_, d) => render(MODELS[kind][v], d, kk * GN[kind][0], kk * GN[kind][1])));
      }
      const pc = { skin: wk.skin[0], shirt: wk.shirt[0], legs: wk.legs[0], ph: 0, bike: PP.bike[0] };
      const m = Math.max(1, Math.round(kk * GN.walk[1]));
      rows.push([0, 1].map(f => grid(PERSON.walk[f], { h: pc.skin, s: pc.shirt, l: pc.legs, d: PP.shadow }, false, m))
        .concat(["E", "W", "N", "S"].map(d => grid(BIKE[d === "W" ? "E" : d][0], { h: pc.skin, s: pc.shirt, l: pc.legs, b: pc.bike, w: PP.wheel }, d === "W", m))));
      const pad = 3, wd = Math.max(...rows.map(r => r.reduce((s, x) => s + x.w + pad, pad)));
      const ht = rows.reduce((s, r) => s + Math.max(...r.map(x => x.h)) + pad, pad);
      const c = document.createElement("canvas"); c.width = wd * scale; c.height = ht * scale;   // QA only, never on the page
      const g = c.getContext("2d"); g.imageSmoothingEnabled = false;
      let y = pad;
      for (const r of rows) {
        let x = pad;
        for (const s of r) { g.drawImage(toCanvas(s.buf, s.w, s.h), 0, 0, s.w, s.h, x * scale, y * scale, s.w * scale, s.h * scale); x += s.w + pad; }
        y += Math.max(...r.map(s => s.h)) + pad;
      }
      k = kOld;
      return c.toDataURL("image/png");
    }
    // #28 QA: trains on the map now (type, platform, state, route direction)
    const trains = TRN ? () => TRN.active(TT0 + simT).map(a => ({ id: Math.round(a.m.tA * 10), type: a.m.type, len: Math.round(a.m.tr.len), pf: TRN.plats[a.m.pf].ref,
      state: TT0 + simT < a.m.tS ? "in" : TT0 + simT < a.m.tD ? "stand" : "out", dir: TRN.dirs[a.r.dir].key, e: Math.round(a.e) })) : null;
    return { set, prep, destroy, get on() { return on; }, counts, stats, bench, probe, sheet, trains, clock: () => TT0 + simT };
  }

  return { init, trainsSetup };   // trainsSetup: #28 headless timetable checks
})();
