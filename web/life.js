// #9 street life overlay: cars, trams, boats, people + river glints on a canvas above OpenSeadragon.
// Data: tiles/<district>_life/life.json (pipeline/09_life.py): paths in map (mosaic) pixels + occlusion mask chunks.
// Drawn into an offscreen canvas in MAP pixels (1 px = 1 map px, or coarser when zoomed out), then scaled up with
// nearest neighbour -> same pixel grid as the map. Deterministic: seeded PRNG, fixed time step per frame.
"use strict";
window.TinyLife = (() => {
  const KINDS = ["glint", "boat", "tram", "car", "walk"];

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

  // A path in map px; cum = metres along it (map px -> ground metres with the inverse projection).
  function makePath(flat, Ainv, A) {
    const n = flat.length / 2, xs = new Float32Array(n), ys = new Float32Array(n), cum = new Float32Array(n);
    const ppm = new Float32Array(n), perp = new Float32Array(n);  // per segment: map px per metre along / across
    for (let i = 0; i < n; i++) { xs[i] = flat[2 * i]; ys[i] = flat[2 * i + 1]; }
    for (let i = 1; i < n; i++) {
      const dx = xs[i] - xs[i - 1], dy = ys[i] - ys[i - 1];
      const wx = Ainv[0] * dx + Ainv[1] * dy, wy = Ainv[2] * dx + Ainv[3] * dy;
      const m = Math.hypot(wx, wy) || 1e-6;
      cum[i] = cum[i - 1] + m;
      ppm[i - 1] = Math.hypot(dx, dy) / m;
      const px = A[0] * -wy / m + A[1] * wx / m, py = A[2] * -wy / m + A[3] * wx / m;
      perp[i - 1] = Math.hypot(px, py);
    }
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (let i = 0; i < n; i++) { x0 = Math.min(x0, xs[i]); x1 = Math.max(x1, xs[i]); y0 = Math.min(y0, ys[i]); y1 = Math.max(y1, ys[i]); }
    return { xs, ys, cum, ppm, perp, len: cum[n - 1], n, box: [x0, y0, x1, y1], agents: [] };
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
    const T = { glint: [], boat: [], tram: [], car: [], walk: [] };  // agents by kind
    const paths = { glint: [], boat: [], tram: [], car: [], walk: [] };
    const pick = a => a[Math.floor(R() * a.length) % a.length];

    // ---- build paths + agents (counts from density per km, capped; deterministic) ----
    function populate(kind, list, perKm, make) {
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
      paths[kind] = list.map(it => it.p);
    }
    const car = V.car, cols = car.colours.map(c => ({ top: shade(c, 1), side: shade(c, 0.72), dark: shade(c, 0.55) }));
    const glass = shade(car.glass, 1);
    populate("car", data.roads.map(r => ({ p: makePath(r.slice(1), Ainv, A), c: data.road_classes[r[0]] })), it => it.c.per_km,
      (it, d) => ({ d, v0: it.c.kmh / 3.6 * (1 + car.speed_jitter * (2 * R() - 1)), ph: R() * 6.28, col: pick(cols), len: car.len_m }));
    const tram = V.tram, liv = tram.liveries.map(l => ({ body: shade(l.body, 0.9), band: shade(l.band, 0.85), ends: shade(l.ends, 0.85) }));
    const tramRoof = shade(tram.roof, 1), tramGlass = shade(tram.glass, 1);
    populate("tram", data.trams.map(t => ({ p: makePath(t, Ainv, A) })), () => data.trams_cfg.per_km,
      (it, d) => ({ d, v0: data.trams_cfg.kmh / 3.6 * (0.9 + 0.2 * R()), ph: R() * 6.28, liv: pick(liv), len: tram.len_m }));
    const wk = V.walk, skin = wk.skin.map(c => shade(c)), shirt = wk.shirt.map(c => shade(c)), legs = wk.legs.map(c => shade(c));
    populate("walk", data.walks.map(t => ({ p: makePath(t, Ainv, A) })), () => data.walk_cfg.per_km,
      (it, d) => ({ d, v0: (wk.speed_ms[0] + R() * (wk.speed_ms[1] - wk.speed_ms[0])) * (R() < 0.5 ? -1 : 1), ph: R() * 6.28,
                    skin: pick(skin), shirt: pick(shirt), legs: pick(legs), len: 0 }));
    const btypes = Object.entries(V.boat.types).map(([k, t]) => ({ k, ...t, boxes: t.boxes.map(b => ({
      f0: b[0], f1: b[1], w: b[2], z0: b[3], z1: b[4], side: shade(b[5], 0.8), top: shade(b[6], 1), win: b[7] ? shade(b[7], 1) : "" })) }));
    const bshare = btypes.reduce((s, t) => s + t.share, 0);
    populate("boat", data.boats.map(b => ({ p: makePath(b.slice(1), Ainv, A) })), () => data.river_cfg.boats_per_km, (it, d) => {
      let r = R() * bshare, t = btypes[0];
      for (const bt of btypes) { if ((r -= bt.share) <= 0) { t = bt; break; } }
      return { d, v0: t.kmh / 3.6 * (0.85 + 0.3 * R()), ph: R() * 6.28, bt: t, len: t.len_m };
    });
    const gl = V.glint;
    const newGlint = (a, fresh) => {
      a.p = pick(paths.glint); a.d = R() * a.p.len; a.si = 0;
      a.L = gl.len_m[0] + R() * (gl.len_m[1] - gl.len_m[0]);
      a.life = gl.life_s[0] + R() * (gl.life_s[1] - gl.life_s[0]);
      a.age = fresh ? R() * a.life : 0;
      a.v0 = gl.kmh / 3.6 * (0.7 + 0.6 * R());
    };
    paths.glint = data.glints.map(g => makePath(g, Ainv, A));
    if (paths.glint.length) {
      const tot = paths.glint.reduce((s, p) => s + p.len, 0) / 1000 * data.river_cfg.glints_per_km;
      for (let i = 0; i < Math.min(V.caps.glint, Math.round(tot)); i++) { const a = { rank: R() }; newGlint(a, true); T.glint.push(a); }
    }
    const glintCol = css(hex(gl.colour));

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

    // ---- canvas ----
    const cv = document.createElement("canvas");
    cv.style.cssText = "position:fixed;inset:0;width:100%;height:100%;pointer-events:none;z-index:2;image-rendering:pixelated";
    document.body.appendChild(cv);
    const ctx = cv.getContext("2d");
    const off = document.createElement("canvas");
    const oc = off.getContext("2d");
    let on = false, raf = 0, last = 0, simT = 0, k = 1, ox = 0, oy = 0;

    function frac(kind, s) {
      const a = V.min_scale[kind], b = V.full_scale[kind];
      return s < a ? 0 : Math.min(1, (s - a) / Math.max(b - a, 1e-6) * 0.85 + 0.15);
    }
    const fade = (p, d) => Math.max(0, Math.min(1, d / V.fade_m, (p.len - d) / V.fade_m));

    function step(dt) {
      simT += dt;
      for (const kind of ["car", "tram", "boat"]) {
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
              mv = Math.min(mv, Math.max(0, gap - b.len - V.gap_m));
            }
            a.d += mv;
            if (a.d >= p.len) a.d -= p.len;
          }
        }
      }
      for (const a of T.walk) {
        a.d += a.v0 * dt;
        if (a.d >= a.p.len) a.d -= a.p.len;
        if (a.d < 0) a.d += a.p.len;
      }
      for (const a of T.glint) {
        a.age += dt;
        a.d += a.v0 * dt;
        if (a.age >= a.life || a.d >= a.p.len) newGlint(a, false);
      }
    }

    // stamps of a box along the path behind the head: map px centres, offscreen coords
    const SX = new Float32Array(4096), SY = new Float32Array(4096);
    function trace(a, f0, f1) {
      const p = a.p, ds = 0.9 / (pxmMax * k);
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
    function box(a, f0, f1, widM, z0, z1, side, top, bands, ends) {
      const n = trace(a, f0, f1);
      if (!n) return;
      const w = Math.max(1, Math.round(widM * a.p.perp[a.si] * k)), h = w / 2;
      const u = UP * k, hz0 = Math.round(z0 * u), hz1 = Math.max(hz0 + 1, Math.round(z1 * u));
      oc.fillStyle = side;
      for (let j = 0; j < n; j++) oc.fillRect(Math.floor(SX[j] - h), Math.floor(SY[j] - h) - hz1, w, w + hz1 - hz0);
      if (bands) for (const [za, zb, col] of bands) {
        const ya = Math.round(za * u), yb = Math.max(ya + 1, Math.round(zb * u));
        if (yb > hz1) continue;
        oc.fillStyle = col;
        for (let j = 0; j < n; j++) oc.fillRect(Math.floor(SX[j] - h), Math.floor(SY[j] + h) - yb, w, yb - ya);
      }
      if (ends) {
        const m = Math.max(1, Math.round(ends[0] / (0.9 / (pxmMax * k))));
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

    const drawers = {
      car(a) {
        const L = car.len_m;
        box(a, 0, L, car.wid_m, 0, 0.8, a.col.side, a.col.top, null, null);
        box(a, 0.22 * L, 0.8 * L, car.wid_m * 0.86, 0.8, car.hgt_m, glass, a.col.top, null, null);
      },
      tram(a) {
        const l = a.liv;
        box(a, 0, tram.len_m, tram.wid_m, 0, tram.hgt_m, l.body, tramRoof, [[0.3, 0.75, l.band], [1.45, 2.55, tramGlass]], [1.2, l.ends]);
      },
      boat(a) {
        for (const b of a.bt.boxes) box(a, b.f0, b.f1, b.w, b.z0, b.z1, b.side, b.top, b.win ? [[b.z0 + 0.35 * (b.z1 - b.z0), b.z0 + 0.8 * (b.z1 - b.z0), b.win]] : null, null);
      },
      walk(a) {
        const [x, y] = headXY(a), u = UP * k;
        const X = Math.floor((x - ox) * k), Y = Math.floor((y - oy) * k);
        const lh = Math.max(1, Math.round(0.8 * u)), sh = Math.max(1, Math.round(0.65 * u)), hh = Math.max(1, Math.round(0.3 * u));
        const bob = (Math.sin(simT * 9 + a.ph) > 0.6 && u > 2) ? 1 : 0;
        oc.fillStyle = a.legs; oc.fillRect(X, Y - lh + bob, 1, lh - bob);
        oc.fillStyle = a.shirt; oc.fillRect(X, Y - lh - sh + bob, 1, sh);
        oc.fillStyle = a.skin; oc.fillRect(X, Y - lh - sh - hh + bob, 1, hh);
      },
    };

    const stats = { ms: 0, drawn: 0, frames: 0 };
    function frame(now) {
      raf = requestAnimationFrame(frame);
      const dt = Math.min(0.1, last ? (now - last) / 1000 : 0);
      last = now;
      const t0 = performance.now();
      step(dt);
      draw();
      stats.frames++;
      stats.ms += (performance.now() - t0 - stats.ms) * (stats.frames < 20 ? 0.3 : 0.05);
      if (opts.debug) {
        ctx.fillStyle = "rgba(0,0,0,.6)"; ctx.fillRect(0, cv.height - 60, 420, 30);
        ctx.fillStyle = "#fff"; ctx.font = "20px monospace";
        ctx.fillText(`life ${stats.ms.toFixed(2)} ms/frame, ${stats.drawn} drawn`, 8, cv.height - 38);
      }
    }
    function draw() {
      const dpr = window.devicePixelRatio || 1, cw = cv.clientWidth, ch = cv.clientHeight;
      if (cv.width !== Math.round(cw * dpr) || cv.height !== Math.round(ch * dpr)) { cv.width = Math.round(cw * dpr); cv.height = Math.round(ch * dpr); }
      ctx.clearRect(0, 0, cv.width, cv.height);
      const ti = viewer.world.getItemAt(0);
      if (!ti) return;
      const b = viewer.viewport.getBoundsNoRotate(true), r = ti.getBounds(true);
      const vc = viewer.viewport.getContainerSize();
      const sCss = (r.width / W) * vc.x / b.width, sDev = sCss * dpr;
      if (sCss < Math.min(...Object.values(V.min_scale))) return;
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
      const M = 260;  // map px margin (long boats)
      const inView = (x, y, m) => x > ox - m && x < ex + m && y > oy - m && y < ey + m;
      const fr = {}; for (const kd of KINDS) fr[kd] = frac(kd, sCss);

      // water: glints + boats, then cut out bridge decks
      if (fr.glint > 0) {
        oc.fillStyle = glintCol;
        for (const a of T.glint) {
          if (a.rank >= fr.glint) continue;
          const [x, y] = headXY(a);
          if (!inView(x, y, 20)) continue;
          const e = Math.sin(Math.PI * a.age / a.life);
          oc.globalAlpha = gl.alpha * e * e * fade(a.p, a.d);
          const n = trace(a, 0, a.L);
          for (let j = 0; j < n; j++) oc.fillRect(Math.floor(SX[j]), Math.floor(SY[j]), 1, 1);
        }
        oc.globalAlpha = 1;
      }
      const vis = [];
      const collect = kind => {
        if (fr[kind] <= 0) return;
        for (const a of T[kind]) {
          if (a.rank >= fr[kind]) continue;
          const [x, y] = headXY(a);
          if (inView(x, y, kind === "boat" ? M : 40)) vis.push({ a, y, kind });
        }
      };
      collect("boat");
      vis.sort((p, q) => p.y - q.y);
      for (const v of vis) { oc.globalAlpha = Math.min(1, fade(v.a.p, v.a.d) * 1.5); drawers.boat(v.a); }
      oc.globalAlpha = 1;
      if (vis.length || fr.glint > 0) {
        oc.globalCompositeOperation = "destination-out";
        oc.setTransform(k, 0, 0, k, -ox * k, -oy * k);
        oc.fill(bridges, "evenodd");
        oc.setTransform(1, 0, 0, 1, 0, 0);
        oc.globalCompositeOperation = "source-over";
      }
      // street: trams, cars, people, back to front
      vis.length = 0;
      collect("tram"); collect("car"); collect("walk");
      vis.sort((p, q) => p.y - q.y);
      stats.drawn = vis.length;
      for (const v of vis) {
        const f = fade(v.a.p, v.a.d), tail = v.kind === "walk" ? 1 : fade(v.a.p, Math.max(0, v.a.d - v.a.len));
        oc.globalAlpha = Math.min(f, tail);
        if (oc.globalAlpha > 0.02) drawers[v.kind](v.a);
      }
      oc.globalAlpha = 1;
      // occlusion: buildings / trees in front hide life
      oc.globalCompositeOperation = "destination-out";
      for (let cy = Math.floor(oy / MC); cy * MC < ey; cy++) {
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
        for (const [kind, col] of [["car", "#ff0"], ["tram", "#f0f"], ["walk", "#0ff"], ["boat", "#00f"]]) {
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
    const counts = Object.fromEntries(KINDS.map(kd => [kd, T[kd].length]));
    return { set, get on() { return on; }, counts, stats };
  }

  return { init };
})();
