// #9 street life overlay: cars, trams, bikes, boats, people + river glints on a canvas above OpenSeadragon.
// Data: tiles/<district>_life/life.json (pipeline/09_life.py): paths in map (mosaic) pixels + occlusion / deck mask chunks.
// #16 sharp pixel art: everything is drawn on an integer pixel grid (1 life px = S device px, S integer). #6 mobile perf:
// the canvas itself is that grid (S x fewer px per side than a devicePixelRatio canvas, no second full-screen blit); the
// browser scales it x S with nearest neighbour (CSS size + translate in whole device px, so still crisp). Sprites are
// pre-made direction frames (cars/trams/boats: rendered once per zoom step from small box models, 16 headings; people +
// bikes: hand-made pixel grids, 4 directions with mirroring), drawn at integer positions, no rotation, no alpha, solid
// 1-px outline. #15 "game scale": zoomed out, sprites grow (gain G, config life.view.game) so life reads at the default view.
// Deterministic: seeded PRNG, fixed time step per frame.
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
          a.p = it.p; a.rank = R(); a.si = 0;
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
      return { cv: toCanvas(buf, w, h), ax: -ox0, ay: -oy0 };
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
      return { cv: toCanvas(buf, w, h), ax: Math.floor(rows[0].length / 2) * m, ay: h };
    }
    // sprite cache (zoom step x variant x direction), filled lazily
    const cache = new Map();
    const Q = v => Math.round(Math.log2(v) * 16);   // ~4 % zoom steps
    function sprite(kind, v, dir, gL, gW) {
      const qL = Q(k * gL), qW = Q(k * gW), key = `${kind}${v}|${dir}|${qL}|${qW}`;
      let s = cache.get(key);
      if (!s) {
        if (cache.size > SP.cache) cache.clear();
        s = render(MODELS[kind][v], dir, 2 ** (qL / 16), 2 ** (qW / 16));
        cache.set(key, s);
      }
      return s;
    }
    function pixSprite(key, make) {
      let s = cache.get(key);
      if (!s) { if (cache.size > SP.cache) cache.clear(); s = make(); cache.set(key, s); }
      return s;
    }

    // occlusion (buildings / trees in front) + bridge deck masks: 1-bit chunks, loaded on demand, cut with nearest scaling
    function Mask(info, prefix) {
      const MC = info ? info.chunk : 1024, chunks = new Map();
      if (info) for (const [cx, cy] of info.chunks) chunks.set(cx + "_" + cy, null);
      function chunk(cx, cy) {
        const key = cx + "_" + cy;
        if (!chunks.has(key)) return undefined;  // empty chunk
        let c = chunks.get(key);
        if (!c) { c = new Image(); c.src = `${opts.base}/${prefix}_${key}.png${opts.q || ""}`; chunks.set(key, c); }
        return c.complete && c.naturalWidth ? c : null;
      }
      // #6 mobile perf: scaling every 1024 px chunk down to life px each frame was the biggest cost at the default view.
      // Chunks are now scaled once per zoom (k) into small canvases and drawn 1:1; while k changes (pinch) they are
      // drawn scaled directly, as before.
      let sk = -1, scaled = new Map(), kSeen = -1, kSame = 0;
      function small(key, img) {
        if (sk !== k) { sk = k; scaled = new Map(); }
        let c = scaled.get(key);
        if (!c) {
          c = document.createElement("canvas");
          c.width = Math.max(1, Math.round(img.naturalWidth * k)); c.height = Math.max(1, Math.round(img.naturalHeight * k));
          const g = c.getContext("2d"); g.imageSmoothingEnabled = false;
          g.drawImage(img, 0, 0, img.naturalWidth * k, img.naturalHeight * k);
          scaled.set(key, c);
        }
        return c;
      }
      function cut() {
        oc.globalCompositeOperation = "destination-out";
        if (k === kSeen) kSame++; else { kSeen = k; kSame = 0; }
        const steady = kSame >= 2;   // same zoom for a few frames: use (and fill) the scaled chunk cache
        for (let cy = Math.max(0, Math.floor(oy / MC)); cy * MC < ey; cy++) for (let cx = Math.max(0, Math.floor(ox / MC)); cx * MC < ex; cx++) {
          const img = chunk(cx, cy);
          if (!img) continue;
          if (steady) oc.drawImage(small(cx + "_" + cy, img), Math.round((cx * MC - ox) * k), Math.round((cy * MC - oy) * k));
          else oc.drawImage(img, (cx * MC - ox) * k, (cy * MC - oy) * k, img.naturalWidth * k, img.naturalHeight * k);
        }
        oc.globalCompositeOperation = "source-over";
      }
      return { chunk, cut, MC, any: chunks.size > 0 };
    }
    const occl = Mask(data.mask, "mask"), decks = Mask(data.decks, "deck");

    // ---- canvas ----
    // #6 mobile perf: one small canvas = the life grid (was: an offscreen grid canvas + a full devicePixelRatio canvas,
    // 1082x2402 on a 412 px phone, blitted every frame, plus a CSS mask on it = a full-screen mask pass per frame). The
    // soft map edge (halo) is now cut into the canvas itself (destination-out ramps), so the layer needs no CSS mask.
    const wrap = document.createElement("div");
    wrap.id = "lifew";
    wrap.style.cssText = "position:fixed;inset:0;overflow:hidden;pointer-events:none;z-index:2";
    const cv = document.createElement("canvas");
    cv.style.cssText = "position:absolute;left:0;top:0;transform-origin:0 0;image-rendering:pixelated;image-rendering:crisp-edges";
    wrap.appendChild(cv);
    document.body.appendChild(wrap);
    const ctx = cv.getContext("2d");
    const off = cv, oc = ctx;   // draw straight into the visible grid canvas
    let cssKey = "";
    const halo = opts.halo || 0;
    // edge fade like the map's CSS mask: alpha x ramp(0 -> 1 over halo life px) on all 4 map edges (x pass, then y pass)
    function edgeFade(L, T0, R, B, h) {
      if (!(h > 0)) return;
      oc.globalCompositeOperation = "destination-out";
      const band = (x0, y0, x1, y1, w, ht) => {
        const g = oc.createLinearGradient(x0, y0, x1, y1);
        g.addColorStop(0, "rgba(0,0,0,1)"); g.addColorStop(1, "rgba(0,0,0,0)");
        oc.fillStyle = g; oc.fillRect(Math.min(x0, x1), Math.min(y0, y1), w, ht);
      };
      const cwid = off.width, chgt = off.height;
      if (L + h > 0 && L < cwid) band(L, 0, L + h, 0, h, chgt);
      if (R - h < cwid && R > 0) band(R, 0, R - h, 0, h, chgt);
      if (T0 + h > 0 && T0 < chgt) band(0, T0, 0, T0 + h, cwid, h);
      if (B - h < chgt && B > 0) band(0, B, 0, B - h, cwid, h);
      oc.globalCompositeOperation = "source-over";
    }
    // #6 phones: frame cap for the whole loop (ui.perf.life_fps_phone; 0 = none)
    const fpsCap = opts.fps || 0;
    let sPrev = 0, zoomHidden = false;
    let on = false, raf = 0, last = 0, simT = 0, k = 1, ox = 0, oy = 0, ex = 0, ey = 0;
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
      for (const kind of ["walk", "crowd", "bike"]) for (const a of T[kind]) {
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

    // point at distance d along path p -> PX, PY (map px), PI (segment)
    let PX = 0, PY = 0, PI = 0;
    function at(p, d, hint) {
      d = Math.max(0, Math.min(p.len, d));
      const i = PI = seg(p, d, hint);
      const t = (d - p.cum[i]) / Math.max(p.cum[i + 1] - p.cum[i], 1e-6);
      PX = p.xs[i] + (p.xs[i + 1] - p.xs[i]) * t; PY = p.ys[i] + (p.ys[i + 1] - p.ys[i]) * t;
    }
    function headXY(a) { at(a.p, a.d, a.si); a.si = PI; return [PX, PY]; }
    // sprite at map px (x, y), integer life px, scaled by integer m
    function blit(s, x, y, m = 1) {
      const X = Math.round((x - ox) * k) - s.ax * m, Y = Math.round((y - oy) * k) - s.ay * m;
      if (m === 1) oc.drawImage(s.cv, X, Y);
      else oc.drawImage(s.cv, X, Y, s.cv.width * m, s.cv.height * m);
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
    function mark(a, L, w) {
      const n = trace(a, 0, L, Math.max(8, 4 * w));
      if (n === 1) oc.fillRect(Math.floor(SX[0] - w / 2), Math.floor(SY[0] - w / 2), w, w);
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
    function personSprite(c, still, m) {
      const fr = still ? 0 : (Math.floor(simT * 4 + c.ph) & 1), rows = (still ? PERSON.still : PERSON.walk)[fr];
      return pixSprite(`p${c.skin}${c.shirt}${c.legs}${still ? 2 : fr}${m}`, () => grid(rows, { h: c.skin, s: c.shirt, l: c.legs, d: PP.shadow }, false, m));
    }
    // zoomed out: a crowd baked into one sprite per heading / zoom step (members standing; saves ~1 draw per person)
    function groupSprite(a, dir, m, s) {
      const key = `${dir}|${m}|${Q(k * s)}`;
      if (a.gk === key) return a.gs;
      const ph = dir * 2 * Math.PI / ND, c = Math.cos(ph), sn = Math.sin(ph), f = s * k;
      const tx = A[0] * c + A[1] * sn, ty = A[2] * c + A[3] * sn, nx = A[0] * -sn + A[1] * c, ny = A[2] * -sn + A[3] * c;
      const pts = a.m.map(q => [Math.round((tx * q.da + nx * q.dn) * f), Math.round((ty * q.da + ny * q.dn) * f), personSprite(q, true, m)]).sort((u, v) => u[1] - v[1]);
      let x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
      for (const [x, y, sp] of pts) { x0 = Math.min(x0, x - sp.ax); y0 = Math.min(y0, y - sp.ay); x1 = Math.max(x1, x - sp.ax + sp.cv.width); y1 = Math.max(y1, y - sp.ay + sp.cv.height); }
      const cv = document.createElement("canvas"); cv.width = x1 - x0; cv.height = y1 - y0;
      const g = cv.getContext("2d");
      for (const [x, y, sp] of pts) g.drawImage(sp.cv, x - sp.ax - x0, y - sp.ay - y0);
      a.gk = key; a.gs = { cv, ax: -x0, ay: -y0 };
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
        const [x, y] = headXY(a);
        blit(personSprite(a, false, pm()), x, y);
      },
      crowd(a) {
        const [x, y] = headXY(a), p = a.p, i = a.si, s = GN.crowd[1], m = pm(), still = a.v0 === 0;
        if (stats.S > 1 && k < 1) { blit(groupSprite(a, dirOf(p.hd[i]), m, s), x, y); return; }  // zoomed out: whole group = 1 cached sprite
        for (const c of a.m) blit(personSprite(c, still, m), x + (p.tx[i] * c.da + p.nx[i] * c.dn) * s, y + (p.ty[i] * c.da + p.ny[i] * c.dn) * s);
      },
      bike(a) {
        const [x, y] = headXY(a), p = a.p, i = a.si, tx = p.tx[i], ty = p.ty[i];
        const d = Math.abs(tx) >= Math.abs(ty) ? (tx >= 0 ? "E" : "W") : (ty < 0 ? "N" : "S");
        const fr = Math.floor(simT * 5 + a.ph) & 1, m = pm();
        const s = pixSprite(`b${d}${a.skin}${a.shirt}${a.legs}${a.bike}${fr}${m}`, () =>
          grid(BIKE[d === "W" ? "E" : d][fr], { h: a.skin, s: a.shirt, l: a.legs, b: a.bike, w: PP.wheel }, d === "W", m));
        blit(s, x, y);
      },
    };

    const stats = { ms: 0, drawn: 0, frames: 0, gain: 1, scale: 0, S: 1 };
    function frame(now) {
      raf = requestAnimationFrame(frame);
      // zoomed out (lots on screen, slow on-screen motion): cap the frame rate (life.view.fps_zoomed_out)
      if (last && V.fps_zoomed_out && stats.scale < 0.5 && now - last < 1000 / V.fps_zoomed_out - 4) return;
      if (last && fpsCap && now - last < 1000 / fpsCap - 4) return;
      const dt = Math.min(0.1, last ? (now - last) / 1000 : 0);
      last = now;
      const t0 = performance.now();
      step(dt);
      draw();
      stats.frames++;
      stats.ms += (performance.now() - t0 - stats.ms) * (stats.frames < 20 ? 0.3 : 0.05);
      if (opts.debug || opts.stats) {
        ctx.fillStyle = "rgba(0,0,0,.6)"; ctx.fillRect(0, cv.height - 30, 310, 15);
        ctx.fillStyle = "#fff"; ctx.font = "10px monospace";
        ctx.fillText(`life ${stats.ms.toFixed(2)} ms/frame, ${stats.drawn} drawn, G ${stats.gain.toFixed(2)}, S ${stats.S}`, 4, cv.height - 19);
      }
    }
    function draw() {
      const ti = viewer.world.getItemAt(0);
      if (!ti) { ctx.clearRect(0, 0, cv.width, cv.height); return; }
      const b = viewer.viewport.getBoundsNoRotate(true), r = ti.getBounds(true);
      const vc = viewer.viewport.getContainerSize();
      const sCss = (r.width / W) * vc.x / b.width;
      // #16: life grid = S device px, S integer (#6: the canvas is that grid, scaled x S by the browser)
      const dpr = window.devicePixelRatio || 1, cw = wrap.clientWidth, ch = wrap.clientHeight, sDev = sCss * dpr;
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      stats.scale = sCss;
      // #6 phones (ui.perf.life_hide_zooming_phone): while the zoom changes (pinch, double tap, glide) life hides instead of
      // re-rendering every sprite + mask for each zoom step; it is back on the first frame the zoom holds still
      const zooming = opts.hideZoom && sPrev > 0 && Math.abs(sCss / sPrev - 1) > 1e-4;
      sPrev = sCss;
      if (zooming !== zoomHidden) { zoomHidden = zooming; cv.style.visibility = zooming ? "hidden" : ""; }
      if (zooming) return;
      if (sCss < Math.min(...Object.values(V.min_scale))) { ctx.clearRect(0, 0, cv.width, cv.height); return; }
      stats.gain = setGain(sCss);
      // zoomed out (below life.view.grid_css_below screen px per map px) the grid is CSS px (S = dpr): 4x fewer px on Retina
      const S = stats.S = sCss < (V.grid_css_below ?? 0) ? Math.max(1, Math.round(dpr)) : Math.max(1, Math.round(sDev));
      k = sDev / S;   // life px per map px
      const mx0 = (b.x - r.x) * W / r.width, my0 = (b.y - r.y) * W / r.width;
      const mx1 = mx0 + vc.x / sCss, my1 = my0 + vc.y / sCss;
      ox = Math.max(0, Math.floor(mx0)); oy = Math.max(0, Math.floor(my0));
      ex = Math.min(W, Math.ceil(mx1)); ey = Math.min(H, Math.ceil(my1));
      if (ex <= ox || ey <= oy) { ctx.clearRect(0, 0, cv.width, cv.height); return; }
      const ow = Math.ceil((ex - ox) * k), oh = Math.ceil((ey - oy) * k);
      // canvas = screen / S + a small margin (resized only when S or the screen changes, or a view needs more)
      const gw = Math.max(ow, Math.ceil(cw * dpr / S) + 4), gh = Math.max(oh, Math.ceil(ch * dpr / S) + 4);
      if (off.width !== gw || off.height !== gh) { off.width = gw; off.height = gh; cssKey = ""; }
      // place it: grid origin = map px (ox, oy) at a whole device px; CSS size = canvas x S device px (nearest, crisp)
      const dx = Math.round((ox - mx0) * sDev), dy = Math.round((oy - my0) * sDev), key = `${gw}|${gh}|${S}|${dx}|${dy}|${dpr}`;
      if (key !== cssKey) {
        cssKey = key;
        cv.style.width = gw * S / dpr + "px"; cv.style.height = gh * S / dpr + "px";
        cv.style.transform = `translate(${dx / dpr}px,${dy / dpr}px)`;
      }
      oc.setTransform(1, 0, 0, 1, 0, 0);
      oc.globalCompositeOperation = "source-over";
      oc.globalAlpha = 1;
      oc.imageSmoothingEnabled = false;
      oc.clearRect(0, 0, off.width, off.height);
      const M = 260 * GN.boat[0] + (wake ? wake.len_m * 4 : 0);  // map px margin (long boats + wakes)
      const inView = (x, y, m) => x > ox - m && x < ex + m && y > oy - m && y < ey + m;
      const fr = {}; for (const kd of KINDS) fr[kd] = V.min_scale[kd] === undefined || SKIP.has(kd) ? 0 : frac(kd, sCss);

      // water: shimmer bands (faint tint), glints (solid 2-tone blink), wakes, boats; then cut out bridge decks
      if (sh && fr.shimmer > 0) {
        const g = GN.shimmer;
        oc.fillStyle = shimCol;
        for (const a of T.shimmer) {
          if (a.rank >= fr.shimmer) continue;
          const [x, y] = headXY(a);
          if (!inView(x, y, a.L * pxmMax * g[0])) continue;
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
          for (const a of T.glint) {
            if (a.rank >= fr.glint) continue;
            const e = Math.sin(Math.PI * a.age / a.life) * fade(a.p, a.d);
            if (e <= show[1] || (e > show[0]) !== core) continue;
            const [x, y] = headXY(a);
            if (!inView(x, y, a.L * pxmMax * g[0])) continue;
            mark(a, a.L * g[0], Math.max(1, Math.round(gl.wid_m * a.p.perp[a.si] * k * g[1])));
          }
        }
      }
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
      for (const v of vs) if (fade(v.a.p, v.a.d) > 0.35) { if (wake) drawWake(v.a); drawers.boat(v.a); }
      let drawn = vs.length;
      if (vs.length || fr.glint > 0) decks.cut();
      // street: trams, cars, bikes, people, groups, back to front (no alpha: pop in/out at path ends)
      vs.length = 0;
      collect("tram"); collect("car"); collect("bike"); collect("walk"); collect("crowd");
      vs.sort((p, q) => p.y - q.y);
      stats.drawn = drawn + vs.length;
      for (const v of vs) {
        const ppl = v.kind === "walk" || v.kind === "crowd" || v.kind === "bike";
        const f = fade(v.a.p, v.a.d), tail = ppl ? 1 : fade(v.a.p, Math.max(0, v.a.d - v.a.len * GN[v.kind][0]));
        if (Math.min(f, tail) > 0.5) drawers[v.kind](v.a);
      }
      occl.cut();  // buildings / trees in front hide life
      edgeFade(-ox * k, -oy * k, (W - ox) * k, (H - oy) * k, halo * dpr / S);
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
      const pad = 3, wd = Math.max(...rows.map(r => r.reduce((s, x) => s + x.cv.width * (x.m || 1) + pad, pad)));
      const ht = rows.reduce((s, r) => s + Math.max(...r.map(x => x.cv.height * (x.m || 1))) + pad, pad);
      const c = document.createElement("canvas"); c.width = wd * scale; c.height = ht * scale;
      const g = c.getContext("2d"); g.imageSmoothingEnabled = false;
      let y = pad;
      for (const r of rows) {
        let x = pad;
        for (const s of r) { const mm = (s.m || 1) * scale; g.drawImage(s.cv, x * scale, y * scale, s.cv.width * mm, s.cv.height * mm); x += s.cv.width * (s.m || 1) + pad; }
        y += Math.max(...r.map(s => s.cv.height * (s.m || 1))) + pad;
      }
      k = kOld;
      return c.toDataURL("image/png");
    }
    return { set, get on() { return on; }, counts, stats, bench, probe, sheet };
  }

  return { init };
})();
