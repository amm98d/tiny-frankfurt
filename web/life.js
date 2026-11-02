// #9 street life overlay: cars, trams, boats, people + river glints on a canvas above OpenSeadragon.
// Data: tiles/<district>_life/life.json (pipeline/09_life.py): paths in map (mosaic) pixels + occlusion mask chunks.
// Drawn into an offscreen canvas in MAP pixels (1 px = 1 map px, or coarser when zoomed out), then scaled up with
// nearest neighbour -> same pixel grid as the map. Deterministic: seeded PRNG, fixed time step per frame.
// #15 "game scale": zoomed out, sprites grow (gain G, config life.view.game) so life reads at the default view;
// zoomed in they shrink back to true size. Life spawns mostly where buildings do not hide it (life.json vis).
"use strict";
window.TinyLife = (() => {
  const KINDS = ["shimmer", "glint", "boat", "tram", "car", "walk", "crowd"];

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
  const css = (c, f = 1) => `rgb(${c.map(v => Math.max(0, Math.min(255, Math.round(v * f)))).join(",")})`;
  const shade = (h, f) => css(hex(h), f);
  const lerp = (a, b, t) => a + (b - a) * Math.max(0, Math.min(1, t));

  // A path in map px; cum = metres along it (map px -> ground metres with the inverse projection).
  // Per segment: ppm = map px per metre along, perp = map px per metre across, (tx,ty) / (nx,ny) = map px of 1 m along / to the left.
  function makePath(flat, Ainv, A) {
    const n = flat.length / 2, xs = new Float32Array(n), ys = new Float32Array(n), cum = new Float32Array(n);
    const ppm = new Float32Array(n), perp = new Float32Array(n), nx = new Float32Array(n), ny = new Float32Array(n);
    const tx = new Float32Array(n), ty = new Float32Array(n);
    for (let i = 0; i < n; i++) { xs[i] = flat[2 * i]; ys[i] = flat[2 * i + 1]; }
    for (let i = 1; i < n; i++) {
      const dx = xs[i] - xs[i - 1], dy = ys[i] - ys[i - 1];
      const wx = Ainv[0] * dx + Ainv[1] * dy, wy = Ainv[2] * dx + Ainv[3] * dy;
      const m = Math.hypot(wx, wy) || 1e-6;
      cum[i] = cum[i - 1] + m;
      ppm[i - 1] = Math.hypot(dx, dy) / m;
      tx[i - 1] = dx / m; ty[i - 1] = dy / m;
      const px = A[0] * -wy / m + A[1] * wx / m, py = A[2] * -wy / m + A[3] * wx / m;
      perp[i - 1] = Math.hypot(px, py);
      nx[i - 1] = px; ny[i - 1] = py;
    }
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (let i = 0; i < n; i++) { x0 = Math.min(x0, xs[i]); x1 = Math.max(x1, xs[i]); y0 = Math.min(y0, ys[i]); y1 = Math.max(y1, ys[i]); }
    return { xs, ys, cum, ppm, perp, nx, ny, tx, ty, len: cum[n - 1], n, box: [x0, y0, x1, y1], agents: [] };
  }

  // segment index i with cum[i] <= d < cum[i+1], starting from a hint
  function seg(p, d, i) {
    i = Math.max(0, Math.min(p.n - 2, i | 0));
    while (i > 0 && d < p.cum[i]) i--;
    while (i < p.n - 2 && d >= p.cum[i + 1]) i++;
    return i;
  }

  function init(data, viewer, opts) {
    const V = data.view, W = data.size[0], H = data.size[1];
    const A = [data.A[0][0], data.A[0][1], data.A[1][0], data.A[1][1]];
    const det = A[0] * A[3] - A[1] * A[2];
    const Ainv = [A[3] / det, -A[1] / det, -A[2] / det, A[0] / det];
    const UP = data.up_px_per_m;
    const pxmMax = Math.max(Math.hypot(A[0], A[2]), Math.hypot(A[1], A[3]));  // most map px per ground metre
    const R = rng(data.seed * 7919 + 1);
    const T = Object.fromEntries(KINDS.map(kd => [kd, []]));      // agents by kind
    const paths = Object.fromEntries(KINDS.map(kd => [kd, []]));
    const pick = a => a[Math.floor(R() * a.length) % a.length];
    const vis = data.vis || {};
    const sv = V.spawn_vis ?? 1;
    const seen = (list, i) => sv + (1 - sv) * (list ? list[i] ?? 1 : 1);   // spawn weight: visible share of the path

    // ---- build paths + agents (counts from density per km, capped; deterministic) ----
    function populate(kind, list, perKm, make, minLen = 0) {
      list = list.filter(it => it.p.len >= minLen);
      const total = list.reduce((s, it) => s + it.p.len / 1000 * perKm(it), 0);
      const scale = Math.min(1, V.caps[kind] / Math.max(total, 1e-6));
      let acc = R();
      for (const it of list) {
        acc += it.p.len / 1000 * perKm(it) * scale;
        const n = Math.floor(acc);
        acc -= n;
        for (let j = 0; j < n; j++) {
          const a = make(it, ((j + 0.15 + 0.7 * R()) / n) * it.p.len);
          a.p = it.p; a.rank = R(); a.si = 0;
          it.p.agents.push(a);
          T[kind].push(a);
        }
        it.p.agents.sort((a, b) => a.d - b.d);
      }
      paths[kind] = paths[kind].concat(list.map(it => it.p));
    }
    const car = V.car, cols = car.colours.map(c => ({ top: shade(c, 1), side: shade(c, 0.74) }));
    const glass = shade(car.glass, 1);
    populate("car", data.roads.map((r, i) => ({ p: makePath(r.slice(1), Ainv, A), c: data.road_classes[r[0]], w: seen(vis.roads, i) })),
      it => it.c.per_km * it.w,
      (it, d) => ({ d, v0: it.c.kmh / 3.6 * (1 + car.speed_jitter * (2 * R() - 1)), ph: R() * 6.28, col: pick(cols), len: car.len_m }));
    const tram = V.tram, liv = tram.liveries.map(l => ({ body: shade(l.body, 0.92), band: shade(l.band, 0.9), ends: shade(l.ends, 0.9) }));
    const tramRoof = shade(tram.roof, 1), tramGlass = shade(tram.glass, 1);
    populate("tram", data.trams.map((t, i) => ({ p: makePath(t, Ainv, A), w: seen(vis.trams, i) })), it => data.trams_cfg.per_km * it.w,
      (it, d) => ({ d, v0: data.trams_cfg.kmh / 3.6 * (0.9 + 0.2 * R()), ph: R() * 6.28, liv: pick(liv), len: tram.len_m }), tram.min_path_m || 0);
    const wk = V.walk, skin = wk.skin.map(c => shade(c)), shirt = wk.shirt.map(c => shade(c)), legs = wk.legs.map(c => shade(c));
    const person = () => ({ skin: pick(skin), shirt: pick(shirt), legs: pick(legs), ph: R() * 6.28 });
    const walkers = data.walks.map((t, i) => ({ p: makePath(t, Ainv, A), w: seen(vis.walks, i), crowd: (data.walk_flags || [])[i] === 1 }));
    populate("walk", walkers, it => data.walk_cfg.per_km * it.w,
      (it, d) => ({ d, v0: (wk.speed_ms[0] + R() * (wk.speed_ms[1] - wk.speed_ms[0])) * (R() < 0.5 ? -1 : 1), ...person(), len: 0 }));
    const cr = data.walk_cfg.crowd;
    if (cr) {  // groups strolling / standing on plazas + the river promenade (own path objects: no queueing with walkers)
      const cw = walkers.filter(it => it.crowd).map(it => ({ p: makePath(data.walks[walkers.indexOf(it)], Ainv, A), w: it.w }));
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
    const btypes = Object.entries(V.boat.types).map(([k, t]) => ({ k, ...t, boxes: t.boxes.map(b => ({
      f0: b[0], f1: b[1], w: b[2], z0: b[3], z1: b[4], side: shade(b[5], 0.8), top: shade(b[6], 1), win: b[7] ? shade(b[7], 1) : "" })) }));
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
    const gl = V.glint, sh = V.shimmer || null;
    const reGlint = spawner("glint", gl, data.river_cfg.glints_per_km);
    const reShim = sh ? spawner("shimmer", sh, data.river_cfg.shimmer_per_km || 0) : null;
    const glintCol = css(hex(gl.colour)), shimCol = sh ? css(hex(sh.colour)) : "";
    const wake = V.wake, wakeCol = wake ? css(hex(wake.colour)) : "";
    const OL = V.outline || { colour: "#000000", alpha: [0, 0] }, olCol = css(hex(OL.colour));

    // bridges (boats + glints pass under them) as one Path2D in map px
    const bridges = new Path2D();
    for (const r of data.bridges) {
      bridges.moveTo(r[0], r[1]);
      for (let i = 2; i < r.length; i += 2) bridges.lineTo(r[i], r[i + 1]);
      bridges.closePath();
    }

    // occlusion mask chunks, loaded on demand
    const MC = data.mask.chunk, chunks = new Map(), maskBase = opts.base;
    for (const [cx, cy] of data.mask.chunks) chunks.set(cx + "_" + cy, null);
    function chunk(cx, cy) {
      const k = cx + "_" + cy;
      if (!chunks.has(k)) return undefined;  // empty chunk (nothing hides life)
      let c = chunks.get(k);
      if (!c) { c = new Image(); c.src = `${maskBase}/mask_${k}.png`; chunks.set(k, c); }
      return c.complete && c.naturalWidth ? c : null;
    }

    // zoomed out: the whole mask pre-scaled once per zoom level (one blit per frame instead of 15 scaled chunks)
    const mcv = document.createElement("canvas"), mcx = mcv.getContext("2d");
    let mK = -1;
    function maskAt(kk) {
      if (Math.abs(kk - mK) < 1e-4) return mcv;
      const imgs = data.mask.chunks.map(([cx, cy]) => [cx, cy, chunk(cx, cy)]);
      if (imgs.some(c => !c[2])) return null;  // still loading
      mcv.width = Math.ceil(W * kk); mcv.height = Math.ceil(H * kk);
      mcx.imageSmoothingEnabled = false;
      for (const [cx, cy, img] of imgs) mcx.drawImage(img, cx * MC * kk, cy * MC * kk, img.naturalWidth * kk, img.naturalHeight * kk);
      mK = kk;
      return mcv;
    }

    // ---- canvas ----
    const cv = document.createElement("canvas");
    cv.style.cssText = "position:fixed;inset:0;width:100%;height:100%;pointer-events:none;z-index:2;image-rendering:pixelated";
    document.body.appendChild(cv);
    const ctx = cv.getContext("2d");
    const off = document.createElement("canvas");
    const oc = off.getContext("2d");
    let on = false, raf = 0, last = 0, simT = 0, k = 1, ox = 0, oy = 0, olA = 0;
    // current game gain per kind: [length, width/height]; G = 1 is true size
    const GN = Object.fromEntries(KINDS.map(kd => [kd, [1, 1]]));
    function setGain(sCss) {
      const g = V.game, G = g ? Math.max(1, Math.min(g.max, Math.pow(g.ref_scale / sCss, g.power))) : 1;
      for (const kd of KINDS) {
        const f = (V.gain || {})[kd === "crowd" ? "walk" : kd] || [0, 0];
        GN[kd][0] = 1 + (G - 1) * f[0]; GN[kd][1] = 1 + (G - 1) * f[1];
      }
      olA = lerp(OL.alpha[0], OL.alpha[1], G - 1);
      return G;
    }

    function frac(kind, s) {
      const a = V.min_scale[kind], b = V.full_scale[kind];
      return s < a ? 0 : Math.min(1, (s - a) / Math.max(b - a, 1e-6) * 0.85 + 0.15);
    }
    const fade = (p, d) => Math.max(0, Math.min(1, d / V.fade_m, (p.len - d) / V.fade_m));

    function step(dt) {
      simT += dt;
      for (const kind of ["car", "tram", "boat"]) {
        const gL = GN[kind][0];
        for (const p of paths[kind]) {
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
      for (const kind of ["walk", "crowd"]) for (const a of T[kind]) {
        a.d += a.v0 * dt;
        if (a.d >= a.p.len) a.d -= a.p.len;
        if (a.d < 0) a.d += a.p.len;
      }
      for (const a of T.glint) {
        a.age += dt; a.d += a.v0 * dt;
        if (a.age >= a.life || a.d >= a.p.len) reGlint(a, false);
      }
      for (const a of T.shimmer) {
        a.age += dt; a.d += a.v0 * dt;
        if (a.age >= a.life || a.d >= a.p.len) reShim(a, false);
      }
    }

    // stamps of a box along the path behind the head: map px centres, offscreen coords. px = stamp spacing (offscreen px)
    const SX = new Float32Array(4096), SY = new Float32Array(4096);
    function trace(a, f0, f1, px = 0.9) {
      const p = a.p, ds = px / (pxmMax * k);
      let i = seg(p, a.d, a.si), n = 0;
      a.si = i;
      for (let d = a.d - f0; d >= a.d - f1 && n < 4096; d -= ds) {
        if (d < 0) break;
        while (i > 0 && d < p.cum[i]) i--;
        const t = (d - p.cum[i]) / Math.max(p.cum[i + 1] - p.cum[i], 1e-6);
        SX[n] = ((p.xs[i] + (p.xs[i + 1] - p.xs[i]) * t) - ox) * k;
        SY[n] = ((p.ys[i] + (p.ys[i + 1] - p.ys[i]) * t) - oy) * k;
        n++;
      }
      return n;
    }
    // A box (footprint widM x (f1 - f0), from z0 to z1 m up) as square stamps; spacing grows with width (fewer rects)
    function box(a, f0, f1, widM, z0, z1, side, top, bands, ends, outline) {
      const w = Math.max(1, Math.round(widM * a.p.perp[a.si] * k)), h = w / 2, sp = Math.max(0.9, 0.7 * w);
      const n = trace(a, f0, f1, sp);
      if (!n) return;
      const u = UP * k, hz0 = Math.round(z0 * u), hz1 = Math.max(hz0 + 1, Math.round(z1 * u));
      if (outline) {
        const al = oc.globalAlpha;
        oc.globalAlpha = al * olA; oc.fillStyle = olCol;
        for (let j = 0; j < n; j++) oc.fillRect(Math.floor(SX[j] - h) - 1, Math.floor(SY[j] - h) - hz1 - 1, w + 2, w + hz1 - hz0 + 2);
        oc.globalAlpha = al;
        return;
      }
      oc.fillStyle = side;
      for (let j = 0; j < n; j++) oc.fillRect(Math.floor(SX[j] - h), Math.floor(SY[j] - h) - hz1, w, w + hz1 - hz0);
      if (bands) for (const [za, zb, col] of bands) {
        const ya = Math.round(za * u), yb = Math.max(ya + 1, Math.round(zb * u));
        if (yb > hz1) continue;
        oc.fillStyle = col;
        for (let j = 0; j < n; j++) oc.fillRect(Math.floor(SX[j] - h), Math.floor(SY[j] + h) - yb, w, yb - ya);
      }
      if (ends) {
        const m = Math.max(1, Math.round(ends[0] / (sp / (pxmMax * k))));
        oc.fillStyle = ends[1];
        for (let j = 0; j < n; j++) if (j < m || j >= n - m) oc.fillRect(Math.floor(SX[j] - h), Math.floor(SY[j] - h) - hz1, w, w + hz1 - hz0);
      }
      oc.fillStyle = top;
      for (let j = 0; j < n; j++) oc.fillRect(Math.floor(SX[j] - h), Math.floor(SY[j] - h) - hz1, w, w);
    }
    function headXY(a) {
      const p = a.p, i = a.si = seg(p, a.d, a.si);
      const t = (a.d - p.cum[i]) / Math.max(p.cum[i + 1] - p.cum[i], 1e-6);
      return [p.xs[i] + (p.xs[i + 1] - p.xs[i]) * t, p.ys[i] + (p.ys[i + 1] - p.ys[i]) * t];
    }
    // straight pixel line of w x w squares from (x0,y0) to (x1,y1) (offscreen px), merged into runs: few rects
    function line(x0, y0, x1, y1, w) {
      const dx = x1 - x0, dy = y1 - y0, h = w / 2;
      if (Math.abs(dx) >= Math.abs(dy)) {
        const n = Math.max(1, Math.ceil(Math.abs(dy) / Math.max(1, h))), sx = dx / n, sy = dy / n;
        for (let j = 0; j < n; j++) {
          const xa = x0 + sx * j, xb = xa + sx;
          oc.fillRect(Math.floor(Math.min(xa, xb) - h), Math.floor(y0 + sy * (j + 0.5) - h), Math.ceil(Math.abs(sx)) + w, w);
        }
      } else {
        const n = Math.max(1, Math.ceil(Math.abs(dx) / Math.max(1, h))), sx = dx / n, sy = dy / n;
        for (let j = 0; j < n; j++) {
          const ya = y0 + sy * j, yb = ya + sy;
          oc.fillRect(Math.floor(x0 + sx * (j + 0.5) - h), Math.floor(Math.min(ya, yb) - h), w, Math.ceil(Math.abs(sy)) + w);
        }
      }
    }
    // a short mark along the path behind the head (glints, shimmer): a few straight pieces
    function mark(a, L, w) {
      const n = trace(a, 0, L, Math.max(8, 4 * w));
      if (n === 1) oc.fillRect(Math.floor(SX[0] - w / 2), Math.floor(SY[0] - w / 2), w, w);
      for (let j = 1; j < n; j++) line(SX[j - 1], SY[j - 1], SX[j], SY[j], w);
    }
    // one person standing at map px (x, y); g = [len, wid] gain; ol = draw dark outline first
    function figure(x, y, c, g, perp) {
      const u = UP * k * g[1], w = Math.max(1, Math.round(wk.wid_m * perp * k * g[1]));
      const X = Math.floor((x - ox) * k - w / 2), Y = Math.floor((y - oy) * k);
      const lh = Math.max(1, Math.round(0.8 * u)), sh = Math.max(1, Math.round(0.65 * u)), hh = Math.max(1, Math.round(0.3 * u));
      const bob = (Math.sin(simT * 9 + c.ph) > 0.6 && u > 2) ? 1 : 0, top = Y - lh - sh - hh + bob;
      if (OL.people && olA > 0.05) {
        const al = oc.globalAlpha;
        oc.globalAlpha = al * olA; oc.fillStyle = olCol;
        oc.fillRect(X - 1, top - 1, w + 2, Y - top + 2);
        oc.globalAlpha = al;
      }
      oc.fillStyle = c.legs; oc.fillRect(X, Y - lh + bob, w, lh - bob);
      oc.fillStyle = c.shirt; oc.fillRect(X, Y - lh - sh + bob, w, sh);
      oc.fillStyle = c.skin; oc.fillRect(X, top, w, hh);
    }
    // white V wake + short stern foam behind a boat, on the water (drawn before the boats); 4 straight pieces per arm
    function drawWake(a) {
      const g = GN.boat, p = a.p, L0 = a.bt.len_m * g[0], Lw = wake.len_m * g[0], N = 4;
      const n = trace(a, L0, L0 + Lw, Lw / N * pxmMax * k), i = a.si;
      if (n < 2) return;
      const nx = p.nx[i], ny = p.ny[i], half = a.bt.boxes[0].w * g[1] / 2;
      const px = Math.max(1, Math.round(wake.line_m * g[1] * k * p.perp[i])), fw = Math.max(1, Math.round(1.2 * half * p.perp[i] * k));
      oc.fillStyle = wakeCol;
      const al = oc.globalAlpha, X = SX.slice(0, n), Y = SY.slice(0, n), seg = Lw / (n - 1);
      oc.globalAlpha = al * wake.alpha;
      const fx = X[0] + (X[1] - X[0]) * Math.min(1, wake.foam_m / seg), fy = Y[0] + (Y[1] - Y[0]) * Math.min(1, wake.foam_m / seg);
      line(X[0], Y[0], fx, fy, fw);
      for (let j = 1; j < n; j++) {
        oc.globalAlpha = al * wake.alpha * (1 - (j - 0.5) / (n - 1));
        const o0 = (half * 0.7 + (j - 1) * seg * wake.spread) * k, o1 = (half * 0.7 + j * seg * wake.spread) * k;
        line(X[j - 1] + nx * o0, Y[j - 1] + ny * o0, X[j] + nx * o1, Y[j] + ny * o1, px);
        line(X[j - 1] - nx * o0, Y[j - 1] - ny * o0, X[j] - nx * o1, Y[j] - ny * o1, px);
      }
      oc.globalAlpha = al;
    }

    const drawers = {
      car(a) {
        const [gL, gW] = GN.car, L = car.len_m * gL, wd = car.wid_m * gW, ht = car.hgt_m * gW;
        if (olA > 0.05) box(a, 0, L, wd, 0, ht, 0, 0, null, null, true);
        if (gW > 1.5) {  // zoomed out: one box with a glass band (3 rect passes instead of 5)
          box(a, 0, L, wd, 0, 0.75 * ht, a.col.side, a.col.top, [[0.4 * ht, 0.75 * ht, glass]], null);
          return;
        }
        box(a, 0, L, wd, 0, 0.55 * ht, a.col.side, a.col.top, null, null);
        box(a, 0.22 * L, 0.8 * L, wd * 0.86, 0.55 * ht, ht, glass, a.col.top, null, null);
      },
      tram(a) {
        const l = a.liv, [gL, gW] = GN.tram, L = tram.len_m * gL;
        if (olA > 0.05) box(a, 0, L, tram.wid_m * gW, 0, tram.hgt_m * gW, 0, 0, null, null, true);
        box(a, 0, L, tram.wid_m * gW, 0, tram.hgt_m * gW, l.body, tramRoof,
          [[0.3 * gW, 0.85 * gW, l.band], [1.45 * gW, 2.55 * gW, tramGlass]], [1.6 * gL, l.ends]);
      },
      boat(a) {
        const [gL, gW] = GN.boat;
        if (olA > 0.05) for (const b of a.bt.boxes) box(a, b.f0 * gL, b.f1 * gL, b.w * gW, b.z0 * gW, b.z1 * gW, 0, 0, null, null, true);
        for (const b of a.bt.boxes) box(a, b.f0 * gL, b.f1 * gL, b.w * gW, b.z0 * gW, b.z1 * gW, b.side, b.top,
          b.win ? [[(b.z0 + 0.35 * (b.z1 - b.z0)) * gW, (b.z0 + 0.8 * (b.z1 - b.z0)) * gW, b.win]] : null, null);
      },
      walk(a) {
        const [x, y] = headXY(a);
        figure(x, y, a, GN.walk, a.p.perp[a.si]);
      },
      crowd(a) {
        const [x, y] = headXY(a), p = a.p, i = a.si, g = GN.crowd, s = g[1];
        for (const m of a.m) figure(x + (p.tx[i] * m.da + p.nx[i] * m.dn) * s, y + (p.ty[i] * m.da + p.ny[i] * m.dn) * s, m, g, p.perp[i]);
      },
    };

    const stats = { ms: 0, drawn: 0, frames: 0, gain: 1, scale: 0 };
    function frame(now) {
      raf = requestAnimationFrame(frame);
      // zoomed out (lots on screen, slow on-screen motion): cap the frame rate (life.view.fps_zoomed_out)
      if (last && V.fps_zoomed_out && stats.scale < 0.5 && now - last < 1000 / V.fps_zoomed_out - 4) return;
      const dt = Math.min(0.1, last ? (now - last) / 1000 : 0);
      last = now;
      const t0 = performance.now();
      step(dt);
      draw();
      stats.frames++;
      stats.ms += (performance.now() - t0 - stats.ms) * (stats.frames < 20 ? 0.3 : 0.05);
      if (opts.debug || opts.stats) {
        ctx.fillStyle = "rgba(0,0,0,.6)"; ctx.fillRect(0, cv.height - 60, 560, 30);
        ctx.fillStyle = "#fff"; ctx.font = "20px monospace";
        ctx.fillText(`life ${stats.ms.toFixed(2)} ms/frame, ${stats.drawn} drawn, G ${stats.gain.toFixed(2)}`, 8, cv.height - 38);
      }
    }
    function draw() {
      const ti = viewer.world.getItemAt(0);
      if (!ti) { ctx.clearRect(0, 0, cv.width, cv.height); return; }
      const b = viewer.viewport.getBoundsNoRotate(true), r = ti.getBounds(true);
      const vc = viewer.viewport.getContainerSize();
      const sCss = (r.width / W) * vc.x / b.width;
      // #15: zoomed out (< 1 screen px per map px) the canvas is CSS px sized; the browser upscales it (pixelated) for free
      const dpr = sCss < 1 ? 1 : window.devicePixelRatio || 1, cw = cv.clientWidth, ch = cv.clientHeight, sDev = sCss * dpr;
      if (cv.width !== Math.round(cw * dpr) || cv.height !== Math.round(ch * dpr)) { cv.width = Math.round(cw * dpr); cv.height = Math.round(ch * dpr); }
      ctx.clearRect(0, 0, cv.width, cv.height);
      stats.scale = sCss;
      if (sCss < Math.min(...Object.values(V.min_scale))) return;
      stats.gain = setGain(sCss);
      const mx0 = (b.x - r.x) * W / r.width, my0 = (b.y - r.y) * W / r.width;
      const mx1 = mx0 + vc.x / sCss, my1 = my0 + vc.y / sCss;
      ox = Math.max(0, Math.floor(mx0)); oy = Math.max(0, Math.floor(my0));
      const ex = Math.min(W, Math.ceil(mx1)), ey = Math.min(H, Math.ceil(my1));
      if (ex <= ox || ey <= oy) return;
      k = Math.min(1, sDev);
      const ow = Math.ceil((ex - ox) * k), oh = Math.ceil((ey - oy) * k);
      if (off.width < ow || off.height < oh) { off.width = Math.max(off.width, ow); off.height = Math.max(off.height, oh); }
      oc.setTransform(1, 0, 0, 1, 0, 0);
      oc.globalCompositeOperation = "source-over";
      oc.globalAlpha = 1;
      oc.imageSmoothingEnabled = false;
      oc.clearRect(0, 0, ow, oh);
      const M = 260 * GN.boat[0] + (wake ? wake.len_m * 4 : 0);  // map px margin (long boats + wakes)
      const inView = (x, y, m) => x > ox - m && x < ex + m && y > oy - m && y < ey + m;
      const fr = {}; for (const kd of KINDS) fr[kd] = V.min_scale[kd] === undefined || SKIP.has(kd) ? 0 : frac(kd, sCss);

      // water: shimmer bands, glints, boat wakes, boats; then cut out bridge decks
      const marks = (kind, c, col, alpha) => {
        if (!(fr[kind] > 0)) return;
        const g = GN[kind];
        oc.fillStyle = col;
        for (const a of T[kind]) {
          if (a.rank >= fr[kind]) continue;
          const [x, y] = headXY(a);
          if (!inView(x, y, a.L * pxmMax * g[0])) continue;
          const e = Math.sin(Math.PI * a.age / a.life);
          oc.globalAlpha = alpha * e * e * fade(a.p, a.d);
          const w = Math.max(1, Math.round(c.wid_m * a.p.perp[a.si] * k * g[1]));
          mark(a, a.L * g[0], w);
        }
        oc.globalAlpha = 1;
      };
      if (sh) marks("shimmer", sh, shimCol, sh.alpha);
      const ga = Array.isArray(gl.alpha) ? lerp(gl.alpha[0], gl.alpha[1], (stats.gain - 1) / Math.max(1e-6, V.game.max - 1)) : gl.alpha;
      marks("glint", gl, glintCol, ga);
      const vs = [];
      const collect = kind => {
        if (!(fr[kind] > 0)) return;
        for (const a of T[kind]) {
          if (a.rank >= fr[kind]) continue;
          const [x, y] = headXY(a);
          if (inView(x, y, kind === "boat" ? M : 40 * GN[kind][0])) vs.push({ a, y, kind });
        }
      };
      collect("boat");
      vs.sort((p, q) => p.y - q.y);
      if (wake) for (const v of vs) { oc.globalAlpha = fade(v.a.p, v.a.d); drawWake(v.a); }
      for (const v of vs) { oc.globalAlpha = Math.min(1, fade(v.a.p, v.a.d) * 1.5); drawers.boat(v.a); }
      oc.globalAlpha = 1;
      let drawn = vs.length;
      if (vs.length || fr.glint > 0) {
        oc.globalCompositeOperation = "destination-out";
        oc.setTransform(k, 0, 0, k, -ox * k, -oy * k);
        oc.fill(bridges, "evenodd");
        oc.setTransform(1, 0, 0, 1, 0, 0);
        oc.globalCompositeOperation = "source-over";
      }
      // street: trams, cars, people, groups, back to front
      vs.length = 0;
      collect("tram"); collect("car"); collect("walk"); collect("crowd");
      vs.sort((p, q) => p.y - q.y);
      stats.drawn = drawn + vs.length;
      for (const v of vs) {
        const ppl = v.kind === "walk" || v.kind === "crowd";
        const f = fade(v.a.p, v.a.d), tail = ppl ? 1 : fade(v.a.p, Math.max(0, v.a.d - v.a.len * GN[v.kind][0]));
        oc.globalAlpha = Math.min(f, tail);
        if (oc.globalAlpha > 0.02) drawers[v.kind](v.a);
      }
      oc.globalAlpha = 1;
      // occlusion: buildings / trees in front hide life
      oc.globalCompositeOperation = "destination-out";
      const mk = k <= 0.5 ? maskAt(k) : null;
      if (mk) oc.drawImage(mk, ox * k, oy * k, ow, oh, 0, 0, ow, oh);
      else for (let cy = Math.floor(oy / MC); cy * MC < ey; cy++) {
        for (let cx = Math.floor(ox / MC); cx * MC < ex; cx++) {
          const img = chunk(cx, cy);
          if (img) oc.drawImage(img, (cx * MC - ox) * k, (cy * MC - oy) * k, img.naturalWidth * k, img.naturalHeight * k);
        }
      }
      oc.globalCompositeOperation = "source-over";
      ctx.imageSmoothingEnabled = false;
      const sc = sDev / k;
      ctx.drawImage(off, 0, 0, ow, oh, Math.round((ox - mx0) * sDev), Math.round((oy - my0) * sDev), Math.round(ow * sc), Math.round(oh * sc));
      if (opts.debug) {  // ?life=debug: path lines on top (alignment check)
        ctx.setTransform(sDev, 0, 0, sDev, -mx0 * sDev, -my0 * sDev);
        ctx.globalAlpha = 0.25;
        for (let cy = Math.floor(oy / MC); cy * MC < ey; cy++) for (let cx = Math.floor(ox / MC); cx * MC < ex; cx++) {
          const img = chunk(cx, cy);
          if (img) ctx.drawImage(img, cx * MC, cy * MC);
        }
        ctx.globalAlpha = 1;
        ctx.lineWidth = 1 / sDev;
        for (const [kind, col] of [["car", "#ff0"], ["tram", "#f0f"], ["walk", "#0ff"], ["crowd", "#f80"], ["boat", "#00f"]]) {
          ctx.strokeStyle = col;
          ctx.beginPath();
          for (const p of paths[kind]) { ctx.moveTo(p.xs[0], p.ys[0]); for (let i = 1; i < p.n; i++) ctx.lineTo(p.xs[i], p.ys[i]); }
          ctx.stroke();
        }
        ctx.setTransform(1, 0, 0, 1, 0, 0);
      }
    }

    function set(v) {
      on = v;
      cancelAnimationFrame(raf);
      last = 0;
      if (on) raf = requestAnimationFrame(frame);
      else ctx.clearRect(0, 0, cv.width, cv.height);
    }
    // fixed warm-up so the first view is already "in motion" and the same every load
    for (let i = 0; i < 300; i++) step(0.1);
    // headless perf check (?life=stats): time n full draws of the current view
    let SKIP = new Set();
    function bench(n = 60, skip = []) {
      SKIP = new Set(skip);
      const t0 = performance.now();
      for (let i = 0; i < n; i++) { step(1 / 60); draw(); }
      SKIP = new Set();
      return (performance.now() - t0) / n;
    }
    const counts = Object.fromEntries(KINDS.map(kd => [kd, T[kd].length]));
    // debugging: agents whose head is within r map px of (x, y)
    function probe(x, y, r = 40) {
      const out = [];
      for (const kd of KINDS) for (const a of T[kd]) {
        const [hx, hy] = headXY(a);
        if (Math.hypot(hx - x, hy - y) < r) out.push([kd, Math.round(hx), Math.round(hy), Math.round(a.p.xs[0]), Math.round(a.p.ys[0]), Math.round(a.p.len)]);
      }
      return out;
    }
    return { set, get on() { return on; }, counts, stats, bench, probe };
  }

  return { init };
})();
