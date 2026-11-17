// #14 transit lines overlay: U-Bahn, S-Bahn and tram lines in their colours, stations, line badges.
// Data: tiles/<district>_ui/lines.json (pipeline/14_lines.py): polylines in map (mosaic) px; per vertex a flag (0 seen,
// 1 behind a building, 2 tunnel) and a side-by-side slot (lines sharing a corridor sit next to each other; the offset is
// in screen px, so bundles stay readable at every zoom). Config: lines.ui (copied into lines.json).
// Pixel look: lines are rasterised by hand into a pixel buffer on an integer art grid (1 art px = S whole device px,
// shown x S with nearest scaling): no anti-aliasing, square brushes, ink outline. #27: the buffer is a texture drawn by
// the map's one GL canvas (web/map.js) in map px, so it moves with the map; badges are DOM chips (crisp browser text)
// in a layer moved by one CSS transform.
// #18e: S-Bahn lines sharing a corridor come as one band (line with trunk: true; per vertex g -> data.groups = its S
// lines); per-mode widths (thin trams); dashes / checker only if the config asks. Hover (mouse) / tap on a line = small
// tip with the line (ref · from – to) or all lines on that track; those are highlighted, the others dimmed. Station tap =
// card. Hit test: grid of segments in map px (built once), only cells near the pointer are checked.
// Buses (mode B): one quiet colour (chip colour in the tip: l.chip), thin, softer outline, drawn under rail, no badges,
// shown only from ui.min_zoom_mode.B x the default zoom (zoomed in); buses sharing a street = one bus band (trunk, like the S band).
// Perf: zero cost while idle / off. The layer covers the screen + ui.margin_px; a pan only moves it (one CSS transform), a
// zoom scales the old picture; it is drawn again only when the view holds still (and the zoom changed / the view left it)
// or the highlighted set changes.
"use strict";
window.TinyLines = (() => {
  const hex = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16));
  const px32 = (c, a = 255) => ((a << 24) | (c[2] << 16) | (c[1] << 8) | c[0]) >>> 0;   // ImageData word (little endian)
  const lum = c => (0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]) / 255;

  function init(data, map, opts = {}) {
    const U = data.ui, C = U.colours, W = data.size[0], H = data.size[1];
    const INK = hex(U.outline);
    const BG = U.badge, ST = U.station, TIP = U.tip || {};
    const DIM = Math.round(255 * (TIP.dim_alpha ?? 0.3));
    // ---- data: chains with vertex normals (map px, left of the line's own direction; mitred, capped) ----
    const lines = data.lines.map((l, li) => {
      const col = hex(l.colour);
      const chains = l.chains.map(c => {
        const n = c.f.length, xs = new Float32Array(n), ys = new Float32Array(n), nx = new Float32Array(n), ny = new Float32Array(n);
        let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
        for (let i = 0; i < n; i++) {
          xs[i] = c.p[2 * i]; ys[i] = c.p[2 * i + 1];
          x0 = Math.min(x0, xs[i]); x1 = Math.max(x1, xs[i]); y0 = Math.min(y0, ys[i]); y1 = Math.max(y1, ys[i]);
        }
        const sn = (i, o) => { const dx = xs[i + 1] - xs[i], dy = ys[i + 1] - ys[i], m = Math.hypot(dx, dy) || 1; o[0] = dy / m; o[1] = -dx / m; return o; };
        const a = [0, 0], b = [0, 0];
        for (let i = 0; i < n; i++) {
          if (i === 0) sn(0, a); else if (i === n - 1) sn(n - 2, a);
          else { sn(i - 1, a); sn(i, b); const mx = a[0] + b[0], my = a[1] + b[1], m = Math.hypot(mx, my);
            if (m > 1e-6) { const d = Math.max(0.5, (mx * b[0] + my * b[1]) / m); a[0] = mx / m / d; a[1] = my / m / d; } else { a[0] = b[0]; a[1] = b[1]; } }
          nx[i] = a[0]; ny[i] = a[1];
        }
        return { n, xs, ys, nx, ny, f: Uint8Array.from(c.f), o: Int8Array.from(c.o), g: c.g ? Uint16Array.from(c.g) : null, box: [x0, y0, x1, y1] };
      });
      const chipC = l.chip || l.colour;
      return { ...l, li, col, chains, chipC, dark: lum(hex(chipC)) < 0.6, ws: 1, wt: 1, c32: 0, o32: 0 };
    });
    const MINS = U.min_scale_mode || {}, MINZ = U.min_zoom_mode || {}, OA = U.outline_alpha_mode || {}, FIRST = new Set(U.draw_first || []), NOBADGE = new Set(U.badge_skip_modes || []);
    // mode visible at this zoom: s = CSS px per map px, hs = s of the default (home) view (min_zoom_mode: x hs, same on every screen)
    const shown = (l, s, hs) => !(s < (MINS[l.mode] ?? 0)) && !(s < (MINZ[l.mode] ?? 0) * hs);
    const drawn = lines.filter(l => FIRST.has(l.mode)).concat(lines.filter(l => !FIRST.has(l.mode)));   // draw order
    const groups = data.groups || [[]];
    const byRef = new Map(lines.filter(l => !l.trunk).map(l => [l.ref, l]));
    const trunks = lines.filter(l => l.trunk);
    // ---- hit grid: segments by map px cell (unoffset centreline), flat [line, chain, segment] triples ----
    const GC = TIP.grid_px || 96, GW = Math.ceil(W / GC) + 4, grid = new Map();
    let maxO = 0;   // biggest |slot| (half spacings): widens the search by the screen offset
    lines.forEach((l, li) => l.chains.forEach((c, ci) => { for (let i = 0; i < c.n - 1; i++) {
      maxO = Math.max(maxO, Math.abs(c.o[i]));
      const a0 = Math.floor(Math.min(c.xs[i], c.xs[i + 1]) / GC), a1 = Math.floor(Math.max(c.xs[i], c.xs[i + 1]) / GC);
      const b0 = Math.floor(Math.min(c.ys[i], c.ys[i + 1]) / GC), b1 = Math.floor(Math.max(c.ys[i], c.ys[i + 1]) / GC);
      for (let a = a0; a <= a1; a++) for (let b = b0; b <= b1; b++) {
        const key = (b + 2) * GW + a + 2; let e = grid.get(key); if (!e) grid.set(key, e = []); e.push(li, ci, i);
      } } }));
    // stations: for each of its lines the nearest point on that line (chain, segment, t) -> drawn as a pill across the
    // bundle; an S line's stop may lie on the band (its own parts are elsewhere)
    const stations = data.stations.map(s => {
      const at = [], seen = new Set();
      for (const ref of s.l) {
        const own = byRef.get(ref); if (!own) continue;
        let best = null, bd = 80 * 80;   // map px
        for (const l of [own, ...trunks.filter(t => t.mode === own.mode)]) l.chains.forEach((c, ci) => { for (let i = 0; i < c.n - 1; i++) {
          const ax = c.xs[i], ay = c.ys[i], dx = c.xs[i + 1] - ax, dy = c.ys[i + 1] - ay, L2 = dx * dx + dy * dy || 1;
          const t = Math.max(0, Math.min(1, ((s.x - ax) * dx + (s.y - ay) * dy) / L2)), ex = ax + t * dx - s.x, ey = ay + t * dy - s.y, d = ex * ex + ey * ey;
          if (d < bd) { bd = d; best = [l, ci, i, t]; } } });
        const k = best && best[0].li + ":" + best[1] + ":" + best[2];
        if (best && !seen.has(k)) { seen.add(k); at.push(best); }
      }
      return { ...s, at };
    });

    // ---- DOM: wrap (fixed, clips) > layer (moved / scaled as one) > badges; station card; line tip. Lines: GL texture ----
    const wrap = document.createElement("div");
    wrap.id = "linesw";
    wrap.style.cssText = "position:fixed;inset:0;overflow:hidden;pointer-events:none;z-index:3;display:none";
    const layer = document.createElement("div");
    layer.style.cssText = "position:absolute;left:0;top:0;transform-origin:0 0;will-change:transform";
    const bl = document.createElement("div");
    bl.style.cssText = "position:absolute;left:0;top:0";
    layer.append(bl); wrap.append(layer); document.body.appendChild(wrap);
    const gl = map.gl;
    let tex = null, texW = 0, texH = 0;
    const pic = { w: 0, h: 0, pieces: [] };
    map.onRestore(() => { tex = null; texW = texH = 0; pic.pieces = []; if (on) raster(); });
    const card = document.createElement("div");
    card.id = "linecard"; card.hidden = true;
    document.body.appendChild(card);
    const tip = document.createElement("div");
    tip.id = "linetip"; tip.hidden = true;
    document.body.appendChild(tip);
    const css = document.createElement("style");
    css.textContent = `
      #linesw .bd { position: absolute; left: 0; top: 0; pointer-events: auto; cursor: pointer; white-space: nowrap; box-sizing: border-box;
        border: 2px solid ${C.ink}; box-shadow: 1px 1px 0 rgba(20,22,28,.55); font: 400 var(--lfs)/1 "${BG.font}", ui-monospace, monospace;
        padding: ${BG.pad[1]}px ${BG.pad[0]}px; -webkit-tap-highlight-color: transparent; }
      #linecard { position: fixed; z-index: 6;   /* placed by index.html (#18: desktop above the about box, phone bottom sheet) */
        box-sizing: border-box; padding: 9px 11px 10px; background: ${C.paper}; color: ${C.ink}; border: 2px solid ${C.ink}; box-shadow: 3px 3px 0 ${C.ink};
        font: calc(14.5px * var(--tf-bs, 1))/calc(1.45 * var(--tf-lh, 1)) var(--tf-body, "${data.ui.fonts.label}", ui-monospace, monospace); }
      #linecard[hidden], #linetip[hidden] { display: none; }
      #linecard h3 { margin: 0 22px 4px 0; font: 400 19px/1.2 "${data.ui.fonts.label}", ui-monospace, monospace; }
      #linecard p { margin: 0; }
      #linecard .ch, #linetip .ch { display: inline-block; margin: 0 4px 3px 0; padding: 1px 4px 2px; border: 2px solid ${C.ink}; font: 400 13px/1 "${BG.font}", ui-monospace, monospace; vertical-align: 1px; }
      #linecard .x { position: absolute; top: 4px; right: 6px; border: 0; background: none; color: ${C.ink}; font: 20px/1 "${data.ui.fonts.label}", monospace; cursor: pointer; padding: 2px 4px;
        transition: background-color var(--tf-fade), color var(--tf-fade); }
      @media (hover: hover) { #linecard .x:hover { color: var(--tf-hot); } }   /* #18 press feedback: see labels.js #card */
      #linecard .x.fl { transition: none; background: var(--tf-hot); color: var(--tf-hot-text); }
      #linetip { position: fixed; left: 0; top: 0; z-index: 5; pointer-events: none; max-width: min(340px, calc(100vw - 16px)); box-sizing: border-box;
        padding: 2px 6px 3px; background: ${C.paper}; color: ${C.ink}; border: 2px solid ${C.ink}; box-shadow: 2px 2px 0 rgba(20,22,28,.55);
        font: 400 var(--lfs, 14px)/1.3 "${data.ui.fonts.label}", ui-monospace, monospace; }
      #linetip .ch { margin: 1px 3px 1px 0; padding: 1px 3px; font-size: calc(var(--lfs, 14px) - 2px); }
    `;
    document.head.appendChild(css);
    const chipCss = l => `background:${l.chipC};color:${l.dark ? "#fff" : C.ink}`;
    const badges = lines.map(l => {   // one pooled badge element per possible badge (max_zoomed per line)
      const els = [];
      for (let j = 0; j < BG.max_zoomed; j++) {
        const e = document.createElement("span");
        e.className = "bd"; e.textContent = l.ref; e.style.cssText = chipCss(l) + ";display:none";
        const at = () => { const r = e.getBoundingClientRect(), o = map.el.getBoundingClientRect(); return [(r.left + r.right) / 2 - o.left, r.top - o.top]; };
        e.onclick = ev => { ev.stopPropagation(); pin(badgeHit(l), ...at()); TF.track("line", { ref: l.ref }); };   // #10
        e.onmouseenter = () => { if (!pinned) showTip(badgeHit(l), ...at(), false); };
        e.onmouseleave = () => { if (!pinned) clearTip(); };
        bl.appendChild(e); els.push(e);
      }
      return { l, els, w: 0, h: 0 };
    });
    let phone = null;
    function measure() {
      const p = innerWidth < (opts.phonePx || 600);
      if (p === phone) return;
      phone = p;
      const fs = (p ? BG.size_px_phone : BG.size_px) + "px";
      bl.style.setProperty("--lfs", fs); tip.style.setProperty("--lfs", fs);
      for (const b of badges) { const e = b.els[0]; e.style.display = "block"; b.w = e.offsetWidth; b.h = e.offsetHeight; e.style.display = "none"; }
    }

    // ---- view <-> map px ----
    function view() {   // s = CSS px per map px, hs = the home view's s, (mx, my) = map px at the screen's top left
      const s = map.s;
      return { s, hs: map.homeS(), mx: map.cx - map.vw / 2 / s, my: map.cy - map.vh / 2 / s, cw: map.vw, ch: map.vh };
    }

    // ---- raster ----
    let on = false, R = null, buf = null, img = null, hl = null, tm = 0;   // hl: Set of highlighted lines (others dimmed)
    const st = { ms: 0, n: 0, px: 0 };
    function raster() {
      tm = 0;
      const v = view();
      if (!on || !v || !v.cw) return;
      const t0 = performance.now();
      measure();
      // zoomed far out (phones at the default view): finer art px, thinner lines, no gaps, small stations (ui.thin)
      const thin = U.thin && v.s < U.thin.below_scale, Z = thin ? { ...U, ...U.thin } : U;
      const dpr = map.bs, S = Math.max(1, Math.round(dpr * Z.px));
      const mgD = Math.round(U.margin_px * dpr), mg = mgD / dpr;   // margin, whole device px
      const gw = Math.ceil((v.cw * dpr + 2 * mgD) / S), gh = Math.ceil((v.ch * dpr + 2 * mgD) / S);
      const k = v.s * dpr / S;   // art px per map px
      const gx0 = v.mx - mg / v.s, gy0 = v.my - mg / v.s;   // map px at the canvas' top left
      if (!img || img.w !== gw || img.h !== gh) { img = { w: gw, h: gh, data: new Uint8Array(gw * gh * 4) }; buf = new Uint32Array(img.data.buffer); } else buf.fill(0);
      const ph = (Math.round(gx0 * k) + Math.round(gy0 * k)) & 1, ox = Math.round(gx0 * k), oy = Math.round(gy0 * k);
      const w0 = Z.width, wt = Z.width_tunnel, sp0 = w0 + (Z.gap ?? 1), spT = wt + (Z.gap_tunnel ?? 0);
      const dash = Array.isArray(U.dash), dOn = dash ? U.dash[0] : 0, dP = dash ? U.dash[0] + U.dash[1] : 1, checker = U.hidden === "checker";
      const WM = Z.width_mode || {};
      for (const l of lines) {   // per line: widths (S band / mode / default), colour + outline words (dimmed when others are highlighted)
        l.ws = l.trunk && !(l.mode in WM) ? Z.width_trunk ?? w0 : WM[l.mode] ?? w0;
        l.wt = l.trunk && !(l.mode in WM) ? Z.width_trunk ?? wt : WM[l.mode] ?? wt;
        const a = hl && !hl.has(l) ? DIM : 255;
        l.c32 = px32(l.col, a); l.o32 = px32(INK, Math.round(a * (OA[l.mode] ?? 1)));
      }
      // square brush at (x, y), w px; pat 0 solid, 1 checker
      const stamp = (x, y, w, col, pat) => {
        const ix = Math.round(x - w / 2), iy = Math.round(y - w / 2);
        const xa = Math.max(0, ix), xb = Math.min(gw, ix + w), ya = Math.max(0, iy), yb = Math.min(gh, iy + w);
        for (let yy = ya; yy < yb; yy++) { const row = yy * gw;
          for (let xx = xa; xx < xb; xx++) if (!pat || ((xx + yy + ph) & 1) === 0) buf[row + xx] = col; }
      };
      // segment in art px, clipped to the canvas (+ brush); dashes from the absolute major-axis coordinate (in step across
      // parallel lines, stable across redraws)
      const seg = (x0, y0, x1, y1, w, col, pat, dsh) => {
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
          if (dsh) { const d = Math.floor(xm ? x + ox : y + oy); if (((d % dP) + dP) % dP >= dOn) continue; }
          stamp(x, y, w, col, pat);
        }
      };
      // map range of the canvas (cull chains)
      const mx1 = gx0 + gw / k, my1 = gy0 + gh / k, pad = 40 / k;
      const AX = [], AY = [];
      const art = (l, c) => {   // offset vertices in art px
        const ax = AX[c.n] || (AX[c.n] = new Float32Array(c.n)), ay = AY[c.n] || (AY[c.n] = new Float32Array(c.n));
        for (let i = 0; i < c.n; i++) {
          const off = c.o[i] / 2 * (c.f[i] === 2 ? spT : sp0);
          ax[i] = (c.xs[i] - gx0) * k + c.nx[i] * off; ay[i] = (c.ys[i] - gy0) * k + c.ny[i] * off;
        }
        return [ax, ay];
      };
      // dimmed lines first, highlighted on top
      const vis = drawn.filter(l => shown(l, v.s, v.hs));
      const order = hl ? vis.filter(l => !hl.has(l)).concat(vis.filter(l => hl.has(l))) : vis;
      // passes: tunnels (outline, colour), behind buildings (checker only), seen (outline, colour); hidden: solid = seen
      const PASS = [[2, true], [2, false], [1, false], [0, true], [0, false]];
      let segs = 0;
      for (const [fl, outl] of PASS) for (const l of order) for (const c of l.chains) {
        if (c.box[2] < gx0 - pad || c.box[0] > mx1 + pad || c.box[3] < gy0 - pad || c.box[1] > my1 + pad) continue;
        const [ax, ay] = art(l, c), w = (fl === 2 ? l.wt : l.ws) + (outl ? 2 : 0);
        for (let i = 0; i < c.n - 1; i++) {
          const f = c.f[i] === 1 && !checker ? 0 : c.f[i];
          if (f !== fl || (fl === 1 && outl)) continue;
          seg(ax[i], ay[i], ax[i + 1], ay[i + 1], w, outl ? l.o32 : l.c32, fl === 1 ? 1 : 0, fl === 2 && dash);
          segs++;
        }
      }
      // stations: pill across the bundle (ink, then white)
      const zoomed = v.s >= ST.zoomed_scale, ss = thin ? Z.station_size : zoomed ? ST.size_zoomed : ST.size, FILL = px32(hex(ST.fill)), SINK = px32(hex(ST.ink));
      const boxes = [];   // CSS px (screen) boxes taken by stations + badges
      for (const s of stations) {
        const P = [];
        for (const [l, ci, i, t] of s.at) {
          const c = l.chains[ci], o0 = c.o[i] / 2 * (c.f[i] === 2 ? spT : sp0);
          const x = (c.xs[i] + (c.xs[i + 1] - c.xs[i]) * t - gx0) * k + c.nx[i] * o0, y = (c.ys[i] + (c.ys[i + 1] - c.ys[i]) * t - gy0) * k + c.ny[i] * o0;
          P.push([x, y]);
        }
        if (!P.length) continue;
        // lines side by side (points closer than ~1.6 spacings, chained) share one pill; lines elsewhere get their own
        const grp = P.map((_, i) => i), root = i => grp[i] === i ? i : (grp[i] = root(grp[i])), th = 1.6 * sp0 + 1;
        for (let i = 0; i < P.length; i++) for (let j = i + 1; j < P.length; j++) if (Math.hypot(P[i][0] - P[j][0], P[i][1] - P[j][1]) < th) grp[root(i)] = root(j);
        s.pills = [];
        for (let i = 0; i < P.length; i++) {
          if (root(i) !== i) continue;
          const Q = P.filter((_, j) => root(j) === i);
          let a = Q[0], b = Q[0], dm = -1;   // the two farthest points = the bundle's width
          for (const p of Q) for (const q of Q) { const d = (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2; if (d > dm) { dm = d; a = p; b = q; } }
          if (a[0] < -ss || a[1] < -ss || a[0] > gw + ss || a[1] > gh + ss) continue;
          seg(a[0], a[1], b[0], b[1], ss + 2, SINK, 0, false);
          seg(a[0], a[1], b[0], b[1], ss, FILL, 0, false);
          s.pills.push([((a[0] + b[0]) / 2 * S - mgD) / dpr, ((a[1] + b[1]) / 2 * S - mgD) / dpr]);   // CSS px (screen at raster time)
          const r = (ss / 2 + 1) * S / dpr;
          boxes.push([Math.min(a[0], b[0]) * S / dpr - mg - r, Math.min(a[1], b[1]) * S / dpr - mg - r, Math.max(a[0], b[0]) * S / dpr - mg + r, Math.max(a[1], b[1]) * S / dpr - mg + r]);
        }
      }
      // soft map edge (like the map: halo CSS px ramp) + nothing outside the map; keeps a dimmed line's alpha
      const L = (0 - gx0) * k, T = (0 - gy0) * k, Rr = (W - gx0) * k, B = (H - gy0) * k, hl_ = (opts.halo || 0) * dpr / S;
      const fade = (p, f) => f <= 0 ? 0 : ((p & 0xffffff) | (Math.round((p >>> 24) * Math.min(1, f)) << 24)) >>> 0;
      for (let y = 0; y < gh; y++) {
        const fy = y + 0.5 < T || y + 0.5 > B ? 0 : hl_ > 0 ? Math.min(1, (y + 0.5 - T) / hl_, (B - y - 0.5) / hl_) : 1;
        const row = y * gw;
        if (fy >= 1) {   // only the left / right bands
          for (const [xa, xb] of [[0, Math.min(gw, Math.ceil(L + hl_))], [Math.max(0, Math.floor(Rr - hl_)), gw]]) for (let x = xa; x < xb; x++) {
            const p = buf[row + x]; if (!p) continue;
            buf[row + x] = fade(p, x + 0.5 < L || x + 0.5 > Rr ? 0 : Math.min(1, (x + 0.5 - L) / hl_, (Rr - x - 0.5) / hl_));
          }
          continue;
        }
        for (let x = 0; x < gw; x++) {
          const p = buf[row + x]; if (!p) continue;
          const fx = x + 0.5 < L || x + 0.5 > Rr ? 0 : hl_ > 0 ? Math.min(1, (x + 0.5 - L) / hl_, (Rr - x - 0.5) / hl_) : 1;
          buf[row + x] = fade(p, Math.min(fx, fy));
        }
      }
      // -> texture (same size: replaced in place)
      if (!tex) tex = map.R.texture(null, gl.NEAREST, gw, gh, img.data);
      else { gl.bindTexture(gl.TEXTURE_2D, tex);
        if (texW === gw && texH === gh) gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, gw, gh, gl.RGBA, gl.UNSIGNED_BYTE, img.data);
        else gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gw, gh, 0, gl.RGBA, gl.UNSIGNED_BYTE, img.data); }
      texW = gw; texH = gh; pic.w = gw; pic.h = gh; pic.pieces = [{ t: tex, x: 0, y: 0, w: gw, h: gh }];
      map.redraw();
      // badges (DOM, CSS px): candidates every gap_px along each line inside the screen + map (minus halo), greedy, no overlap
      // with stations, other badges, UI boxes or map labels; round robin: first one per line, then more when zoomed in.
      // Kept in place while only the highlight changes (no jumping under the pointer).
      if (!R || R.s !== v.s || R.mx !== v.mx || R.my !== v.my || R.cw !== v.cw || R.ch !== v.ch || !R.badged) placeBadges(v, { gx0, gy0, mx1, my1, k, S, dpr, mg, art, boxes, zoomed });
      for (const b of badges) for (const e of b.els) e.style.opacity = hl && !hl.has(b.l) ? (TIP.dim_alpha ?? 0.3) : "";
      R = { s: v.s, hs: v.hs, mx: v.mx, my: v.my, cw: v.cw, ch: v.ch, gx0, gy0, k, gw, gh, S, dpr, sp0, spT, mg, badged: true };
      follow();
      st.ms = performance.now() - t0; st.n++; st.segs = segs; st.px = gw * gh;
    }
    function placeBadges(v, A) {
      const { gx0, gy0, mx1, my1, S, dpr, mg, art, boxes, zoomed } = A;
      const ui = ["title", "prog", "tools", "dice", "zoom", "credits", "card", "linecard"].map(i => document.getElementById(i)).filter(e => e && !e.hidden && e.offsetWidth)
        .map(e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; });
      if (window.tinyLabels) for (const it of tinyLabels.items) if (it.shown) ui.push([it.x, it.y, it.x + it.w, it.y + it.h]);
      const hc = opts.halo || 0, mL = (0 - v.mx) * v.s + hc, mT = (0 - v.my) * v.s + hc, mR = (W - v.mx) * v.s - hc, mB = (H - v.my) * v.s - hc;
      const free = (x0, y0, x1, y1) => {
        if (x0 < Math.max(4, mL) || y0 < Math.max(4, mT) || x1 > Math.min(v.cw - 4, mR) || y1 > Math.min(v.ch - 4, mB)) return false;
        for (const b of ui) if (x0 < b[2] + 3 && b[0] < x1 + 3 && y0 < b[3] + 3 && b[1] < y1 + 3) return false;
        for (const b of boxes) if (x0 < b[2] + 2 && b[0] < x1 + 2 && y0 < b[3] + 2 && b[1] < y1 + 2) return false;
        return true;
      };
      const maxN = zoomed ? BG.max_zoomed : BG.max_default, gapA = (BG.step_px || 40) * dpr / S;   // candidates every step_px
      const cands = badges.map(b => {   // screen CSS px points along the line, every step_px (badges of one line stay gap_px apart)
        const out = [];
        if (NOBADGE.has(b.l.mode) || !shown(b.l, v.s, v.hs)) return out;
        for (const c of b.l.chains) {
          if (c.box[2] < gx0 || c.box[0] > mx1 || c.box[3] < gy0 || c.box[1] > my1) continue;
          const [ax, ay] = art(b.l, c);
          let acc = gapA / 2;
          for (let i = 0; i < c.n - 1; i++) {
            const dx = ax[i + 1] - ax[i], dy = ay[i + 1] - ay[i], L2 = Math.hypot(dx, dy);
            while (acc <= L2) { const t = acc / (L2 || 1); out.push([(ax[i] + dx * t) * S / dpr - mg, (ay[i] + dy * t) * S / dpr - mg]); acc += gapA; }
            acc -= L2;
          }
        }
        return out;
      });
      const used = badges.map(() => []);
      for (let round = 0; round < maxN; round++) badges.forEach((b, bi) => {
        if (used[bi].length > round) return;
        for (const [x, y] of cands[bi]) {
          if (used[bi].some(([px, py]) => Math.hypot(px - x, py - y) < BG.gap_px)) continue;
          const x0 = Math.round(x - b.w / 2), y0 = Math.round(y - b.h / 2);
          if (!free(x0, y0, x0 + b.w, y0 + b.h)) continue;
          boxes.push([x0, y0, x0 + b.w, y0 + b.h]); used[bi].push([x, y, x0, y0]); return;
        }
      });
      badges.forEach((b, bi) => b.els.forEach((e, j) => {
        const u = used[bi][j];
        if (u) { e.style.transform = `translate(${u[2]}px,${u[3]}px)`; e.style.display = "block"; } else e.style.display = "none";
      }));
    }
    // move / scale the drawn layer to the current view (whole device px when the zoom is the same: stays crisp)
    function follow() {
      const v = view();
      if (!R || !v) return;
      const f = v.s / R.s, dpr = window.devicePixelRatio || 1;
      let dx = (R.mx - v.mx) * v.s, dy = (R.my - v.my) * v.s;
      if (Math.abs(f - 1) < 1e-6) { dx = Math.round(dx * dpr) / dpr; dy = Math.round(dy * dpr) / dpr; layer.style.transform = `translate(${dx}px,${dy}px)`; }
      else layer.style.transform = `translate(${dx}px,${dy}px) scale(${f})`;
      // redraw when the view holds still and: the zoom changed, the view left the drawn area, or it moved > half the margin
      const out = Math.abs(f - 1) > 1e-6 || Math.abs(dx) > U.margin_px / 2 || Math.abs(dy) > U.margin_px / 2 || v.cw !== R.cw || v.ch !== R.ch;
      if (out) R.badged = false;
      clearTimeout(tm); tm = out ? setTimeout(raster, U.settle_ms ?? 120) : 0;
      placeTip(v);
    }
    map.on("change", () => { if (on) follow(); });
    // GL: the raster in map px (top left = map px (gx0, gy0), k art px per map px); whole device px while the zoom is the raster's
    map.add({ z: 35, name: "lines", draw(Rr) {
      if (!on || !R || !pic.pieces.length) return;
      Rr.image(pic, [R.gx0, R.gy0, R.gx0 + R.gw / R.k, R.gy0 + R.gh / R.k], { snap: Math.abs(map.s / R.s - 1) < 1e-6 });
    } });
    addEventListener("resize", () => { phone = null; if (on) { clearTimeout(tm); tm = setTimeout(raster, 60); } });

    // ---- hit test (CSS px relative to the viewer): grid cells near the pointer, exact distance on the offset line ----
    // -> {hits: [{l, d, i (segment), c (chain)}] nearest first, x, y (map px of the nearest)} or null
    function hitLines(cx, cy, tol) {
      const v = view(); if (!v || !R) return null;
      const u = R.S / R.dpr, offMax = maxO / 2 * Math.max(R.sp0, R.spT) * u;   // CSS px
      const qx = v.mx + cx / v.s, qy = v.my + cy / v.s, rq = (tol + offMax) / v.s;
      const a0 = Math.floor((qx - rq) / GC), a1 = Math.floor((qx + rq) / GC), b0 = Math.floor((qy - rq) / GC), b1 = Math.floor((qy + rq) / GC);
      const best = new Map();   // line -> hit
      for (let b = b0; b <= b1; b++) for (let a = a0; a <= a1; a++) {
        const e = grid.get((b + 2) * GW + a + 2); if (!e) continue;
        for (let j = 0; j < e.length; j += 3) {
          const l = lines[e[j]];
          if (!shown(l, R.s, R.hs)) continue;
          const c = l.chains[e[j + 1]], i = e[j + 2];
          const o0 = c.o[i] / 2 * (c.f[i] === 2 ? R.spT : R.sp0) * u, o1 = c.o[i + 1] / 2 * (c.f[i + 1] === 2 ? R.spT : R.sp0) * u;
          const px = (c.xs[i] - v.mx) * v.s + c.nx[i] * o0, py = (c.ys[i] - v.my) * v.s + c.ny[i] * o0;
          const dx = (c.xs[i + 1] - v.mx) * v.s + c.nx[i + 1] * o1 - px, dy = (c.ys[i + 1] - v.my) * v.s + c.ny[i + 1] * o1 - py;
          const t = Math.max(0, Math.min(1, ((cx - px) * dx + (cy - py) * dy) / (dx * dx + dy * dy || 1)));
          const d = Math.hypot(px + t * dx - cx, py + t * dy - cy);
          const h = best.get(l);
          if (!h || d < h.d) best.set(l, { l, c, i, t, d });
        }
      }
      const all = [...best.values()].sort((p, q) => p.d - q.d);
      if (!all.length || all[0].d > tol) return null;
      // same track: the nearest + lines of the same mode (S / U / tram) that are bundled with it and whose centreline is
      // within share_px (map px); other modes side by side are separate track (only the nearest line counts)
      const n = all[0], nc = n.c, nxm = nc.xs[n.i] + (nc.xs[n.i + 1] - nc.xs[n.i]) * n.t, nym = nc.ys[n.i] + (nc.ys[n.i + 1] - nc.ys[n.i]) * n.t;
      const share = TIP.share_px ?? 60, out = [n];
      for (const h of all.slice(1)) {
        if (h.l.mode !== n.l.mode || (!nc.o[n.i] && !h.c.o[h.i])) continue;
        const c = h.c, ax = c.xs[h.i], ay = c.ys[h.i], dx = c.xs[h.i + 1] - ax, dy = c.ys[h.i + 1] - ay;
        const t = Math.max(0, Math.min(1, ((nxm - ax) * dx + (nym - ay) * dy) / (dx * dx + dy * dy || 1)));
        if (Math.hypot(ax + t * dx - nxm, ay + t * dy - nym) <= share) out.push(h);
      }
      return { hits: out, x: nxm, y: nym };
    }
    function hitStation(cx, cy, tol) {
      const v = view(); if (!v || !R) return null;
      let best = null, bd = tol;
      for (const s of stations) for (const [sx, sy] of s.pills || []) {
        const d = Math.hypot(sx * v.s / R.s + (R.mx - v.mx) * v.s - cx, sy * v.s / R.s + (R.my - v.my) * v.s - cy) - 3;
        if (d < bd) { bd = d; best = s; }
      }
      return best;
    }
    // a badge = its line at the badge (trunk: all its S lines)
    function badgeHit(l) {
      return { hits: [{ l, c: l.chains[0], i: 0, t: 0, d: 0, all: true }], x: null, y: null };
    }
    // hits -> refs (line order; a band = its group at the hit, or all its groups for a badge) + highlighted lines
    function resolve(H) {
      const refs = new Set(), set = new Set();
      for (const h of H.hits) {
        set.add(h.l);
        if (!h.l.trunk) { refs.add(h.l.ref); continue; }
        const gs = h.all ? new Set(h.l.chains.flatMap(c => [...c.g])) : [h.c.g[h.i]];
        for (const gi of gs) for (const r of groups[gi] || []) refs.add(r);
      }
      for (const r of refs) { const l = byRef.get(r); if (l) set.add(l); }
      const R_ = [...refs].map(r => byRef.get(r)).filter(Boolean).sort((a, b) => a.li - b.li);
      return { refs: R_, set };
    }

    // ---- tip ----
    const tr = s => window.TFL ? TFL.t(s) : s;   // T43 German mode
    const esc = t => String(t).replace(/[&<>"]/g, ch => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[ch]);
    const chip = l => `<span class="ch" style="${chipCss(l)}">${esc(l.ref)}</span>`;
    let pinned = false, tipAt = null, tipKey = "";   // tipAt: [map x, map y] (follows the map) or [screen x, y] (badge)
    function showTip(H, sx, sy, pin_) {
      const { refs, set } = resolve(H);
      if (!refs.length) return clearTip();
      const key = refs.map(l => l.ref).join(",");
      if (key !== tipKey) {
        tipKey = key;
        const one = refs[0];
        tip.innerHTML = refs.length === 1
          ? chip(one) + esc((TIP.sep ?? " · ").trimStart()) + esc([one.from, one.to].filter(Boolean).join(TIP.to ?? " – ") || tr(data.modes[one.mode] || ""))
          : refs.map(chip).join("");
      }
      tip.hidden = false;
      const v = view();
      tipAt = H.x != null && v ? { mx: H.x, my: H.y, sx: sx, sy: sy, ox: sx - (H.x - v.mx) * v.s, oy: sy - (H.y - v.my) * v.s } : { sx, sy };
      pinned = !!pin_;
      placeTip(v);
      setHl(set);
      map.canvas.style.cursor = "pointer"; map.canvas.classList.add("tf-hot");   // tf-hot: #12 pixel cursor (red hand)
    }
    function placeTip(v) {
      if (tip.hidden || !tipAt) return;
      v = v || view();
      let x = tipAt.sx, y = tipAt.sy;
      if (tipAt.mx != null && v) { x = (tipAt.mx - v.mx) * v.s + tipAt.ox; y = (tipAt.my - v.my) * v.s + tipAt.oy; }
      const r = map.el.getBoundingClientRect(), off = TIP.offset_px ?? 14, w = tip.offsetWidth, h = tip.offsetHeight;
      let X = r.left + x - w / 2, Y = r.top + y - off - h;
      if (Y < 4) Y = r.top + y + off;
      X = Math.max(4, Math.min(innerWidth - w - 4, X)); Y = Math.max(4, Math.min(innerHeight - h - 4, Y));
      tip.style.transform = `translate(${Math.round(X)}px,${Math.round(Y)}px)`;
    }
    function clearTip() {
      pinned = false; tipAt = null; tipKey = "";
      if (!tip.hidden) tip.hidden = true;
      map.canvas.style.cursor = ""; map.canvas.classList.remove("tf-hot");
      setHl(null);
    }
    function setHl(set) {
      const same = (!set && !hl) || (set && hl && set.size === hl.size && [...set].every(l => hl.has(l)));
      if (same) return;
      hl = set;
      if (on && R) { clearTimeout(tm); raster(); }
    }
    const pin = (H, sx, sy) => { closeCard(); showTip(H, sx, sy, true); };

    // ---- station card ----
    function show(html) {
      const lc = document.querySelector("#card:not([hidden]) .x");   // one card at a time (labels.js info card)
      if (lc) lc.click();
      card.innerHTML = `<button class="x" aria-label="${tr(U.card.close)}" title="${tr(U.card.close)}">×</button>` + html;
      card.querySelector(".x").onclick = closeCard;
      if (TF.cancelHide) TF.cancelHide(card);
      card.hidden = false;
      if (window.tinyLabels) tinyLabels.uiChanged();
    }
    function openStation(s) {
      clearTip();
      show(`<h3>${esc(s.n)}</h3><p>${s.l.map(r => byRef.get(r)).filter(Boolean).map(chip).join("")}</p>`);
      R && (R.badged = false); raster();
    }
    function closeCard() {
      if (card.hidden) return;
      if (TF.hideSheet) TF.hideSheet(card, () => { card.hidden = true; if (window.tinyLabels) tinyLabels.uiChanged(); }); else card.hidden = true;   // phone slide-down
      if (window.tinyLabels) tinyLabels.uiChanged();
    }

    // ---- input: mouse hover (rAF), tap / click (OSD quick click), leave ----
    let mv = null, raf = 0;
    const hover = () => {
      raf = 0;
      if (!on || pinned || !mv) return;
      const H = hitLines(mv[0], mv[1], U.hover_px ?? 6);
      if (H) showTip(H, mv[0], mv[1], false); else if (tipAt) clearTip();
    };
    const vp = ev => { const r = map.el.getBoundingClientRect(); return [ev.clientX - r.left, ev.clientY - r.top]; };
    map.canvas.addEventListener("pointermove", ev => {
      if (!on || ev.pointerType !== "mouse" || pinned) return;
      if (ev.buttons) { if (tipAt) clearTip(); return; }   // dragging the map
      mv = vp(ev);
      if (!raf) { raf = 1; TF.frame.request(hover, "lines-hover"); }   // one shared frame loop (DECISIONS T28)
    });
    map.el.addEventListener("pointerleave", () => { mv = null; if (on && !pinned && tipAt) clearTip(); });
    map.on("click", e => {
      if (!on || !e.quick) return;
      const x = e.x, y = e.y, s = hitStation(x, y, U.tap_px);
      if (s) { TF.track("station", { name: s.n }); return openStation(s); }   // #10 analytics
      const H = hitLines(x, y, U.tap_px);
      if (H) { pin(H, x, y); TF.track("line", { ref: resolve(H).refs.map(l => l.ref).join(",") }); } else { clearTip(); closeCard(); }
    });
    addEventListener("keydown", e => { if (e.key === "Escape") { clearTip(); closeCard(); } });
    document.addEventListener("click", e => { if (e.target.closest && e.target.closest("#labels .lm")) { clearTip(); closeCard(); } }, true);

    function set(v) {
      on = v;
      wrap.style.display = on ? "" : "none";
      clearTimeout(tm); tm = 0;
      if (on) raster(); else { clearTip(); closeCard(); R = null; }
      map.redraw();
    }
    const F = document.fonts;   // badge widths change once the pixel font is in
    if (F) F.load(`12px "${BG.font}"`).catch(() => 0).then(() => { phone = null; if (on) { R && (R.badged = false); raster(); } });
    // QA / API: openLine(i) pins the tip of line i at the middle of its first chain
    function openLine(l) {
      const v = view(), c = l.chains[0]; if (!v || !c) return;
      const i = c.n >> 1;
      pin({ hits: [{ l, c, i: Math.min(i, c.n - 2), t: 0, d: 0 }], x: c.xs[i], y: c.ys[i] }, (c.xs[i] - v.mx) * v.s, (c.ys[i] - v.my) * v.s);
    }
    return { set, get on() { return on; }, raster, stats: st, hit: hitLines, hitStation, openLine: i => openLine(lines[i]), clearTip, lines, stations,
      get tip() { return tip.hidden ? null : tip.textContent; } };
  }
  return { init };
})();
