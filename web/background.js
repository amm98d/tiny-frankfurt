// #6 background beyond the map edge, one of config ui.background.styles (?bg=<name> overrides):
//   paper  = paper + dotted grid + dashed "coming soon" squares (the #3 baseline)
//   sketch = the rest of Frankfurt as a pencil drawing (OSM, pipeline/12_sketch.py -> bg_sketch.png)
//   clouds = sky gradient + chunky pixel clouds around the map (floating diorama)
//   night  = dark city with tiny street lights and windows (bg_night.png)
//   atlas  = muted low-res colour preview of the rest of the city (bg_atlas.png)
// Everything is static: redrawn only when the view changes (one canvas pass + one CSS transform), never per frame.
"use strict";
window.TinyBackground = (() => {
  function rng(seed) { let s = seed >>> 0 || 1; return () => ((s = (s * 1664525 + 1013904223) >>> 0) / 4294967296); }

  // one pixel cloud: a few overlapping blobs on a coarse grid, shaded (light top, shade bottom, 1-cell outline)
  function cloudSprite(r, w, K) {
    const cols = Math.max(6, Math.round(w)), rows = Math.max(4, Math.round(cols * (0.32 + 0.12 * r())));
    const m = new Uint8Array(cols * rows), blobs = 3 + Math.floor(r() * 4);
    for (let b = 0; b < blobs; b++) {
      const cx = cols * (0.18 + 0.64 * r()), rx = cols * (0.16 + 0.16 * r()), ry = rows * (0.32 + 0.22 * r());
      const cy = rows - ry - 1;
      for (let y = 0; y < rows; y++) for (let x = 0; x < cols; x++)
        if (((x + .5 - cx) / rx) ** 2 + ((y + .5 - cy) / ry) ** 2 <= 1) m[y * cols + x] = 1;
    }
    for (let x = 0; x < cols; x++) for (let y = Math.floor(rows * .62); y < rows - 1; y++)   // flat bottom
      if (m[(y - 1) * cols + x]) m[y * cols + x] = 1;
    const cv = document.createElement("canvas");
    cv.width = cols + 2; cv.height = rows + 2;
    const g = cv.getContext("2d"), at = (x, y) => x >= 0 && y >= 0 && x < cols && y < rows && m[y * cols + x];
    for (let y = -1; y <= rows; y++) for (let x = -1; x <= cols; x++) {
      let c = null;
      if (at(x, y)) {
        const top = !at(x, y - 1) || !at(x, y - 2), bot = !at(x, y + 1) || !at(x, y + 2);
        c = bot ? K.shade : top ? K.light : K.mid;
      } else if (at(x - 1, y) || at(x + 1, y) || at(x, y - 1) || at(x, y + 1)) c = K.line;
      if (c) { g.fillStyle = c; g.fillRect(x + 1, y + 1, 1, 1); }
    }
    return cv;
  }

  // after = promise: the picture loads only once it resolves (#6 round 3: after the first map view; it fades in)
  function init(prog, viewer, B, name, base, after = Promise.resolve(), q = "") {   // q = "?v=<hash>" (#7b)
    const S = B.styles[name] || B.styles[B.style], U = prog.ui, C = U.colours, W = prog.size[0], H = prog.size[1];
    const phoneW = 600;
    document.body.style.background = S.dots ? `${S.bg} radial-gradient(${S.dots} 1px, transparent 1.2px) 0 0 / 8px 8px` : S.bg;
    document.body.style.backgroundAttachment = "fixed";
    document.documentElement.style.background = S.bg.startsWith("#") ? S.bg : "";
    document.getElementById("map").style.zIndex = 1;
    const layer = (z, tag = "canvas") => {
      const el = document.createElement(tag);
      el.style.cssText = `position:fixed;left:0;top:0;pointer-events:none;z-index:${z}`;
      if (tag === "canvas") el.style.width = el.style.height = "100%";
      document.body.prepend(el);
      return el;
    };
    const bg = layer(0), g = bg.getContext("2d");
    const TF = window.TF, lo0 = document.getElementById("bglo");
    if (lo0) document.body.prepend(lo0);   // #6 first frame: low-res picture (TF in index.html) stays under the grid lines
    let img = null, meta = null;
    if (S.image) {   // pre-drawn OSM picture in mosaic px (bg.json: origin, scale), moved by one CSS transform
      after.then(() => fetch(`${base}/bg.json${q}`)).then(r => r.ok ? r.json() : Promise.reject(r.status)).then(m => {
        meta = m;
        img = layer(0, "img");
        img.style.cssText += `;transform-origin:0 0;image-rendering:pixelated;will-change:transform;opacity:0;transition:opacity ${B.fade_in_ms || 0}ms`;
        img.onload = () => { req(); requestAnimationFrame(() => { img.style.opacity = 1; });
          // crossfade from the low-res first-frame picture: drop it once the full one is opaque
          setTimeout(() => { if (TF.lo) { TF.lo.el.remove(); TF.lo = null; } }, (B.fade_in_ms || 0) + 100); };
        img.onerror = () => { img.remove(); img = null; };
        img.src = `${base}/bg_${S.image}.${m.ext || "png"}${q}`;
        bg.style.zIndex = 0; document.body.insertBefore(img, bg);   // picture under the grid lines
      }).catch(e => console.warn("no background picture:", e));
    }
    // soft map edge: one CSS mask (TF.maskEl / TF.place in index.html, set from the first frame on the map + preview)
    // fades the last halo_px to transparent, so the background shows through. The life canvas cuts its own fade (#6 perf).

    // clouds: sprites placed once on a ring around the map edge (map px), drawn above the map edge
    let clouds = [], cg = null, ccv = null;
    if (S.clouds) {
      const K = B.clouds, r = rng(K.seed);
      ccv = document.createElement("canvas");
      ccv.style.cssText = "position:fixed;inset:0;width:100%;height:100%;pointer-events:none;z-index:3";
      document.body.appendChild(ccv);
      cg = ccv.getContext("2d");
      const per = 2 * (W + H);
      for (let i = 0; i < K.count; i++) {
        const t = (i + r() * 0.8) / K.count * per, d = K.ring_px[0] + (K.ring_px[1] - K.ring_px[0]) * r() ** 1.6;
        const w = K.size_px[0] + (K.size_px[1] - K.size_px[0]) * r();
        // place the cloud so its inner edge is d from the map edge (d < 0 = overlaps the map by -d)
        const sp = cloudSprite(r, w / K.cell_px, K.colours), cw = sp.width * K.cell_px, ch = sp.height * K.cell_px;
        let x, y;
        if (t < W) { x = t - cw / 2; y = -d - ch; } else if (t < W + H) { x = W + d; y = t - W - ch / 2; }
        else if (t < 2 * W + H) { x = W - (t - W - H) - cw / 2; y = H + d; } else { x = -d - cw; y = H - (t - 2 * W - H) - ch / 2; }
        clouds.push({ x, y, sp });
      }
      clouds.sort((a, b) => a.y - b.y);
    }

    // perf (DECISIONS T28): dashed lines are added to the path only where they cross the screen (+ pad). Zoomed in, a
    // "soon" square / the city line is thousands of px long and the GPU made every dash of it (~15 ms GPU per frame,
    // the deep-zoom jank). A cut piece starts where the dash pattern restarts (whole periods from the line's start),
    // so the dashes on screen are exactly the same; fully visible shapes stay one closed subpath as before.
    function dashPath(g, pts, closed, per, R) {
      const n = pts.length / 2, m = closed ? n : n - 1;
      const inside = (x, y) => x >= R[0] && x <= R[2] && y >= R[1] && y <= R[3];
      let all = true;
      for (let i = 0; i < n && all; i++) all = inside(pts[2 * i], pts[2 * i + 1]);
      if (all) {
        g.moveTo(pts[0], pts[1]);
        for (let i = 1; i < n; i++) g.lineTo(pts[2 * i], pts[2 * i + 1]);
        if (closed) g.closePath();
        return;
      }
      let L = 0, open = false;
      for (let i = 0; i < m; i++) {
        const x0 = pts[2 * i], y0 = pts[2 * i + 1], j = (i + 1) % n, x1 = pts[2 * j], y1 = pts[2 * j + 1];
        const dx = x1 - x0, dy = y1 - y0, len = Math.hypot(dx, dy);
        // Liang-Barsky: visible part [ta, tb] of the segment
        let ta = 0, tb = 1;
        for (const [pp, q] of [[-dx, x0 - R[0]], [dx, R[2] - x0], [-dy, y0 - R[1]], [dy, R[3] - y0]]) {
          if (pp === 0) { if (q < 0) { ta = 1; tb = 0; } continue; }
          const r = q / pp;
          if (pp < 0) { if (r > ta) ta = r; } else if (r < tb) tb = r;
        }
        if (ta >= tb || len === 0) { open = false; L += len; continue; }
        if (!open || ta > 0) {   // new piece: start on the next pattern restart at or after ta
          const d0 = ta * len, d = d0 + ((per - ((L + d0) % per)) % per);
          if (d >= tb * len) { open = false; L += len; continue; }
          g.moveTo(x0 + dx * d / len, y0 + dy * d / len); open = true;
        }
        g.lineTo(x0 + dx * tb, y0 + dy * tb);
        if (tb < 1) open = false;
        L += len;
      }
    }
    let raf = 0, uiR = null, uiT = 0;
    addEventListener("resize", () => { uiR = null; });
    function draw() {
      raf = 0;
      const ti = viewer.world.getItemAt(0);
      const dpr = devicePixelRatio || 1, cw = innerWidth, ch = innerHeight;
      for (const c of [bg, ccv]) if (c && (c.width !== Math.round(cw * dpr) || c.height !== Math.round(ch * dpr))) { c.width = Math.round(cw * dpr); c.height = Math.round(ch * dpr); }
      g.setTransform(1, 0, 0, 1, 0, 0);
      g.clearRect(0, 0, bg.width, bg.height);
      if (!ti) return;
      const o = ti.imageToViewerElementCoordinates(new OpenSeadragon.Point(0, 0), true);
      const e = ti.imageToViewerElementCoordinates(new OpenSeadragon.Point(W, H), true);
      const s = (e.x - o.x) / W;
      TF.place(o.x, o.y, e.x - o.x, e.y - o.y);
      if (img && meta) img.style.transform = `translate(${o.x + meta.origin[0] * s}px,${o.y + meta.origin[1] * s}px) scale(${s / meta.scale})`;
      if (cg) {
        cg.setTransform(1, 0, 0, 1, 0, 0);
        cg.clearRect(0, 0, ccv.width, ccv.height);
        cg.imageSmoothingEnabled = false;
        const q = Math.max(1, Math.round(B.clouds.cell_px * s * dpr));   // whole device px per cloud pixel: crisp
        for (const c of clouds) cg.drawImage(c.sp, Math.round((o.x + c.x * s) * dpr), Math.round((o.y + c.y * s) * dpr), c.sp.width * q, c.sp.height * q);
      }
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      if (s < U.soon_min_scale) return;
      const X = x => o.x + x * s, Y = y => o.y + y * s;
      const labels = [];
      if (S.grid > 0 || S.soon_text) {
        g.globalAlpha = S.grid;
        g.lineWidth = 1;
        g.setLineDash([4, 4]);
        g.strokeStyle = C.soon;
        g.beginPath();
        const R = [-16, -16, cw + 16, ch + 16];   // screen + pad (CSS px; > dash period + line width)
        for (const q of prog.soon) {
          const xs = [X(q[0]), X(q[2]), X(q[4]), X(q[6])], ys = [Y(q[1]), Y(q[3]), Y(q[5]), Y(q[7])];
          if (Math.max(...xs) < 0 || Math.min(...xs) > cw || Math.max(...ys) < 0 || Math.min(...ys) > ch) continue;
          if (S.grid > 0) dashPath(g, [0, 1, 2, 3].flatMap(i => [Math.round(xs[i]) + .5, Math.round(ys[i]) + .5]), true, 8, R);
          const cx = (xs[0] + xs[2]) / 2, cy = (ys[0] + ys[2]) / 2;
          if (cx > 0 && cx < cw && cy > 0 && cy < ch && (cx < o.x || cx > e.x || cy < o.y || cy > e.y)) labels.push([cx, cy, Math.abs(xs[1] - xs[0])]);
        }
        if (S.grid > 0) g.stroke();
        g.globalAlpha = 1;
      }
      if (S.city) {
        g.setLineDash([2, 3]);
        g.strokeStyle = S.city_colour || C.city;
        g.lineWidth = 2;
        g.beginPath();
        const R = [-16, -16, cw + 16, ch + 16];
        for (const r of prog.city) dashPath(g, r.map((v, i) => i % 2 ? Y(v) : X(v)), false, 5, R);
        g.stroke();
      }
      g.setLineDash([]);
      if (S.soon_text) {   // "coming soon" in the squares around the map, when they are big enough to hold the words
        // #6 owner: readable but calm. Dark ink on a small paper backing, only a few, in squares near the map, never cut
        // by the screen edge or under a UI box (config ui.progress.soon_label)
        const T = U.soon_label || {}, ph = innerWidth < phoneW;
        const fs = ph ? (T.px_phone || 8) : (T.px || 16), pad = T.pad_px ?? 4, edge = T.edge_px ?? 8;
        g.font = `${fs}px "${U.fonts.district}", monospace`;
        g.textAlign = "center"; g.textBaseline = "middle";
        const txt = U.soon.toUpperCase(), bw = Math.ceil(g.measureText(txt).width) + 2 * pad, bh = fs + 2 * pad;
        const gap = ph ? (T.spacing_phone_px || 120) : (T.spacing_px || 240), mx = (o.x + e.x) / 2, my = (o.y + e.y) / 2;
        // perf (DECISIONS T28): UI boxes read at most once a second / on resize, not every frame (a forced layout per frame)
        if (!uiR || performance.now() - uiT > 1000) {
          uiT = performance.now();
          uiR = ["title", "prog", "credits", "zoom", "tools", "dice"].map(i => document.getElementById(i)).filter(Boolean)
            .map(el => el.getBoundingClientRect()).filter(r => r.width > 0);
        }
        const ui = uiR;
        const hit = (x0, y0, x1, y1, r) => x0 < r.right && r.left < x1 && y0 < r.bottom && r.top < y1;
        const placed = [];
        labels.sort((a, b) => Math.hypot(a[0] - mx, a[1] - my) - Math.hypot(b[0] - mx, b[1] - my));
        for (const [cx, cy, w] of labels) {
          if (placed.length >= (T.max || 8)) break;
          const x0 = Math.round(cx - bw / 2), y0 = Math.round(cy - bh / 2), x1 = x0 + bw, y1 = y0 + bh;
          if (w < bw * 1.1 || x0 < edge || y0 < edge || x1 > cw - edge || y1 > ch - edge) continue;
          if (hit(x0, y0, x1, y1, { left: o.x, top: o.y, right: e.x, bottom: e.y })) continue;   // not over the map
          if (ui.some(r => hit(x0 - pad, y0 - pad, x1 + pad, y1 + pad, r))) continue;
          if (placed.some(p => Math.hypot(p[0] - cx, p[1] - cy) < gap)) continue;
          placed.push([cx, cy, x0, y0]);
        }
        for (const [cx, cy, x0, y0] of placed) {
          g.globalAlpha = T.backing_alpha ?? 0.85;
          g.fillStyle = T.backing || "#f6f0df";
          g.fillRect(x0, y0, bw, bh);
          g.globalAlpha = 1;
          g.fillStyle = T.ink || C.soon;
          g.fillText(txt, Math.round(cx), Math.round(cy) + (T.dy ?? 1));
        }
      }
    }
    const req = () => { if (!raf) { raf = 1; TF.frame.request(draw, "background"); } };   // one shared frame loop (DECISIONS T28)
    viewer.addHandler("update-viewport", req);
    viewer.addHandler("open", req);
    addEventListener("resize", req);
    if (document.fonts) document.fonts.load(`16px "${U.fonts.district}"`).catch(() => 0).then(req);
    req();
    return { draw, name };
  }
  return { init };
})();
