// Map edge = island (owner pick 2026-12-10, DECISIONS): the map is a block of earth that floats on a cloud sea; cloud puffs
// lie on the sea along the whole edge, their tops below the block's upper soil. The sea is the page itself (sea colour,
// web/index.html: no background picture while the island is on), open-sea puffs (edge.json far) dot it out to the widest
// view; on back edges (no block side shows) a bank of puffs rises behind the cut (edge.json bank, foot hidden by the map).
// Pan stop: the screen centre stays near the land (ui.edge.pan, map.setBound). Numbers: config ui.edge (config.json
// ui_edge). Outline + puffs: tiles/<city>_ui/edge.json (pipeline/24_edge.py, traced from the city pyramid: follows every
// cover / city.trim_px change). A map layer in the one WebGL canvas (map px: pans + zooms with the map).
// Perf (phones first): the edge is baked ONCE per block on a 2D canvas and kept as a texture: blocks of
// block_px texture px at a power-of-two scale k (px per map px) that follows the zoom (like the tile pyramid: about one
// texture px per device px); only blocks near the edge are baked (open sea = the page: nothing drawn). The coarsest
// level is baked at start (always a fallback); a missing block shows its coarser parent until it is baked (a few per
// frame at rest, one while moving only when nothing covers it). Least recently drawn blocks are freed above cache_blocks.
// Open-sea puffs: static sprites, a grid lookup per frame (no texture of their own).
// Puffs: baked into the blocks of coarse levels (k <= clouds.bake_k: the drift is under a px there); zoomed in they are
// sprites that drift: one redraw per 1 / fps s, only while puffs are in view; none with prefers-reduced-motion.
"use strict";
window.TinyEdge = (() => {
  const sstep = (a, b, x) => { const t = Math.max(0, Math.min(1, (x - a) / (b - a))); return t * t * (3 - 2 * t); };
  function rng(seed) { let s = seed >>> 0 || 1; return () => ((s = (s * 1664525 + 1013904223) >>> 0) / 4294967296); }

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
    const paint = g => {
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
    };
    // a 2D canvas copy (baked into coarse blocks) + a small one (far out: cheap, no aliasing)
    const big = document.createElement("canvas"); big.width = w; big.height = h; paint(big.getContext("2d"));
    const sw = 64, sm = document.createElement("canvas"); sm.width = sw; sm.height = Math.round(h * sw / w);
    const sg = sm.getContext("2d"); sg.imageSmoothingQuality = "high"; sg.drawImage(big, 0, 0, sm.width, sm.height);
    return { big, sm, a: h / w, flat };
  }

  // ---- outline: rings (map px), segment grid (distance / nearby segments), even-odd point test -------------------
  function outline(D, cell) {
    const rings = D.rings.map(r => Float64Array.from(r)), segs = [], grid = new Map();
    for (const r of rings) for (let i = 0, n = r.length / 2; i < n; i++) {
      const j = (i + 1) % n; segs.push([r[2 * i], r[2 * i + 1], r[2 * j], r[2 * j + 1]]);
    }
    segs.forEach((s, id) => {
      const x0 = Math.floor(Math.min(s[0], s[2]) / cell), x1 = Math.floor(Math.max(s[0], s[2]) / cell);
      const y0 = Math.floor(Math.min(s[1], s[3]) / cell), y1 = Math.floor(Math.max(s[1], s[3]) / cell);
      for (let y = y0; y <= y1; y++) for (let x = x0; x <= x1; x++) { const k = x + "," + y; (grid.get(k) || grid.set(k, []).get(k)).push(id); }
    });
    const near = (x0, y0, x1, y1) => {   // segment ids whose cells touch the box
      const out = new Set();
      for (let y = Math.floor(y0 / cell); y <= Math.floor(y1 / cell); y++) for (let x = Math.floor(x0 / cell); x <= Math.floor(x1 / cell); x++) {
        const L = grid.get(x + "," + y); if (L) for (const id of L) out.add(id); }
      return out;
    };
    const ptSeg = (px, py, s) => { const dx = s[2] - s[0], dy = s[3] - s[1], L2 = dx * dx + dy * dy || 1;
      const t = Math.max(0, Math.min(1, ((px - s[0]) * dx + (py - s[1]) * dy) / L2)); return Math.hypot(px - s[0] - dx * t, py - s[1] - dy * t); };
    const ptBox = (px, py, b) => Math.hypot(Math.max(b[0] - px, 0, px - b[2]), Math.max(b[1] - py, 0, py - b[3]));
    const cross = (s, b) => {   // segment meets the box (Liang-Barsky)
      let t0 = 0, t1 = 1; const dx = s[2] - s[0], dy = s[3] - s[1];
      for (const [p, q] of [[-dx, s[0] - b[0]], [dx, b[2] - s[0]], [-dy, s[1] - b[1]], [dy, b[3] - s[1]]]) {
        if (p === 0) { if (q < 0) return false; continue; }
        const t = q / p; if (p < 0) { if (t > t1) return false; if (t > t0) t0 = t; } else { if (t < t0) return false; if (t < t1) t1 = t; }
      }
      return true;
    };
    // distance (map px) from the box to the edge, searched up to max (more = "> max")
    const dist = (b, max) => {
      let best = Infinity;
      for (const id of near(b[0] - max, b[1] - max, b[2] + max, b[3] + max)) {
        const s = segs[id];
        if (cross(s, b)) return 0;
        best = Math.min(best, ptBox(s[0], s[1], b), ptBox(s[2], s[3], b),
          ptSeg(b[0], b[1], s), ptSeg(b[2], b[1], s), ptSeg(b[0], b[3], s), ptSeg(b[2], b[3], s));
      }
      return best;
    };
    const inside = (x, y) => {   // even-odd over every ring
      let c = false;
      for (const s of segs) if ((s[1] > y) !== (s[3] > y) && x < s[0] + (y - s[1]) * (s[2] - s[0]) / (s[3] - s[1])) c = !c;
      return c;
    };
    const path = new Path2D();
    for (const r of rings) { path.moveTo(r[0], r[1]); for (let i = 2; i < r.length; i += 2) path.lineTo(r[i], r[i + 1]); path.closePath(); }
    const outside = new Path2D(); outside.rect(-1e6, -1e6, 2e6, 2e6); outside.addPath(path);
    const part = ids => { const p = new Path2D(); for (const id of ids) { const s = segs[id]; p.moveTo(s[0], s[1]); p.lineTo(s[2], s[3]); } return p; };
    return { rings, segs, near, dist, inside, path, outside, part };
  }

  function init(map, E, D) {
    const R = map.R, gl = () => map.gl, C = E.clouds, S = E.block_px, O = outline(D, E.grid_px);
    const reach = E.sea_reach, depth = E.depth, so = E.soil, SH = E.shadow;
    const kMin = 2 ** E.levels[0], kMax = 2 ** E.levels[1];
    const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches, anim = !reduced;
    const box = D.box.map((v, i) => v + (i < 2 ? -reach[1] : reach[1]));   // no block to draw outside this
    // stones in the block side, every soil.stones.every px of edge (seeded): [x, y, r, light]
    const stones = [], sr = rng(11), stoneGrid = new Map(), SC = 1024;
    for (const s of O.segs) {
      const L = Math.hypot(s[2] - s[0], s[3] - s[1]);
      for (let t = 0; t < L; t += so.stones.every) {
        if (sr() >= so.stones.share) continue;
        const f = t / L, x = s[0] + (s[2] - s[0]) * f + (sr() - 0.5) * 8, y = s[1] + (s[3] - s[1]) * f + 24 + sr() * (depth - 32);
        const st = [x, y, 1.2 + sr() * 2.2, sr()], k = Math.floor(x / SC) + "," + Math.floor(y / SC);
        stones.push(st); (stoneGrid.get(k) || stoneGrid.set(k, []).get(k)).push(st);
      }
    }
    // puffs from edge.json: [x, y, w, sprite, alpha, (amp, period s, phase)], sorted by y; grid by anchor (cell = PG map px)
    const PG = E.grid_px;
    const puffGrid = (list, PG) => {
      const grid = new Map(); let m = 0;
      list.forEach((p, i) => { const k = Math.floor(p[0] / PG) + "," + Math.floor(p[1] / PG); (grid.get(k) || grid.set(k, []).get(k)).push(i); if (p[2] > m) m = p[2]; });
      m += 80;   // + drift
      return (x0, y0, x1, y1) => {   // indices whose drawn box may touch the box, back to front
        const out = [];
        for (let y = Math.floor((y0 - m * 0.3) / PG); y <= Math.floor((y1 + m * 0.7) / PG); y++)
          for (let x = Math.floor((x0 - m / 2) / PG); x <= Math.floor((x1 + m / 2) / PG); x++) { const L = grid.get(x + "," + y); if (L) for (const i of L) out.push(i); }
        return out.sort((a, b) => a - b);
      };
    };
    const puffs = D.puffs || [], bankP = D.bank || [], farP = D.far || [];
    const puffsIn = puffGrid(puffs, PG), bankIn = puffGrid(bankP, PG), farIn = puffGrid(farP, PG * 4);
    // draw some puffs on a 2D context (map px transform set), cut to the box
    const drawPuffs = (g, k, list, ids, X0, Y0, X1, Y1) => {
      for (const i of ids) {
        const [x, y, w, sp, a] = list[i], s = sprites[sp], h = w * s.a;
        if (x + w / 2 < X0 || x - w / 2 > X1 || y + h * 0.3 < Y0 || y - h * 0.7 > Y1) continue;
        g.globalAlpha = a; g.drawImage(w * k < 64 ? s.sm : s.big, x - w / 2, y - h * 0.7, w, h);
      }
      g.globalAlpha = 1;
    };
    const r0 = rng(C.seed), sprites = [];
    for (let i = 0; i < C.sprites; i++) { const fl = i % 3 === 2; sprites.push(puffSprite(r0, C.sprite[0], fl ? C.sprite[2] : C.sprite[1], fl)); }
    let sprTex = null;   // GL textures of the sprites (mipmapped), made when live puffs are first drawn
    const spriteTex = () => {
      if (sprTex) return sprTex;
      const GL = gl();
      // live puffs: uploaded from a TF.bake bitmap like the owner-approved prototype (its soft rims read a bit darker)
      sprTex = sprites.map(s => { const bm = TF.bake(s.big.width, s.big.height, g => g.drawImage(s.big, 0, 0)), t = R.texture(bm, GL.LINEAR);
        if (bm.close) bm.close(); GL.bindTexture(GL.TEXTURE_2D, t);
        GL.generateMipmap(GL.TEXTURE_2D); GL.texParameteri(GL.TEXTURE_2D, GL.TEXTURE_MIN_FILTER, GL.LINEAR_MIPMAP_LINEAR); return t; });
      return sprTex;
    };

    // ---- one block: level k (texture px per map px), index bx, by -> its map box ----------------------------------
    const blockBox = (k, bx, by) => { const M = S / k; return [bx * M, by * M, (bx + 1) * M, (by + 1) * M]; };
    const FR = E.fringe_px;
    function paint(g, k, b) {
      const [X0, Y0, X1, Y1] = b, M = X1 - X0;
      g.setTransform(k, 0, 0, k, -X0 * k, -Y0 * k);
      g.lineJoin = g.lineCap = "round";
      // 1 the sea over the tiles' own ragged edge outside the cut line (the page beyond is the sea colour already)
      g.strokeStyle = E.sea; g.lineWidth = 2 * FR; g.stroke(O.part(O.near(X0 - FR, Y0 - FR, X1 + FR, Y1 + FR)));
      // 2 the block's soft shadow on the sea (down left)
      for (let i = 0; i < SH.steps.length; i++) {
        g.fillStyle = `rgba(${SH.rgb},${SH.steps[i]})`;
        g.save(); g.translate(SH.dx[0] + i * SH.dx[1], SH.dy[0] + i * SH.dy[1]); g.fill(O.path, "evenodd"); g.restore();
      }
      // 2b back edges: the cloud bank behind the cut (the block side below and the map cut out after cover its foot)
      drawPuffs(g, k, bankP, bankIn(X0, Y0, X1, Y1), X0, Y0, X1, Y1);
      // 3 the block's side: under the edge, depth px deep, only where it is not map (south-facing parts show)
      const near = O.part(O.near(X0 - depth - 40, Y0 - depth - 40, X1 + 40, Y1 + 40));
      g.save();
      g.clip(O.outside, "evenodd");
      g.translate(0, depth); g.clip(O.path, "evenodd"); g.translate(0, -depth);
      g.fillStyle = so.side; g.fillRect(X0, Y0, M, M);
      const band = (dy, w, c) => { g.strokeStyle = c; g.lineWidth = w; g.translate(0, dy); g.stroke(near); g.translate(0, -dy); };
      for (const [dy, w, c] of so.bands) band(dy, w, c);
      if (k >= 0.125) for (const dy of so.lines) band(dy, 1.5, so.line);
      band(...so.top); band(...so.grass);
      if (k >= 0.25) for (let y = Math.floor((Y0 - depth) / SC); y <= Math.floor(Y1 / SC); y++) for (let x = Math.floor((X0 - 8) / SC); x <= Math.floor((X1 + 8) / SC); x++)
        for (const [sx, sy, rr, c] of stoneGrid.get(x + "," + y) || []) {
          g.fillStyle = c < 0.5 ? so.stones.dark : so.stones.light; g.beginPath(); g.ellipse(sx, sy, rr * 1.3, rr, 0, 0, 7); g.fill(); }
      band(depth, 2, so.bottom);
      g.restore();
      // 4 coarse levels: the puffs, baked (no drift there)
      if (k <= C.bake_k) drawPuffs(g, k, puffs, puffsIn(X0, Y0, X1, Y1), X0, Y0, X1, Y1);
      // 5 the map itself stays the tiles: cut out; 6 a lit cut edge
      g.globalCompositeOperation = "destination-out"; g.fillStyle = "#000"; g.fill(O.path, "evenodd"); g.globalCompositeOperation = "source-over";
      g.strokeStyle = so.lip; g.lineWidth = 2; g.stroke(near);
    }

    // block state: "none" (nothing there), "bake" (not baked yet) or "tex" (a baked texture)
    const cache = new Map();   // key -> {k, b, kind, t, used}
    let baked = 0, frameNo = 0, pending = [], timer = 0, livePuffs = 0, farLive = 0;
    // one draw per (alpha, sprite) run in back-to-front order; byA = alpha step -> [[texture, x0, y0, x1, y1], ...]
    const drawRuns = (R_, byA) => {
      for (const [a, list] of [...byA].sort((p, q) => q[0] - p[0])) {
        let run = null; const runs = [];
        for (const [tex, ...b] of list) { if (!run || run[0] !== tex) runs.push(run = [tex, [], 0]); run[1].push(...b, 0, 0, 1, 1); run[2]++; }
        R_.quads(runs, { alpha: a });
      }
    };
    function classify(k, bx, by) {
      const key = k + ":" + bx + ":" + by;
      let e = cache.get(key);
      if (e) return e;
      const b = blockBox(k, bx, by);
      if (b[2] < box[0] || b[0] > box[2] || b[3] < box[1] || b[1] > box[3]) e = { kind: "none" };
      else {   // far inside the map or out on the sea (nothing there but the page / live puffs): nothing to bake
        const need = k <= C.bake_k ? reach[1] : E.band_px;
        e = { kind: O.dist(b, need + 1) > need ? "none" : "bake" };
      }
      e.k = k; e.b = b; e.key = key; cache.set(key, e);
      return e;
    }
    // blocks are painted on one plain canvas and uploaded from it: straight alpha, as the map's shader wants (an
    // ImageBitmap from TF.bake arrives premultiplied: alpha twice = grey bands in the sea's fade). NEAREST like the tiles.
    const cv = document.createElement("canvas"); cv.width = cv.height = S;
    const cg = cv.getContext("2d", { willReadFrequently: false });
    const st = { bakes: 0, bakeMs: 0, bakeMax: 0, initMs: 0 };
    function bake(e) {
      const GL = gl(), t0 = performance.now();
      cg.setTransform(1, 0, 0, 1, 0, 0); cg.globalAlpha = 1; cg.globalCompositeOperation = "source-over"; cg.clearRect(0, 0, S, S);
      cg.save(); paint(cg, e.k, e.b); cg.restore();
      e.t = R.texture(cv, GL.NEAREST);
      e.kind = "tex"; baked++;
      const d = performance.now() - t0; st.bakes++; st.bakeMs += d; if (d > st.bakeMax) st.bakeMax = d;
    }
    let onScreen = 0;   // baked blocks the last frame drew
    function evict() {   // above the cap (at least twice what one screen needs): least recently drawn first, never this frame's
      const cap = Math.max(E.cache_blocks, onScreen * 2);
      if (baked <= cap) return;
      const old = [...cache.values()].filter(e => e.kind === "tex" && e.k > kMin && e.used < frameNo).sort((a, b) => a.used - b.used);
      for (const e of old.slice(0, baked - cap)) { gl().deleteTexture(e.t); e.t = null; e.kind = "bake"; baked--; }
    }
    // the coarsest level: all baked at start (always a fallback)
    const levelBlocks = (k, x0, y0, x1, y1) => { const M = S / k, out = [];
      for (let by = Math.floor(Math.max(y0, box[1]) / M); by * M < Math.min(y1, box[3]); by++)
        for (let bx = Math.floor(Math.max(x0, box[0]) / M); bx * M < Math.min(x1, box[2]); bx++) out.push([bx, by]);
      return out; };
    function bakeCoarse() { for (const [bx, by] of levelBlocks(kMin, box[0], box[1], box[2], box[3])) { const e = classify(kMin, bx, by); if (e.kind === "bake") bake(e); } }
    const tInit = performance.now(); bakeCoarse(); st.initMs = performance.now() - tInit;
    map.onRestore(() => { for (const e of cache.values()) if (e.kind === "tex") e.kind = "bake"; baked = 0; sprTex = null; bakeCoarse(); map.redraw(); });

    const L = map.add({ z: 28, name: "edge",
      update() {   // bake what the last frame missed: some at rest, one while moving (only if nothing covers it)
        if (!pending.length) return false;
        const t0 = performance.now(), moving = map.moving;
        while (pending.length) {
          const [e, covered] = pending.shift();
          if (e.kind !== "bake") continue;
          if (moving && covered) continue;
          bake(e);
          if (moving || performance.now() - t0 > E.bake_ms) break;
        }
        evict();
        if (!moving) pending = pending.filter(([e]) => e.kind === "bake");
        map.redraw();
        return pending.length ? true : false;
      },
      draw(R_) {
        const v = R_.view, x0 = v.mx0, y0 = v.my0, x1 = x0 + v.cw / v.sDev, y1 = y0 + v.ch / v.sDev;
        frameNo++;
        // open-sea puffs (static sprites), under the edge blocks
        farLive = 0;
        if (farP.length) {
          const T = spriteTex(), byA = new Map();
          for (const i of farIn(x0, y0, x1, y1)) {
            const [x, y, w, sp, a] = farP[i], h = w * sprites[sp].a;
            if (x + w / 2 < x0 || x - w / 2 > x1 || y + h * 0.3 < y0 || y - h * 0.7 > y1) continue;
            farLive++;
            const ak = Math.round(a * 8) / 8; let A = byA.get(ak); if (!A) byA.set(ak, A = []);
            A.push([T[sp], x - w / 2, y - h * 0.7, x + w / 2, y + h * 0.3]);
          }
          drawRuns(R_, byA);
        }
        if (x1 < box[0] || x0 > box[2] || y1 < box[1] || y0 > box[3]) { livePuffs = 0; return; }
        const k = Math.min(kMax, Math.max(kMin, 2 ** Math.ceil(Math.log2(v.sDev) - E.lod_bias)));
        const groups = new Map(), want = [];
        onScreen = 0;
        const push = (t, b, u = [0, 0, 1, 1]) => { let G = groups.get(t); if (!G) groups.set(t, G = []); G.push(b[0], b[1], b[2], b[3], u[0], u[1], u[2], u[3]); };
        for (const [bx, by] of levelBlocks(k, x0, y0, x1, y1)) {
          const e = classify(k, bx, by);
          if (e.kind === "none") continue;
          if (e.kind === "tex") { e.used = frameNo; onScreen++; push(e.t, e.b); continue; }
          // not baked yet: the nearest baked coarser block, its part over this block
          let covered = false;
          for (let kk = k / 2; kk >= kMin; kk /= 2) {
            const M = S / kk, p = classify(kk, Math.floor(e.b[0] / M), Math.floor(e.b[1] / M));
            if (p.kind === "none") { covered = true; break; }
            if (p.kind === "tex") { p.used = frameNo; onScreen++; const pb = p.b;
              push(p.t, e.b, [(e.b[0] - pb[0]) / M, (e.b[1] - pb[1]) / M, (e.b[2] - pb[0]) / M, (e.b[3] - pb[1]) / M]); covered = true; break; }
          }
          want.push([e, covered]);
        }
        R_.quads([...groups].map(([t, f]) => [t, f, f.length / 8]));
        if (want.length) { pending = want; map.redraw(); }
        // live puffs (zoomed in): drift, back to front
        livePuffs = 0;
        if (k > C.bake_k && puffs.length) {
          const T = spriteTex(), t = anim ? performance.now() / 1000 : 0, byA = new Map();
          for (const i of puffsIn(x0, y0, x1, y1)) {
            const [px, py, w, sp, a, amp, per, ph0] = puffs[i], s = sprites[sp], h = w * s.a, ph = 6.283 * t / per + ph0;
            const x = px + amp * Math.sin(ph), y = py + amp * 0.22 * Math.sin(ph * 0.71 + 1.3);
            if (x + w / 2 < x0 || x - w / 2 > x1 || y + h * 0.3 < y0 || y - h * 0.7 > y1) continue;
            livePuffs++;
            const ak = Math.round(a * 8) / 8;   // alpha in a few steps: one draw list per step
            let A = byA.get(ak); if (!A) byA.set(ak, A = []);
            A.push([T[sp], x - w / 2, y - h * 0.7, x + w / 2, y + h * 0.3]);
          }
          drawRuns(R_, byA);
          if (livePuffs && anim && !timer) timer = setTimeout(() => { timer = 0; if (livePuffs) map.redraw(); }, 1000 / C.fps);
        }
      } });
    // pan stop: the screen centre stays within pan.land_view x half the short screen side of the land
    const PN = E.pan || {};
    if (PN.land_view && map.setBound) map.setBound((sv, x, y) => {
      const lim = PN.land_view * Math.min(map.vw, map.vh) / 2 / sv;
      if (O.inside(x, y)) return [x, y];
      let best = Infinity, qx = x, qy = y;
      for (const s of O.segs) {
        const dx = s[2] - s[0], dy = s[3] - s[1], t = Math.max(0, Math.min(1, ((x - s[0]) * dx + (y - s[1]) * dy) / (dx * dx + dy * dy || 1)));
        const px = s[0] + dx * t, py = s[1] + dy * t, d = Math.hypot(x - px, y - py);
        if (d < best) { best = d; qx = px; qy = py; }
      }
      return best <= lim ? [x, y] : [qx + (x - qx) * lim / best, qy + (y - qy) * lim / best];
    });
    map.redraw();
    return { layer: L, get far() { return farLive; }, get baked() { return baked; }, get blocks() { return cache.size; }, get puffs() { return puffs.length; }, get live() { return livePuffs; }, stats: st };
  }
  return { init };
})();
