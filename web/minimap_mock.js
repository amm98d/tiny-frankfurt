// #13 minimap: PARKED mock (owner 2026-11-13: liked b best, c not bad, not convinced). Loaded by index.html only with
// ?minimap=b|c; normal visitors never load this file. From commit 3bfd740 (web/mock_mm_iv.js; option a only there).
// owner 2026-11-17: no layer, no new button: the "work in progress" chip (#prog, bottom left) is the switch. Tap it ->
// it grows upward in the same spot into the minimap (progress line stays inside, at the bottom); tap again or x = chip.
//   b = iso thumbnail of the map (the districts so far) + dim around the red view box
//   c = "where in frankfurt": whole city outline + coming-soon squares + tiles + red view box
// Drag / tap on the thumbnail moves the map. ?mmopen=1 = open at start. Phone: it closes when a sheet (card, history)
// opens and never grows into the control column or the top boxes.
// All DOM (SVG + <image> tiles): no extra canvas, no CSS filter / blend (DECISIONS T29).
"use strict";
(() => {
  const q = new URLSearchParams(location.search), MM = q.get("minimap");
  const map = window.tinyMap;
  if (!map) return;
  const $ = i => document.getElementById(i);
  const K = { ink: "#20232b", paper: "#f6f0df", red: "#d8452f", mute: "#6b6a66", todo: "#cdc3ab", bg: "#e6dfcc" };
  const NS = "http://www.w3.org/2000/svg";
  const el = (tag, attrs = {}, html = "") => { const e = document.createElement(tag); for (const k in attrs) e.setAttribute(k, attrs[k]); if (html) e.innerHTML = html; return e; };
  const sv = (tag, attrs = {}) => { const e = document.createElementNS(NS, tag); for (const k in attrs) e.setAttribute(k, attrs[k]); return e; };
  const until = f => new Promise(r => { const t = () => { const v = f(); if (v) r(v); else setTimeout(t, 100); }; t(); });
  const isPh = () => TF.isPhone();
  const uiChanged = () => { if (window.tinyLabels) tinyLabels.uiChanged(); };

  const css = el("style");
  css.textContent = `
  #prog.mk { cursor: pointer; }
  #prog.mk .mmp { display: none; cursor: default; }
  #prog.mk.open { display: grid; grid-template-columns: auto 1fr; align-items: center; }   /* panel on top, chip row under it */
  #prog.mk.open .mmp { display: block; grid-column: 1 / -1; grid-row: 1; }
  #prog .mmp .hd { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin: 0 1px 4px; white-space: nowrap; }
  #prog .mmp svg.th { display: block; background: ${K.bg}; outline: 2px solid ${K.ink}; cursor: grab; touch-action: none; image-rendering: pixelated; margin: 2px 2px 6px; }
  #prog .mmp svg.th:active { cursor: grabbing; }
  html:not(.ph) .mk-ph { display: none; }   /* phone chip shows only "work in progress": the squares go in the panel head */
  .mk-hint { color: ${K.mute}; font-size: .78em; white-space: nowrap; }
  .mk-x { border: 0; background: none; padding: 0 2px; font: 18px/1 "Pixelify Sans", monospace; color: ${K.ink}; cursor: pointer; }
  @media (hover: hover) { .mk-x:hover { color: ${K.red}; } #prog.mk:not(.open):hover { outline: 2px solid ${K.red}; } }
  `;
  document.head.append(css);

  const view = () => { const a = map.toMap(0, 0), b = map.toMap(map.vw, map.vh); return [a[0], a[1], b[0], b[1]]; };

  // ---------------------------------------------------------------------------------------------- minimap
  // the district thumbnail as <image> tiles of one DZI level, in map px (viewBox = map px)
  // #24 city mode: files of the sparse city pyramid (TF.city.pyr) over vb (map px); vbW = vb width in map px
  const thumbTiles = (g, cssW, vb) => {
    const S = TF.source, CY = TF.city; if (!S) return;
    if (CY) {
      const P = CY.pyr, B = CY.box, maxL = CY.levels - 1, FILE = CY.tile, FS = TF.fileSplit || 1;
      const l = Math.max(0, Math.min(maxL, maxL + Math.ceil(Math.log2(cssW * (devicePixelRatio || 1) * 1.25 / vb[2]))));
      const f = 2 ** (maxL - l), t = FILE * f, lw = Math.ceil(P.w / f), lh = Math.ceil(P.h / f);
      for (let y = Math.floor((B[1] - P.oy) / t); y * t < B[3] - P.oy; y++) for (let x = Math.floor((B[0] - P.ox) / t); x * t < B[2] - P.ox; x++) {
        const u = TF.tileUrl(l, x * FS, y * FS); if (u.endsWith("?v=0")) continue;   // no district there
        g.append(sv("image", { href: u, x: P.ox + x * t, y: P.oy + y * t, width: Math.min(FILE, lw - x * FILE) * f, height: Math.min(FILE, lh - y * FILE) * f, preserveAspectRatio: "none" }));
      }
      return;
    }
    cssW *= S.w / vb[2];   // one district (no city): the district's share of vb
    const maxL = Math.ceil(Math.log2(Math.max(S.w, S.h)));
    const l = Math.max(0, Math.min(maxL, Math.ceil(Math.log2(cssW * (devicePixelRatio || 1) * 1.25 * 2 ** maxL / S.w))));
    const f = 2 ** (maxL - l), lw = Math.ceil(S.w / f), lh = Math.ceil(S.h / f), T = S.tile, ov = S.overlap;
    for (let y = 0; y < Math.ceil(lh / T); y++) for (let x = 0; x < Math.ceil(lw / T); x++) {
      const x0 = x * T - (x ? ov : 0), y0 = y * T - (y ? ov : 0);
      const w = Math.min(lw, (x + 1) * T + ov) - x0, h = Math.min(lh, (y + 1) * T + ov) - y0;
      g.append(sv("image", { href: `${S.base}${l}/${x}_${y}.${S.fmt}`, x: x0 * f, y: y0 * f, width: w * f, height: h * f, preserveAspectRatio: "none" }));
    }
  };
  // pointer on a thumbnail svg (viewBox vb = [x, y, w, h] in map px): drag = pan (immediate), tap = glide there
  const dragNav = (svg, vb) => {
    let down = null;
    const toMapPt = e => { const r = svg.getBoundingClientRect(), b = vb(); return [b[0] + (e.clientX - r.left) / r.width * b[2], b[1] + (e.clientY - r.top) / r.height * b[3]]; };
    svg.addEventListener("pointerdown", e => { if (e.button) return; down = { x: e.clientX, y: e.clientY, moved: false }; svg.setPointerCapture(e.pointerId); e.preventDefault(); });
    svg.addEventListener("pointermove", e => {
      if (!down) return;
      if (!down.moved && Math.hypot(e.clientX - down.x, e.clientY - down.y) < 4) return;
      down.moved = true; const m = toMapPt(e); map.set(map.s, m[0], m[1]);
    });
    svg.addEventListener("pointerup", e => { if (down && !down.moved) { const m = toMapPt(e); map.animTo(map.target().s, m[0], m[1]); } down = null; });
    svg.addEventListener("pointercancel", () => { down = null; });
  };
  // view rect + dim around it; min size so it stays findable when zoomed in
  const viewMarks = (svg, minPx, noDim) => {
    const dim = sv("path", { "fill-rule": "evenodd", fill: "rgba(32,35,43,.32)" });
    const rc = sv("rect", { fill: "none", stroke: K.red, "stroke-width": 2, "vector-effect": "non-scaling-stroke", "shape-rendering": "crispEdges" });
    svg.append(...(noDim ? [] : [dim]), rc);
    return (vb, clampTo) => {
      let [x0, y0, x1, y1] = view();
      if (clampTo) { x0 = Math.max(clampTo[0], x0); y0 = Math.max(clampTo[1], y0); x1 = Math.min(clampTo[2], x1); y1 = Math.min(clampTo[3], y1); }
      const r = svg.getBoundingClientRect(), k = r.width ? vb[2] / r.width : 1, mn = minPx * k;
      if (x1 - x0 < mn) { const c = (x0 + x1) / 2; x0 = c - mn / 2; x1 = c + mn / 2; }
      if (y1 - y0 < mn) { const c = (y0 + y1) / 2; y0 = c - mn / 2; y1 = c + mn / 2; }
      const i = k;   // stroke inside the rect edge
      rc.setAttribute("x", x0 + i); rc.setAttribute("y", y0 + i); rc.setAttribute("width", Math.max(0, x1 - x0 - 2 * i)); rc.setAttribute("height", Math.max(0, y1 - y0 - 2 * i));
      dim.setAttribute("d", `M${vb[0]} ${vb[1]}h${vb[2]}v${vb[3]}h${-vb[2]}zM${x0} ${y0}V${y1}H${x1}V${y0}z`);
    };
  };

  // whole city (iso, map px): soon squares + city line + the tiles; vb = city outline + pad (b and c)
  const citySvg = d => {
    const xs = [], ys = [];
    for (const r of d.city) for (let i = 0; i < r.length; i += 2) { xs.push(r[i]); ys.push(r[i + 1]); }
    const pad = 600, vb = [Math.min(...xs, 0) - pad, Math.min(...ys, 0) - pad, 0, 0];
    vb[2] = Math.max(...xs, map.W) + pad - vb[0]; vb[3] = Math.max(...ys, map.H) + pad - vb[1];
    const svg = sv("svg", { class: "th", viewBox: vb.join(" ") });
    svg.append(sv("path", { fill: K.todo, d: d.soon.map(p => "M" + p.join(" ").replace(/(\S+ \S+) /g, "$1L") + "z").join("") }));
    const g = sv("g"); svg.append(g);
    svg.append(sv("path", { fill: "none", stroke: "#8a806a", "stroke-width": 2, "vector-effect": "non-scaling-stroke", d: d.city.map(p => "M" + p.join(" ").replace(/(\S+ \S+) /g, "$1L") + "z").join("") }));
    return { svg, g, vb };
  };

  // the #prog chip grows into the minimap (look = "b" | "c")
  async function minimapChip(look) {
    const d = await until(() => TF.progress), box = $("prog");
    let svg, g, vb;
    if (look === "c") ({ svg, g, vb } = citySvg(d));
    else { const B = map.box; vb = [B[0], B[1], B[2] - B[0], B[3] - B[1]]; svg = sv("svg", { class: "th", viewBox: vb.join(" ") }); g = sv("g"); svg.append(g); }
    const pan = el("div", { class: "mmp" });
    pan.innerHTML = `<div class="hd"><span>${look === "c" ? "where in frankfurt" : "your view"}</span><span class="mk-hint mk-ph">${d.done} of ${d.total} squares</span><button class="mk-x" aria-label="close">×</button></div>`;
    pan.append(svg);
    box.classList.add("mk"); box.append(pan);   // after the chip svg: progress.js redraws the first svg
    box.setAttribute("role", "button"); box.setAttribute("tabindex", "0");
    const marks = viewMarks(svg, look === "c" ? 7 : 6, look === "c");
    const upd = () => { if (box.classList.contains("open")) marks(vb, look === "c" ? null : [vb[0], vb[1], vb[0] + vb[2], vb[1] + vb[3]]); };
    // size: wanted width, but never into the control column (right) or over the top boxes (EN | DE, in-view box)
    const size = () => {
      const ph = isPh(), want = look === "c" ? (ph ? 230 : 260) : (ph ? 200 : 240);
      const k = $("ctrl").getBoundingClientRect(), r = box.getBoundingClientRect();
      const maxW = (k.width ? k.left : innerWidth) - r.left - 8 - 24;
      const chip = [...box.children].filter(c => c !== pan).reduce((h, c) => Math.max(h, c.getBoundingClientRect().height), 0);
      const top = Math.max(...["langSw", "lstack"].map(i => { const e = $(i); return e && e.offsetHeight ? e.getBoundingClientRect().bottom : 0; })) + 8;
      const maxH = innerHeight - parseFloat(getComputedStyle(box).bottom) - chip - 40 - top;
      const w = Math.max(80, Math.min(want, maxW, maxH * vb[2] / vb[3]));
      svg.setAttribute("width", Math.round(w)); svg.setAttribute("height", Math.round(w * vb[3] / vb[2]));
      return w;
    };
    let tiles = false;
    const set = on => {
      box.classList.toggle("open", on); box.setAttribute("aria-expanded", on);
      if (on) { const w = size(); if (!tiles) { tiles = true; thumbTiles(g, w, vb); } upd(); }
      uiChanged();
    };
    box.addEventListener("click", e => { if (e.target.closest(".mk-x")) { e.stopPropagation(); set(false); return; }
      if (!e.target.closest(".mmp")) set(!box.classList.contains("open")); });
    box.addEventListener("keydown", e => { if ((e.key === "Enter" || e.key === " ") && e.target === box) { e.preventDefault(); set(!box.classList.contains("open")); } });
    map.on("change", upd);
    dragNav(svg, () => vb);
    addEventListener("resize", () => { if (box.classList.contains("open")) { size(); upd(); } });
    // phone: a card / station card (html.sheet) or the history sheet opens -> back to the chip
    const sheet = () => { if (!isPh() || !box.classList.contains("open")) return;
      const hs = $("hslider"), hsOn = hs && !hs.hidden && hs.offsetHeight && getComputedStyle(hs).visibility !== "hidden";
      if (document.documentElement.classList.contains("sheet") || hsOn) set(false); };
    new MutationObserver(sheet).observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
    setInterval(sheet, 400);
    set(q.get("mmopen") === "1");
  }

  if (MM === "b" || MM === "c") minimapChip(MM);
})();
