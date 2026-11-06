// #2 map labels: landmarks (pixel chip + pointer at the building top) and city quarters, with a small info card.
// Data: tiles/<district>_ui/poi.json (pipeline/10_poi.py): label anchors in map (mosaic) px, rank order, short text,
// all UI text + sizes from config ui. Zoom-aware: quarter names + the top ui.labels.default_count landmarks at the
// default view, more when zoomed in; greedy by rank, no overlaps. DOM overlay (one transform per label per view change).
"use strict";
window.TinyLabels = (() => {
  function init(data, viewer, opts = {}) {
    const U = data.ui, C = U.colours, W = data.size[0];
    const root = document.createElement("div");
    root.id = "labels";
    const HL = ["red", "caret", "raised", "pulse"].includes(opts.hl) ? opts.hl : U.highlight || "red";   // #18 fix: ?hl=<name>
    root.className = "hl-" + HL;
    document.body.appendChild(root);
    const card = document.createElement("div");
    card.id = "card";
    card.hidden = true;
    document.body.appendChild(card);
    const css = document.createElement("style");
    css.textContent = `
      #labels { position: fixed; inset: 0; z-index: 4; pointer-events: none; overflow: hidden; }
      #labels .lb { position: absolute; left: 0; top: 0; will-change: transform; white-space: nowrap; display: none; }
      #labels .lm { pointer-events: auto; cursor: pointer; }
      #labels .chip { display: block; padding: 1px 5px 2px; background: ${C.paper}; color: ${C.ink}; border: 2px solid ${C.ink};
        box-shadow: 2px 2px 0 rgba(20,22,28,.55); font: 400 var(--fs)/1.1 "${U.fonts.label}", ui-monospace, monospace; }
      #labels .tail { display: block; margin: -2px auto 0; width: 10px; height: 6px; image-rendering: pixelated; }
      #labels .lm:hover .chip, #labels .lm.sel .chip { background: ${C.ink}; color: ${C.paper}; }
      #labels .lm.sel .tail path.f, #labels .lm:hover .tail path.f { fill: ${C.ink}; }
      #labels .ds { font: 400 var(--fs)/1 "${U.fonts.district}", ui-monospace, monospace; color: ${C.district}; text-transform: uppercase;
        letter-spacing: .12em; text-shadow: 1px 0 ${C.ink}, -1px 0 ${C.ink}, 0 1px ${C.ink}, 0 -1px ${C.ink}, 1px 1px ${C.ink}, -1px -1px ${C.ink}, 1px -1px ${C.ink}, -1px 1px ${C.ink}, 2px 2px ${C.ink}; }
      #card { position: fixed; z-index: 6; box-sizing: border-box; padding: 9px 11px 10px; background: ${C.paper}; color: ${C.ink}; border: 2px solid ${C.ink};
        box-shadow: 3px 3px 0 ${C.ink}; font: calc(14.5px * var(--tf-bs, 1))/calc(1.45 * var(--tf-lh, 1)) var(--tf-body, "${U.fonts.label}", ui-monospace, monospace);
        font-size: round(calc(14.5px * var(--tf-bs, 1)), var(--tf-snap, .01px)); }
      #card h3 { margin: 0 22px 4px 0; font: 400 19px/1.1 "${U.fonts.label}", ui-monospace, monospace; }
      #card p { margin: 0 0 8px; letter-spacing: var(--tf-ls, 0); }
      #card .row { display: flex; gap: 8px; }
      #card a, #card button.act { padding: 3px 8px 4px; border: 2px solid ${C.ink}; background: ${C.paper}; color: ${C.ink}; font: 14px/1.15 "${U.fonts.label}", ui-monospace, monospace;
        text-decoration: none; cursor: pointer; box-shadow: 2px 2px 0 ${C.ink}; }
      /* #18 fix: card buttons: hover = lifted 1 px with a deeper shadow (mouse only); press = pushed in, ink fill (mouse + touch) */
      @media (hover: hover) { #card a:hover, #card button.act:hover { transform: translate(-1px,-1px); box-shadow: 3px 3px 0 ${C.ink}; background: #e6dfcc; }
        #card .x:hover { color: ${C.pin}; } }
      #card a:active, #card button.act:active, #card a.pr, #card button.act.pr { transform: translate(2px,2px); box-shadow: none; background: ${C.ink}; color: ${C.paper}; }
      #card a:focus-visible, #card button:focus-visible { outline: 2px dashed ${C.ink}; outline-offset: 2px; }
      /* #18 fix: selected landmark highlight (ui.labels.highlight, ?hl=<name>): root class hl-<name> */
      #labels.hl-red .lm.sel .chip, #labels.hl-pulse .lm.sel .chip { background: ${C.pin}; color: ${C.paper}; }
      #labels.hl-red .lm.sel .tail path.f, #labels.hl-pulse .lm.sel .tail path.f { fill: ${C.pin}; }
      #labels.hl-caret .lm.sel::before { content: ""; position: absolute; left: 50%; bottom: 100%; width: 21px; height: 15px; margin: 0 0 3px -10px;
        background: url("data:image/svg+xml,${encodeURIComponent(`<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 7 5' shape-rendering='crispEdges'><path d='M0 0h7v2h-1v1h-1v1h-1v1h-1v-1h-1v-1h-1v-1h-1z' fill='${C.ink}'/><path d='M1 1h5v1h-1v1h-1v1h-1v-1h-1v-1h-1z' fill='${C.pin}'/></svg>`)}") 0 0 / 100% 100%;
        image-rendering: pixelated; animation: tfbob .9s steps(1) infinite; }
      @keyframes tfbob { 50% { transform: translateY(-3px); } }
      #labels.hl-raised .lm.sel .chip, #labels.hl-raised .lm.sel .tail { transform: translateY(-3px); }
      #labels.hl-raised .lm.sel .chip { box-shadow: 3px 5px 0 rgba(20,22,28,.75); }
      #labels.hl-pulse .lm.sel .chip { position: relative; }
      #labels.hl-pulse .lm.sel .chip::after { content: ""; position: absolute; inset: -2px; border: 2px solid ${C.pin}; pointer-events: none;
        animation: tfpulse 1.4s steps(4, end) infinite; }
      @keyframes tfpulse { 0% { inset: -2px; opacity: 1; } 100% { inset: -10px; opacity: 0; } }
      @media (prefers-reduced-motion: reduce) { #labels .lm.sel::before, #labels .lm.sel .chip::after { animation: none; } }
      #card .x { position: absolute; top: 4px; right: 6px; border: 0; background: none; color: ${C.ink}; font: 20px/1 "${U.fonts.label}", monospace; cursor: pointer; padding: 2px 4px; }
      @media (max-width: ${U.phone_px}px) { #card { font-size: calc(14px * var(--tf-bs, 1)); font-size: round(calc(14px * var(--tf-bs, 1)), var(--tf-snap, .01px)); } }
    `;
    document.head.appendChild(css);
    // pixel tail (pointer) under the chip: ink outline, paper fill, tip = anchor
    const TAIL = `<svg class="tail" viewBox="0 0 10 6" shape-rendering="crispEdges"><path d="M0 0h10v2H9v1H8v1H7v1H6v1H4V5H3V4H2V3H1V2H0z" fill="${C.ink}"/><path class="f" d="M2 0h6v2H7v1H6v1H4V3H3V2H2z" fill="${C.paper}"/></svg>`;
    const items = data.labels.map(l => {
      const el = document.createElement("div");
      el.className = "lb " + (l.k === "d" ? "ds" : "lm");
      if (l.k === "d") el.textContent = l.n;
      else {
        el.innerHTML = `<span class="chip"></span>${TAIL}`;
        el.firstChild.textContent = l.n;
        el.onclick = ev => { ev.stopPropagation(); open(it); };
      }
      root.appendChild(el);
      const it = { l, el, w: 0, h: 0, shown: false, x: -1e9, y: -1e9 };
      return it;
    });
    const lms = items.filter(i => i.l.k === "l"), dss = items.filter(i => i.l.k === "d");
    let on = true, phone = null, sel = null, raf = 0;
    // #18 every UI box labels keep clear of (the landmark card is added per layout: it moves with its label)
    const UI_IDS = ["title", "prog", "tools", "dice", "zoom", "credits", "linecard"];
    const LY = opts.layout || {}, PK = LY.card || {}, SH = LY.sheet || {};
    const isPhone = opts.isPhone || (() => innerWidth < U.phone_px);
    let ui = null;
    const uiChanged = () => { ui = null; req(); };
    const rectOf = e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
    const area = (a, b) => Math.max(0, Math.min(a[2], b[2]) - Math.max(a[0], b[0])) * Math.max(0, Math.min(a[3], b[3]) - Math.max(a[1], b[1]));
    // #18 desktop popover: pixel arrow (8 x 13 art px) on the card side next to the label; ink outline, paper fill
    const AP = PK.arrow_px ?? 2;
    const arrowSvg = right => {
      let p = "";
      for (let c = 0; c <= 7; c++) for (let y = 0; y < 13; y++) {
        const d = Math.abs(y - 6); if (d > c) continue;
        p += `<rect x="${right ? c : 7 - c}" y="${y}" width="1" height="1" fill="${c < 7 && d === c ? C.ink : C.paper}"/>`;
      }
      return `<svg class="arrow" width="${8 * AP}" height="${13 * AP}" viewBox="0 0 8 13" style="${right ? "left" : "right"}:${-8 * AP}px">${p}</svg>`;
    };
    // Desktop: beside the label (right if it fits, else left), card top tip_dy_px above the label middle; candidates
    // also above / below the label and moved off UI boxes; best = least overlap (screen edge, UI boxes, the label),
    // then the preferred side. Always fully on screen. Phone: bottom sheet (CSS). Returns the card rect.
    let arrowSide = null;
    function placeCard(o, s, placed) {
      if (card.hidden || !sel) return null;
      if (isPhone()) {
        if (arrowSide !== null || card.style.top) { card.querySelector(".arrow")?.remove(); arrowSide = null; card.style.left = card.style.top = ""; }
        return rectOf(card);
      }
      const E = PK.edge_px ?? 10, G = PK.gap_px ?? 18, W = card.offsetWidth, h = card.offsetHeight, vw = innerWidth, vh = innerHeight;
      let r;
      if (placed) r = [sel.x, sel.y, sel.x + sel.w, sel.y + sel.h - 6];   // chip (without the pointer tail)
      else { const ax = o.x + sel.l.x * s, ay = o.y + sel.l.y * s; r = [ax - 4, ay - 8, ax + 4, ay]; }
      const tipY = (r[1] + r[3]) / 2, tipX = (r[0] + r[2]) / 2;
      const clampY = y => Math.round(Math.max(E, Math.min(vh - h - E, y))), clampX = x => Math.round(Math.max(E, Math.min(vw - W - E, x)));
      const top0 = clampY(tipY - (PK.tip_dy_px ?? 30));
      const pref = r[2] + G + W <= vw - E || r[0] - G - W < E;   // right side fits (or neither does)
      const cands = [];
      for (const right of [pref, !pref]) {
        const x = right ? r[2] + G : r[0] - G - W, tops = [top0];
        for (const b of ui) if (b[0] < x + W && x < b[2]) tops.push(clampY(b[1] - G / 2 - h), clampY(b[3] + G / 2));
        for (const t of tops) { const ay = tipY - t - 13 * AP / 2, beside = ay >= 2 && ay <= h - 13 * AP - 2;   // arrow fits: label middle beside the card
          cands.push({ x, top: t, side: right, pen: (right === pref ? 0 : 1) + (beside ? 0 : 3) + Math.abs(t - top0) * 0.01 }); }
      }
      for (const t of [r[3] + G, r[1] - G - h]) cands.push({ x: clampX(tipX - W / 2), top: Math.round(t), side: null, pen: 40 });
      let best = null;
      for (const c of cands) {
        const q = [c.x, c.top, c.x + W, c.top + h], inside = area(q, [E, E, vw - E, vh - E]);
        let cost = (W * h - inside) * 10 + area(q, r) * 5 + c.pen * 100;
        for (const b of ui) cost += area(q, b);
        if (!best || cost < best.cost) best = { ...c, cost };
      }
      const x = clampX(best.x), top = clampY(best.top);
      card.style.left = x + "px"; card.style.top = top + "px";
      // arrow only while the label middle is beside the card (side placements)
      const ay = Math.round(tipY - top - 13 * AP / 2), show = best.side !== null && x === Math.round(best.x) && ay >= 2 && ay <= h - 13 * AP - 2;
      const side = show ? (best.side ? "r" : "l") : "";   // which arrow is in the card ("" = none)
      if (side !== arrowSide) { card.querySelector(".arrow")?.remove(); if (show) card.insertAdjacentHTML("beforeend", arrowSvg(best.side)); arrowSide = side; }
      if (show) card.querySelector(".arrow").style.top = ay - 2 + "px";
      return [x, top, x + W, top + h];
    }

    function measure() {
      const p = innerWidth < U.phone_px;
      if (p === phone) return;
      phone = p;
      root.style.setProperty("--fs", "0px");
      for (const it of items) {
        const fs = U.size_px[(it.l.k === "d" ? "district" : "landmark") + (phone ? "_phone" : "")];
        it.el.style.setProperty("--fs", fs + "px");
        it.el.style.display = "block";
        it.el.style.transform = "translate(-9999px,0)";
      }
      for (const it of items) { it.w = it.el.offsetWidth; it.h = it.el.offsetHeight; it.el.style.display = "none"; it.shown = false; }
    }
    function scaleNow() {  // CSS px per map px
      const ti = viewer.world.getItemAt(0);
      if (!ti) return 0;
      const a = ti.imageToViewerElementCoordinates(new OpenSeadragon.Point(0, 0), true);
      const b = ti.imageToViewerElementCoordinates(new OpenSeadragon.Point(W, 0), true);
      return (b.x - a.x) / W;
    }
    function layout() {
      raf = 0;
      const ti = viewer.world.getItemAt(0);
      if (!ti || !on) { for (const it of items) if (it.shown) { it.el.style.display = "none"; it.shown = false; } return; }
      measure();
      const o = ti.imageToViewerElementCoordinates(new OpenSeadragon.Point(0, 0), true);
      const s = scaleNow(), vp = viewer.viewport;
      const homeS = s * vp.getHomeZoom() / vp.getZoom(true);   // scale of the default (whole-map) view
      const n = Math.round(U.default_count * Math.pow(Math.max(1, s / homeS), U.grow_power));
      const vw = innerWidth, vh = innerHeight, pad = U.pad_px, boxes = [];
      // #6 A34: never under a UI box (about box, progress chip, controls, credits, info card); rects cached, refreshed
      // when the layout changes (index.html place() -> uiChanged, resize, card open/close)
      if (!ui) ui = UI_IDS.map(i => document.getElementById(i)).filter(e => e && !e.hidden && e.offsetWidth).map(rectOf);
      const uiNow = [...ui];   // + the landmark card (phone sheet: before the selected label; desktop: placed beside it)
      const free = (x0, y0, x1, y1) => {
        if (x0 < 2 || y0 < 2 || x1 > vw - 2 || y1 > vh - 2) return false;
        for (const b of uiNow) if (x0 < b[2] + pad && b[0] < x1 + pad && y0 < b[3] + pad && b[1] < y1 + pad) return false;
        for (const b of boxes) if (x0 < b[2] + pad && b[0] < x1 + pad && y0 < b[3] + pad && b[1] < y1 + pad) return false;
        return true;
      };
      const want = new Set();
      const tryLm = it => {
        const ax = o.x + it.l.x * s, ay = o.y + it.l.y * s;
        const x0 = Math.round(ax - it.w / 2), y0 = Math.round(ay - it.h);
        if (!free(x0, y0, x0 + it.w, y0 + it.h)) return;
        boxes.push([x0, y0, x0 + it.w, y0 + it.h]); want.add(it); it.x = x0; it.y = y0;
      };
      const offs = [[0, 0], [0, -1], [0, 1], [-1, 0], [1, 0], [0, -2], [0, 2]];
      const tryDs = it => {
        if (s > U.district_max_scale) return;
        const ax = o.x + it.l.x * s, ay = o.y + it.l.y * s;
        for (const [dx, dy] of offs) {
          const x0 = Math.round(ax - it.w / 2 + dx * it.w * 0.6), y0 = Math.round(ay - it.h / 2 + dy * it.h * 1.6);
          if (free(x0, y0, x0 + it.w, y0 + it.h)) { boxes.push([x0, y0, x0 + it.w, y0 + it.h]); want.add(it); it.x = x0; it.y = y0; return; }
        }
      };
      if (sel && isPhone()) { const c = placeCard(o, s, false); if (c) uiNow.push(c); }
      if (sel) tryLm(sel);
      if (sel && !isPhone()) { const c = placeCard(o, s, want.has(sel)); if (c) uiNow.push(c); }
      const top = Math.min(3, n);
      lms.slice(0, top).forEach(tryLm);
      dss.forEach(tryDs);
      lms.slice(top, n).forEach(tryLm);
      for (const it of items) {
        const w = want.has(it);
        if (w) it.el.style.transform = `translate(${it.x}px,${it.y}px)`;
        if (w !== it.shown) { it.el.style.display = w ? "block" : "none"; it.shown = w; }
      }
    }
    const req = () => { if (!raf) raf = requestAnimationFrame(layout); };
    viewer.addHandler("update-viewport", req);
    viewer.addHandler("open", req);
    addEventListener("resize", () => { phone = null; ui = null; req(); });

    function close() {
      if (card.hidden && !sel) return;
      card.hidden = true; ui = null; arrowSide = null;
      if (sel) sel.el.classList.remove("sel");
      sel = null; req();
    }
    // quiet = only measure (dice: the card is closed again at once; no pan)
    function open(it, quiet) {
      if (sel) sel.el.classList.remove("sel");
      sel = it; it.el.classList.add("sel"); arrowSide = null;
      const l = it.l, K = U.card;
      card.innerHTML = `<button class="x" aria-label="${K.close}" title="${K.close}">×</button><h3></h3>${l.d ? "<p></p>" : ""}<div class="row"><button class="act">${K.zoom}</button>${l.w ? `<a target="_blank" rel="noopener">${K.wiki} ↗</a>` : ""}</div>`;
      card.querySelector("h3").textContent = l.n;
      if (l.d) card.querySelector("p").textContent = l.d;
      if (l.w) card.querySelector("a").href = K.wiki_base + encodeURIComponent(l.w.replace(/ /g, "_"));
      card.querySelector(".x").onclick = close;
      card.querySelector(".act").onclick = () => {
        const vp = viewer.viewport, cs = vp.getContainerSize();
        vp.zoomTo(Math.max(vp.getZoom(), K.zoom_to * W / cs.x));
        vp.panTo(new OpenSeadragon.Point(l.x / W, l.y / W));
      };
      card.hidden = false; ui = null;
      if (quiet) return;
      layout();   // place the card now (no frame with the card at its old place)
      // #18 phone: a landmark under the sheet (or under the top edge / off the side) is panned into the free map above it
      const ti = viewer.world.getItemAt(0);
      if (isPhone() && ti) {
        const a = ti.imageToViewerElementCoordinates(new OpenSeadragon.Point(l.x, l.y), true), top = card.getBoundingClientRect().top;
        const m = SH.pan_margin_px ?? 40, dx = a.x < m || a.x > innerWidth - m ? a.x - innerWidth / 2 : 0;
        const dy = a.y > top - m || a.y - it.h < m ? a.y - top * (SH.pan_to ?? 0.6) : 0;
        if (dx || dy) { const vp = viewer.viewport; vp.panBy(vp.deltaPointsFromPixels(new OpenSeadragon.Point(dx, dy))); vp.applyConstraints(); }
      }
    }
    viewer.addHandler("canvas-click", e => { if (e.quick && sel) close(); });
    addEventListener("keydown", e => { if (e.key === "Escape") close(); });
    // #18 fix: press feedback on the card buttons that also works on touch (:active is unreliable there): .pr while pressed
    card.addEventListener("pointerdown", e => { const b = e.target.closest("a, button.act"); if (b) b.classList.add("pr"); });
    for (const t of ["pointerup", "pointercancel"]) addEventListener(t, () => { for (const b of card.querySelectorAll(".pr")) b.classList.remove("pr"); }, true);
    // phone sheet: swipe down on it = close
    let sy = null;
    card.addEventListener("touchstart", e => { sy = e.touches.length === 1 ? e.touches[0].clientY : null; }, { passive: true });
    card.addEventListener("touchend", e => {
      if (sy != null && isPhone() && e.changedTouches[0].clientY - sy > (SH.swipe_px ?? 40)) close();
      sy = null;
    }, { passive: true });

    function set(v) { on = v; if (!on) close(); req(); }
    const F = document.fonts;  // re-measure once the pixel fonts are in (widths change)
    if (F) Promise.all([F.load(`14px "${U.fonts.label}"`), F.load(`16px "${U.fonts.district}"`)]).catch(() => 0).then(() => { phone = null; req(); });
    req();
    return { set, get on() { return on; }, open: (i, quiet) => open(lms[i], quiet), close, lms, layout, items, uiChanged };   // lms / close: #11 dice
  }
  return { init };
})();
