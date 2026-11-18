// #22 "in view" list (owner pick: option a, 2026-11-13). Box top left: "in view N" + the landmarks whose anchor is on
// screen, in rank order (curated first). Tap a row = same as tapping its label (card opens, Umami "inview" event).
// Phone: starts closed as a small pill (tap to open); a row tap closes it again so the map + card stay free.
// Config ui.inview (config.json ui_inview). Work: on map "change" at most every throttle_ms (+ one trailing check),
// pure math per landmark (no DOM reads); the DOM changes only when the set of landmarks in view changes, rows are made
// once per landmark and reused. No canvas, no per-frame timer (DECISIONS T28 / T29).
"use strict";
window.TinyInview = (() => {
  function init(L, map, C = {}) {
    const $ = i => document.getElementById(i), isPh = () => TF.isPhone();
    const K = C.colours || {}, T = C.text || {};
    const css = document.createElement("style");
    css.textContent = `
      #lstack { position: fixed; left: calc(var(--tf-edge, 10px) + var(--tf-vl, 0px)); top: calc(max(var(--tf-edge, 10px), env(safe-area-inset-top)) + var(--tf-vt, 0px)); z-index: 5; display: flex;
                flex-direction: column; align-items: flex-start; gap: var(--tf-gap, 6px); max-width: var(--iv-max, 60vw); }
      #lstack > .box { position: relative; max-width: 100%; }
      #iv { padding: 4px; width: var(--iv-w, 210px); }
      #iv .hd { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin: 0; padding: 0 2px; white-space: nowrap; cursor: pointer;
                -webkit-tap-highlight-color: transparent; }
      #iv .hd b { font-weight: 400; }
      #iv .hd > span { display: flex; gap: 6px; align-items: center; }
      #iv .n { display: inline-grid; place-items: center; min-width: 10px; height: 14px; padding: 0 3px; background: ${K.ink}; color: ${K.paper};
               font: 700 10px/1 "Silkscreen", ui-monospace, monospace; }
      #iv .car { width: 10px; height: 10px; flex: none; shape-rendering: crispEdges; }
      #iv.closed { width: auto; } #iv.closed .ivl, #iv.closed .ivm { display: none; }
      #iv:not(.closed) .hd { margin-bottom: 3px; padding-bottom: 3px; border-bottom: 2px solid ${K.ink}; }
      #iv .ivl { display: flex; flex-direction: column; }
      #iv .ivr { display: flex; align-items: center; gap: 6px; width: 100%; box-sizing: border-box; margin: 0; padding: 2px 4px 3px; border: 0; background: none;
                 font: inherit; color: inherit; text-align: left; cursor: pointer; white-space: nowrap; -webkit-tap-highlight-color: transparent; }
      #iv .ivr > span { overflow: hidden; text-overflow: ellipsis; min-width: 0; }
      #iv .ivr .pin { flex: none; width: 6px; height: 6px; border: 2px solid ${K.ink}; background: ${K.pin}; }
      @media (hover: hover) { #iv .ivr:hover { background: ${K.ink}; color: ${K.paper}; } #iv .ivr:hover .pin { border-color: ${K.paper}; } }
      #iv .ivr:active, #iv .ivr:focus-visible { background: ${K.pin}; color: ${K.paper}; outline: none; }
      #iv .ivr + .ivr { border-top: 1px dashed ${K.todo}; }
      #iv .ivm { padding: 3px 4px 0; color: ${K.mute}; font-size: .8em; white-space: nowrap; }
      #iv .ivm:empty { display: none; }
      #labels .lm.ivhl .chip { background: ${K.ink}; color: ${K.paper}; }
    `;
    document.head.append(css);
    const de = document.documentElement;
    const stack = $("lstack") || Object.assign(document.createElement("div"), { id: "lstack" });
    if (!stack.isConnected) document.body.append(stack);
    const box = Object.assign(document.createElement("div"), { id: "iv", className: "box" });
    const hd = document.createElement("div"), list = document.createElement("div"), more = document.createElement("div");
    hd.className = "hd"; hd.setAttribute("role", "button"); hd.tabIndex = 0; list.className = "ivl"; more.className = "ivm";
    box.append(hd, list, more); stack.prepend(box);
    const car = open => `<svg class="car" viewBox="0 0 5 5" aria-hidden="true"><path fill="currentColor" d="${open ? "M0 1h5v1h-5zM1 2h3v1h-3zM2 3h1v1h-1z" : "M1 0h1v5h-1zM2 1h1v3h-1zM3 2h1v1h-1z"}"/></svg>`;
    hd.innerHTML = `<b></b><span><span class="n">0</span>${car(false)}</span>`;
    const t = (s, v) => window.TFL ? TFL.t(s, v) : s;   // T43 German mode
    hd.querySelector("b").textContent = t(T.title || "in view");
    const nEl = hd.querySelector(".n"), carEl = hd.querySelector(".car path");
    const uiChanged = () => L.uiChanged();

    // width: config width, never past the language switch (top right) on narrow screens
    const fit = () => {
      const Ly = TF.L(), edge = Ly.edge_px ?? 10, gap = Ly.gap_px ?? 6, pg = $("langSw");
      const right = pg && !pg.hidden && pg.offsetWidth ? pg.getBoundingClientRect().left : innerWidth - edge;
      de.style.setProperty("--iv-max", Math.max(C.min_w_px ?? 120, right - edge - gap * 2) + "px");
      de.style.setProperty("--iv-w", (C.width_px ?? 210) + "px");
    };
    fit(); addEventListener("resize", fit);
    if (window.ResizeObserver) { const ro = new ResizeObserver(() => uiChanged()); ro.observe(stack); const pg = $("prog"); if (pg) new ResizeObserver(fit).observe(pg); }

    let closed = isPh() && !C.phone_open, n = 0, ids = [], key = "";
    const head = () => {
      nEl.textContent = n; box.classList.toggle("closed", closed); hd.setAttribute("aria-expanded", !closed);
      carEl.setAttribute("d", closed ? "M1 0h1v5h-1zM2 1h1v3h-1zM3 2h1v1h-1z" : "M0 1h5v1h-5zM1 2h3v1h-3zM2 3h1v1h-1z");
    };
    hd.onclick = () => { closed = !closed; head(); if (!closed) fill(); };
    hd.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); hd.onclick(); } };

    const hl = (i, on) => { const it = L.lms[i]; if (it) it.el.classList.toggle("ivhl", on); };
    const rows = new Map();   // landmark index -> row button (made once)
    const row = i => {
      let b = rows.get(i);
      if (b) return b;
      const l = L.lms[i].l;
      b = document.createElement("button"); b.className = "ivr"; b.type = "button";
      b.innerHTML = `<i class="pin"></i><span></span>`; b.lastChild.textContent = t(l.n);
      b.onclick = () => {
        hl(i, false); L.open(i); TF.track("inview", { poi: l.n });   // #10 analytics
        if (isPh()) { closed = true; head(); }
      };
      b.onpointerenter = e => { if (e.pointerType === "mouse") hl(i, true); };
      b.onpointerleave = () => hl(i, false);
      rows.set(i, b); return b;
    };
    const fill = () => {
      if (closed) return;   // closed: only the count changes
      const max = isPh() ? C.max_rows_phone ?? 6 : C.max_rows ?? 8;
      list.replaceChildren(...ids.slice(0, max).map(row));
      more.textContent = ids.length > max ? t(T.more || "+{n} more · zoom in", { n: ids.length - max }) : ids.length ? "" : t(T.none || "no landmark here · zoom out");
    };
    if (window.TFL) TFL.on(() => { hd.querySelector("b").textContent = t(T.title || "in view"); rows.clear(); fill(); uiChanged(); });

    // landmarks with the anchor on screen (margin_px inside the edge), rank order
    const calc = () => {
      tmr = 0; last = performance.now();
      const m = C.margin_px ?? 8, vw = map.vw, vh = map.vh, out = [];
      for (let i = 0; i < L.lms.length; i++) { const l = L.lms[i].l, [x, y] = map.toScreen(l.x, l.y); if (x > m && x < vw - m && y > m && y < vh - m) out.push(i); }
      const k = out.join(",");
      if (k === key) return;
      key = k; ids = out; n = out.length; head(); fill();
    };
    let last = -1e9, tmr = 0;
    const onChange = () => {
      if (tmr) return;
      const wait = (C.throttle_ms ?? 150) - (performance.now() - last);
      if (wait <= 0) calc(); else tmr = setTimeout(calc, wait);   // trailing check: the list matches the view once it holds
    };
    map.on("change", onChange);
    head(); calc(); fit(); uiChanged();
    return { box, refresh: calc };
  }
  return { init };
})();
