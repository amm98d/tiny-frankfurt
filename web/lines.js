// #14 transit lines overlay: U-Bahn, S-Bahn and tram lines in their colours, stations, line badges, tap = small card.
// Data: tiles/<district>_ui/lines.json (pipeline/14_lines.py): polylines in map (mosaic) px; per vertex a flag (0 seen,
// 1 behind a building, 2 tunnel) and a side-by-side slot (lines sharing a corridor sit next to each other; the offset is
// in screen px, so bundles stay readable at every zoom). Config: lines.ui (copied into lines.json).
// Pixel look: lines are rasterised by hand into a small canvas on an integer art grid (1 art px = S whole device px,
// shown x S with nearest scaling): no anti-aliasing, square brushes, ink outline, tunnels dashed + thinner, parts behind
// buildings as a checker (every 2nd px). Badges are DOM chips (crisp browser text) in the same moving layer.
// Perf: zero cost while idle. The layer covers the screen + ui.margin_px; a pan only moves it (one CSS transform), a zoom
// scales the old picture; it is drawn again only when the view holds still (and the zoom changed / the view left it).
"use strict";
window.TinyLines = (() => {
  const hex = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16));
  const px32 = (c, a = 255) => ((a << 24) | (c[2] << 16) | (c[1] << 8) | c[0]) >>> 0;   // ImageData word (little endian)
  const lum = c => (0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]) / 255;

  function init(data, viewer, opts = {}) {
    const U = data.ui, C = U.colours, W = data.size[0], H = data.size[1], Pt = OpenSeadragon.Point;
    const INK = hex(U.outline), OUT = px32(INK);
    const BG = U.badge, ST = U.station;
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
        return { n, xs, ys, nx, ny, f: Uint8Array.from(c.f), o: Int8Array.from(c.o), box: [x0, y0, x1, y1] };
      });
      return { ...l, li, col, c32: px32(col), chains, dark: lum(col) < 0.6 };
    });
    const byRef = new Map(lines.map(l => [l.ref, l]));
    // stations: for each of its lines the nearest point on that line (chain, segment, t) -> drawn as a pill across the bundle
    const stations = data.stations.map(s => {
      const at = [];
      for (const ref of s.l) {
        const l = byRef.get(ref); if (!l) continue;
        let best = null, bd = 80 * 80;   // map px
        l.chains.forEach((c, ci) => { for (let i = 0; i < c.n - 1; i++) {
          const ax = c.xs[i], ay = c.ys[i], dx = c.xs[i + 1] - ax, dy = c.ys[i + 1] - ay, L2 = dx * dx + dy * dy || 1;
          const t = Math.max(0, Math.min(1, ((s.x - ax) * dx + (s.y - ay) * dy) / L2)), ex = ax + t * dx - s.x, ey = ay + t * dy - s.y, d = ex * ex + ey * ey;
          if (d < bd) { bd = d; best = [l, ci, i, t]; } } });
        if (best) at.push(best);
      }
      return { ...s, at };
    });

    // ---- DOM: wrap (fixed, clips) > layer (moved / scaled as one) > canvas + badges; card ----
    const wrap = document.createElement("div");
    wrap.id = "linesw";
    wrap.style.cssText = "position:fixed;inset:0;overflow:hidden;pointer-events:none;z-index:3;display:none";
    const layer = document.createElement("div");
    layer.style.cssText = "position:absolute;left:0;top:0;transform-origin:0 0;will-change:transform";
    const cv = document.createElement("canvas");
    cv.style.cssText = "position:absolute;image-rendering:pixelated;image-rendering:crisp-edges";
    const bl = document.createElement("div");
    bl.style.cssText = "position:absolute;left:0;top:0";
    layer.append(cv, bl); wrap.append(layer); document.body.appendChild(wrap);
    const g = cv.getContext("2d");
    const card = document.createElement("div");
    card.id = "linecard"; card.hidden = true;
    document.body.appendChild(card);
    const css = document.createElement("style");
    css.textContent = `
      #linesw .bd { position: absolute; left: 0; top: 0; pointer-events: auto; cursor: pointer; white-space: nowrap; box-sizing: border-box;
        border: 2px solid ${C.ink}; box-shadow: 1px 1px 0 rgba(20,22,28,.55); font: 400 var(--lfs)/1 "${BG.font}", ui-monospace, monospace;
        padding: ${BG.pad[1]}px ${BG.pad[0]}px; -webkit-tap-highlight-color: transparent; }
      #linecard { position: fixed; z-index: 6; left: var(--tf-edge, 8px); bottom: var(--tf-card-b, 34px); width: var(--tf-card-w, min(320px, calc(100vw - 16px)));
        box-sizing: border-box; padding: 9px 11px 10px; background: ${C.paper}; color: ${C.ink}; border: 2px solid ${C.ink}; box-shadow: 3px 3px 0 ${C.ink};
        font: calc(14.5px * var(--tf-bs, 1))/calc(1.45 * var(--tf-lh, 1)) var(--tf-body, "${data.ui.fonts.label}", ui-monospace, monospace); }
      #linecard[hidden] { display: none; }
      #linecard h3 { margin: 0 22px 4px 0; font: 400 19px/1.2 "${data.ui.fonts.label}", ui-monospace, monospace; }
      #linecard p { margin: 0; }
      #linecard .ch { display: inline-block; margin: 0 4px 3px 0; padding: 1px 4px 2px; border: 2px solid ${C.ink}; font: 400 13px/1 "${BG.font}", ui-monospace, monospace; vertical-align: 1px; }
      #linecard .x { position: absolute; top: 4px; right: 6px; border: 0; background: none; color: ${C.ink}; font: 20px/1 "${data.ui.fonts.label}", monospace; cursor: pointer; padding: 2px 4px; }
    `;
    document.head.appendChild(css);
    const chipCss = l => `background:${l.colour};color:${l.dark ? "#fff" : C.ink}`;
    const badges = lines.map(l => {   // one pooled badge element per possible badge (max_zoomed per line)
      const els = [];
      for (let j = 0; j < BG.max_zoomed; j++) {
        const e = document.createElement("span");
        e.className = "bd"; e.textContent = l.ref; e.style.cssText = chipCss(l) + ";display:none";
        e.onclick = ev => { ev.stopPropagation(); openLine(l); };
        bl.appendChild(e); els.push(e);
      }
      return { l, els, w: 0, h: 0 };
    });
    let phone = null;
    function measure() {
      const p = innerWidth < (opts.phonePx || 600);
      if (p === phone) return;
      phone = p;
      bl.style.setProperty("--lfs", (p ? BG.size_px_phone : BG.size_px) + "px");
      for (const b of badges) { const e = b.els[0]; e.style.display = "block"; b.w = e.offsetWidth; b.h = e.offsetHeight; e.style.display = "none"; }
    }

    // ---- view <-> map px ----
    function view() {
      const ti = viewer.world.getItemAt(0);
      if (!ti) return null;
      const b = viewer.viewport.getBoundsNoRotate(true), r = ti.getBounds(true), vc = viewer.viewport.getContainerSize();
      const s = (r.width / W) * vc.x / b.width;   // CSS px per map px
      return { s, mx: (b.x - r.x) * W / r.width, my: (b.y - r.y) * W / r.width, cw: vc.x, ch: vc.y };
    }

    // ---- raster ----
    let on = false, R = null, buf = null, img = null, sel = null, tm = 0;
    const st = { ms: 0, n: 0, px: 0 };
    function raster() {
      tm = 0;
      const v = view();
      if (!on || !v || !v.cw) return;
      const t0 = performance.now();
      measure();
      // zoomed far out (phones at the default view): finer art px, thinner lines, no gaps, small stations (ui.thin)
      const thin = U.thin && v.s < U.thin.below_scale, Z = thin ? { ...U, ...U.thin } : U;
      const dpr = window.devicePixelRatio || 1, S = Math.max(1, Math.round(dpr * Z.px));
      const mgD = Math.round(U.margin_px * dpr), mg = mgD / dpr;   // margin, whole device px
      const gw = Math.ceil((v.cw * dpr + 2 * mgD) / S), gh = Math.ceil((v.ch * dpr + 2 * mgD) / S);
      const k = v.s * dpr / S;   // art px per map px
      const gx0 = v.mx - mg / v.s, gy0 = v.my - mg / v.s;   // map px at the canvas' top left
      if (cv.width !== gw || cv.height !== gh) { cv.width = gw; cv.height = gh; img = null; }
      if (!img) { img = g.createImageData(gw, gh); buf = new Uint32Array(img.data.buffer); } else buf.fill(0);
      const ph = (Math.round(gx0 * k) + Math.round(gy0 * k)) & 1, ox = Math.round(gx0 * k), oy = Math.round(gy0 * k);
      const w0 = Z.width, wt = Z.width_tunnel, sp0 = w0 + (Z.gap ?? 1), spT = wt + (Z.gap_tunnel ?? 0);
      const dOn = U.dash[0], dP = U.dash[0] + U.dash[1], checker = U.hidden === "checker";
      // square brush at (x, y), w px; pat 0 solid, 1 checker
      const stamp = (x, y, w, col, pat) => {
        const ix = Math.round(x - w / 2), iy = Math.round(y - w / 2);
        const xa = Math.max(0, ix), xb = Math.min(gw, ix + w), ya = Math.max(0, iy), yb = Math.min(gh, iy + w);
        for (let yy = ya; yy < yb; yy++) { const row = yy * gw;
          for (let xx = xa; xx < xb; xx++) if (!pat || ((xx + yy + ph) & 1) === 0) buf[row + xx] = col; }
      };
      // segment in art px, clipped to the canvas (+ brush); dashes from the absolute major-axis coordinate (in step across
      // parallel lines, stable across redraws)
      const seg = (x0, y0, x1, y1, w, col, pat, dash) => {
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
          if (dash) { const d = Math.floor(xm ? x + ox : y + oy); if (((d % dP) + dP) % dP >= dOn) continue; }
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
      const order = sel ? lines.filter(l => l !== sel).concat([sel]) : lines;
      // passes: tunnels (outline, colour), behind buildings, seen (outline, colour)
      const PASS = [[2, wt + 2, true], [2, wt, false], [1, w0, false], [0, w0 + 2, true], [0, w0, false]];
      let segs = 0;
      for (const [fl, w, outl] of PASS) for (const l of order) for (const c of l.chains) {
        if (c.box[2] < gx0 - pad || c.box[0] > mx1 + pad || c.box[3] < gy0 - pad || c.box[1] > my1 + pad) continue;
        const [ax, ay] = art(l, c);
        for (let i = 0; i < c.n - 1; i++) {
          if (c.f[i] !== fl) continue;
          if (fl === 1 && outl) continue;
          seg(ax[i], ay[i], ax[i + 1], ay[i + 1], w, outl ? OUT : l.c32, fl === 1 && checker ? 1 : 0, fl === 2);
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
      // soft map edge (like the map: halo CSS px ramp) + nothing outside the map
      const L = (0 - gx0) * k, T = (0 - gy0) * k, Rr = (W - gx0) * k, B = (H - gy0) * k, hl = (opts.halo || 0) * dpr / S;
      for (let y = 0; y < gh; y++) {
        const fy = y + 0.5 < T || y + 0.5 > B ? 0 : hl > 0 ? Math.min(1, (y + 0.5 - T) / hl, (B - y - 0.5) / hl) : 1;
        const row = y * gw;
        if (fy >= 1) {   // only the left / right bands
          for (const [xa, xb] of [[0, Math.min(gw, Math.ceil(L + hl))], [Math.max(0, Math.floor(Rr - hl)), gw]]) for (let x = xa; x < xb; x++) {
            const p = buf[row + x]; if (!p) continue;
            const f = x + 0.5 < L || x + 0.5 > Rr ? 0 : Math.min(1, (x + 0.5 - L) / hl, (Rr - x - 0.5) / hl);
            buf[row + x] = f <= 0 ? 0 : ((p & 0xffffff) | (Math.round(255 * f) << 24)) >>> 0;
          }
          continue;
        }
        for (let x = 0; x < gw; x++) {
          const p = buf[row + x]; if (!p) continue;
          const fx = x + 0.5 < L || x + 0.5 > Rr ? 0 : hl > 0 ? Math.min(1, (x + 0.5 - L) / hl, (Rr - x - 0.5) / hl) : 1, f = Math.min(fx, fy);
          buf[row + x] = f <= 0 ? 0 : ((p & 0xffffff) | (Math.round(255 * Math.min(1, f)) << 24)) >>> 0;
        }
      }
      g.putImageData(img, 0, 0);
      // badges (DOM, CSS px): candidates every gap_px along each line inside the screen + map (minus halo), greedy, no overlap
      // with stations, other badges, UI boxes or map labels; round robin: first one per line, then more when zoomed in
      const ui = ["title", "prog", "ctrl", "credits", "card", "linecard"].map(i => document.getElementById(i)).filter(e => e && !e.hidden && e.offsetWidth)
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
      // canvas place: its top left = screen (-mg, -mg) at raster time; CSS size = canvas x S device px
      cv.style.left = cv.style.top = -mg + "px";
      cv.style.width = gw * S / dpr + "px"; cv.style.height = gh * S / dpr + "px";
      R = { s: v.s, mx: v.mx, my: v.my, cw: v.cw, ch: v.ch, gx0, gy0, k, gw, gh, S, dpr, sp0, spT, mg };
      follow();
      st.ms = performance.now() - t0; st.n++; st.segs = segs; st.px = gw * gh;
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
      clearTimeout(tm); tm = out ? setTimeout(raster, U.settle_ms ?? 120) : 0;
    }
    viewer.addHandler("update-viewport", () => { if (on) follow(); });
    addEventListener("resize", () => { phone = null; if (on) { clearTimeout(tm); tm = setTimeout(raster, 60); } });

    // ---- tap: nearest station / line within ui.tap_px -> card ----
    function hit(cx, cy) {
      const v = view(); if (!v || !R) return null;
      const dpr = window.devicePixelRatio || 1, u = R.S / dpr, tol = U.tap_px;
      let best = null, bd = tol;
      for (const s of stations) for (const [sx, sy] of s.pills || []) {
        const d = Math.hypot(sx * v.s / R.s + (R.mx - v.mx) * v.s - cx, sy * v.s / R.s + (R.my - v.my) * v.s - cy) - 3;
        if (d < bd) { bd = d; best = { s }; }
      }
      if (best) return best;
      for (const l of lines) for (const c of l.chains) {
        let px = 0, py = 0;
        for (let i = 0; i < c.n; i++) {
          const off = c.o[i] / 2 * (c.f[i] === 2 ? R.spT : R.sp0) * u;
          const x = (c.xs[i] - v.mx) * v.s + c.nx[i] * off, y = (c.ys[i] - v.my) * v.s + c.ny[i] * off;
          if (i) { const dx = x - px, dy = y - py, L2 = dx * dx + dy * dy || 1, t = Math.max(0, Math.min(1, ((cx - px) * dx + (cy - py) * dy) / L2));
            const d = Math.hypot(px + t * dx - cx, py + t * dy - cy); if (d < bd) { bd = d; best = { l }; } }
          px = x; py = y;
        }
      }
      return best;
    }
    const chip = l => `<span class="ch" style="${chipCss(l)}">${l.ref}</span>`;
    function show(html) {
      const lc = document.querySelector("#card:not([hidden]) .x");   // one card at a time (labels.js info card)
      if (lc) lc.click();
      card.innerHTML = `<button class="x" aria-label="${U.card.close}" title="${U.card.close}">×</button>` + html;
      card.querySelector(".x").onclick = close;
      card.hidden = false;
      if (window.tinyLabels) tinyLabels.uiChanged();
    }
    const esc = t => String(t).replace(/[&<>"]/g, ch => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[ch]);
    function openLine(l) {
      sel = l;
      show(`<h3>${chip(l)}${esc(data.modes[l.mode] || "")}</h3><p>${esc(l.from)}${l.from && l.to ? " ↔ " : ""}${esc(l.to)}</p>`);
      raster();
    }
    function openStation(s) {
      sel = null;
      show(`<h3>${esc(s.n)}</h3><p>${s.l.map(r => byRef.get(r)).filter(Boolean).map(chip).join("")}</p>`);
      raster();
    }
    function close() {
      if (card.hidden) return;
      card.hidden = true;
      if (window.tinyLabels) tinyLabels.uiChanged();
      if (sel) { sel = null; if (on) raster(); }
    }
    viewer.addHandler("canvas-click", e => {
      if (!on || !e.quick) return;
      const h = hit(e.position.x, e.position.y);
      if (h && h.s) openStation(h.s); else if (h && h.l) openLine(h.l); else close();
    });
    addEventListener("keydown", e => { if (e.key === "Escape") close(); });
    document.addEventListener("click", e => { if (e.target.closest && e.target.closest("#labels .lm")) close(); }, true);

    function set(v) {
      on = v;
      wrap.style.display = on ? "" : "none";
      clearTimeout(tm); tm = 0;
      if (on) raster(); else { close(); R = null; }
    }
    const F = document.fonts;   // badge widths change once the pixel font is in
    if (F) F.load(`12px "${BG.font}"`).catch(() => 0).then(() => { phone = null; if (on) raster(); });
    return { set, get on() { return on; }, raster, stats: st, hit, openLine: i => openLine(lines[i]), lines, stations };
  }
  return { init };
})();
