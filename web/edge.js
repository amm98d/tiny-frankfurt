// Edge prototype (owner 2026-11-21): three ways to end the map at its edge, tried on ONE stretch of the west edge
// (Sossenheim, ?at=-16270,2585,0.5). ?edge=clouds | paper | diorama (index.html; no flag = this file is never loaded).
// Mixes of clouds + diorama (owner 2026-12-02): ?edge=island (block floats on a cloud sea, cloud tops stay below its upper
// soil) | distant (diorama on its floor, a thin cloud band far out) | wisps (diorama, a few small clouds now and then cross its lip).
// A map layer in the one WebGL canvas (map px: pans + zooms with the map). Everything is baked ONCE on the scratch
// canvas (TF.bake): a smooth low-res "far" picture (ground / cloud sea) + full-res blocks along the edge only + (clouds)
// a few puff sprites. Only the clouds move: a slow drift, 25 redraws/s (timer) and only while the stretch is in view; none with
// prefers-reduced-motion. Prototype numbers live in P (they move to config/project.yaml if the owner keeps one).
"use strict";
window.TinyEdge = (() => {
  const P = {
    // the drawn map's real edge on this stretch (map px, traced from the city tiles); walking it, the void is on the left
    edge: [[-15520, 1210], [-16984, 1392], [-16984, 1968], [-16480, 2960], [-16168, 2956], [-13440, 2616]],
    box: [-19200, 600, -12000, 5200],   // what the pictures cover (map px)
    fade_in: 500, fade_out: 1100,       // the treatment fades in / out over this much edge at the stretch's two ends
    far: [1300, 2200],                  // outside the edge: full strength up to far[0], gone at far[1]
    mask_k: 1 / 16, far_k: 1 / 8, block: 512,
    clouds: { fog_k: 1 / 32, fog_from: 30, fog: "#e2e7f1", sprites: 10, reach: 110, fps: 25, seed: 7,
              // rows of puffs along the edge: spacing (map px of edge), distance from the edge (- = inside), width
              rows: [[130, [-50, 20], [320, 480], 1, 1], [130, [20, 220], [400, 600], 1, 0], [210, [280, 620], [540, 780], 1, 0], [330, [680, 1300], [720, 1040], 1, 0]],
              drift: [[16, 34], [22, 44]] },   // drift: amplitude (map px), period (s)
    paper: { inset: 50, band: 140, ground: "#c9c0ae", paper: "#f7f2e5", torn: [[7, 90], [3, 26], [1.5, 8]], rim: [6, 9, 4] },
    diorama: { inset: 40, band: 300, depth: 110, ground: "#e3ded2" },
    // mixes: block = the diorama block above; puff rows as in clouds ([spacing, distance, width, alpha, flat])
    island: { fog: "#e4e9f3", far_k: 1 / 16, cut: 66, margin: 22, shadow: [92, 104, 148],
              rows: [[100, [70, 150], [210, 320], 1, 1], [140, [150, 360], [340, 500], 1, 0], [230, [420, 800], [520, 740], 1, 0], [340, [850, 1350], [720, 1000], 1, 0]] },
    distant: { fog: "#e4e9f3", from: 330, soft: [7, 28], clear: 200,
               rows: [[120, [330, 420], [260, 380], 0.95, 1], [200, [430, 640], [420, 580], 1, 0], [320, [700, 1100], [620, 900], 1, 0]] },
    wisps: { n: 9, w: [210, 300], alpha: 0.92, slide: 160, per: [40, 64], on: 0.68, ramp: 0.14, seed: 23 },
  };

  // ---- geometry (map px) ------------------------------------------------------------------------------------------
  const norm = (x, y) => { const l = Math.hypot(x, y) || 1; return [x / l, y / l]; };
  const segN = (a, b) => norm(-(b[1] - a[1]), b[0] - a[0]);   // outward normal (void side)
  function offset(pts, d) {   // whole line moved d along its outward normal (miter joins)
    return pts.map((p, i) => {
      const n1 = i > 0 ? segN(pts[i - 1], p) : null, n2 = i < pts.length - 1 ? segN(p, pts[i + 1]) : null;
      if (!n1) return [p[0] + n2[0] * d, p[1] + n2[1] * d];
      if (!n2) return [p[0] + n1[0] * d, p[1] + n1[1] * d];
      const k = 1 + n1[0] * n2[0] + n1[1] * n2[1];
      return [p[0] + (n1[0] + n2[0]) / k * d, p[1] + (n1[1] + n2[1]) / k * d];
    });
  }
  function dense(pts, step) {   // points every ~step px: [x, y, s (arc), nx, ny]
    const out = []; let s0 = 0;
    for (let i = 0; i < pts.length - 1; i++) {
      const a = pts[i], b = pts[i + 1], L = Math.hypot(b[0] - a[0], b[1] - a[1]), n = segN(a, b), k = Math.max(1, Math.round(L / step));
      for (let j = 0; j < k; j++) { const t = j / k; out.push([a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, s0 + L * t, n[0], n[1]]); }
      s0 += L;
    }
    const e = pts[pts.length - 1], n = segN(pts[pts.length - 2], e); out.push([e[0], e[1], s0, n[0], n[1]]);
    return out;
  }
  function nearest(T, x, y) {   // -> [s (arc), signed distance (+ = outside)]
    let best = Infinity, bs = 0, bd = 0, s0 = 0;
    for (let i = 0; i < T.length - 1; i++) {
      const a = T[i], b = T[i + 1], dx = b[0] - a[0], dy = b[1] - a[1], L2 = dx * dx + dy * dy, L = Math.sqrt(L2);
      const t = Math.max(0, Math.min(1, ((x - a[0]) * dx + (y - a[1]) * dy) / L2)), px = a[0] + dx * t, py = a[1] + dy * t;
      const d = Math.hypot(x - px, y - py);
      if (d < best) { best = d; bs = s0 + L * t; const n = segN(a, b); bd = (x - px) * n[0] + (y - py) * n[1] >= 0 ? d : -d; }
      s0 += L;
    }
    return [bs, bd];
  }
  const sstep = (a, b, x) => { const t = Math.max(0, Math.min(1, (x - a) / (b - a))); return t * t * (3 - 2 * t); };
  function rng(seed) { let s = seed >>> 0 || 1; return () => ((s = (s * 1664525 + 1013904223) >>> 0) / 4294967296); }
  function noise1(seed) {   // smooth 1D value noise, -1..1
    const h = i => { let x = (i * 374761393 + seed * 668265263) | 0; x = (x ^ (x >>> 13)) * 1274126177 | 0; return ((x ^ (x >>> 16)) >>> 0) / 4294967296 * 2 - 1; };
    return u => { const i = Math.floor(u), f = u - i, w = (1 - Math.cos(f * Math.PI)) / 2; return h(i) * (1 - w) + h(i + 1) * w; };
  }
  const fbm = (oct, seed) => { const ns = oct.map((_, i) => noise1(seed + i * 17)); return s => oct.reduce((v, [a, wl], i) => v + a * ns[i](s / wl), 0); };

  // closed paths: the inside (map side) / the outside (void side) of a line that runs from the top-left end to the right end
  function inside(g, line, dx = 0, dy = 0) {
    const a = line[0], e = line[line.length - 1], F = 6000;
    g.beginPath(); g.moveTo(a[0] + dx, a[1] + dy); for (const p of line) g.lineTo(p[0] + dx, p[1] + dy);
    g.lineTo(e[0] + F + dx, e[1] + dy); g.lineTo(e[0] + F + dx, a[1] - F + dy); g.lineTo(a[0] + dx, a[1] - F + dy); g.closePath();
  }
  function outside(g, line, dx = 0, dy = 0) {
    const a = line[0], e = line[line.length - 1], F = 6000;
    g.beginPath(); g.moveTo(a[0] + dx, a[1] + dy); for (const p of line) g.lineTo(p[0] + dx, p[1] + dy);
    g.lineTo(e[0] + F + dx, e[1] + dy); g.lineTo(e[0] + F + dx, e[1] + F + dy); g.lineTo(a[0] - F + dx, e[1] + F + dy);
    g.lineTo(a[0] - F + dx, a[1] - F + dy); g.lineTo(a[0] + dx, a[1] - F + dy); g.closePath();
  }
  const strokeLine = (g, line, dx = 0, dy = 0) => { g.beginPath(); line.forEach((p, i) => i ? g.lineTo(p[0] + dx, p[1] + dy) : g.moveTo(p[0] + dx, p[1] + dy)); g.stroke(); };

  // ---- cloud puff sprite: a cauliflower heap of round puffs (back ones higher), each lit from the top left with a cool
  // shaded rim, so overlaps read as soft folds; warm sunlit top, cool flat underside, faint soft edge (illustrated look)
  function puffSprite(r, w, h, flat) {
    const base = h * 0.8, circ = [], cx0 = w / 2, hw = w * 0.4;
    const add = (n, yf, rr) => { for (let i = 0; i < n; i++) {
      const u = (i + 0.5) / n * 2 - 1, x = cx0 + u * hw * (1 - 0.35 * yf) + (r() - 0.5) * 24, rad = (rr[0] + (rr[1] - rr[0]) * r()) * h;
      circ.push([x, base - rad * 0.6 - yf * h * (flat ? 0.18 : 0.42) * (1 - 0.6 * u * u), rad]); } };
    add(6 + Math.floor(r() * 3), 0, [0.1, 0.17]);                 // front row along the flat base
    add(4 + Math.floor(r() * 2), 0.45, [0.15, 0.24]);             // middle
    if (!flat) add(1 + Math.floor(r() * 2), 0.95, [0.2, 0.3]);    // tall top
    circ.sort((a, b) => a[1] - b[1]);                              // back (high) to front (low)
    const blob = (g, grow = 0) => { g.beginPath(); for (const [x, y, rr] of circ) { g.moveTo(x + rr + grow, y); g.arc(x, y, rr + grow, 0, 7); } };
    const below = (g, k) => { g.beginPath(); g.rect(0, 0, w, base + k); g.clip(); };
    const shifted = (g, dx, dy, k) => { g.beginPath(); for (const [x, y, rr] of circ) { const R_ = rr * k, X = x + rr * dx, Y = y + rr * dy; g.moveTo(X + R_, Y); g.arc(X, Y, R_, 0, 7); } };
    return TF.bake(w, h, g => {
      g.save(); below(g, h);
      g.fillStyle = "rgba(150,160,196,0.3)"; blob(g, 1.5); g.fill();                    // faint edge
      g.restore(); g.save(); below(g, h); blob(g); g.clip();
      g.fillStyle = "#d2d8ea"; g.fillRect(0, 0, w, h);                                   // shade tone
      g.fillStyle = "#e6eaf4"; shifted(g, -0.1, -0.16, 0.98); g.fill();                  // half tone
      g.fillStyle = "#fcfbf7"; shifted(g, -0.2, -0.3, 0.9); g.fill();                    // lit tops (bumpy terminator)
      g.fillStyle = "rgba(255,255,255,0.45)"; shifted(g, -0.34, -0.46, 0.5); g.fill();   // highlights
      const sh = g.createLinearGradient(0, base - h * 0.3, 0, h);                        // cool bumpy underside
      sh.addColorStop(0, "rgba(186,195,222,0)"); sh.addColorStop(1, "rgba(172,183,214,0.7)");
      g.fillStyle = sh; g.fillRect(0, base - h * 0.3, w, h);
      const sun = g.createRadialGradient(w * 0.32, base - h * 0.85, 0, w * 0.32, base - h * 0.85, w * 0.5);   // warm sunlit top
      sun.addColorStop(0, "rgba(255,244,214,0.22)"); sun.addColorStop(1, "rgba(255,244,214,0)");
      g.fillStyle = sun; g.fillRect(0, 0, w, h);
      g.restore();
    });
  }

  function init(map, mode) {
    const R = map.R, gl = () => map.gl, T = P.edge, B = P.box, BW = B[2] - B[0], BH = B[3] - B[1];
    const LEN = dense(T, 1e9).pop()[2];
    const fade = (x, y) => { const [s, d] = nearest(T, x, y);
      return sstep(0, P.fade_in, s) * sstep(LEN, LEN - P.fade_out, s) * (d <= P.far[0] ? 1 : sstep(P.far[1], P.far[0], d)); };
    const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
    let far = null, band = null, puffs = [], sprites = [], t0 = performance.now(), last = 0;
    const cloudy = /^(clouds|island|distant|wisps)$/.test(mode);

    // fade mask (alpha), low res, applied to every baked picture
    const mw = Math.ceil(BW * P.mask_k), mh = Math.ceil(BH * P.mask_k), md = new ImageData(mw, mh);
    for (let j = 0; j < mh; j++) for (let i = 0; i < mw; i++) md.data[(j * mw + i) * 4 + 3] = Math.round(255 * fade(B[0] + (i + 0.5) / P.mask_k, B[1] + (j + 0.5) / P.mask_k));
    const maskBm = TF.bake(mw, mh, g => g.putImageData(md, 0, 0));
    const applyMask = g => { g.globalCompositeOperation = "destination-in"; g.imageSmoothingEnabled = true; g.drawImage(maskBm, B[0], B[1], BW, BH); g.globalCompositeOperation = "source-over"; };

    // ---- per look: paint(g, hi) in map px. hi = full-res edge block, else the low-res far picture --------------------
    let paint, bandPx;
    if (mode === "paper") {
      const C = P.paper, L0 = offset(T, -C.inset), tear = fbm(C.torn, 3), rim = fbm([[C.rim[0], 40], [C.rim[2], 6]], 9), r = rng(5);
      const Lin = dense(L0, 4).map(([x, y, s, nx, ny]) => { const o = tear(s); return [x + nx * o, y + ny * o]; });
      const Lout = dense(L0, 3).map(([x, y, s, nx, ny]) => { const o = tear(s) + C.rim[1] + rim(s) + r() * 3; return [x + nx * o, y + ny * o]; });
      const Lfar = offset(T, 10);
      bandPx = C.band;
      paint = (g, hi) => {
        if (!hi) { g.fillStyle = C.ground; outside(g, Lfar); g.fill(); return; }
        g.fillStyle = C.ground; g.fillRect(B[0], B[1], BW, BH);
        for (const [dx, dy, a] of [[2, 5, 0.16], [4, 9, 0.12], [7, 14, 0.08], [10, 20, 0.05]]) { g.fillStyle = `rgba(70,55,35,${a})`; inside(g, Lout, dx, dy); g.fill(); }
        g.fillStyle = C.paper; inside(g, Lout); g.fill();
        g.strokeStyle = "rgba(160,145,118,0.55)"; g.lineWidth = 1.2; g.lineJoin = "round"; strokeLine(g, Lout);
        g.globalCompositeOperation = "destination-out"; inside(g, Lin); g.fill(); g.globalCompositeOperation = "source-over";
        g.strokeStyle = "rgba(80,70,50,0.2)"; g.lineWidth = 1.5; strokeLine(g, Lin);
      };
    } else if (mode !== "clouds") {   // diorama and the three mixes: the same earth block
      const C = P.diorama, D = C.depth, L0 = offset(T, -C.inset), Lfar = offset(T, 10), r = rng(11);
      const stones = dense(L0, 9).filter(() => r() < 0.55).map(([x, y]) => [x + (r() - 0.5) * 8, y + 24 + r() * (D - 32), 1.2 + r() * 2.2, r()]);
      const I = P.island, Dn = P.distant, sea = mode === "island", sh = sea ? I.shadow : [60, 50, 40];
      bandPx = C.band;
      paint = (g, hi) => {
        if (!hi) {
          if (sea) { g.fillStyle = I.fog; outside(g, Lfar); g.fill(); return; }   // the cloud sea under the block
          g.fillStyle = C.ground; outside(g, Lfar); g.fill();
          if (mode === "distant") for (let i = 0; i < Dn.soft[0]; i++) {          // floor fades into a cloud bank far out
            g.fillStyle = Dn.fog; g.globalAlpha = 1 / (Dn.soft[0] - i); outside(g, offset(T, Dn.from + i * Dn.soft[1])); g.fill(); }
          g.globalAlpha = 1; return;
        }
        if (!sea) { g.fillStyle = C.ground; g.fillRect(B[0], B[1], BW, BH); }
        for (const [i, a] of [[0, 0.14], [1, 0.1], [2, 0.07], [3, 0.05], [4, 0.03]]) { g.fillStyle = `rgba(${sh},${sea ? a * 1.3 : a})`; inside(g, L0, -14 - i * 7, D + 6 + i * 7); g.fill(); }
        g.save(); outside(g, L0); g.clip();
        g.fillStyle = "#7c5636"; inside(g, L0, 0, D); g.fill();                       // the slab's side face
        g.lineJoin = "round";
        const band_ = (k, w, c) => { g.strokeStyle = c; g.lineWidth = w; strokeLine(g, L0, 0, k); };
        band_(44, 16, "#8d6743"); band_(62, 9, "#a5814f"); band_(80, 14, "#6c4a2e"); band_(D - 8, 14, "#5a3c25");
        for (const k of [24, 54, 70, 90]) band_(k, 1.5, "rgba(40,25,12,0.28)");
        band_(9, 18, "#4e3521"); band_(2, 5, "#6f8c3c");                                // topsoil + grass lip
        for (const [x, y, rr, c] of stones) { g.fillStyle = c < 0.5 ? "#5b4129" : "#b39f84"; g.beginPath(); g.ellipse(x, y, rr * 1.3, rr, 0, 0, 7); g.fill(); }
        g.strokeStyle = "#3a2717"; g.lineWidth = 2; strokeLine(g, L0, 0, D);
        g.restore();
        g.fillStyle = "#000"; g.globalCompositeOperation = "destination-out"; inside(g, L0); g.fill(); g.globalCompositeOperation = "source-over";
        g.strokeStyle = "rgba(255,250,235,0.6)"; g.lineWidth = 2; strokeLine(g, L0);   // lit cut edge
      };
    } else {   // clouds: a soft cloud sea far out (low res) + puffs along the edge
      const C = P.clouds, Lfog = offset(T, C.fog_from);
      bandPx = 0;
      paint = (g, hi) => { if (hi) return; g.fillStyle = C.fog; outside(g, Lfog); g.fill(); };
    }

    function build() {
      const GL = gl();
      // far picture (smooth low res): clouds bake it coarser = a soft edge
      const k = mode === "clouds" ? P.clouds.fog_k : mode === "island" ? P.island.far_k : P.far_k, fw = Math.ceil(BW * k), fh = Math.ceil(BH * k);
      const fbm_ = TF.bake(fw, fh, g => { g.setTransform(k, 0, 0, k, -B[0] * k, -B[1] * k); paint(g, false); applyMask(g); });
      R.picture(fbm_, GL.LINEAR).then(p => { far = p; map.redraw(); });
      // full-res blocks along the edge only
      if (bandPx) {
        const pts = dense(T, 32), S = P.block, pieces = [];
        for (let by = 0; by < BH; by += S) for (let bx = 0; bx < BW; bx += S) {
          const x0 = B[0] + bx, y0 = B[1] + by;
          if (!pts.some(p => p[0] > x0 - bandPx && p[0] < x0 + S + bandPx && p[1] > y0 - bandPx && p[1] < y0 + S + bandPx)) continue;
          const bm = TF.bake(S, S, g => { g.setTransform(1, 0, 0, 1, -x0, -y0); paint(g, true); applyMask(g); });
          pieces.push({ t: R.texture(bm, GL.LINEAR), x: bx, y: by, w: S, h: S }); if (bm.close) bm.close();
        }
        band = { w: BW, h: BH, pieces, free() { pieces.forEach(p => GL.deleteTexture(p.t)); pieces.length = 0; } };
      }
      if (cloudy) {
        const C = P.clouds, r = rng(C.seed);
        sprites = [];
        for (let i = 0; i < C.sprites; i++) { const fl = i % 3 === 2, bm = puffSprite(r, 512, fl ? 220 : 320, fl); sprites.push({ t: R.picture(bm, GL.LINEAR), a: (fl ? 220 : 320) / 512, flat: fl }); }
        Promise.all(sprites.map(s => s.t)).then(ps => { ps.forEach((p, i) => { sprites[i].pic = p; }); map.redraw(); });
        if (!puffs.length && mode === "wisps") {   // a few small clouds that slide along the lip and fade in / out
          const W = P.wisps, rw = rng(W.seed), L0 = offset(T, -P.diorama.inset);
          const pts = dense(L0, 8), n = pts.length;
          for (let i = 0; i < W.n; i++) {
            const [x, y, , nx, ny] = pts[Math.floor(n * (i + 0.2 + rw() * 0.6) / W.n)], w = W.w[0] + (W.w[1] - W.w[0]) * rw();
            const a = fade(x, y) * W.alpha; if (a < 0.04) continue;
            const per = (W.per[0] + (W.per[1] - W.per[0]) * rw()) * 1000;
            puffs.push({ x: x + nx * 10, y: y + ny * 10 + w * 0.12, w, sp: Math.floor(rw() * sprites.length), a, tx: ny, ty: -nx,
                         amp: W.slide, per, ph: rw() * 6.283, per2: per * 0.53, ph2: rw() * 6.283 });
          }
        } else if (!puffs.length) {
          const M = mode === "clouds" ? C : P[mode], L0 = offset(T, -P.diorama.inset);
          // island / distant: a puff (its drawn top, wherever it drifts) must stay off the map, the lip and the block's upper soil
          let bad = null;
          if (mode !== "clouds") {
            const cv = document.createElement("canvas").getContext("2d"), cut = mode === "island" ? M.cut : P.diorama.depth + 60;
            const mg = mode === "island" ? M.margin : M.clear;
            inside(cv, L0, 0, cut);
            const hit = (x, y) => cv.isPointInPath(x, y) || nearest(L0, x, y)[1] < mg;
            bad = (cx, cy, w, h, flat, amp) => { for (let u = -1; u <= 1; u += 0.25) for (const dx of [-amp, 0, amp]) {
              const x = cx + dx + u * 0.46 * w, y = cy - 0.7 * h + h * ((flat ? 0.22 : 0.06) + 0.55 * u * u) - amp * 0.22;
              if (hit(x, y)) return true; } return false; };
          }
          for (const [step, dr, wr, al, wisp] of M.rows) for (const [x, y, , nx, ny] of dense(T, step)) {
            const w = wr[0] + (wr[1] - wr[0]) * r(), d0 = dr[0] + (dr[1] - dr[0]) * r();
            let d = wisp || bad ? d0 : Math.max(d0, w * 0.45 - C.reach);
            const j = (r() - 0.5) * step * 0.6;
            let cx = x + ny * -j + nx * d, cy = y + nx * j + ny * d;   // big puffs reach at most C.reach inside
            const a = fade(cx, cy) * al; if (a < 0.04) continue;
            const flats = [...sprites.keys()].filter(i => sprites[i].flat), sp = wisp ? flats[Math.floor(r() * flats.length)] : Math.floor(r() * C.sprites);
            const amp = C.drift[0][0] + (C.drift[0][1] - C.drift[0][0]) * r();
            let a2 = a;
            if (bad) {   // push it out along the normal until clear (its alpha follows the new spot)
              const h = w * sprites[sp].a; let k = 0;
              while (bad(cx, cy, w, h, sprites[sp].flat, amp) && k++ < 80) { d += 15; cx = x + ny * -j + nx * d; cy = y + nx * j + ny * d; }
              if (k > 80) continue;
              a2 = fade(cx, cy) * al; if (a2 < 0.04) continue;
            }
            puffs.push({ x: cx, y: cy, w, sp, a: a2, amp, per: (C.drift[1][0] + (C.drift[1][1] - C.drift[1][0]) * r()) * 1000, ph: r() * 6.283 });
          }
          puffs.sort((p, q) => p.y - q.y);   // back to front
        }
      }
    }
    build();
    map.onRestore(() => { far = band = null; build(); });

    const inView = () => { const v = R.view, x0 = v.mx0, y0 = v.my0, x1 = x0 + v.vw / v.s, y1 = y0 + v.vh / v.s;
      return x1 > B[0] && x0 < B[2] && y1 > B[1] && y0 < B[3]; };
    const anim = cloudy && !reduced;
    const L = map.add({ z: 28, name: "edge-proto",
      draw(R_) {
        if (far) R_.image(far, B);
        if (band) R_.image(band, B);
        if (!puffs.length || !sprites.length) return;
        const t = anim ? performance.now() - t0 : 0;
        for (const p of puffs) {
          const s = sprites[p.sp]; if (!s || !s.pic) continue;
          const w = p.w, h = w * s.a, ph = 6.283 * t / p.per + p.ph;
          let x, y, a = p.a;
          if (p.tx !== undefined) {   // wisp: slides along the lip, shows only while its pulse is up
            const v = 0.5 + 0.5 * Math.sin(6.283 * t / p.per2 + p.ph2), W = P.wisps; a *= sstep(W.on, W.on + W.ramp, v);
            if (a < 0.01) continue;
            x = p.x + p.tx * p.amp * Math.sin(ph); y = p.y + p.ty * p.amp * Math.sin(ph);
          } else { x = p.x + p.amp * Math.sin(ph); y = p.y + p.amp * 0.22 * Math.sin(ph * 0.71 + 1.3); }
          R_.image(s.pic, [x - w / 2, y - h * 0.7, x + w / 2, y + h * 0.3], { alpha: a });
        }
      } });
    // drift: one redraw per tick (a timer, not an update() that asks for frames: no empty frames between drawn ones),
    // only while the stretch is in view; a view change starts it again
    let timer = 0;
    const tick = () => { timer = 0; if (!inView()) return; map.redraw(); timer = setTimeout(tick, 1000 / P.clouds.fps); };
    if (anim) map.on("change", () => { if (!timer) timer = setTimeout(tick, 1000 / P.clouds.fps); });
    map.redraw();
    return { mode, layer: L, get puffs() { return puffs.length; }, get blocks() { return band ? band.pieces.length : 0; } };
  }
  return { init };
})();
