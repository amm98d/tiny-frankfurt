// #31 districts layer: Frankfurt's 46 Stadtteile as pixel borders over the whole city map (drawn or "coming soon").
// Data: tiles/<city>_ui/districts.json (pipeline/22_districts.py): unique border pieces + per Stadtteil its rings, label
// point, wash colour, facts (area from OSM, population from Wikidata); map px, delta-coded. Config: stadtteile.ui.
// Looks (?dlook=a|b|c, default ui.look): a = dashed border, b = solid border + light colour wash per Stadtteil,
// c = solid border + name chips (replace labels.js' quarter names while on), d = b + c (owner pick 2026-11-18; lighter wash
// on phones: ui.wash_alpha_phone; owner 2026-11-18: stronger, + inner band). Name style ?dname=1|2 (ui.name): 1 = letter-
// spaced capitals without a box, 2 = dark box with light text.
// Pixel look as web/lines.js: rasterised by hand on an integer art grid (1 art px = S whole device px, nearest), square
// brush, ink outline; the buffer is one texture drawn by the map's GL canvas in map px. Perf: zero cost while off or idle;
// a pan only moves the picture (and the chips layer, one CSS transform); drawn again only when the view holds still.
// Tap (layer on, not a landmark / line): the Stadtteil is highlighted + a small card (phone: bottom sheet).
"use strict";
window.TinyDistricts = (() => {
  const hex = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16));
  const px32 = (c, a = 255) => ((a << 24) | (c[2] << 16) | (c[1] << 8) | c[0]) >>> 0;
  const tr = s => window.TFL ? TFL.t(s) : s;
  const esc = t => String(t).replace(/[&<>"]/g, ch => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[ch]);
  const undelta = a => { const n = a.length >> 1, xs = new Float32Array(n), ys = new Float32Array(n); let x = 0, y = 0;
    for (let i = 0; i < n; i++) { x += a[2 * i]; y += a[2 * i + 1]; xs[i] = x; ys[i] = y; } return { n, xs, ys }; };
  const boxOf = c => { let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (let i = 0; i < c.n; i++) { const x = c.xs[i], y = c.ys[i]; if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y; } return [x0, y0, x1, y1]; };

  function init(data, map, opts = {}) {
    const U = data.ui, K = U.card;
    const look = /^[abcd]$/.test(opts.look || "") ? opts.look : U.look;
    const WASHED = look === "b" || look === "d", NAMED = look === "c" || look === "d";
    const NM = /^[12]$/.test(opts.name || "") ? +opts.name : +(U.name || 1);   // name style: 1 = caps without a box, 2 = dark box
    const INK = hex(U.ink), LINE = hex(U.line), HL = hex(U.hl), WASH = U.wash.map(hex);
    const edges = data.edges.map(e => { const c = undelta(e.p); c.box = boxOf(c); c.o = e.o; return c; });
    const ds = data.districts.map((d, i) => {
      const rings = d.r.map(undelta), box = rings.map(boxOf).reduce((a, b) => [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[2], b[2]), Math.max(a[3], b[3])]);
      return { ...d, i, rings, box };
    });

    // ---- DOM: wrap (fixed, clips) > layer (moved / scaled as one) > chips; card ----
    const wrap = document.createElement("div");
    wrap.id = "distw";
    wrap.style.cssText = "position:fixed;inset:0;overflow:hidden;pointer-events:none;z-index:2;display:none";
    const layer = document.createElement("div");
    layer.style.cssText = "position:absolute;left:0;top:0;transform-origin:0 0;will-change:transform";
    wrap.append(layer); document.body.appendChild(wrap);
    const card = document.createElement("div");
    card.id = "dcard"; card.hidden = true;
    document.body.appendChild(card);
    const F = { label: U.font }, CH = U.chip || {}, CP = U.caps || {}, ink = U.ink;
    const OUTL = `1px 0 ${ink}, -1px 0 ${ink}, 0 1px ${ink}, 0 -1px ${ink}, 1px 1px ${ink}, -1px -1px ${ink}, 1px -1px ${ink}, -1px 1px ${ink}, 2px 2px ${ink}`;
    const css = document.createElement("style");
    css.textContent = `
      #distw .dc { position: absolute; left: 0; top: 0; display: none; pointer-events: auto; cursor: pointer; white-space: nowrap; box-sizing: border-box;
        -webkit-tap-highlight-color: transparent; }
      /* name style 2: dark box, light text */
      #distw .dc.n2 { padding: ${CH.pad[1]}px ${CH.pad[0]}px ${CH.pad[1] + 1}px; background: ${ink}; color: ${U.line}; border: 2px solid ${ink}; box-shadow: 2px 2px 0 rgba(20,22,28,.45);
        font: 400 var(--dfs)/1 "${F.label || "Pixelify Sans"}", ui-monospace, monospace; }
      #distw .dc.n2.sel { background: ${U.hl}; border-color: ${U.hl}; }
      @media (hover: hover) { #distw .dc.n2:hover { color: var(--tf-hot, ${U.hl}); } }
      /* name style 1: big letter-spaced capitals, no box (like labels.js' quarter names) */
      #distw .dc.n1 { padding: 2px 3px; color: ${CP.colour || U.line}; text-transform: uppercase; letter-spacing: .12em; text-shadow: ${OUTL};
        font: 400 var(--dfs)/1 "${U.font_caps || "Silkscreen"}", ui-monospace, monospace; }
      #distw .dc.n1.sel { color: ${U.hl}; }
      @media (hover: hover) { #distw .dc.n1:hover { color: var(--tf-hot, ${U.hl}); } }
      #dcard { position: fixed; z-index: 6; box-sizing: border-box; padding: 9px 11px 10px; background: #f6f0df; color: ${U.ink}; border: 2px solid ${U.ink}; box-shadow: 3px 3px 0 ${U.ink};
        font: calc(14.5px * var(--tf-bs, 1))/calc(1.45 * var(--tf-lh, 1)) var(--tf-body, "${F.label || "Pixelify Sans"}", ui-monospace, monospace); }
      #dcard[hidden] { display: none; }
      #dcard h3 { margin: 0 22px 2px 0; font: 400 19px/1.2 "${F.label || "Pixelify Sans"}", ui-monospace, monospace; }
      #dcard .en { margin: 0 0 4px; color: #6b6a66; }
      #dcard .k { display: inline-block; margin: 0 4px 4px 0; padding: 1px 5px 2px; border: 2px solid ${U.ink}; font: 400 13px/1 "${F.label || "Pixelify Sans"}", ui-monospace, monospace; }
      #dcard .k.st { background: ${U.hl}; color: ${U.line}; }
      #dcard p { margin: 0 0 6px; }
      #dcard a { color: ${U.ink}; }
      #dcard small { display: block; color: #6b6a66; font-size: 11px; line-height: 1.3; }
      #dcard .arrow { position: absolute; pointer-events: none; shape-rendering: crispEdges; }
      html.ph #dcard .arrow { display: none; }
      #dcard .x { position: absolute; top: 4px; right: 6px; border: 0; background: none; color: ${U.ink}; font: 20px/1 "${F.label || "Pixelify Sans"}", monospace; cursor: pointer; padding: 2px 4px; }
    `;
    document.head.appendChild(css);
    const chips = NAMED ? ds.map(d => {
      const e = document.createElement("span");
      e.className = "dc n" + NM; e.textContent = d.n;
      e.onclick = ev => { ev.stopPropagation(); const r = e.getBoundingClientRect(); select(d, [(r.left + r.right) / 2, (r.top + r.bottom) / 2]); };
      layer.appendChild(e);
      return { d, e, w: 0, h: 0 };
    }) : [];
    let phone = null;
    function measure() {
      const p = !!(opts.isPhone && opts.isPhone());
      if (p === phone) return;
      phone = p;
      const Z = NM === 1 ? CP : CH;
      layer.style.setProperty("--dfs", (p ? Z.size_px_phone : Z.size_px) + "px");
      for (const c of chips) { c.e.style.display = "block"; c.w = c.e.offsetWidth; c.h = c.e.offsetHeight; c.e.style.display = "none"; }
    }

    const gl = map.gl;
    let tex = null, texW = 0, texH = 0;
    const pic = { w: 0, h: 0, pieces: [] };
    map.onRestore(() => { tex = null; texW = texH = 0; pic.pieces = []; if (on) raster(); });
    const view = () => { const s = map.s; return { s, mx: map.cx - map.vw / 2 / s, my: map.cy - map.vh / 2 / s, cw: map.vw, ch: map.vh }; };

    let on = false, R = null, buf = null, img = null, sel = null, tm = 0;
    const st = { ms: 0, n: 0, px: 0, segs: 0 };
    let rowX = [];   // per art row: x crossings (scanline fill), reused
    // paint the layer into buf (gw x gh art px; k art px per map px, map px (gx0, gy0) at the top left). lo = the whole-city
    // low-res copy: thin 1 px borders, no outline, no selection
    function paint(buf, gw, gh, k, gx0, gy0, lo) {
      const mx1 = gx0 + gw / k, my1 = gy0 + gh / k;
      const inView = b => !(b[2] < gx0 || b[0] > mx1 || b[3] < gy0 || b[1] > my1);
      // scanline fill (even-odd, pixel centres) of a Stadtteil's rings in one colour word
      const fill = (d, col) => {
        if (rowX.length < gh) rowX = Array.from({ length: gh }, (_, i) => rowX[i] || []);
        let r0 = gh, r1 = -1;
        for (const c of d.rings) for (let i = 0; i < c.n; i++) {
          const j = i + 1 < c.n ? i + 1 : 0;
          let xa = (c.xs[i] - gx0) * k, ya = (c.ys[i] - gy0) * k, xb = (c.xs[j] - gx0) * k, yb = (c.ys[j] - gy0) * k;
          if (ya === yb) continue;
          if (ya > yb) { let t = xa; xa = xb; xb = t; t = ya; ya = yb; yb = t; }
          const a = Math.max(0, Math.ceil(ya - 0.5)), b = Math.min(gh - 1, Math.ceil(yb - 0.5) - 1);
          const sl = (xb - xa) / (yb - ya);
          for (let y = a; y <= b; y++) rowX[y].push(xa + (y + 0.5 - ya) * sl);
          if (a < r0) r0 = a; if (b > r1) r1 = b;
        }
        for (let y = r0; y <= r1; y++) {
          const xs = rowX[y]; if (!xs.length) continue;
          xs.sort((p, q) => p - q);
          const row = y * gw;
          for (let i = 0; i + 1 < xs.length; i += 2) {
            const xa = Math.max(0, Math.ceil(xs[i] - 0.5)), xb = Math.min(gw, Math.ceil(xs[i + 1] - 0.5));
            for (let x = xa; x < xb; x++) buf[row + x] = col;
          }
          xs.length = 0;
        }
      };
      const ph = (Math.round(gx0 * k) + Math.round(gy0 * k)) & 1, ox = Math.round(gx0 * k), oy = Math.round(gy0 * k);
      let ONLY = 0;   // != 0: the brush writes only over px of this colour word (inner band: stays inside its Stadtteil)
      const stamp = (x, y, w, col) => {
        const ix = Math.round(x - w / 2), iy = Math.round(y - w / 2);
        const xa = Math.max(0, ix), xb = Math.min(gw, ix + w), ya = Math.max(0, iy), yb = Math.min(gh, iy + w);
        if (ONLY) { for (let yy = ya; yy < yb; yy++) { const row = yy * gw; for (let xx = xa; xx < xb; xx++) if (buf[row + xx] === ONLY) buf[row + xx] = col; } return; }
        for (let yy = ya; yy < yb; yy++) { const row = yy * gw; for (let xx = xa; xx < xb; xx++) buf[row + xx] = col; }
      };
      const dOn = U.dash[0], dP = U.dash[0] + U.dash[1];
      const seg = (x0, y0, x1, y1, w, col, dsh) => {   // clipped segment, square brush; dashes in step on the major axis
        let ta = 0, tb = 1;
        const dx = x1 - x0, dy = y1 - y0, m = w + 2;
        for (const [p, q] of [[-dx, x0 + m], [dx, gw + m - x0], [-dy, y0 + m], [dy, gh + m - y0]]) {
          if (p === 0) { if (q < 0) return; continue; }
          const r = q / p;
          if (p < 0) { if (r > tb) return; if (r > ta) ta = r; } else { if (r < ta) return; if (r < tb) tb = r; }
        }
        const n = Math.max(1, Math.ceil(Math.max(Math.abs(dx), Math.abs(dy)) * (tb - ta))), xm = Math.abs(dx) >= Math.abs(dy);
        for (let i = 0; i <= n; i++) {
          const t = ta + (tb - ta) * i / n, x = x0 + dx * t, y = y0 + dy * t;
          if (dsh) { const q = Math.floor(xm ? x + ox : y + oy); if (((q % dP) + dP) % dP >= dOn) continue; }
          stamp(x, y, w, col);
        }
      };
      const poly = (c, w, col, dsh, closed) => {
        const n = c.n; let px = (c.xs[0] - gx0) * k, py = (c.ys[0] - gy0) * k;
        for (let i = 1; i <= (closed ? n : n - 1); i++) {
          const j = i % n, x = (c.xs[j] - gx0) * k, y = (c.ys[j] - gy0) * k;
          if (Math.abs(x - px) + Math.abs(y - py) >= 0.5 || i === n - 1) { seg(px, py, x, y, w, col, dsh); px = x; py = y; st.segs++; }
        }
      };
      st.segs = 0;
      // 1. wash (look b), then the selected Stadtteil's fill
      // looks b / d: pastel fill per Stadtteil + a stronger band of its colour just inside its border (neighbours differ,
      // so the band brush only paints over its own fill)
      if (WASHED) {
        const wa = Math.round(255 * (phone ? U.wash_alpha_phone ?? U.wash_alpha : U.wash_alpha)), ba = Math.round(255 * (U.band_alpha ?? 0)), bw = lo ? 2 : 2 * (U.band_px || 0);
        const vis = ds.filter(d => inView(d.box));
        for (const d of vis) fill(d, px32(WASH[d.w % WASH.length], wa));
        if (bw && ba) for (const d of vis) { ONLY = px32(WASH[d.w % WASH.length], wa); for (const c of d.rings) poly(c, bw, px32(WASH[d.w % WASH.length], ba), false, true); }
        ONLY = 0;
      }
      if (!lo && sel && inView(sel.box)) fill(sel, px32(HL, Math.round(255 * U.hl_alpha)));
      // 2. borders: ink outline pass, then the light core (dashed in look a); city edge a bit wider
      const dash = look === "a" && !lo, OUT = px32(INK, Math.round(255 * U.outline_alpha)), CORE = px32(LINE);
      for (const pass of lo ? [1] : [0, 1]) for (const e of edges) {   // low-res: 1 px light core, no outline
        if (!inView(e.box)) continue;
        const w = lo ? 1 : (e.o ? U.width_outer : U.width) + (pass ? 0 : 2);
        poly(e, w, pass ? CORE : OUT, dash, false);
      }
      // 3. selected Stadtteil: its rings in the label red (solid)
      if (!lo && sel && inView(sel.box)) for (const c of sel.rings) { poly(c, U.width + 2, OUT, false, true); poly(c, U.width, px32(HL), false, true); }
    }
    function raster() {
      tm = 0;
      const v = view();
      if (!on || !v.cw) return;
      if (map.moving) { tm = setTimeout(raster, U.settle_ms ?? 120); return; }   // never mid-gesture (slow phones: frames > settle_ms apart)
      const t0 = performance.now();
      measure();
      const dpr = map.bs, S = Math.max(1, Math.round(dpr * U.px));
      const mgD = Math.round(U.margin_px * dpr), mg = mgD / dpr;
      const gw = Math.ceil((v.cw * dpr + 2 * mgD) / S), gh = Math.ceil((v.ch * dpr + 2 * mgD) / S);
      const k = v.s * dpr / S, gx0 = v.mx - mg / v.s, gy0 = v.my - mg / v.s;
      if (!img || img.w !== gw || img.h !== gh) { img = { w: gw, h: gh, data: new Uint8Array(gw * gh * 4) }; buf = new Uint32Array(img.data.buffer); } else buf.fill(0);
      paint(buf, gw, gh, k, gx0, gy0, false);
      if (!tex) tex = map.R.texture(null, gl.NEAREST, gw, gh, img.data);
      else { gl.bindTexture(gl.TEXTURE_2D, tex);
        if (texW === gw && texH === gh) gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, gw, gh, gl.RGBA, gl.UNSIGNED_BYTE, img.data);
        else gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gw, gh, 0, gl.RGBA, gl.UNSIGNED_BYTE, img.data); }
      texW = gw; texH = gh; pic.w = gw; pic.h = gh; pic.pieces = [{ t: tex, x: 0, y: 0, w: gw, h: gh }];
      map.redraw();
      R = { s: v.s, mx: v.mx, my: v.my, cw: v.cw, ch: v.ch, gx0, gy0, k, gw, gh };
      if (NAMED) placeChips(v);
      follow();
      st.ms = performance.now() - t0; st.n++; st.px = gw * gh;
    }
    // look c: name chips at each Stadtteil's label point (biggest first), never over UI boxes, landmark labels or each other
    const OFFS = [[0, 0], [0, -1.4], [0, 1.4], [-0.7, 0], [0.7, 0], [0, -2.8], [0, 2.8], [-0.7, -1.4], [0.7, 1.4]];
    function placeChips(v) {
      const ui = ["title", "prog", "tools", "lwrap", "dice", "zoom", "credits", "card", "linecard", "dcard", "langSw", "lstack"].map(i => document.getElementById(i))
        .filter(e => e && !e.hidden && e.offsetWidth).map(e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; });
      if (window.tinyLabels) for (const it of tinyLabels.items) if (it.shown && it.l.k !== "d") ui.push([it.x, it.y, it.x + it.w, it.y + it.h]);
      const boxes = [], pad = 3;
      const free = (x0, y0, x1, y1) => {
        if (x0 < 4 || y0 < 4 || x1 > v.cw - 4 || y1 > v.ch - 4) return false;
        for (const b of ui) if (x0 < b[2] + pad && b[0] < x1 + pad && y0 < b[3] + pad && b[1] < y1 + pad) return false;
        for (const b of boxes) if (x0 < b[2] + pad && b[0] < x1 + pad && y0 < b[3] + pad && b[1] < y1 + pad) return false;
        return true;
      };
      const order = sel ? [chips.find(c => c.d === sel), ...chips.filter(c => c.d !== sel)] : chips;
      for (const c of order) {
        // the label point, else a little above / below / beside it (dense landmark labels in the centre on phones)
        const x = (c.d.c[0] - v.mx) * v.s, y = (c.d.c[1] - v.my) * v.s;
        let ok = false;
        for (const [dx, dy] of OFFS) {
          const x0 = Math.round(x - c.w / 2 + dx * c.w), y0 = Math.round(y - c.h / 2 + dy * c.h);
          if (free(x0, y0, x0 + c.w, y0 + c.h)) { ok = true; boxes.push([x0, y0, x0 + c.w, y0 + c.h]); c.e.style.transform = `translate(${x0}px,${y0}px)`; break; }
        }
        c.e.style.display = ok ? "block" : "none";
        c.e.classList.toggle("sel", c.d === sel);
      }
    }
    function follow() {
      const v = view();
      if (!R) return;
      const f = v.s / R.s, dpr = window.devicePixelRatio || 1;
      let dx = (R.mx - v.mx) * v.s, dy = (R.my - v.my) * v.s;
      if (Math.abs(f - 1) < 1e-6) { dx = Math.round(dx * dpr) / dpr; dy = Math.round(dy * dpr) / dpr; layer.style.transform = `translate(${dx}px,${dy}px)`; }
      else layer.style.transform = `translate(${dx}px,${dy}px) scale(${f})`;
      const out = Math.abs(f - 1) > 1e-6 || Math.abs(dx) > U.margin_px / 2 || Math.abs(dy) > U.margin_px / 2 || v.cw !== R.cw || v.ch !== R.ch;
      clearTimeout(tm); tm = out ? setTimeout(raster, U.settle_ms ?? 120) : 0;
    }
    map.on("change", () => { if (on) { follow(); if (sel) placeCard(); } });
    // ---- zoom-out / pan fill-in (owner bug 2026-11-18: newly revealed map had no colours until the redraw at rest): a
    // whole-city low-res copy (opts.loPx on its long side, NEAREST), painted once when the layer is switched on, freed when
    // off. Drawn every frame with the map, but only OUTSIDE the sharp picture's screen rect (4 scissor bands), so the two
    // never double the tint; the sharp picture is drawn on top as before.
    const CB = ds.reduce((a, d) => [Math.min(a[0], d.box[0]), Math.min(a[1], d.box[1]), Math.max(a[2], d.box[2]), Math.max(a[3], d.box[3])], [Infinity, Infinity, -Infinity, -Infinity]);
    let lo = null, loTm = 0;
    const loSt = { ms: 0, w: 0, h: 0, mb: 0 };
    function makeLo() {
      loTm = 0;
      if (lo || !on || opts.loPx < 0) return;   // ?dlo=0 (QA): no low-res copy
      const t0 = performance.now(), pad = 64;
      const x0 = CB[0] - pad, y0 = CB[1] - pad, bw = CB[2] - CB[0] + 2 * pad, bh = CB[3] - CB[1] + 2 * pad;
      const M = Math.min(gl.getParameter(gl.MAX_TEXTURE_SIZE) || 4096, opts.loPx || 2048), k = M / Math.max(bw, bh);
      const w = Math.ceil(bw * k), h = Math.ceil(bh * k), data = new Uint8Array(w * h * 4);
      paint(new Uint32Array(data.buffer), w, h, k, x0, y0, true);
      const t = map.R.texture(null, gl.NEAREST, w, h, data);
      lo = { pic: { w, h, pieces: [{ t, x: 0, y: 0, w, h }] }, box: [x0, y0, x0 + w / k, y0 + h / k] };
      Object.assign(loSt, { ms: performance.now() - t0, w, h, mb: +(w * h * 4 / 1048576).toFixed(1) });
      map.redraw();
    }
    function freeLo() { clearTimeout(loTm); loTm = 0; if (lo) { gl.deleteTexture(lo.pic.pieces[0].t); lo = null; } }
    map.onRestore(() => { lo = null; if (on) loTm = setTimeout(makeLo, 50); });
    map.add({ z: 33, name: "districts", draw(Rr) {   // above life / light (<= 30), under the transit lines (35)
      if (!on) return;
      const sharp = R && pic.pieces.length, v = Rr.view;
      if (lo) {
        if (!sharp) Rr.image(lo.pic, lo.box);
        else {   // device px rect of the sharp picture; lo only in the 4 bands around it (GL scissor: y from the bottom)
          const W = v.cw, H = v.ch, X = mx => Math.round((mx - v.mx0) * v.sDev), Y = my => Math.round((my - v.my0) * v.sDev);
          const a = Math.max(0, Math.min(W, X(R.gx0))), b = Math.max(0, Math.min(H, Y(R.gy0))), c = Math.max(0, Math.min(W, X(R.gx0 + R.gw / R.k))), d = Math.max(0, Math.min(H, Y(R.gy0 + R.gh / R.k)));
          const bands = [[0, 0, W, b], [0, d, W, H], [0, b, a, d], [c, b, W, d]];
          gl.enable(gl.SCISSOR_TEST);
          for (const [x0, y0, x1, y1] of bands) if (x1 > x0 && y1 > y0) { gl.scissor(x0, H - y1, x1 - x0, y1 - y0); Rr.image(lo.pic, lo.box); }
          gl.disable(gl.SCISSOR_TEST);
        }
      }
      if (sharp) Rr.image(pic, [R.gx0, R.gy0, R.gx0 + R.gw / R.k, R.gy0 + R.gh / R.k], { snap: Math.abs(map.s / R.s - 1) < 1e-6 });
    } });
    addEventListener("resize", () => { phone = null; if (on) { clearTimeout(tm); tm = setTimeout(raster, 60); } });

    // ---- hit test: point in the Stadtteil's rings (even-odd), map px ----
    function hit(mx, my) {
      for (const d of ds) {
        const b = d.box; if (mx < b[0] || mx > b[2] || my < b[1] || my > b[3]) continue;
        let inside = false;
        for (const c of d.rings) for (let i = 0, j = c.n - 1; i < c.n; j = i++) {
          const yi = c.ys[i], yj = c.ys[j];
          if ((yi > my) !== (yj > my) && mx < (c.xs[j] - c.xs[i]) * (my - yi) / (yj - yi) + c.xs[i]) inside = !inside;
        }
        if (inside) return d;
      }
      return null;
    }

    // ---- card ----
    const nf = n => n.toLocaleString(window.TFL && TFL.lang === "de" ? "de-DE" : "en-GB");
    function cardHtml(d) {
      const de = window.TFL && TFL.lang === "de", km = d.km2.toLocaleString(de ? "de-DE" : "en-GB", { maximumFractionDigits: 1 });
      const fx = [`${esc(tr(K.area))} ${km} km²`];
      if (d.pop) fx.push(`${esc(tr(K.pop))} ${nf(d.pop)}${d.pop_date ? ` (${d.pop_date.slice(0, 4)})` : ""}`);
      const wt = de ? d.dewiki : d.enwiki || d.dewiki, wb = de || !d.enwiki ? "https://de.wikipedia.org/wiki/" : "https://en.wikipedia.org/wiki/";
      return `<button class="x" aria-label="${esc(tr(K.close))}" title="${esc(tr(K.close))}">×</button><h3>${esc(d.n)}</h3>`
        + (d.en && !de ? `<p class="en">${esc(d.en)}</p>` : "")
        + `<p><span class="k st">${esc(tr(K.title))}</span>${d.ob && d.ob !== d.n ? `<span class="k">${esc(tr(K.ob))} ${esc(d.ob)}</span>` : d.ob ? `<span class="k">= ${esc(tr(K.ob))}</span>` : ""}</p>`
        + `<p>${fx.join(" · ")}${wt ? ` · <a href="${wb}${encodeURIComponent(wt.replace(/ /g, "_"))}" target="_blank" rel="noopener">${esc(K.wiki)} ↗</a>` : ""}</p>`
        + `<small>${esc(tr(K.src))}</small>`;
    }
    // ---- card place: desktop = beside the click point like the landmark card (labels.js placeCard): right if it fits,
    // else left, top tip_dy_px above the point, pixel arrow at the point; candidates above / below; least overlap with the
    // screen edge, UI boxes and the point; always fully on screen; follows the map (anchor in map px). Phone: bottom sheet.
    const LY = opts.layout || {}, PK = LY.card || {}, AP = PK.arrow_px ?? 2, PAPER = "#f6f0df";
    const area = (a, b) => Math.max(0, Math.min(a[2], b[2]) - Math.max(a[0], b[0])) * Math.max(0, Math.min(a[3], b[3]) - Math.max(a[1], b[1]));
    const arrowSvg = right => {
      let p = "";
      for (let c = 0; c <= 7; c++) for (let y = 0; y < 13; y++) {
        const d = Math.abs(y - 6); if (d > c) continue;
        p += `<rect x="${right ? c : 7 - c}" y="${y}" width="1" height="1" fill="${c < 7 && d === c ? U.ink : PAPER}"/>`;
      }
      return `<svg class="arrow" width="${8 * AP}" height="${13 * AP}" viewBox="0 0 8 13" style="${right ? "left" : "right"}:${-8 * AP}px">${p}</svg>`;
    };
    let anchor = null, arrowSide = null;   // anchor = map px of the click
    function placeCard() {
      if (card.hidden || !sel || !anchor) return;
      if (opts.isPhone && opts.isPhone()) {
        if (card.style.top) { card.querySelector(".arrow")?.remove(); arrowSide = null; for (const k of ["left", "top", "bottom", "width"]) card.style[k] = ""; }
        return;
      }
      card.style.width = (PK.w_px ?? 300) + "px"; card.style.bottom = "auto";
      const E = PK.edge_px ?? 10, G = PK.gap_px ?? 18, W = card.offsetWidth, h = card.offsetHeight, vw = innerWidth, vh = innerHeight;
      const [ax, ay] = map.toScreen(anchor[0], anchor[1]), r = [ax - 4, ay - 4, ax + 4, ay + 4];
      const ui = ["title", "prog", "ctrl", "credits", "langSw", "lstack", "hslider"].map(i => document.getElementById(i))
        .filter(e => e && !e.hidden && e.offsetWidth).map(e => { const b = e.getBoundingClientRect(); return [b.left, b.top, b.right, b.bottom]; });
      const clampY = y => Math.round(Math.max(E, Math.min(vh - h - E, y))), clampX = x => Math.round(Math.max(E, Math.min(vw - W - E, x)));
      const top0 = clampY(ay - (PK.tip_dy_px ?? 30));
      const pref = r[2] + G + W <= vw - E || r[0] - G - W < E;
      const cands = [];
      for (const right of [pref, !pref]) {
        const x = right ? r[2] + G : r[0] - G - W, tops = [top0];
        for (const b of ui) if (b[0] < x + W && x < b[2]) tops.push(clampY(b[1] - G / 2 - h), clampY(b[3] + G / 2));
        for (const t of tops) { const a = ay - t - 13 * AP / 2, beside = a >= 2 && a <= h - 13 * AP - 2;
          cands.push({ x, top: t, side: right, pen: (right === pref ? 0 : 1) + (beside ? 0 : 3) + Math.abs(t - top0) * 0.01 }); }
      }
      for (const t of [r[3] + G, r[1] - G - h]) cands.push({ x: clampX(ax - W / 2), top: Math.round(t), side: null, pen: 40 });
      let best = null;
      for (const c of cands) {
        const q = [c.x, c.top, c.x + W, c.top + h];
        let cost = (W * h - area(q, [E, E, vw - E, vh - E])) * 10 + area(q, r) * 5 + c.pen * 100;
        for (const b of ui) cost += area(q, b);
        if (!best || cost < best.cost) best = { ...c, cost };
      }
      const x = clampX(best.x), top = clampY(best.top);
      card.style.left = x + "px"; card.style.top = top + "px";
      const a = Math.round(ay - top - 13 * AP / 2), show = best.side !== null && x === Math.round(best.x) && a >= 2 && a <= h - 13 * AP - 2;
      const side = show ? (best.side ? "r" : "l") : "";
      if (side !== arrowSide) { card.querySelector(".arrow")?.remove(); if (show) card.insertAdjacentHTML("beforeend", arrowSvg(best.side)); arrowSide = side; }
      if (show) card.querySelector(".arrow").style.top = a - 2 + "px";
    }
    addEventListener("resize", () => { if (sel) placeCard(); });
    function select(d, at) {   // at = screen CSS px of the tap / click (card anchor)
      if (sel === d) return;
      sel = d;
      anchor = d ? (at ? map.toMap(at[0], at[1]) : [d.c[0], d.c[1]]) : null;
      const lc = document.querySelector("#card:not([hidden]) .x, #linecard:not([hidden]) .x");   // one card at a time
      if (lc) lc.click();
      if (d) {
        card.innerHTML = cardHtml(d);
        card.querySelector(".x").onclick = () => select(null);
        if (TF.cancelHide) TF.cancelHide(card);
        card.hidden = false; arrowSide = null;
        placeCard();
        if (TF.track) TF.track("district", { name: d.n });
      } else if (!card.hidden) {
        if (TF.hideSheet) TF.hideSheet(card, () => { card.hidden = true; if (window.tinyLabels) tinyLabels.uiChanged(); }); else card.hidden = true;
      }
      if (window.tinyLabels) tinyLabels.uiChanged();
      if (on) { clearTimeout(tm); raster(); }
    }
    map.on("click", e => {
      if (!on || !e.quick) return;
      const L = window.tinyLines;   // transit lines / stations keep priority (landmark chips are DOM: they never get here)
      if (L && L.on && (L.hitStation(e.x, e.y, 12) || L.hit(e.x, e.y, 10))) return select(null);
      const [mx, my] = map.toMap(e.x, e.y), d = hit(mx, my);
      select(d && d !== sel ? d : null, [e.x, e.y]);
    });
    addEventListener("keydown", e => { if (e.key === "Escape" && sel) select(null); });
    document.addEventListener("click", e => { if (sel && e.target.closest && e.target.closest("#labels .lm")) select(null); }, true);
    if (window.TFL) TFL.on(() => { if (sel && !card.hidden) { card.innerHTML = cardHtml(sel); card.querySelector(".x").onclick = () => select(null); arrowSide = null; placeCard(); } });
    if (document.fonts) Promise.all([document.fonts.load(`12px "${F.label || "Pixelify Sans"}"`), document.fonts.load(`16px "${U.font_caps || "Silkscreen"}"`)]).catch(() => 0).then(() => { phone = null; if (on && NAMED) raster(); });

    function set(v) {
      on = v;
      wrap.style.display = on ? "" : "none";
      clearTimeout(tm); tm = 0;
      if (opts.quarters) opts.quarters(!(on && NAMED));   // looks c / d: our chips replace labels.js' quarter names
      if (on) { raster(); if (!lo && !loTm) loTm = setTimeout(makeLo, 30); } else { select(null); R = null; freeLo(); }
      map.redraw();
    }
    return { set, get on() { return on; }, loStats: loSt, look, nameStyle: NM, raster, stats: st, districts: ds, hit, select: (i, at) => select(typeof i === "number" ? ds[i] : i, at),
      byName: n => ds.find(d => d.n === n) };
  }
  return { init };
})();
