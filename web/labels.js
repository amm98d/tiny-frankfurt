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
      #card { position: fixed; z-index: 6; left: var(--tf-edge, 8px); bottom: var(--tf-card-b, calc(max(2px, env(safe-area-inset-bottom)) + 26px)); width: var(--tf-card-w, min(320px, calc(100vw - 16px))); box-sizing: border-box;
        box-sizing: border-box; padding: 9px 11px 10px; background: ${C.paper}; color: ${C.ink}; border: 2px solid ${C.ink};
        box-shadow: 3px 3px 0 ${C.ink}; font: calc(14.5px * var(--tf-bs, 1))/calc(1.45 * var(--tf-lh, 1)) var(--tf-body, "${U.fonts.label}", ui-monospace, monospace);
        font-size: round(calc(14.5px * var(--tf-bs, 1)), var(--tf-snap, .01px)); }
      #card h3 { margin: 0 22px 4px 0; font: 400 19px/1.1 "${U.fonts.label}", ui-monospace, monospace; }
      #card p { margin: 0 0 8px; letter-spacing: var(--tf-ls, 0); }
      #card .row { display: flex; gap: 8px; }
      #card a, #card button.act { padding: 3px 8px 4px; border: 2px solid ${C.ink}; background: ${C.paper}; color: ${C.ink}; font: 14px/1.15 "${U.fonts.label}", ui-monospace, monospace;
        text-decoration: none; cursor: pointer; box-shadow: 2px 2px 0 ${C.ink}; }
      #card a:active, #card button.act:active { transform: translate(2px,2px); box-shadow: none; }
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
    const UI_IDS = ["title", "prog", "ctrl", "credits", "card", "linecard"];
    let ui = null;
    const uiChanged = () => { ui = null; req(); };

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
      if (!ui) ui = UI_IDS.map(i => document.getElementById(i)).filter(e => e && !e.hidden && e.offsetWidth)
        .map(e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; });
      const free = (x0, y0, x1, y1) => {
        if (x0 < 2 || y0 < 2 || x1 > vw - 2 || y1 > vh - 2) return false;
        for (const b of ui) if (x0 < b[2] + pad && b[0] < x1 + pad && y0 < b[3] + pad && b[1] < y1 + pad) return false;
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
      if (sel) tryLm(sel);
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
      card.hidden = true; ui = null;
      if (sel) sel.el.classList.remove("sel");
      sel = null;
    }
    function open(it) {
      if (sel) sel.el.classList.remove("sel");
      sel = it; it.el.classList.add("sel");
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
      req();
    }
    viewer.addHandler("canvas-click", e => { if (e.quick && sel) close(); });
    addEventListener("keydown", e => { if (e.key === "Escape") close(); });

    function set(v) { on = v; if (!on) close(); req(); }
    const F = document.fonts;  // re-measure once the pixel fonts are in (widths change)
    if (F) Promise.all([F.load(`14px "${U.fonts.label}"`), F.load(`16px "${U.fonts.district}"`)]).catch(() => 0).then(() => { phone = null; req(); });
    req();
    return { set, get on() { return on; }, open: i => open(lms[i]), close, lms, layout, items, uiChanged };   // lms / close: #11 dice
  }
  return { init };
})();
