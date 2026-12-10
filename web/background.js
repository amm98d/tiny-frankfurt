// #6 background beyond the map edge, one of config ui.background.styles (?bg=<name> overrides):
//   paper  = paper + dotted grid + dashed "coming soon" squares (the #3 baseline)
//   sketch = the rest of Frankfurt as a pencil drawing (OSM, pipeline/12_sketch.py -> bg_sketch.png)
//   clouds = sky gradient + chunky pixel clouds around the map (floating diorama)
//   night  = dark city with tiny street lights and windows (bg_night.png)
//   atlas  = muted low-res colour preview of the rest of the city (bg_atlas.png)
// #27 (DECISIONS T29): drawn in the map's one WebGL canvas, under the map tiles: the picture (low-res first, the big one
// fades in after the sharp view), the dashed "soon" grid + city line (one static line buffer, constant CSS width, crisp),
// clouds (sprites made once). The "coming soon" words are DOM chips moved by transform. The page colour / gradient stays
// CSS (static, behind the see-through canvas).
"use strict";
window.TinyBackground = (() => {
  function rng(seed) { let s = seed >>> 0 || 1; return () => ((s = (s * 1664525 + 1013904223) >>> 0) / 4294967296); }
  const rgba = (h, a = 1) => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16) / 255).concat(a);

  // one pixel cloud: a few overlapping blobs on a coarse grid, shaded (light top, shade bottom, 1-cell outline). Made once.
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
    const at = (x, y) => x >= 0 && y >= 0 && x < cols && y < rows && m[y * cols + x];
    return TF.bake(cols + 2, rows + 2, g => {
      for (let y = -1; y <= rows; y++) for (let x = -1; x <= cols; x++) {
        let c = null;
        if (at(x, y)) {
          const top = !at(x, y - 1) || !at(x, y - 2), bot = !at(x, y + 1) || !at(x, y + 2);
          c = bot ? K.shade : top ? K.light : K.mid;
        } else if (at(x - 1, y) || at(x + 1, y) || at(x, y - 1) || at(x, y + 1)) c = K.line;
        if (c) { g.fillStyle = c; g.fillRect(x + 1, y + 1, 1, 1); }
      }
    });
  }

  // o.after = promise: the big picture loads only once it resolves (after the sharp view; it fades in). o.lo = TF.lo
  // (low-res picture started in <head>), o.bgInfo = config bg_info (placement of the pictures), o.soon = false: no
  // "coming soon" grid, city line or words (the map edge outline, web/edge.js, owner 2026-12-10)
  function init(map, B, name, base, q = "", o = {}) {   // q = "?v=<hash>" (#7b)
    const S = B.styles[name] || B.styles[B.style], R = map.R;
    document.body.style.background = S.dots ? `${S.bg} radial-gradient(${S.dots} 1px, transparent 1.2px) 0 0 / 8px 8px` : S.bg;
    document.body.style.backgroundAttachment = "fixed";
    document.documentElement.style.background = S.bg.startsWith("#") ? S.bg : "";
    const W = map.W, H = map.H;
    // pictures: { pic, box (map px), alpha, t0 (fade-in start) }
    let lo = null, big = null, fadeMs = B.fade_in_ms || 0;
    const boxOf = (img, origin, scale) => [origin[0], origin[1], origin[0] + img.width / scale, origin[1] + img.height / scale];
    const upload = async (img, filter, origin, scale) => ({ pic: await R.picture(img, filter), box: boxOf(img, origin, scale) });
    if (o.lo && o.bgInfo) o.lo.ready.then(ok => ok && upload(o.lo.img, map.gl.LINEAR, o.lo.origin, o.lo.scale))   // smooth (it is faint)
      .then(p => { if (p) { lo = p; map.redraw(); } }).catch(e => console.warn("no low-res background:", e));
    let meta = null, gen = 0;
    // #27 GPU memory (DECISIONS T38): with an index picture (12_sketch: bg_<style>_idx.bin = gzip palette indices, bg.json
    // idx) the big picture is R8 textures (1 byte per px, 18 instead of 70 MB on centre) + a 256 x 1 palette; the shader
    // looks the colour up (map.js mode 5): the same px. Unpacked off the main thread (DecompressionStream); uploaded in row
    // strips, one per frame (a 15 MB upload in one go stalled frames during the intro glide -> quality stepped down).
    async function indexed(m) {
      const gl = map.gl, X = m.idx[S.image], w = X.w, h = X.h, g0 = gen;
      const r = await fetch(`${base}/${X.file}${q}`); if (!r.ok) throw new Error(r.status);
      const data = new Uint8Array(await new Response(r.body.pipeThrough(new DecompressionStream("gzip"))).arrayBuffer());
      if (data.length !== w * h) throw new Error("bad index picture");
      const M = Math.min(4096, gl.getParameter(gl.MAX_TEXTURE_SIZE) || 4096), STRIP = 256, pieces = [];
      let strip = null;
      const tick = () => new Promise(ok => requestAnimationFrame(() => setTimeout(ok, 0)));   // one strip per frame, after it
      for (let y = 0; y < h; y += M) for (let x = 0; x < w; x += M) {
        const pw = Math.min(M, w - x), ph = Math.min(M, h - y), t = gl.createTexture();
        gl.bindTexture(gl.TEXTURE_2D, t);
        for (const [pn, v] of [[gl.TEXTURE_MIN_FILTER, gl.NEAREST], [gl.TEXTURE_MAG_FILTER, gl.NEAREST], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]])
          gl.texParameteri(gl.TEXTURE_2D, pn, v);
        gl.texStorage2D(gl.TEXTURE_2D, 1, gl.R8, pw, ph);
        pieces.push({ t, x, y, w: pw, h: ph });
        for (let r0 = 0; r0 < ph; r0 += STRIP) {
          await tick();
          if (g0 !== gen) { for (const p of pieces) gl.deleteTexture(p.t); return null; }   // context lost meanwhile
          // the strip as a tight buffer (Firefox ignored UNPACK_ROW_LENGTH here: a sheared picture)
          const rows = Math.min(STRIP, ph - r0), sb = strip && strip.length === pw * rows ? strip : (strip = new Uint8Array(pw * rows));
          for (let j = 0; j < rows; j++) { const o = (y + r0 + j) * w + x; sb.set(data.subarray(o, o + pw), j * pw); }
          gl.bindTexture(gl.TEXTURE_2D, t);
          gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
          gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, r0, pw, rows, gl.RED, gl.UNSIGNED_BYTE, sb);
          gl.pixelStorei(gl.UNPACK_ALIGNMENT, 4);
        }
      }
      const pd = new Uint8Array(256 * 4); X.pal.forEach((c, i) => pd.set(c, i * 4));
      const pal = R.texture(null, gl.NEAREST, 256, 1, pd, gl.RGBA);
      const pic = { w, h, pieces, free() { for (const p of pieces) gl.deleteTexture(p.t); gl.deleteTexture(pal); pieces.length = 0; } };
      return { pic, box: boxOf({ width: w, height: h }, m.origin, m.scale), mode: 5,
        uni: (g, P) => { g.activeTexture(g.TEXTURE1); g.bindTexture(g.TEXTURE_2D, pal); g.uniform1i(P.u_pal, 1); g.activeTexture(g.TEXTURE0); } };
    }
    // #24 city-wide picture (12_sketch --city, bg.json blocks): the same index format in block_px blocks per level
    // (bg_<style>_b<f>/<bx>_<by>.bin: level f = 1/f of the picture), loaded by view: the finest level whose blocks in view
    // fit X.max (the GPU budget; the coarsest level holds the whole city), least recently drawn blocks go first. The
    // whole-city low-res picture stays under them. One-colour blocks have no file: a 1 x 1 texture per palette index.
    function blocked(m) {
      const gl = map.gl, X = m.blocks[S.image], b = X.b, g0 = gen;
      const cap = Math.max(1, X.max - 6);   // room for blocks in flight / just uploaded (qa_perf: 20.5 of 20 MB with X.max)
      const pd = new Uint8Array(256 * 4); X.pal.forEach((c, i) => pd.set(c, i * 4));
      const pal = R.texture(null, gl.NEAREST, 256, 1, pd, gl.RGBA);
      if (!lo) R.load(`${base}/bg_${S.image}_lo.webp${q}`).then(img => upload(img, gl.LINEAR, m.origin, m.lo_scale))
        .then(p => { if (g0 === gen) { lo = p; map.redraw(); } }).catch(e => console.warn("no low-res background:", e));
      const live = new Map(), one = new Map(), busy = new Set();
      let tick = 0;
      const pics = X.levels.map(L => ({ w: L.w, h: L.h, pieces: [] }));
      const res = { pic: pics[0], box: boxOf({ width: X.w, height: X.h }, m.origin, m.scale), mode: 5, keepLo: true, want,
        uni: (g, P) => { g.activeTexture(g.TEXTURE1); g.bindTexture(g.TEXTURE_2D, pal); g.uniform1i(P.u_pal, 1); g.activeTexture(g.TEXTURE0); } };
      pics.forEach(p => { p.free = () => {
        for (const e of live.values()) gl.deleteTexture(e.t);
        for (const t of one.values()) gl.deleteTexture(t);
        gl.deleteTexture(pal); live.clear(); one.clear(); pics.forEach(q => { q.pieces = []; });
      }; });
      const flat = v => { let t = one.get(v); if (!t) one.set(v, t = R.texture(null, gl.NEAREST, 1, 1, new Uint8Array([v]), gl.R8)); return t; };
      async function get(L, key, x, y, w, h) {
        busy.add(key);
        try {
          const r = await fetch(`${base}/${L.dir}/${key.split(":")[1]}.bin${q}`); if (!r.ok) throw new Error(r.status);
          const d = new Uint8Array(await new Response(r.body.pipeThrough(new DecompressionStream("gzip"))).arrayBuffer());
          if (g0 !== gen) return;
          if (d.length !== w * h) throw new Error("bad block");
          live.set(key, { t: R.texture(null, gl.NEAREST, w, h, d, gl.R8), x, y, w, h, used: tick });
          map.redraw();
        } catch (e) { console.warn("background block", key, e); } finally { busy.delete(key); }
      }
      function want() {   // res.pic = the finest level that fits, its pieces = the blocks in view (a few dozen keys at most)
        const s = map.s, [ox, oy] = map.toScreen(0, 0), k = m.scale;
        const px0 = (-ox / s - m.origin[0]) * k, py0 = (-oy / s - m.origin[1]) * k;
        const px1 = px0 + map.vw / s * k, py1 = py0 + map.vh / s * k;
        tick++;
        let li = -1, r = null;
        for (let i = 0; i < X.levels.length && li < 0; i++) {
          const L = X.levels[i], f = L.f;
          const c = [Math.max(0, Math.floor(px0 / f / b)), Math.max(0, Math.floor(py0 / f / b)),
                     Math.min(L.nx - 1, Math.floor(px1 / f / b)), Math.min(L.ny - 1, Math.floor(py1 / f / b))];
          if ((c[2] - c[0] + 1) * (c[3] - c[1] + 1) <= cap) { li = i; r = c; }
        }
        const pieces = [];
        if (li >= 0) {
          const L = X.levels[li];
          for (let by = r[1]; by <= r[3]; by++) for (let bx = r[0]; bx <= r[2]; bx++) {
            const k2 = bx + "_" + by, key = li + ":" + k2, x = bx * b, y = by * b, w = Math.min(b, L.w - x), h = Math.min(b, L.h - y), u = L.u[k2];
            if (u !== undefined) { pieces.push({ t: flat(u), x, y, w, h }); continue; }
            const e = live.get(key);
            if (e) { e.used = tick; pieces.push(e); }
            else if (!busy.has(key) && busy.size < 4) get(L, key, x, y, w, h);
          }
        }
        if (live.size > cap) {   // evict the least recently drawn blocks not in view
          const old = [...live].filter(([, e]) => e.used !== tick).sort((a, c) => a[1].used - c[1].used);
          for (const [key, e] of old.slice(0, live.size - cap)) { gl.deleteTexture(e.t); live.delete(key); }
        }
        res.pic = li >= 0 ? pics[li] : pics[0];
        res.pic.pieces = pieces;
      }
      return res;
    }
    const loadBig = () => fetch(`${base}/bg.json${q}`).then(r => r.ok ? r.json() : Promise.reject(r.status))
      .then(m => { meta = m;
        if (m.blocks && m.blocks[S.image] && window.DecompressionStream) return blocked(m);
        if (m.blocks) return R.load(`${base}/bg_${S.image}_lo.webp${q}`)   // city picture without DecompressionStream: low-res only
          .then(img => upload(img, map.gl.LINEAR, m.origin, m.lo_scale)).then(p => { if (!lo) { lo = p; map.redraw(); } return null; });
        if (m.idx && m.idx[S.image] && window.DecompressionStream) return indexed(m);
        return R.load(`${base}/bg_${S.image}.${m.ext || "png"}${q}`)
          .then(img => upload(img, map.gl.NEAREST, meta.origin, meta.scale).then(p => { if (img.close) img.close(); return p; })); })
      .then(p => { if (!p) return; big = p; big.t0 = 0; map.redraw(); });
    if (S.image) (o.after || Promise.resolve()).then(loadBig).catch(e => console.warn("no background picture:", e));
    map.onRestore(() => {   // lost GL context: pictures again
      gen++;
      if (big && big.keepLo && !o.lo) lo = null;   // #24 block mode loads its own low-res picture again
      if (lo && o.lo) upload(o.lo.img, map.gl.LINEAR, o.lo.origin, o.lo.scale).then(p => { lo = p; map.mark(); });
      if (big) { big = null; loadBig().catch(() => 0); }
      // dash buffers (grid, city line) are made again by R.drawDashes (map.js: new GL context generation)
    });

    // clouds: sprites placed once on a ring around the map edge (map px), drawn above the map edge
    const clouds = [];
    if (S.clouds) {
      const K = B.clouds, r = rng(K.seed), per = 2 * (W + H);
      for (let i = 0; i < K.count; i++) {
        const t = (i + r() * 0.8) / K.count * per, d = K.ring_px[0] + (K.ring_px[1] - K.ring_px[0]) * r() ** 1.6;
        const w = K.size_px[0] + (K.size_px[1] - K.size_px[0]) * r();
        // place the cloud so its inner edge is d from the map edge (d < 0 = overlaps the map by -d)
        const sp = cloudSprite(r, w / K.cell_px, K.colours), cw = sp.width * K.cell_px, ch = sp.height * K.cell_px;
        let x, y;
        if (t < W) { x = t - cw / 2; y = -d - ch; } else if (t < W + H) { x = W + d; y = t - W - ch / 2; }
        else if (t < 2 * W + H) { x = W - (t - W - H) - cw / 2; y = H + d; } else { x = -d - cw; y = H - (t - 2 * W - H) - ch / 2; }
        clouds.push({ x, y, sp, pic: null });
      }
      clouds.sort((a, b) => a.y - b.y);
      Promise.all(clouds.map(async c => { c.pic = await R.picture(c.sp); })).then(() => map.mark());
    }

    // progress data (#3): dashed "soon" squares + city line, "coming soon" words
    let prog = null, dash = null, cityDash = null, U = null, C = null;
    const pool = [], root = document.createElement("div");
    root.id = "soonw"; root.setAttribute("aria-hidden", "true");
    root.style.cssText = "position:fixed;inset:0;z-index:1;pointer-events:none;overflow:hidden";
    document.body.appendChild(root);
    function progress(d) {
      if (o.soon === false) return;
      prog = d; U = d.ui; C = U.colours;
      soonXY = Float64Array.from(d.soon.flatMap(q => [q[0], q[1], q[2], q[4], q[5]]));   // words(): corners 0, 1 (x), 2 (y)
      dash = R.dashes(d.soon.map(q => [q[0], q[1], q[2], q[3], q[4], q[5], q[6], q[7], q[0], q[1]]));
      cityDash = R.dashes(d.city);
      if (document.fonts) document.fonts.load(`16px "${U.fonts.district}"`).catch(() => 0).then(() => { measured = null; words(); });
      map.mark(); words();
    }

    // "coming soon" in the squares around the map, when they are big enough to hold the words. #6 owner: readable but
    // calm. Dark ink on a small paper backing, only a few, in squares near the map, never cut by the screen edge or
    // under a UI box (config ui.progress.soon_label). Placed on each view change (DOM transform only).
    let uiR = null, uiT = 0, measured = null, soonXY = null;
    const soonText = () => (window.TFL ? TFL.t(U.soon) : U.soon).toUpperCase();   // T43 German mode
    if (window.TFL) TFL.on(() => { if (!U) return; for (const e of pool) e.textContent = soonText(); measured = null; words(); });
    addEventListener("resize", () => { uiR = null; measured = null; words(); });
    function words() {
      if (!prog || !S.soon_text) return;
      const T = U.soon_label || {}, ph = innerWidth < 600, s = map.s;
      const fs = ph ? (T.px_phone || 8) : (T.px || 16), pad = T.pad_px ?? 4, edge = T.edge_px ?? 8, max = T.max || 8;
      while (pool.length < max) {
        const e = document.createElement("span");
        e.style.cssText = "position:absolute;left:0;top:0;display:none;white-space:nowrap;box-sizing:border-box;text-align:center";
        e.textContent = soonText(); root.appendChild(e); pool.push(e);
      }
      if (measured !== fs) {
        measured = fs;
        const bk = rgba(T.backing || "#f6f0df", T.backing_alpha ?? 0.85);
        for (const e of pool) Object.assign(e.style, { font: `${fs}px/${fs}px "${U.fonts.district}", monospace`, padding: `${pad + (T.dy ?? 1)}px ${pad}px ${pad - (T.dy ?? 1)}px`,
          color: T.ink || C.soon, background: `rgba(${bk.slice(0, 3).map(v => Math.round(v * 255)).join(",")},${bk[3]})` });
        pool[0].style.display = "block"; pool[0].style.transform = "translate(-9999px,0)";
        measured = fs; pool.bw = pool[0].offsetWidth; pool.bh = pool[0].offsetHeight; pool[0].style.display = "none";
      }
      const bw = pool.bw, bh = pool.bh, cw = map.vw, ch = map.vh, placed = [];
      if (s >= U.soon_min_scale) {
        const B0 = map.box || [0, 0], [ox, oy] = map.toScreen(B0[0], B0[1]), ex = ox + W * s, ey = oy + H * s;   // #24: content box
        const X = x => ox + x * s, Y = y => oy + y * s, labels = [];
        // #27 phone budget: runs every moving frame over all squares of the city -> flat numbers, no arrays per square
        for (let i = 0, Q = soonXY; i < Q.length; i += 5) {
          const x0 = X(Q[i]), cx = (x0 + X(Q[i + 3])) / 2, cy = (Y(Q[i + 1]) + Y(Q[i + 4])) / 2;
          if (cx > 0 && cx < cw && cy > 0 && cy < ch && (cx < ox || cx > ex || cy < oy || cy > ey)) labels.push([cx, cy, Math.abs(X(Q[i + 2]) - x0)]);
        }
        const gap = ph ? (T.spacing_phone_px || 120) : (T.spacing_px || 240), mx = (ox + ex) / 2, my = (oy + ey) / 2;
        // perf (DECISIONS T28): UI boxes read at most once a second / on resize, not every frame (a forced layout per frame)
        if (!uiR || performance.now() - uiT > 1000) {
          uiT = performance.now();
          uiR = ["title", "prog", "credits", "zoom", "tools", "dice"].map(i => document.getElementById(i)).filter(Boolean)
            .map(el => el.getBoundingClientRect()).filter(r => r.width > 0);
        }
        const hit = (x0, y0, x1, y1, r) => x0 < r.right && r.left < x1 && y0 < r.bottom && r.top < y1;
        labels.sort((a, b) => Math.hypot(a[0] - mx, a[1] - my) - Math.hypot(b[0] - mx, b[1] - my));
        for (const [cx, cy, w] of labels) {
          if (placed.length >= max) break;
          const x0 = Math.round(cx - bw / 2), y0 = Math.round(cy - bh / 2), x1 = x0 + bw, y1 = y0 + bh;
          if (w < bw * 1.1 || x0 < edge || y0 < edge || x1 > cw - edge || y1 > ch - edge) continue;
          if (hit(x0, y0, x1, y1, { left: ox, top: oy, right: ex, bottom: ey })) continue;   // not over the map
          if (uiR.some(r => hit(x0 - pad, y0 - pad, x1 + pad, y1 + pad, r))) continue;
          if (placed.some(p => Math.hypot(p[0] - cx, p[1] - cy) < gap)) continue;
          placed.push([cx, cy, x0, y0]);
        }
      }
      pool.forEach((e, i) => {
        const p = placed[i];
        if (p) { e.style.transform = `translate(${p[2]}px,${p[3]}px)`; if (e.style.display !== "block") e.style.display = "block"; }
        else if (e.style.display !== "none") e.style.display = "none";
      });
    }
    map.on("change", words);

    // GL layers: pictures (z 1), lines (z 2) under the map; clouds (z 30) over its edge
    const pictureLayer = map.add({ z: 1, name: "bg-picture",
      update(now) { if (big && big.t0 === 0) big.t0 = now; const f = !!(big && ((fadeMs && now - big.t0 < fadeMs) || (lo && !big.keepLo))); if (f) map.redraw(); return f; },
      draw(R, now) {
        const a = big ? (fadeMs ? Math.min(1, (now - (big.t0 || now)) / fadeMs) : 1) : 0, keep = !!(big && big.keepLo);
        if (big && big.want) big.want();   // #24 city picture: blocks in view
        if (lo && (a < 1 || keep)) R.image(lo.pic, lo.box, {});
        if (big) R.image(big.pic, big.box, { alpha: a, mode: big.mode, uni: big.uni });
        if (lo && a >= 1 && !keep) { lo.pic.free(); lo = null; }   // crossfade done: the low-res picture goes
      } });
    map.add({ z: 2, name: "bg-lines", draw(R) {
      if (!prog || map.s < U.soon_min_scale) return;
      if (S.grid > 0) R.drawDashes(dash, 1, [4, 4], rgba(C.soon, S.grid));
      if (S.city) R.drawDashes(cityDash, 2, [2, 3], rgba(S.city_colour || C.city, 1));
    } });
    if (clouds.length) map.add({ z: 30, name: "bg-clouds", draw(R) {
      const v = R.view, q = Math.max(1, Math.round(B.clouds.cell_px * v.sDev)), ox = -v.mx0 * v.sDev, oy = -v.my0 * v.sDev;   // whole device px per cloud px
      for (const c of clouds) if (c.pic) {
        const x = Math.round(ox + c.x * v.sDev), y = Math.round(oy + c.y * v.sDev);
        R.image(c.pic, [x, y, x + c.sp.width * q, y + c.sp.height * q], { dev: true });
      }
    } });
    // drawPicture(R, now): the picture again (web/edge.js: over the map tiles' ragged fringe outside the outline)
    return { name, progress, words, drawPicture: (R_, now) => pictureLayer.draw(R_, now), get state() { return { lo: !!lo, big: !!big, t0: big && big.t0, meta: !!meta } } };
  }
  return { init };
})();
