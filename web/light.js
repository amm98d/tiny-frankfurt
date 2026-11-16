// #26 MOCKUP: tower highlights (?towers=a|b|c|mix|mix2|mix3, default mix3) + golden-hour light (?golden=gentle|strong|sun|sun2).
// ?towers=mix = c minus the Commerzbank (its hand-made sprite from web/towers.js sits on top); with a golden variant
// that has sprite layers (sun2), those are drawn after the sprite (layer order: light 11, sprites 12, sprite light 13).
// Data: tiles/<district>_light/ (pipeline/15_light.py): RGBA overlays in map px (repainted tower px, gold on tower glass,
// gold on the river) + points (aviation lights on tower tops, river / glass twinkles) + settings (grade, blink, sizes).
// #27 (DECISIONS T29): everything is drawn in the map's one GL canvas (web/map.js): overlays as textures (nearest, small
// mips when zoomed out, soft map edge), the warm grade as one gradient fill, blinking lights / twinkles as solid rects
// (the map is woken only when a dot changes). Blends: normal, multiply, screen; soft-light is approximated (half-strength
// normal) - only the parked golden / sunset mockups use it.
// drawMap / mips / load / pictures are shared with web/sunset.js (?sunset=1). Red lights: only when TF.towerLights() says so.
"use strict";
window.TinyLight = (() => {
  const hex = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16));
  const rgba = (h, a) => [...hex(h).map(v => v / 255), a];
  const load = src => new Promise((ok, no) => { const im = new Image(); im.onload = () => ok(im); im.onerror = no; im.src = src; });

  // mip chain (1, 1/2, 1/4, 1/8), made once (smooth downscale): zoomed out, the big overlays are drawn from a small copy
  function mips(im) {
    const out = [im]; let src = im, w = im.width, h = im.height;
    for (let i = 0; i < 3 && w > 64; i++) {
      w = Math.ceil(w / 2); h = Math.ceil(h / 2);
      const c = TF.bake(w, h, g => { g.imageSmoothingEnabled = true; g.drawImage(src, 0, 0, w, h); });   // ImageBitmap (T28)
      out.push(c); src = c;
    }
    return out;
  }
  // a layer's mips as GL pictures (big ones cut into pieces by the map)
  // blocks (light.json, 15_light): only image blocks with visible px become textures, in every mip
  async function pictures(map, im, blocks) {
    const lv = mips(im), out = [];
    for (let i = 0; i < lv.length; i++) {
      const m = lv[i];
      out.push(await map.R.picture(m, undefined, blocks ? { ...blocks, m: i } : null)); if (m !== im && m.close) m.close();
    }
    return out;
  }

  // ---- #27 per-view GPU memory (DECISIONS T38) -----------------------------------------------------------------------
  // A layer with L.view (15_light per-view files) never uploads its whole image. Its visible px live in cells (c x c
  // image px; a tower overlay is ~3 % visible px). Zoomed out (mip >= 2): a low-res copy (1/4, and 1/8 made from it)
  // packed into one small texture per mip. Zoomed in (mip 0 / 1): the cells in view, cut from their block PNG (fetched
  // when first needed), live in shared atlas pages (one atlas per mip, LRU, at most budget bytes; a cell without a slot
  // draws low-res). Cells not drawn for idle_ms are freed, empty pages deleted. Same px as the old whole-layer mips
  // (cut + halved on the same 2D canvas, nearest).
  function Atlas(map, P, c, budget, idleMs) {
    const gl = map.gl, row = P / c, per = row * row, pages = [], slots = new Map();   // key -> {pg, i, x, y, w, h, used, at}
    let frame = 0;
    return {
      c, P, slots, get bytes() { return pages.length * P * P * 4; },
      tick() { frame++; },
      get(key) { const e = slots.get(key); if (e) { e.used = frame; e.at = performance.now(); } return e; },
      alloc(key) {   // a free slot (new page while under budget, else the least recently drawn one not drawn now) or null
        let pg = pages.find(q => q.free.length);
        if (!pg && (pages.length + 1) * P * P * 4 <= budget) {
          pg = { t: map.R.texture(null, gl.NEAREST, P, P), free: [] };
          for (let i = per - 1; i >= 0; i--) pg.free.push(i);
          pages.push(pg);
        }
        if (!pg) {
          let old = null;
          for (const [k, e] of slots) if (e.used < frame && (!old || e.used < old[1].used)) old = [k, e];
          if (!old) return null;
          slots.delete(old[0]); pg = old[1].pg; pg.free.push(old[1].i);
        }
        const i = pg.free.pop(), e = { pg, i, x: (i % row) * c, y: Math.floor(i / row) * c, w: 0, h: 0, used: frame, at: performance.now() };
        slots.set(key, e);
        return e;
      },
      put(e, src) { gl.bindTexture(gl.TEXTURE_2D, e.pg.t); gl.texSubImage2D(gl.TEXTURE_2D, 0, e.x, e.y, gl.RGBA, gl.UNSIGNED_BYTE, src); },
      trim(now) {   // free cells not drawn in the last frame for idle_ms; delete empty pages. -> any cells held
        for (const [k, e] of slots) if (e.used < frame && now - e.at > idleMs) { slots.delete(k); e.pg.free.push(e.i); }
        for (let j = pages.length - 1; j >= 0; j--) if (pages[j].free.length === per) { gl.deleteTexture(pages[j].t); pages.splice(j, 1); }
        return slots.size > 0;
      },
      has(t) { return pages.some(q => q.t === t); },
      lost() { pages.length = 0; slots.clear(); },
      free() { for (const q of pages) gl.deleteTexture(q.t); pages.length = 0; slots.clear(); },   // #19 sunset sprites: freed with the look
    };
  }

  // one per-view layer: lo pictures (mip 2, 3) + hi cells (mip 0, 1) through the shared atlases AT[0], AT[1]
  function viewLayer(map, L, o, AT) {
    const V = L.view, c = V.cell, s = L.scale || 1, B = L.blocks.size, per = B / c, f = V.lo_f;
    const IW = Math.round((L.box[2] - L.box[0]) / s), IH = Math.round((L.box[3] - L.box[1]) / s);
    const n = V.cells.length, on = new Map(V.cells.map(([x, y], i) => [y * 65536 + x, i]));
    // per cell, made once (no allocation per frame, T30): map rect, atlas keys per mip; reused output buffers
    const rect = new Float64Array(n * 4), keys = [[], []], vis = new Int32Array(n);
    V.cells.forEach(([cx, cy], i) => {
      const px = L.box[0] + cx * c * s, py = L.box[1] + cy * c * s;
      rect.set([px, py, px + Math.min(c, IW - cx * c) * s, py + Math.min(c, IH - cy * c) * s], i * 4);
      keys[0].push(`${L.file}|0|${cx}_${cy}`); keys[1].push(`${L.file}|1|${cx}_${cy}`);
    });
    const loBuf = new Float32Array(n * 8), out = new Map();   // page texture -> {b: Float32Array, k: quads}
    let maxM = 0; for (let w = IW; maxM < 3 && w > 64; maxM++) w = Math.ceil(w / 2);   // = the old mips() chain length
    const lo = [null, null];   // mip 2, 3: {t, uv: Float32Array 4 per cell}
    let gen = 0, loading = 0;
    const blocks = new Map(), queue = [];   // "m|bx_by" -> {state: load | ready | done, bm}; ready keys in fetch order
    const pack = (src, lc, sw, sh) => {   // every cell of src (lc px per cell, src sw x sh px) -> one texture, row-major
      const cols = Math.ceil(Math.sqrt(n)), rows = Math.ceil(n / cols), TW = cols * lc, TH = rows * lc, uv = new Float32Array(n * 4);
      const bm = TF.bake(TW, TH, g => V.cells.forEach(([cx, cy], i) => {
        const w = Math.max(0, Math.min(lc, sw - cx * lc)), h = Math.max(0, Math.min(lc, sh - cy * lc)), x = (i % cols) * lc, y = Math.floor(i / cols) * lc;
        if (w > 0 && h > 0) g.drawImage(src, cx * lc, cy * lc, w, h, x, y, w, h);
        uv.set([x / TW, y / TH, (x + w) / TW, (y + h) / TH], i * 4);
      }));
      const t = map.R.texture(bm, map.gl.NEAREST); if (bm.close) bm.close();
      return { t, uv };
    };
    async function loadLo() {
      if (maxM < 2 || lo[0]) return;
      const g0 = gen, im = await map.R.load(`${o.base}/${V.lo}${o.q}`);
      if (g0 !== gen) { if (im.close) im.close(); return; }
      const lc = c / f, w3 = Math.ceil(im.width / 2), h3 = Math.ceil(im.height / 2);
      lo[0] = pack(im, lc, im.width, im.height);
      if (maxM >= 3) {
        const half = TF.bake(w3, h3, g => { g.imageSmoothingEnabled = true; g.drawImage(im, 0, 0, w3, h3); });
        lo[1] = pack(half, lc / 2, w3, h3); if (half.close) half.close();
      }
      if (im.close) im.close();
      map.redraw();
    }
    function fetchBlock(m, bx, by) {
      const key = `${m}|${bx}_${by}`, g0 = gen;
      blocks.set(key, { state: "load" }); loading++;
      map.R.load(`${o.base}/${V.dir}/${bx}_${by}.png${o.q}`).then(bm => {
        loading--;
        if (g0 !== gen) { if (bm.close) bm.close(); return; }
        blocks.set(key, { state: "ready", bm, m, bx, by, i: 0 }); queue.push(key); map.redraw();
      }).catch(e => { loading--; blocks.delete(key); console.warn("light block", key, e); });
    }
    function uploads(maxCells) {   // cut the cells of fetched blocks into atlas slots (a few per frame)
      let made = false;
      while (queue.length && maxCells > 0) {
        const key = queue[0], b = blocks.get(key);
        if (!b || !b.bm) { queue.shift(); continue; }
        const A = AT[b.m];
        const list = b.list || (b.list = V.cells.filter(([cx, cy]) => Math.floor(cx / per) === b.bx && Math.floor(cy / per) === b.by));
        for (; b.i < list.length && maxCells > 0; b.i++, maxCells--) {
          const [cx, cy] = list[b.i], ck = `${L.file}|${b.m}|${cx}_${cy}`;
          if (A.slots.has(ck)) continue;
          const sx = cx * c - b.bx * B, sy = cy * c - b.by * B, w = Math.min(c, b.bm.width - sx), h = Math.min(c, b.bm.height - sy);
          if (w <= 0 || h <= 0) continue;
          const e = A.alloc(ck); if (!e) { b.i = list.length; break; }   // atlas full of cells drawn now: low-res stands in
          const k2 = 2 ** b.m, w2 = Math.ceil(w / k2), h2 = Math.ceil(h / k2);
          const cut = TF.bake(w2, h2, g => { if (b.m) g.imageSmoothingEnabled = true; g.drawImage(b.bm, sx, sy, w, h, 0, 0, w2, h2); });
          A.put(e, cut); e.w = w2; e.h = h2; if (cut.close) cut.close();
          made = true;
        }
        if (b.i >= list.length) { queue.shift(); if (b.bm.close) b.bm.close(); blocks.set(key, { state: "done", at: performance.now() }); }
      }
      if (queue.length || made) map.redraw();
    }
    loadLo();
    return {
      lost() { gen++; lo[0] = lo[1] = null; blocks.clear(); queue.length = 0; loading = 0; loadLo(); },
      free() {   // #19: drop every texture of this layer (the look that owns it went off)
        gen++; for (const P of lo) if (P) map.gl.deleteTexture(P.t); lo[0] = lo[1] = null;
        for (const b of blocks.values()) if (b.bm && b.bm.close) b.bm.close();
        blocks.clear(); queue.length = 0; loading = 0;
      },
      draw(R, opt) {
        const v = R.view, k = v.sDev, [x0, y0] = L.box;
        let m = 0; while (m < maxM && k * s * 2 ** (m + 1) <= 1.01) m++;
        // view in image px -> cell range -> visible cells (a range scan or the cell list, whichever is shorter)
        const ix0 = (v.mx0 - x0) / s, iy0 = (v.my0 - y0) / s, ix1 = ix0 + v.cw / k / s, iy1 = iy0 + v.ch / k / s;
        const ca = Math.max(0, Math.floor(ix0 / c)), cb = Math.floor(ix1 / c), cc = Math.max(0, Math.floor(iy0 / c)), cd = Math.floor(iy1 / c);
        if (cb < ca || cd < cc) return;
        let nv = 0;
        if ((cb - ca + 1) * (cd - cc + 1) < n) {
          for (let cy = cc; cy <= cd; cy++) for (let cx = ca; cx <= cb; cx++) { const i = on.get(cy * 65536 + cx); if (i !== undefined) vis[nv++] = i; }
        } else for (let i = 0; i < n; i++) { const [cx, cy] = V.cells[i]; if (cx >= ca && cx <= cb && cy >= cc && cy <= cd) vis[nv++] = i; }
        if (!nv) return;
        const put = (b, j, i, uv, u0, v0, u1, v1) => {   // quad j of buffer b: cell i's map rect + uv
          const o = j * 8, r = i * 4;
          b[o] = rect[r]; b[o + 1] = rect[r + 1]; b[o + 2] = rect[r + 2]; b[o + 3] = rect[r + 3];
          if (uv) { b[o + 4] = uv[r]; b[o + 5] = uv[r + 1]; b[o + 6] = uv[r + 2]; b[o + 7] = uv[r + 3]; }
          else { b[o + 4] = u0; b[o + 5] = v0; b[o + 6] = u1; b[o + 7] = v1; }
        };
        if (m >= 2) {
          const P = lo[m - 2] || lo[0];
          if (!P) return;
          for (let j = 0; j < nv; j++) put(loBuf, j, vis[j], P.uv);
          R.quads([[P.t, loBuf, nv]], opt);
          return;
        }
        const A = AT[m], now = performance.now();
        for (const g of out.values()) g.k = 0;
        let nl = 0;
        for (let j = 0; j < nv; j++) {
          const i = vis[j], e = A.get(keys[m][i]);
          if (e) {
            let g = out.get(e.pg.t); if (!g) out.set(e.pg.t, g = { b: new Float32Array(n * 8), k: 0 });
            put(g.b, g.k++, i, null, e.x / A.P, e.y / A.P, (e.x + e.w) / A.P, (e.y + e.h) / A.P);
            continue;
          }
          const [cx, cy] = V.cells[i], bx = Math.floor(cx / per), by = Math.floor(cy / per), bk = `${m}|${bx}_${by}`, b = blocks.get(bk);
          if (!b) { if (loading < 2) fetchBlock(m, bx, by); }
          else if (b.state === "done" && now - b.at > 1000) blocks.delete(bk);   // cells evicted (or no slot) since: fetch again
          if (lo[0]) put(loBuf, nl++, i, lo[0].uv);
        }
        uploads(map.moving ? 4 : 48);   // after the cells drawn now are marked: LRU never takes those (new cells show next frame)
        const groups = nl ? [[lo[0].t, loBuf, nl]] : [];
        for (const [t, g] of out) { if (g.k) groups.push([t, g.b, g.k]); else if (!AT.some(X => X.has(t))) out.delete(t); }
        R.quads(groups, opt);
      },
    };
  }

  // draw map-px layers {lv: pictures, box, scale, blend, alpha}: coarsest mip still >= 1 device px per px, soft edge
  // (#27: {vl: per-view layer} draws itself)
  function drawMap(R, list) {
    const k = R.view.sDev;
    for (const L of list) {
      // #19 sunset: the tower overlay is baked into the sunset tiles, so its live copy fades out (R.overlayHide = k)
      const al = (L.alpha ?? 1) * (L.overlay && R.overlayHide ? 1 - R.overlayHide : 1);
      if (al < 0.004) continue;
      if (L.vl) {
        const soft = L.blend === "soft-light", nt = L.tower && R.towerNight;   // #19 night: tower windows (quad shader mode 6)
        L.vl.draw(R, { fade: true, alpha: al * (soft ? 0.5 : 1), blend: soft ? null : L.blend, mode: nt ? 6 : 0, uni: nt ? R.towerNight : undefined });
        continue;
      }
      if (!L.lv) continue;
      const [x0, y0] = L.box, s = L.scale;
      let m = 0; while (m < L.lv.length - 1 && k * s * 2 ** (m + 1) <= 1.01) m++;
      const im = L.lv[m], f = s * 2 ** m;   // map px per mip px
      const soft = L.blend === "soft-light";
      // #19 night (web/time.js sets R.towerNight): tower px keep more light + lit windows (quad shader mode 6)
      const nt = L.tower && R.towerNight;
      R.image(im, [x0, y0, x0 + im.w * f, y0 + im.h * f], { fade: true, alpha: al * (soft ? 0.5 : 1), blend: soft ? null : L.blend,
        mode: nt ? 6 : 0, uni: nt ? R.towerNight : undefined });
    }
  }

  async function init(data, map, o) {
    const T = o.towers && data.towers_cfg[o.towers] ? o.towers : null;
    const Gd = o.golden && data.golden_cfg[o.golden] ? o.golden : null;
    // ?golden=sun: sun_cool_ (multiply) + sun_warm_ (soft-light) full-map layers instead of golden_ + grade
    const names = [...(T ? [`towers_${T}`] : []), ...(Gd ? [`sun_cool_${Gd}`, `sun_warm_${Gd}`, `golden_${Gd}`, `water_${Gd}`] : [])]
      .filter(n => data.layers[n]);
    // light on the hand-made sprites (only when this tower variant shows them): cool first, then warm
    const spr = T && Gd ? (data.towers_cfg[T].sprites || []).flatMap(k => [`spr_cool_${Gd}_${k}`, `spr_warm_${Gd}_${k}`]) : [];
    names.push(...spr.filter(n => data.layers[n]));
    // #27 (DECISIONS T38): layers with per-view files share two atlases (mip 0 / mip 1 cells); budgets: config viewer.render.gpu
    const GB = o.gpu || {}, cell = (Object.values(data.layers).find(L => L.view) || { view: { cell: 128 } }).view.cell, VP = GB.light_page_px || 1024;
    const AT = [Atlas(map, VP, cell, (GB.light_mb ?? 24) * 1048576, GB.idle_ms ?? 3000),
                Atlas(map, VP, cell / 2, (GB.light_mid_mb ?? 8) * 1048576, GB.idle_ms ?? 3000)];
    const loadAll = () => Promise.all(names.map(async n => {
      const L = data.layers[n];
      if (L.view) return { ...L, tower: n.startsWith("towers_"), overlay: n.startsWith("towers_"), vl: viewLayer(map, L, o, AT) };
      const im = await load(`${o.base}/${L.file}${o.q}`);
      return { ...L, tower: n.startsWith("towers_"), overlay: n.startsWith("towers_"), lv: await pictures(map, im, L.blocks) };
    }));
    let layers = await loadAll();
    map.onRestore(() => {
      AT.forEach(A => A.lost());
      layers.forEach(L => { L.lv = null; if (L.vl) L.vl.lost(); });
      loadAll().then(ls => { layers.splice(0, layers.length, ...ls); map.redraw(); });
    });
    // free cells off screen after idle_ms: checked once a second while any are held (wakes the map then)
    let trimAt = 0;
    if (layers.some(L => L.vl)) map.add({ z: 10.9, name: "light-free", draw() {},
      update(now) {
        if (!AT.some(A => A.slots.size)) return false;
        if (now - trimAt >= 1000) { trimAt = now; let held = false; for (const A of AT) held = A.trim(now) || held; if (!held) return false; }
        return trimAt + 1000;
      } });
    const GC = Gd ? data.golden_cfg[Gd] : null, W = map.W, H = map.H;

    // --- static: GL layers right after the map tiles ---------------------------------------------------------------
    const base = () => layers.filter(L => !L.sprite), onSpr = () => layers.filter(L => L.sprite);
    map.add({ z: 11, name: "light", draw(R) {
      AT.forEach(A => A.tick());
      drawMap(R, base());
      if (!(GC && GC.grade)) return;
      const v = R.view, cw = v.cw, ch = v.ch, gr = GC.grade;   // warm grade over the map (screen space: warmer towards the low sun, top left)
      R.fill([0, 0, W, H], rgba(gr.hex[0], gr.a), { mode: 2, c2: rgba(gr.hex[1], gr.a * 0.75), g: [cw, ch, 1 / (cw * cw + ch * ch), 0], blend: gr.blend, fade: true });
      if (GC.haze) { const hz = GC.haze; R.fill([0, 0, W, H], rgba(hz.hex, hz.a), { mode: 3, c2: rgba(hz.hex, 0), g: [0, 0, 1 / Math.hypot(cw, ch), 0], blend: hz.blend, fade: true }); }
    } });
    if (spr.length) map.add({ z: 13, name: "light-sprites", draw(R) { drawMap(R, onSpr()); } });
    map.redraw();

    // --- animated dots: aviation lights + twinkles ---------------------------------------------------------------
    const LT = data.light, TK = data.twinkle;
    const lights = T && data.towers_cfg[T].lights ? data.towers_cfg[T].pts || data.lights : [];
    const glow = T && data.towers_cfg[T].glow;
    const tw = Gd ? data.twinkles[Gd] || [] : [];
    if (!lights.length && !tw.length) return { layers, atlases: AT };
    const red = hex(LT.hex), gold = [hex("#fff2c4"), hex("#ffd36b")], dots = map.R.makeBatch();
    const lightsOn = () => lights.length > 0 && (!TF.towerLights || TF.towerLights());
    const blinkOn = now => (now % LT.period_ms) < LT.on_ms && lightsOn();
    map.add({ z: 25, name: "light-dots",
      // the map wakes this layer only when a dot changes: next blink edge / next twinkle tick
      update(now) {
        if (!tw.length && !lightsOn()) { if (dots.n) { dots.clear(); map.redraw(); } return false; }
        const key = `${blinkOn(now)}|${tw.length ? Math.floor(now / (1000 / TK.fps)) : 0}`;
        if (key !== this.key) { this.key = key; map.redraw(); }
        let next = Infinity;
        if (tw.length) next = (Math.floor(now / (1000 / TK.fps)) + 1) * (1000 / TK.fps);
        if (lightsOn()) { const ph = now % LT.period_ms; next = Math.min(next, now - ph + (ph < LT.on_ms ? LT.on_ms : LT.period_ms)); }
        return next;
      },
      draw(R, now) {
        dots.clear();
        const v = R.view, k = v.sDev, dpr = v.bs, cw = v.cw, ch = v.ch;
        const S = (css, mp) => Math.max(1, Math.round(Math.max(css * dpr, mp * k)));   // dot size in device px
        const X = mx => (mx - v.mx0) * k, Y = my => (my - v.my0) * k;
        if (tw.length) {
          const s = S(TK.css_px, TK.map_px), tick = Math.floor(now / (1000 / TK.fps));
          for (let i = 0; i < tw.length; i += 3) {
            const x = X(tw[i] + 0.5), y = Y(tw[i + 1] + 0.5);
            if (x < -4 || y < -4 || x > cw + 4 || y > ch + 4) continue;
            const ph = ((i * 2654435761) >>> 0) / 4294967296, t = ((tick / 9 + ph) % 1);
            if (t > TK.on_share) continue;
            const big = t < TK.on_share * 0.4, sz = tw[i + 2] ? s : s * (big ? 2 : 1);   // water: short horizontal flash
            dots.push(0, 0, Math.round(x - sz / 2), Math.round(y - s / 2), sz, s, 0, 0, 0, 1, [...gold[big ? 0 : 1], 255]);
          }
        }
        if (blinkOn(now)) {
          const s = S(LT.css_px, LT.map_px);
          for (const [mx, my] of lights) {
            const x = Math.round(X(mx + 0.5) - s / 2), y = Math.round(Y(my) - s);
            if (glow) dots.push(0, 0, x - s, y - s, 3 * s, 3 * s, 0, 0, 0, 1, [...red, 89]);
            dots.push(0, 0, x, y, s, s, 0, 0, 0, 1, [...red, 255]);
          }
        }
        R.sprites(dots, null, [0, 0, 1, 1]);
      } });
    return { layers, atlases: AT };
  }
  return { init, drawMap, mips, load, pictures, Atlas, viewLayer };
})();
