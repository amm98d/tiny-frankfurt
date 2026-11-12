// #9 street life overlay: cars, trams, bikes, boats, people + river glints on a canvas above OpenSeadragon.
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
  const KINDS = ["shimmer", "glint", "boat", "tram", "car", "bike", "walk", "crowd"];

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

  function init(data, viewer, opts) {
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
          a.p = it.p; a.rank = R(); a.si = 0; a.id = T[kind].length + 1e5 * KINDS.indexOf(kind);
          it.p.agents.push(a);
          T[kind].push(a);
        }
        it.p.agents.sort((a, b) => a.d - b.d);
      }
      paths[kind] = paths[kind].concat(list.map(it => it.p));
    }
    const car = V.car;
    populate("car", data.roads.map((r, i) => ({ p: makePath(r.slice(1), Ainv, A), c: data.road_classes[r[0]], w: seen(vis.roads, i) })),
      it => it.c.per_km * it.w,
      (it, d) => ({ d, v0: it.c.kmh / 3.6 * (1 + car.speed_jitter * (2 * R() - 1)), ph: R() * 6.28, ci: Math.floor(R() * car.colours.length), len: car.len_m }));
    const tram = V.tram;
    populate("tram", data.trams.map((t, i) => ({ p: makePath(t, Ainv, A), w: seen(vis.trams, i) })), it => data.trams_cfg.per_km * it.w,
      (it, d) => ({ d, v0: data.trams_cfg.kmh / 3.6 * (0.9 + 0.2 * R()), ph: R() * 6.28, li: Math.floor(R() * tram.liveries.length), len: tram.len_m }), tram.min_path_m || 0);
    const wk = V.walk;
    const person = () => ({ skin: pick(wk.skin), shirt: pick(wk.shirt), legs: pick(wk.legs), ph: R() * 6.28 });
    const flags = data.walk_flags || [];
    const walkers = data.walks.map((t, i) => ({ p: makePath(t, Ainv, A), w: seen(vis.walks, i), crowd: flags[i] >= 1 }));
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
    // #16 cyclists: OSM cycleways, bike lanes, promenade (one direction per path, no queueing)
    const bcl = (data.bikes_cfg || {}).classes || [];
    populate("bike", (data.bikes || []).map((b, i) => ({ p: makePath(b.slice(1), Ainv, A), c: bcl[b[0]], w: seen(vis.bikes, i) })),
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
    const gl = V.glint, sh = V.shimmer || null;
    const reGlint = spawner("glint", gl, data.river_cfg.glints_per_km);
    const reShim = sh ? spawner("shimmer", sh, data.river_cfg.shimmer_per_km || 0) : null;
    const glintCol = [css(hex(gl.colour)), css(hex(gl.colour2 || gl.colour))], shimCol = sh ? css(hex(sh.colour)) : "";
    const wake = V.wake, wakeCol = wake ? [css(hex(wake.colour)), css(hex(wake.colour2 || wake.colour))] : null;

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
      boat: btypes.map(t => t.boxes.map(([f0, f1, wd, z0, z1, side, top, win]) => {
        const S = hex(side), Tp = hex(top), Wn = win ? hex(win) : null, hz = z1 - z0;
        return box(t.len_m / 2 - f1, t.len_m / 2 - f0, -wd / 2, wd / 2, z0, z1, (f, x, y, z) =>
          f === "top" ? Tp : Wn && z > z0 + 0.35 * hz && z < z0 + 0.8 * hz ? Wn : S);
      })),
    };

    // rasterise a model for heading dir at life px per map px kL (along) / kW (across + up): point-sampled faces (crisp),
    // painter's order (low first, then back to front), top = highlight, right-facing sides = shade, solid 1-px outline
    function render(boxes, dir, kL, kW) {
      const ph = dir * 2 * Math.PI / ND, c = Math.cos(ph), s = Math.sin(ph);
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
      const cv = document.createElement("canvas");
      cv.width = w; cv.height = h;
      cv.getContext("2d").putImageData(new ImageData(buf, w, h), 0, 0);
      return cv;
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
      return { buf, w, h, ax: Math.floor(rows[0].length / 2) * m, ay: h };
    }
    // #6 v2 sprite atlas: every sprite is a slot (sx, sy, w, h) in an atlas page (shelf packing). Page full -> a new page
    // (up to ui.perf.life_atlas_pages, so zooming back and forth keeps its sprites), then all cleared and refilled
    // (gen++ invalidates cached group sprites). Too big for a page -> own canvas.
    const ATS = opts.atlas || 1024, ATP = opts.atlasPages || 4, AT = { cv: null, g: null, pages: 0, x: 0, y: 0, h: 0, gen: 0 };
    function newPage() {
      AT.cv = document.createElement("canvas"); AT.cv.width = AT.cv.height = ATS;
      AT.g = AT.cv.getContext("2d"); AT.pages++; AT.x = AT.y = AT.h = 0;
    }
    newPage();
    function resetAtlas() { AT.pages = 0; newPage(); AT.gen++; cache.clear(); }
    function pack(s) {   // s = {buf, w, h, ax, ay} (pixels) or {cv, ax, ay} (canvas)
      const w = s.w ?? s.cv.width, h = s.h ?? s.cv.height;
      if (w + 1 > ATS || h + 1 > ATS) return { cv: s.cv || toCanvas(s.buf, w, h), sx: 0, sy: 0, w, h, ax: s.ax, ay: s.ay };
      if (AT.x + w + 1 > ATS) { AT.x = 0; AT.y += AT.h + 1; AT.h = 0; }
      if (AT.y + h + 1 > ATS) { if (AT.pages < ATP) newPage(); else resetAtlas(); }
      if (s.buf) AT.g.putImageData(new ImageData(s.buf, w, h), AT.x, AT.y); else AT.g.drawImage(s.cv, AT.x, AT.y);
      const r = { cv: AT.cv, sx: AT.x, sy: AT.y, w, h, ax: s.ax, ay: s.ay };
      AT.x += w + 1; AT.h = Math.max(AT.h, h);
      return r;
    }
    // sprite cache (zoom step x variant x direction), filled lazily
    const cache = new Map();
    const Q = v => Math.round(Math.log2(v) * 16);   // ~4 % zoom steps
    function sprite(kind, v, dir, gL, gW) {
      const qL = Q(k * gL), qW = Q(k * gW), key = `${kind}${v}|${dir}|${qL}|${qW}`;
      let s = cache.get(key);
      if (!s) {
        if (cache.size > SP.cache) resetAtlas();
        s = pack(render(MODELS[kind][v], dir, 2 ** (qL / 16), 2 ** (qW / 16)));
        cache.set(key, s);
      }
      return s;
    }
    function pixSprite(key, make) {
      let s = cache.get(key);
      if (!s) { if (cache.size > SP.cache) resetAtlas(); s = pack(make()); cache.set(key, s); }
      return s;
    }

    // occlusion (buildings / trees in front) + bridge deck masks: 1-bit chunks, loaded on demand, cut with nearest scaling
    function Mask(info, prefix) {
      const MC = info ? info.chunk : 1024, chunks = new Map();
      if (info) for (const [cx, cy] of info.chunks) chunks.set(cx + "_" + cy, null);
      // #18 h: a chunk is fetched once (low priority: map tiles first) and shown from that Blob (object URL); prefill
      // makes its scaled copies from the same Blob (before: an <img> load + a second fetch of the same file)
      function img(key) {
        let c = chunks.get(key);
        if (!c) {
          const url = `${opts.base}/${prefix}_${key}.png${opts.q || ""}`;
          c = new Image(); c.decoding = "async"; chunks.set(key, c);
          c.ready = fetch(url, { priority: "low" }).then(r => { if (!r.ok) throw r.status; return r.blob(); })
            .then(b => { c.blob = b; return url; }, () => url)   // no Blob (fetch failed): plain <img> load as before
            .then(u => new Promise(r => { c.onload = c.onerror = r; c.src = c.blob ? URL.createObjectURL(c.blob) : u; }))
            // perf (DECISIONS T28): + a decoded copy (off the main thread). Drawing the <img> after a zoom made Chrome decode
            // the 1024 px chunk again inside the frame (~30-60 ms at the end of a zoom on a 2560 px screen)
            .then(() => c.blob && window.createImageBitmap ? createImageBitmap(c.blob).then(b => { c.bmp = b; }, () => {}) : 0);
        }
        return c;
      }
      // the chunks of the current canvas rect (ox..ex, oy..ey): start their downloads
      function load() { for (const key of keysIn()) img(key); }
      function keysIn() {
        const keys = [];
        for (let cy = Math.max(0, Math.floor(oy / MC)); cy * MC < ey; cy++) for (let cx = Math.max(0, Math.floor(ox / MC)); cx * MC < ex; cx++) {
          const key = cx + "_" + cy;
          if (chunks.has(key)) keys.push(key);
        }
        return keys;
      }
      function chunk(cx, cy) {
        const key = cx + "_" + cy;
        if (!chunks.has(key)) return undefined;  // empty chunk
        const c = img(key);
        return c.complete && c.naturalWidth ? c : null;
      }
      // #6 mobile perf: scaling every 1024 px chunk down to life px each frame was the biggest cost at the default view.
      // Chunks are now scaled once per zoom (k) into small canvases and drawn 1:1; while k changes (pinch) they are
      // drawn scaled directly, as before.
      let sk = -1, scaled = new Map(), kSeen = -1, kSame = 0;
      // #6 v2: power-of-two copies of each chunk (1/2, 1/4, ...; made once each, nearest) are the source for the zoom's
      // scaled copy: a new zoom (after a pinch) no longer scales every full 1024 px chunk again (that was ~170 ms at CPU 6x)
      const levels = new Map();
      // Levels <= 1/4 are made all at once from one full-size decode (1/4 -> 1/8 -> ... -> 1/64, each from the one above):
      // a zoom step to another level costs no new 1024 px decode (that was ~600 ms at CPU 6x on the first pinch).
      function level(src, L, key, img) {
        const c = document.createElement("canvas");
        c.width = Math.max(1, Math.round(img.naturalWidth * L)); c.height = Math.max(1, Math.round(img.naturalHeight * L));
        const g = c.getContext("2d"); g.imageSmoothingEnabled = false;
        g.drawImage(src, 0, 0, c.width, c.height);
        levels.set(key + "|" + L, c);
        return c;
      }
      function base(key, img) {
        const L = Math.max(1 / 64, Math.min(1, 2 ** Math.ceil(Math.log2(Math.max(k, 1e-3)))));
        if (L >= 1) return [img.bmp || img, 1];
        let c = levels.get(key + "|" + L);
        if (!c && L <= 0.25) { let src = img.bmp || img; for (let l = 0.25; l >= 1 / 64; l /= 2) src = levels.get(key + "|" + l) || level(src, l, key, img); c = levels.get(key + "|" + L); }
        if (!c) c = level(img.bmp || img, L, key, img);
        return [c, L];
      }
      // #18 h: copies made ahead for another zoom (the intro glide's end) wait here until the view reaches that zoom
      const ahead = new Map(), near = (a, b) => Math.abs(a / b - 1) < 1e-6;   // (float noise: zoom vs 1 / bounds width)
      const reK = () => { sk = k; scaled = new Map(); for (const [f, m] of ahead) if (near(f, k)) scaled = m; ahead.clear(); };
      function small(key, img) {
        if (sk !== k) reK();
        let c = scaled.get(key);
        if (!c) {
          const [src] = base(key, img);
          c = document.createElement("canvas");
          c.width = Math.max(1, Math.round(img.naturalWidth * k)); c.height = Math.max(1, Math.round(img.naturalHeight * k));
          const g = c.getContext("2d"); g.imageSmoothingEnabled = false;
          g.drawImage(src, 0, 0, img.naturalWidth * k, img.naturalHeight * k);
          scaled.set(key, c);
        }
        return c;
      }
      function paint(g, steady) {
        for (let cy = Math.max(0, Math.floor(oy / MC)); cy * MC < ey; cy++) for (let cx = Math.max(0, Math.floor(ox / MC)); cx * MC < ex; cx++) {
          const img = chunk(cx, cy);
          if (!img) continue;
          if (steady) g.drawImage(small(cx + "_" + cy, img), Math.round((cx * MC - ox) * k), Math.round((cy * MC - oy) * k));
          else g.drawImage(base(cx + "_" + cy, img)[0], (cx * MC - ox) * k, (cy * MC - oy) * k, img.naturalWidth * k, img.naturalHeight * k);
        }
      }
      // #6 v2: the whole cut (chunks + extra, e.g. the edge fade) is drawn once into its own canvas when the view holds
      // for a few frames (key = view + loaded chunks); then every frame = one destination-out drawImage
      let cKey = "", cSame = 0, cc = null, ccKey = "";
      function cut(bb, extra, extraKey = "") {
        if (k === kSeen) kSame++; else { kSeen = k; kSame = 0; }
        const steady = kSame >= 2 || zoomHeld;   // same zoom for a few frames (or a zoom just ended, T28): use (and fill) the scaled chunk cache
        let ready = 0;
        for (let cy = Math.max(0, Math.floor(oy / MC)); cy * MC < ey; cy++) for (let cx = Math.max(0, Math.floor(ox / MC)); cx * MC < ex; cx++) if (chunk(cx, cy)) ready++;
        const key = `${ox}|${oy}|${k}|${off.width}|${off.height}|${ready}|${extraKey}`;
        if (key === cKey) cSame++; else { cKey = key; cSame = 0; }
        const bx = Math.max(0, Math.floor(bb[0])), by = Math.max(0, Math.floor(bb[1]));
        const bw = Math.min(off.width, Math.ceil(bb[2])) - bx, bh = Math.min(off.height, Math.ceil(bb[3])) - by;
        if (bw <= 0 || bh <= 0) return;   // nothing drawn: nothing to cut
        oc.globalCompositeOperation = "destination-out";
        if (cSame >= 2 && steady) {
          if (ccKey !== key) {
            if (!cc) cc = document.createElement("canvas");
            const g = cc.getContext("2d");
            if (cc.width !== off.width || cc.height !== off.height) { cc.width = off.width; cc.height = off.height; } else g.clearRect(0, 0, cc.width, cc.height);
            g.imageSmoothingEnabled = false; g.globalCompositeOperation = "source-over";
            paint(g, true);
            if (extra) extra(g);   // source-over union of the cuts = the same result as cutting them one by one
            ccKey = key;
          }
          oc.drawImage(cc, bx, by, bw, bh, bx, by, bw, bh);   // only where something was drawn
        } else { oc.save(); oc.beginPath(); oc.rect(bx, by, bw, bh); oc.clip(); paint(oc, steady); if (extra) extra(oc); oc.restore(); }
        oc.globalCompositeOperation = "source-over";
      }
      // #18 g: before life shows, the chunks of the view are fetched + decoded (img.decode, off the main thread) and their
      // scaled copies for this zoom (level L + the zoom's own size) made with createImageBitmap (also off the main thread).
      // Before, the first frames decoded + scaled every 1024 px chunk on the main thread (~120 ms desktop, ~800 ms A34).
      // Browsers without resize options: the copies are made later as before (one chunk per idle slice here, see prep).
      // #18 h: kNext = the zoom the view is about to reach (intro glide end): its level + scaled copies are made too, so
      // the glide and its end need no main-thread scaling either
      async function prefill(yieldFn, kNext = 0) {
        const lvOf = f => Math.max(1 / 64, Math.min(1, 2 ** Math.ceil(Math.log2(Math.max(f, 1e-3)))));
        const kk = k, ks = kNext && kNext !== kk ? [kk, kNext] : [kk];
        if (ks.length > 1) ahead.set(kNext, new Map());
        // from the Blob: decode + resize run off the main thread (from an <img> Chrome does it inline)
        const bmp = (blob, im, f) => createImageBitmap(blob, { resizeWidth: Math.max(1, Math.round(im.naturalWidth * f)),
          resizeHeight: Math.max(1, Math.round(im.naturalHeight * f)), resizeQuality: "pixelated" });
        const later = [];
        await Promise.all(keysIn().map(async key => {
          const im = img(key);
          await im.ready;
          if (!im.naturalWidth) return;
          try {
            const blob = im.blob || await (await fetch(im.src)).blob();
            await Promise.all(ks.flatMap(f => {
              const L = lvOf(f);
              return [L < 1 && !levels.has(key + "|" + L) ? bmp(blob, im, L).then(lv => { if (!levels.has(key + "|" + L)) levels.set(key + "|" + L, lv); }) : null,
                bmp(blob, im, f).then(sm => {
                  if (near(k, f)) { if (sk !== k) reK(); scaled.set(key, sm); }
                  else if (ahead.has(f)) ahead.get(f).set(key, sm);
                })];
            }));
          } catch (e) { later.push([key, im]); }   // no createImageBitmap resize: made below, one chunk per slice
        }));
        for (const [key, im] of later) { if (k === kk) small(key, im); await yieldFn(); }
      }
      return { chunk, cut, prefill, load, MC, any: chunks.size > 0, get state() { return cKey + (ccKey === cKey ? "|c" : "|d"); } };
    }
    const occl = Mask(data.mask, "mask"), decks = Mask(data.decks, "deck");

    // ---- canvas ----
    // #6 mobile perf: one small canvas = the life grid (was: an offscreen grid canvas + a full devicePixelRatio canvas,
    // 1082x2402 on a 412 px phone, blitted every frame, plus a CSS mask on it = a full-screen mask pass per frame). The
    // soft map edge (halo) is now cut into the canvas itself (destination-out ramps), so the layer needs no CSS mask.
    const wrap = document.createElement("div");
    wrap.id = "lifew";
    wrap.style.cssText = "position:fixed;inset:0;overflow:hidden;pointer-events:none;z-index:2;opacity:0";
    const mk = () => {
      const c = document.createElement("canvas");
      c.style.cssText = "position:absolute;left:0;top:0;transform-origin:0 0;image-rendering:pixelated;image-rendering:crisp-edges";
      wrap.appendChild(c);
      return c;
    };
    const wcv = mk(), cv = mk();   // #6 v2: water layer under the street layer
    document.body.appendChild(wrap);
    const wc = wcv.getContext("2d"), ctx = cv.getContext("2d");
    let off = cv, oc = ctx;   // the layer being drawn (both have the same size + place)
    const clearAll = () => { wc.clearRect(0, 0, wcv.width, wcv.height); ctx.clearRect(0, 0, cv.width, cv.height); full = true; drawnOnce = false; };
    let cssKey = "";
    const halo = opts.halo || 0;
    // edge fade like the map's CSS mask: alpha x ramp(0 -> 1 over halo life px) on all 4 map edges (x pass, then y pass)
    // drawn on g with the caller's composite op (destination-out on the life canvas, or source-over into the cached cut)
    function edgeFade(g, L, T0, R, B, h) {
      if (!(h > 0)) return;
      const band = (x0, y0, x1, y1, w, ht) => {
        const gr = g.createLinearGradient(x0, y0, x1, y1);
        gr.addColorStop(0, "rgba(0,0,0,1)"); gr.addColorStop(1, "rgba(0,0,0,0)");
        g.fillStyle = gr; g.fillRect(Math.min(x0, x1), Math.min(y0, y1), w, ht);
      };
      const cwid = off.width, chgt = off.height;
      if (L + h > 0 && L < cwid) band(L, 0, L + h, 0, h, chgt);
      if (R - h < cwid && R > 0) band(R, 0, R - h, 0, h, chgt);
      if (T0 + h > 0 && T0 < chgt) band(0, T0, 0, T0 + h, cwid, h);
      if (B - h < chgt && B > 0) band(0, B, 0, B - h, cwid, h);
      // #6 v2: nothing outside the map rect (sprites at a path end could stick out past the edge as dark specks)
      g.fillStyle = "#000";
      if (L > 0) g.fillRect(0, 0, Math.ceil(L), chgt);
      if (R < cwid) g.fillRect(Math.floor(R), 0, cwid, chgt);
      if (T0 > 0) g.fillRect(0, 0, cwid, Math.ceil(T0));
      if (B < chgt) g.fillRect(0, Math.floor(B), cwid, chgt);
    }
    // #6 phones: frame cap for the whole loop (ui.perf.life_fps_phone; 0 = none)
    const fpsCap = opts.fps || 0;
    // #6 v2: idle view -> draw again once the fastest visible kind may have moved redrawPx life px (>= fpsMin, <= every frame)
    const redrawPx = opts.redrawPx || 0, fpsMin = opts.fpsMin || 15;
    let drawGap = 0, lastView = "";
    const viewKey = () => { const b = viewer.viewport.getBoundsNoRotate(true); return `${b.x}|${b.y}|${b.width}|${innerWidth}|${innerHeight}`; };
    let sPrev = 0, zoomHidden = false, zoomingNow = false, scaledView = false, drawnOnce = false, zoomHeld = false;
    let preK = 0, preDone = false, preT = -1e9;   // mask prefill for the zoom a gesture ended at
    let on = false, last = 0, simT = 0, k = 1, ox = 0, oy = 0, ex = 0, ey = 0;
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

    const shown = { walk: true, crowd: true, bike: true }, owed = { walk: 0, crowd: 0, bike: 0 };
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
      for (const kind of ["walk", "crowd", "bike"]) {
        if (!shown[kind]) { owed[kind] += dt; continue; }   // #6 v2: hidden kind (e.g. walkers at the default view): catch up later
        const t = dt + owed[kind];
        owed[kind] = 0;
        for (const a of T[kind]) {
          a.d += a.v0 * t;
          if (a.d >= a.p.len || a.d < 0) a.d = ((a.d % a.p.len) + a.p.len) % a.p.len;
        }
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

    // point at distance d along path p -> PX, PY (map px), PI (segment)
    let PX = 0, PY = 0, PI = 0;
    function at(p, d, hint) {
      d = Math.max(0, Math.min(p.len, d));
      const i = PI = seg(p, d, hint);
      const t = (d - p.cum[i]) / Math.max(p.cum[i + 1] - p.cum[i], 1e-6);
      PX = p.xs[i] + (p.xs[i + 1] - p.xs[i]) * t; PY = p.ys[i] + (p.ys[i + 1] - p.ys[i]) * t;
    }
    function headXY(a) { at(a.p, a.d, a.si); a.si = PI; }   // -> PX, PY (no array per call)
    // #6 v2: box of everything drawn this frame (life px): clear / cut only there; BATCH: rects go into one path (1 fill)
    const BB = [1e9, 1e9, -1e9, -1e9], PREV = [0, 0, 0, 0];
    let BATCH = false;
    function grow(x, y, w, h) { if (x < BB[0]) BB[0] = x; if (y < BB[1]) BB[1] = y; if (x + w > BB[2]) BB[2] = x + w; if (y + h > BB[3]) BB[3] = y + h; }
    function rect(x, y, w, h) { grow(x, y, w, h); if (BATCH) oc.rect(x, y, w, h); else oc.fillRect(x, y, w, h); }
    // sprite at map px (x, y), integer life px, scaled by integer m
    function blit(s, x, y) {
      const X = Math.round((x - ox) * k) - s.ax, Y = Math.round((y - oy) * k) - s.ay;
      if (X >= off.width || Y >= off.height || X + s.w <= 0 || Y + s.h <= 0) return;
      if (REC) { record(s, X, Y); return; }
      oc.drawImage(s.cv, s.sx, s.sy, s.w, s.h, X, Y, s.w, s.h);
      grow(X, Y, s.w, s.h);
      stats.blits++;
    }
    // ---- #6 v2 street layer: record the blits, compare with each agent's last ones, redraw only the dirty tiles ----
    const TS = 8;   // tile size (life px)
    let REC = false, CUR = null, CJ = 0, full = true, fullKey = "", frameNo = 0, tw = 0, th = 0, tiles = new Uint8Array(0);
    let RN = 0, prevA = [], curA = [];
    const RS = [], RX = [], RY = [];
    function dirty(s, X, Y) {
      const i0 = Math.max(0, Math.floor(X / TS)), i1 = Math.min(tw - 1, Math.floor((X + s.w - 1) / TS));
      const j0 = Math.max(0, Math.floor(Y / TS)), j1 = Math.min(th - 1, Math.floor((Y + s.h - 1) / TS));
      for (let j = j0; j <= j1; j++) for (let i = i0; i <= i1; i++) tiles[j * tw + i] = 1;
    }
    function hits(s, X, Y) {
      const i0 = Math.max(0, Math.floor(X / TS)), i1 = Math.min(tw - 1, Math.floor((X + s.w - 1) / TS));
      const j0 = Math.max(0, Math.floor(Y / TS)), j1 = Math.min(th - 1, Math.floor((Y + s.h - 1) / TS));
      for (let j = j0; j <= j1; j++) for (let i = i0; i <= i1; i++) if (tiles[j * tw + i]) return true;
      return false;
    }
    function record(s, X, Y) {
      RS[RN] = s; RX[RN] = X; RY[RN] = Y; RN++;
      const a = CUR, j = 3 * CJ++, pb = a.pb || (a.pb = []), pn = 3 * (a.pn || 0);
      if (!full && (j >= pn || pb[j] !== s || pb[j + 1] !== X || pb[j + 2] !== Y)) {
        if (j < pn) dirty(pb[j], pb[j + 1], pb[j + 2]);
        stats.changed++;
        dirty(s, X, Y);
      }
      pb[j] = s; pb[j + 1] = X; pb[j + 2] = Y;
    }
    function forget(a, from) {   // old blits of a that are gone this frame -> dirty
      if (!full) for (let j = 3 * from; j < 3 * (a.pn || 0); j += 3) dirty(a.pb[j], a.pb[j + 1], a.pb[j + 2]);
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
        SX[n] = ((p.xs[i] + (p.xs[i + 1] - p.xs[i]) * t) - ox) * k;
        SY[n] = ((p.ys[i] + (p.ys[i + 1] - p.ys[i]) * t) - oy) * k;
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
    function drawWake(a) {
      const g = GN.boat, p = a.p, L0 = a.bt.len_m * g[0], Lw = wake.len_m * g[0], N = 4;
      const n = trace(a, L0, L0 + Lw, Lw / N * pxmMax * k), i = a.si;
      if (n < 2) return;
      const nx = p.nx[i], ny = p.ny[i], half = a.bt.boxes[0][2] * g[1] / 2;
      const px = Math.max(1, Math.round(wake.line_m * g[1] * k * p.perp[i])), fw = Math.max(1, Math.round(1.2 * half * p.perp[i] * k));
      const X = SX.slice(0, n), Y = SY.slice(0, n), sg = Lw / (n - 1);
      oc.fillStyle = wakeCol[0];
      const fx = X[0] + (X[1] - X[0]) * Math.min(1, wake.foam_m / sg), fy = Y[0] + (Y[1] - Y[0]) * Math.min(1, wake.foam_m / sg);
      line(X[0], Y[0], fx, fy, fw);
      for (let j = 1; j < n; j++) {
        oc.fillStyle = wakeCol[j <= (n - 1) / 2 ? 0 : 1];
        const o0 = (half * 0.7 + (j - 1) * sg * wake.spread) * k, o1 = (half * 0.7 + j * sg * wake.spread) * k;
        line(X[j - 1] + nx * o0, Y[j - 1] + ny * o0, X[j] + nx * o1, Y[j] + ny * o1, px);
        line(X[j - 1] - nx * o0, Y[j - 1] - ny * o0, X[j] - nx * o1, Y[j] - ny * o1, px);
      }
    }

    // people + bikes: hand-made grids, integer scale m (life px per grid px) from the game gain
    const pm = () => Math.max(1, Math.round(k * GN.walk[1]));
    // perf (DECISIONS T28): a person's pixels (grid) are kept too, so a crowd's group sprite is put together in memory
    // (no small canvas per group + drawImage from the atlas, which made the GPU send pixels back: ~10 ms per zoom end)
    const raw = new Map();
    function personGrid(c, still, m) {
      const fr = still ? 0 : (Math.floor(simT * 4 + c.ph) & 1), key = `p${c.skin}${c.shirt}${c.legs}${still ? 2 : fr}${m}`;
      let r = raw.get(key);
      if (!r) {
        if (raw.size > 4000) raw.clear();
        r = grid((still ? PERSON.still : PERSON.walk)[fr], { h: c.skin, s: c.shirt, l: c.legs, d: PP.shadow }, false, m);
        raw.set(key, r);
      }
      return [key, r];
    }
    function personSprite(c, still, m) {
      const [key, r] = personGrid(c, still, m);
      return pixSprite(key, () => r);
    }
    // zoomed out: a crowd baked into one sprite per heading / zoom step (members standing; saves ~1 draw per person)
    function groupSprite(a, dir, m, s) {
      const key = `${dir}|${m}|${Q(k * s)}`;
      if (a.gk === key && a.gg === AT.gen) return a.gs;
      const ph = dir * 2 * Math.PI / ND, c = Math.cos(ph), sn = Math.sin(ph), f = s * k;
      const tx = A[0] * c + A[1] * sn, ty = A[2] * c + A[3] * sn, nx = A[0] * -sn + A[1] * c, ny = A[2] * -sn + A[3] * c;
      const pts = a.m.map(q => [Math.round((tx * q.da + nx * q.dn) * f), Math.round((ty * q.da + ny * q.dn) * f), personGrid(q, true, m)[1]]).sort((u, v) => u[1] - v[1]);
      let x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
      for (const [x, y, sp] of pts) { x0 = Math.min(x0, x - sp.ax); y0 = Math.min(y0, y - sp.ay); x1 = Math.max(x1, x - sp.ax + sp.w); y1 = Math.max(y1, y - sp.ay + sp.h); }
      const w = x1 - x0, h = y1 - y0, buf = new Uint8ClampedArray(w * h * 4);
      for (const [x, y, sp] of pts) {   // later members over earlier ones (opaque px only, like drawImage of these sprites)
        const bx = x - sp.ax - x0, by = y - sp.ay - y0, sb = sp.buf;
        for (let j = 0; j < sp.h; j++) for (let i = 0; i < sp.w; i++) {
          const q = 4 * (j * sp.w + i);
          if (!sb[q + 3]) continue;
          const o = 4 * ((by + j) * w + bx + i);
          buf[o] = sb[q]; buf[o + 1] = sb[q + 1]; buf[o + 2] = sb[q + 2]; buf[o + 3] = sb[q + 3];
        }
      }
      a.gs = pack({ buf, w, h, ax: -x0, ay: -y0 }); a.gk = key; a.gg = AT.gen;
      return a.gs;
    }
    const drawers = {
      car(a) {
        const [gL, gW] = GN.car;
        at(a.p, a.d - car.len_m * gL / 2, a.si);
        blit(sprite("car", a.ci, dirOf(a.p.hd[PI]), gL, gW), PX, PY);
      },
      tram(a) {  // articulated: each segment its own sprite + heading (follows curves)
        const [gL, gW] = GN.tram, n = tram.segments, Ls = tram.len_m / n * gL, segs = [];
        for (let j = 0; j < n; j++) {
          at(a.p, a.d - Ls * (j + 0.5), a.si);
          const d0 = dirOf(a.p.hd[PI]), end = j === 0 || j === n - 1;
          segs.push([PY, PX, end ? 2 * a.li : 2 * a.li + 1, j === n - 1 && n > 1 ? (d0 + ND / 2) % ND : d0]);
        }
        segs.sort((p, q) => p[0] - q[0]);
        for (const [y, x, v, d] of segs) blit(sprite("tram", v, d, gL, gW), x, y);
      },
      boat(a) {
        const [gL, gW] = GN.boat, ti = btypes.indexOf(a.bt);
        at(a.p, a.d - a.bt.len_m * gL / 2, a.si);
        blit(sprite("boat", ti, dirOf(a.p.hd[PI]), gL, gW), PX, PY);
      },
      walk(a) {
        headXY(a);
        blit(personSprite(a, false, pm()), PX, PY);
      },
      crowd(a) {
        headXY(a);
        const x = PX, y = PY, p = a.p, i = a.si, s = GN.crowd[1], m = pm(), still = a.v0 === 0;
        if (stats.S > 1 && k < 1) { blit(groupSprite(a, dirOf(p.hd[i]), m, s), x, y); return; }  // zoomed out: whole group = 1 cached sprite
        for (const c of a.m) blit(personSprite(c, still, m), x + (p.tx[i] * c.da + p.nx[i] * c.dn) * s, y + (p.ty[i] * c.da + p.ny[i] * c.dn) * s);
      },
      bike(a) {
        headXY(a);
        const x = PX, y = PY, p = a.p, i = a.si, tx = p.tx[i], ty = p.ty[i];
        const d = Math.abs(tx) >= Math.abs(ty) ? (tx >= 0 ? "E" : "W") : (ty < 0 ? "N" : "S");
        const fr = Math.floor(simT * 5 + a.ph) & 1, m = pm();
        const s = pixSprite(`b${d}${a.skin}${a.shirt}${a.legs}${a.bike}${fr}${m}`, () =>
          grid(BIKE[d === "W" ? "E" : d][fr], { h: a.skin, s: a.shirt, l: a.legs, b: a.bike, w: PP.wheel }, d === "W", m));
        blit(s, x, y);
      },
    };

    const stats = { ms: 0, drawn: 0, frames: 0, gain: 1, scale: 0, S: 1, blits: 0, fps: 0 };
    // fastest agent per kind (m/s; cars: + the speed wobble in step()) for the redraw rate
    const VMAX = Object.fromEntries(KINDS.map(kd => [kd, T[kd].reduce((m, a) => Math.max(m, Math.abs(a.v0 || 0)), 0) * (kd === "car" ? 1.1 : 1)]));
    const VS = [];   // visible agents this frame (reused)
    // #6 v2 frame loop: the canvases follow the map on every frame (CSS move only, while the canvas still covers the view);
    // sprites are drawn again only when due (adaptive rate, phone cap, zoomed-out cap) or when the canvas must re-anchor
    function frame(now) {
      TF.frame.request(frame, "life");   // one shared frame loop (DECISIONS T28)
      const vk = viewKey(), moved = vk !== lastView;
      lastView = vk;
      // zoom changing this frame? (once per frame: layout() may run twice in a frame)
      const sNow = cssScale();
      zoomingNow = sPrev > 0 && Math.abs(sNow / sPrev - 1) > 1e-4;
      sPrev = sNow;
      let due = !last || (scaledView && !zoomingNow);   // the zoom holds again after a CSS-scaled stretch: draw now
      zoomHeld = (scaledView || zoomHidden) && !zoomingNow;   // ... at a zoom that stays: masks go straight to their cached copies
      // perf (DECISIONS T28): the zoom just ended. The occlusion / deck mask copies for the new zoom are made off the main
      // thread first (createImageBitmap, like the intro's prefill); the CSS-scaled picture stays up meanwhile (a few
      // frames, max life_prefill_wait_ms). Before, the first sharp frame scaled every 1024 px mask chunk inline (~30 ms).
      if (zoomHeld && sNow > 0) {
        const kn = kFor(sNow);
        if (kn !== k) {
          if (preK !== kn) {
            preK = kn; preDone = false; preT = now;
            const y = () => new Promise(r => setTimeout(r));
            Promise.all([occl.prefill(y, kn), decks.prefill(y, kn)]).then(() => { if (preK === kn) preDone = true; }, () => { preDone = true; });
          }
          if (!preDone && now - preT < (opts.prefillWait ?? 150)) return;
        }
      }
      if (!due) {
        let gap = redrawPx > 0 ? drawGap : 0;
        if (fpsCap) gap = Math.max(gap, 1000 / fpsCap);
        if (V.fps_zoomed_out && stats.scale < 0.5) gap = Math.max(gap, 1000 / V.fps_zoomed_out);   // whole-map view: slow motion
        due = now - last >= gap - 4;
      }
      if (!due && (!moved || layout() !== 3)) return;   // nothing due, or the view moved and the canvas still covers it
      const dt = Math.min(0.25, last ? (now - last) / 1000 : 0);
      last = now;
      const t0 = performance.now();
      step(dt);
      draw();
      stats.frames++;
      stats.ms += (performance.now() - t0 - stats.ms) * (stats.frames < 20 ? 0.3 : 0.05);
      if (opts.slowLog) { const ms = performance.now() - t0; if (ms > 30) (stats.slow = stats.slow || []).push(Math.round(ms)); }
      if (opts.debug || opts.stats) {
        ctx.fillStyle = "rgba(0,0,0,.6)"; ctx.fillRect(0, cv.height - 30, 310, 15);
        ctx.fillStyle = "#fff"; ctx.font = "10px monospace";
        ctx.fillText(`life ${stats.ms.toFixed(2)} ms/frame, ${stats.drawn} drawn, G ${stats.gain.toFixed(2)}, S ${stats.S}`, 4, cv.height - 19);
      }
    }
    // view -> life grid + canvas place. 0 = nothing to draw (cleared), 1 = hidden (zooming), 2 = placed (the canvas still
    // covers the view: content stays valid), 3 = (re)anchored: grid origin (ox, oy) / zoom / size changed -> draw all.
    // #6 v2: phones get a margin around the screen (ui.perf.life_margin_phone_px), so short pans only move the canvas.
    let sC = 0, dprC = 1;
    function kFor(sCss) {   // life px per map px at this CSS scale (same rule as layout())
      const dpr = window.devicePixelRatio || 1, sDev = sCss * dpr;
      return sDev / (sCss < (V.grid_css_below ?? 0) ? Math.max(1, Math.round(dpr)) : Math.max(1, Math.round(sDev)));
    }
    function cssScale() {   // CSS px per map px (0 = no map)
      const ti = viewer.world.getItemAt(0);
      if (!ti) return 0;
      const b = viewer.viewport.getBoundsNoRotate(true), r = ti.getBounds(true);
      return (r.width / W) * viewer.viewport.getContainerSize().x / b.width;
    }
    function layout() {
      const ti = viewer.world.getItemAt(0);
      if (!ti) { clearAll(); return 0; }
      const b = viewer.viewport.getBoundsNoRotate(true), r = ti.getBounds(true);
      const vc = viewer.viewport.getContainerSize();
      const sCss = sC = (r.width / W) * vc.x / b.width;
      // #16: life grid = S device px, S integer (#6: the canvas is that grid, scaled x S by the browser)
      const dpr = dprC = window.devicePixelRatio || 1, cw = wrap.clientWidth, ch = wrap.clientHeight, sDev = sCss * dpr;
      stats.scale = sCss;
      // #6 phones (ui.perf.life_hide_zooming_phone): while the zoom changes (pinch, double tap, glide) life hides instead of
      // re-rendering every sprite + mask for each zoom step; it is back on the first frame the zoom holds still
      const zooming = opts.hideZoom && zoomingNow;
      if (zooming !== zoomHidden) { zoomHidden = zooming; wrap.style.visibility = zooming ? "hidden" : ""; }
      if (zooming) { full = true; return 1; }
      // perf (DECISIONS T28), other screens: while the zoom changes, the last drawn canvases are scaled with the map by CSS
      // (like lines.js) instead of rendering every sprite + mask again for each ~4 % zoom step (frames up to ~90 ms on a
      // desktop, ~290 ms at CPU 4x). Drawn again (sharp, same look) on the first frame the zoom holds.
      if (zoomingNow && drawnOnce) {
        const b = viewer.viewport.getBoundsNoRotate(true), r = ti.getBounds(true);
        const mx0 = (b.x - r.x) * W / r.width, my0 = (b.y - r.y) * W / r.width, f = (sCss / k) / (stats.S / dpr);
        const t = `translate(${(ox - mx0) * sCss}px,${(oy - my0) * sCss}px) scale(${f})`;
        for (const c of [wcv, cv]) c.style.transform = t;
        cssKey = ""; scaledView = true;
        return 1;
      }
      scaledView = false;
      if (sCss < Math.min(...Object.values(V.min_scale))) { clearAll(); return 0; }
      // zoomed out (below life.view.grid_css_below screen px per map px) the grid is CSS px (S = dpr): 4x fewer px on Retina
      const S = sCss < (V.grid_css_below ?? 0) ? Math.max(1, Math.round(dpr)) : Math.max(1, Math.round(sDev));
      const kk = sDev / S;   // life px per map px
      const mx0 = (b.x - r.x) * W / r.width, my0 = (b.y - r.y) * W / r.width;
      const mx1 = mx0 + vc.x / sCss, my1 = my0 + vc.y / sCss;
      const vx0 = Math.max(0, mx0), vy0 = Math.max(0, my0), vx1 = Math.min(W, mx1), vy1 = Math.min(H, my1);
      if (vx1 <= vx0 || vy1 <= vy0) { clearAll(); return 0; }
      // canvas = screen / S + margin + 4 px slack (resized only when S or the screen changes)
      const mg = Math.round((opts.margin || 0) * dpr / S);
      const gw = Math.ceil(cw * dpr / S) + 4 + 2 * mg, gh = Math.ceil(ch * dpr / S) + 4 + 2 * mg;
      let st = 2;
      if (kk !== k || S !== stats.S || cv.width !== gw || cv.height !== gh || vx0 < ox || vy0 < oy || (vx1 - ox) * k > gw || (vy1 - oy) * k > gh) {
        st = 3;
        k = kk; stats.S = S;
        ox = Math.max(0, Math.floor(mx0 - mg / k)); oy = Math.max(0, Math.floor(my0 - mg / k));
        ex = Math.min(W, Math.ceil(ox + gw / k)); ey = Math.min(H, Math.ceil(oy + gh / k));
      }
      if (cv.width !== gw || cv.height !== gh) {
        for (const c of [wcv, cv]) { c.width = gw; c.height = gh; }
        cssKey = ""; PREV[2] = PREV[0] - 1;
        tw = Math.ceil(gw / TS); th = Math.ceil(gh / TS); tiles = new Uint8Array(tw * th);
      }
      // place it: grid origin = map px (ox, oy) at a whole device px; CSS size = canvas x S device px (nearest, crisp)
      const dx = Math.round((ox - mx0) * sDev), dy = Math.round((oy - my0) * sDev), key = `${gw}|${gh}|${S}|${dx}|${dy}|${dpr}`;
      if (key !== cssKey) {
        cssKey = key;
        for (const c of [wcv, cv]) {
          c.style.width = gw * S / dpr + "px"; c.style.height = gh * S / dpr + "px";
          c.style.transform = `translate(${dx / dpr}px,${dy / dpr}px)`;
        }
      }
      return st;
    }
    function draw() {
      if (layout() < 2) return;
      drawnOnce = true;
      const sCss = sC, dpr = dprC, S = stats.S;
      stats.gain = setGain(sCss);
      for (const g of [wc, ctx]) {
        g.setTransform(1, 0, 0, 1, 0, 0);
        g.globalCompositeOperation = "source-over";
        g.globalAlpha = 1;
        g.imageSmoothingEnabled = false;
      }
      // water layer: cleared (last frame's box) and drawn again every frame
      off = wcv; oc = wc;
      if (PREV[2] > PREV[0]) oc.clearRect(PREV[0] - 1, PREV[1] - 1, PREV[2] - PREV[0] + 2, PREV[3] - PREV[1] + 2);
      BB[0] = BB[1] = 1e9; BB[2] = BB[3] = -1e9;
      const M = 260 * GN.boat[0] + (wake ? wake.len_m * 4 : 0);  // map px margin (long boats + wakes)
      const inView = (x, y, m) => x > ox - m && x < ex + m && y > oy - m && y < ey + m;
      const fr = {}; for (const kd of KINDS) fr[kd] = V.min_scale[kd] === undefined || SKIP.has(kd) ? 0 : frac(kd, sCss);
      let vmax = 0;
      for (const kd of KINDS) if (fr[kd] > 0) vmax = Math.max(vmax, VMAX[kd]);
      for (const kd in shown) {
        const was = shown[kd];
        shown[kd] = fr[kd] > 0;
        if (shown[kd] && !was) step(0);   // apply the owed time before drawing them
      }
      stats.fps = Math.min(60, Math.max(fpsMin, vmax * pxmMax * k / Math.max(redrawPx, 1e-6)));
      drawGap = 1000 / stats.fps;
      stats.blits = 0; stats.atlas = [AT.gen, AT.pages, AT.y, cache.size];

      // water: shimmer bands (faint tint), glints (solid 2-tone blink), wakes, boats; then cut out bridge decks
      if (sh && fr.shimmer > 0) {
        const g = GN.shimmer;
        oc.fillStyle = shimCol;
        for (const a of T.shimmer) {
          if (a.rank >= fr.shimmer) continue;
          headXY(a);
          if (!inView(PX, PY, a.L * pxmMax * g[0])) continue;
          const e = Math.sin(Math.PI * a.age / a.life);
          oc.globalAlpha = sh.alpha * e * e * fade(a.p, a.d);
          mark(a, a.L * g[0], Math.max(1, Math.round(sh.wid_m * a.p.perp[a.si] * k * g[1])));
        }
        oc.globalAlpha = 1;
      }
      if (fr.glint > 0) {
        const g = GN.glint, show = gl.show || [0.5, 0.2];
        for (const core of [false, true]) {  // one pass per colour (no fillStyle switch per glint)
          oc.fillStyle = glintCol[core ? 0 : 1];
          oc.beginPath(); BATCH = true;   // #6 v2: all glints of a colour = one fill (was ~1 fillRect per piece)
          for (const a of T.glint) {
            if (a.rank >= fr.glint) continue;
            const e = Math.sin(Math.PI * a.age / a.life) * fade(a.p, a.d);
            if (e <= show[1] || (e > show[0]) !== core) continue;
            headXY(a);
            if (!inView(PX, PY, a.L * pxmMax * g[0])) continue;
            mark(a, a.L * g[0], Math.max(1, Math.round(gl.wid_m * a.p.perp[a.si] * k * g[1])));
          }
          BATCH = false; oc.fill();
        }
      }
      const vs = VS;
      vs.length = 0;
      const collect = kind => {   // paths whose box is off screen are skipped whole
        if (!(fr[kind] > 0)) return;
        const f = fr[kind], m = kind === "boat" ? M : 40 * GN[kind][0];
        for (const p of paths[kind]) {
          const bx = p.box;
          if (bx[2] < ox - m || bx[0] > ex + m || bx[3] < oy - m || bx[1] > ey + m) continue;
          for (const a of p.agents) {
            if (a.rank >= f) continue;
            headXY(a);
            if (inView(PX, PY, m)) { a.y = PY; a.kq = Math.round((PY - oy) * k); a.kind = kind; vs.push(a); }
          }
        }
      };
      // back to front by whole life px row, ties by a fixed id: the order only changes when a row changes (dirty tiles)
      const byY = (p, q) => p.kq - q.kq || p.id - q.id;
      collect("boat");
      vs.sort(byY);
      for (const a of vs) if (fade(a.p, a.d) > 0.35) { if (wake) drawWake(a); drawers.boat(a); }
      let drawn = vs.length;
      if (vs.length || fr.glint > 0) decks.cut(BB);   // water box only
      // buildings / trees in front hide life; + the soft map edge (one cached cut while the view holds)
      const hl = halo * dpr / S, fadeCut = g => edgeFade(g, -ox * k, -oy * k, (W - ox) * k, (H - oy) * k, hl);
      occl.cut(BB, fadeCut, hl);
      PREV[0] = BB[0]; PREV[1] = BB[1]; PREV[2] = BB[2]; PREV[3] = BB[3];

      // street layer: trams, cars, bikes, people, groups, back to front (no alpha: pop in/out at path ends)
      off = cv; oc = ctx;
      vs.length = 0;
      collect("tram"); collect("car"); collect("bike"); collect("walk"); collect("crowd");
      vs.sort(byY);
      stats.drawn = drawn + vs.length;
      if (opts.stats || opts.debug) { const n = stats.kinds = { boat: drawn }; for (const a of vs) n[a.kind] = (n[a.kind] || 0) + 1; }
      const fk = `${ox}|${oy}|${k}|${cv.width}|${cv.height}|${occl.state}`;
      if (fk !== fullKey || opts.debug || opts.stats || SKIP.size) { full = true; fullKey = fk; }
      let gen;
      do {   // record the blits (atlas refilled meanwhile: records point at old slots -> record again, full redraw)
        gen = AT.gen; RN = 0; frameNo++; curA.length = 0; REC = true; stats.changed = 0;
        if (!full) tiles.fill(0);
        for (const a of vs) {
          const ppl = a.kind === "walk" || a.kind === "crowd" || a.kind === "bike";
          const f = fade(a.p, a.d), tail = ppl ? 1 : fade(a.p, Math.max(0, a.d - a.len * GN[a.kind][0]));
          if (!(Math.min(f, tail) > 0.5)) continue;
          CUR = a; CJ = 0;
          drawers[a.kind](a);
          if (CJ) {
            forget(a, CJ);
            if (!full && a.kq !== a.pkq) for (let i = RN - CJ; i < RN; i++) dirty(RS[i], RX[i], RY[i]);   // moved in the order
            a.pn = CJ; a.pf = frameNo; a.pkq = a.kq; curA.push(a);
          }
        }
        REC = false;
        if (gen !== AT.gen) full = true;
      } while (gen !== AT.gen);
      for (const a of prevA) if (a.pf !== frameNo) { forget(a, 0); a.pn = 0; }   // gone since last frame
      [prevA, curA] = [curA, prevA];
      vs.length = 0;
      let n = 0;
      if (!full) for (let i = 0; i < tiles.length; i++) n += tiles[i];
      if (!full && n > 0.5 * tiles.length) full = true;   // most of it changed: a plain full redraw is cheaper
      if (full) {
        ctx.clearRect(0, 0, cv.width, cv.height);
        BB[0] = BB[1] = 1e9; BB[2] = BB[3] = -1e9;
        for (let i = 0; i < RN; i++) { const s = RS[i]; ctx.drawImage(s.cv, s.sx, s.sy, s.w, s.h, RX[i], RY[i], s.w, s.h); grow(RX[i], RY[i], s.w, s.h); }
        stats.blits += RN;
        occl.cut(BB, fadeCut, hl);
        full = false;
      } else if (n) {   // clip to the dirty tiles (row runs), clear them, draw what touches them, cut again there
        ctx.save(); ctx.beginPath();
        let x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
        for (let j = 0; j < th; j++) for (let i = 0; i < tw; i++) {
          if (!tiles[j * tw + i]) continue;
          let e = i;
          while (e + 1 < tw && tiles[j * tw + e + 1]) e++;
          ctx.rect(i * TS, j * TS, (e - i + 1) * TS, TS);
          x0 = Math.min(x0, i * TS); x1 = Math.max(x1, (e + 1) * TS); y0 = Math.min(y0, j * TS); y1 = Math.max(y1, (j + 1) * TS);
          i = e;
        }
        ctx.clip();
        ctx.clearRect(x0, y0, x1 - x0, y1 - y0);
        for (let i = 0; i < RN; i++) {
          const s = RS[i];
          if (hits(s, RX[i], RY[i])) { ctx.drawImage(s.cv, s.sx, s.sy, s.w, s.h, RX[i], RY[i], s.w, s.h); stats.blits++; }
        }
        BB[0] = x0; BB[1] = y0; BB[2] = x1; BB[3] = y1;
        occl.cut(BB, fadeCut, hl);
        ctx.restore();
      }
      stats.tiles = n;
      if (opts.debug) {  // ?life=debug: path lines on top (alignment check)
        ctx.setTransform(k, 0, 0, k, -ox * k, -oy * k);
        ctx.globalAlpha = 0.25;
        for (let cy = Math.floor(oy / occl.MC); cy * occl.MC < ey; cy++) for (let cx = Math.floor(ox / occl.MC); cx * occl.MC < ex; cx++) {
          const img = occl.chunk(cx, cy);
          if (img) ctx.drawImage(img, cx * occl.MC, cy * occl.MC);
        }
        ctx.globalAlpha = 1;
        ctx.lineWidth = 1 / k;
        for (const [kind, col] of [["car", "#ff0"], ["tram", "#f0f"], ["bike", "#0f0"], ["walk", "#0ff"], ["crowd", "#f80"], ["boat", "#00f"]]) {
          ctx.strokeStyle = col;
          ctx.beginPath();
          for (const p of paths[kind]) { ctx.moveTo(p.xs[0], p.ys[0]); for (let i = 1; i < p.n; i++) ctx.lineTo(p.xs[i], p.ys[i]); }
          ctx.stroke();
        }
        ctx.setTransform(1, 0, 0, 1, 0, 0);
      }
    }

    // #18 g: life fades in / out (ui.perf.life_fade_ms) instead of popping. Opacity is set back to "" (no extra layer)
    // once the fade is over.
    const fadeMs = opts.fadeMs ?? 300;
    let fadeT = 0;
    function set(v) {
      on = v;
      TF.frame.cancel(frame); clearTimeout(fadeT);
      last = 0; drawnOnce = false; scaledView = false;
      warm(Infinity);
      if (on) {
        TF.frame.request(frame, "life");
        requestAnimationFrame(() => requestAnimationFrame(() => {   // after the first frame is drawn
          if (!on) return;
          wrap.style.transition = fadeMs ? `opacity ${fadeMs}ms ease-out` : ""; wrap.style.opacity = "1";
          fadeT = setTimeout(() => { if (on) wrap.style.transition = ""; }, fadeMs + 50);
        }));
      } else {
        wrap.style.transition = fadeMs ? `opacity ${fadeMs}ms ease-in` : ""; wrap.style.opacity = "0";
        fadeT = setTimeout(() => { if (!on) clearAll(); }, fadeMs);
      }
    }
    // fixed warm-up so the first view is already "in motion" and the same every load (#18 g: done in slices by prep())
    // 30 s of simulated time in 40 steps (was 300 x 0.1 s: ~2 s of CPU on an A34-like phone; queues still form)
    let warmed = 0;
    function warm(budget) {
      const t0 = performance.now();
      while (warmed < 40 && performance.now() - t0 < budget) { step(0.75); warmed++; }
      return warmed >= 40;
    }
    // #18 g: all setup before the first frame, in idle slices of ui.perf.life_slice_ms (the map stays smooth meanwhile):
    // warm-up steps; then (once the view holds: intro glide over, at most stillMs) the zoom-dependent part: mask chunks of
    // the view fetched + decoded + scaled off the main thread, and the sprites of this zoom step pre-rendered into the atlas
    // #18 h: prep starts at page load, in parallel with the map tiles (before: after the sharp view, ~2 s later). Mask
    // downloads start as soon as the map has its first view; the zoom-dependent part is made for the first view AND for
    // nextZoom (the intro glide's end = home zoom), so life can show at the handoff and glide in without main-thread work.
    function scaleAt(z) {   // viewport zoom -> [k, screen px per map px], the same numbers layout() gets at that zoom
      const ti = viewer.world.getItemAt(0), r = ti.getBounds(true), dpr = window.devicePixelRatio || 1;
      const sCss = (r.width / W) * viewer.viewport.getContainerSize().x * z, sDev = sCss * dpr;
      const S = sCss < (V.grid_css_below ?? 0) ? Math.max(1, Math.round(dpr)) : Math.max(1, Math.round(sDev));
      return [sDev / S, sCss];
    }
    async function prep(slice = 6, stillMs = 3000, nextZoom = 0) {
      // yield between slices: a normal task (rendering + input run in between; "background" priority starved on a busy
      // phone: the warm-up took ~6 s at CPU 6x while tiles loaded)
      const idle = () => new Promise(r => setTimeout(r, 0));
      const mark = n => { try { performance.mark("life_" + n); } catch (e) { /* old browsers */ } };
      mark("prep");
      const view = (async () => {
        while (!viewer.world.getItemAt(0)) await new Promise(r => setTimeout(r, 50));
        if (layout() >= 2) { occl.load(); decks.load(); }
      })();
      while (!warm(slice)) await idle();
      mark("warm");
      await view;
      const vp = viewer.viewport, t0 = performance.now();
      const still = () => Math.abs(vp.getZoom(true) / vp.getZoom(false) - 1) < 1e-3 && vp.getCenter(true).distanceTo(vp.getCenter(false)) < 1e-4;
      while (!still() && performance.now() - t0 < stillMs) await idle();
      mark("still");
      if (layout() < 2) return;   // nothing in view (or zooming): the first frames do it as before
      const nx = nextZoom ? scaleAt(nextZoom) : null, kNext = nx && Math.abs(nx[0] / k - 1) > 1e-9 ? nx[0] : 0;
      await Promise.all([occl.prefill(idle, kNext), decks.prefill(idle, kNext)]);
      mark("masks");
      const k0 = k, views = kNext ? [[k0, sC], nx] : [[k0, sC]], jobs = [];
      for (const [kk, s] of views) for (const kind of ["car", "tram", "boat"]) if (frac(kind, s) > 0)
        for (let v = 0; v < MODELS[kind].length; v++) for (let d = 0; d < ND; d++) jobs.push([kk, s, kind, v, d]);
      let t = performance.now();
      for (const [kk, s, kind, v, d] of jobs) {
        k = kk; setGain(s);
        sprite(kind, v, d, GN[kind][0], GN[kind][1]);
        if (performance.now() - t > slice) { k = k0; setGain(sC); await idle(); t = performance.now(); }
      }
      k = k0; setGain(sC);
      mark("sprites");
    }
    // headless perf check (?life=stats): time n full draws of the current view
    let SKIP = new Set();
    function bench(n = 60, skip = []) {
      SKIP = new Set(skip); warm(Infinity);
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
        headXY(a);
        const hx = PX, hy = PY;
        if (Math.hypot(hx - x, hy - y) < r) out.push([kd, Math.round(hx), Math.round(hy), Math.round(a.p.xs[0]), Math.round(a.p.ys[0]), Math.round(a.p.len)]);
      }
      return out;
    }
    // QA: sprite sheet of every model / design at life px per map px kk (zoom) and gain G (#16 sprite close-up)
    function sheet(kk = 1, G = 1, scale = 4, kinds = ["car", "tram", "boat"]) {
      const kOld = k; k = kk;
      setGain(V.game.ref_scale / Math.pow(G, 1 / V.game.power));
      const rows = [];
      for (const kind of kinds) for (let v = 0; v < MODELS[kind].length; v += kind === "tram" ? 1 : 1) {
        if (kind === "car" && v > 3) break;
        rows.push(Array.from({ length: ND }, (_, d) => sprite(kind, v, d, GN[kind][0], GN[kind][1])));
      }
      const pc = { skin: wk.skin[0], shirt: wk.shirt[0], legs: wk.legs[0], ph: 0, bike: PP.bike[0] };
      const m = Math.max(1, Math.round(kk * GN.walk[1]));
      rows.push([0, 1].map(f => grid(PERSON.walk[f], { h: pc.skin, s: pc.shirt, l: pc.legs, d: PP.shadow }, false, m))
        .concat(["E", "W", "N", "S"].map(d => grid(BIKE[d === "W" ? "E" : d][0], { h: pc.skin, s: pc.shirt, l: pc.legs, b: pc.bike, w: PP.wheel }, d === "W", m))));
      const raw = rows.map(r => r.map(s => s.buf ? { cv: toCanvas(s.buf, s.w, s.h), sx: 0, sy: 0, w: s.w, h: s.h } : s));
      const pad = 3, wd = Math.max(...raw.map(r => r.reduce((s, x) => s + x.w + pad, pad)));
      const ht = raw.reduce((s, r) => s + Math.max(...r.map(x => x.h)) + pad, pad);
      const c = document.createElement("canvas"); c.width = wd * scale; c.height = ht * scale;
      const g = c.getContext("2d"); g.imageSmoothingEnabled = false;
      let y = pad;
      for (const r of raw) {
        let x = pad;
        for (const s of r) { g.drawImage(s.cv, s.sx, s.sy, s.w, s.h, x * scale, y * scale, s.w * scale, s.h * scale); x += s.w + pad; }
        y += Math.max(...r.map(s => s.h)) + pad;
      }
      k = kOld;
      return c.toDataURL("image/png");
    }
    // QA (#6 v2): n steps drawn with dirty tiles, then the same state drawn whole: number of street px that differ (want 0)
    function selfcheck(n = 30, dt = 0.25) {
      warm(Infinity);
      for (let i = 0; i < n; i++) { step(dt); draw(); }
      const tilesUsed = stats.tiles, a = ctx.getImageData(0, 0, cv.width, cv.height).data;
      full = true; draw();
      const b = ctx.getImageData(0, 0, cv.width, cv.height).data;
      let bad = 0;
      const where = [];
      for (let i = 0; i < a.length; i += 4) if (a[i] !== b[i] || a[i + 1] !== b[i + 1] || a[i + 2] !== b[i + 2] || a[i + 3] !== b[i + 3]) {
        bad++;
        if (where.length < 5) where.push([(i / 4) % cv.width, Math.floor(i / 4 / cv.width), [...a.slice(i, i + 4)], [...b.slice(i, i + 4)]]);
      }
      return { bad, where, tiles: tilesUsed, of: tiles.length };
    }
    return { set, prep, get on() { return on; }, counts, stats, bench, probe, sheet, selfcheck };
  }

  return { init };
})();
