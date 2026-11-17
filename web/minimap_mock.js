// #13 minimap: PARKED mock (owner 2026-11-13: liked b best, c not bad, not convinced). Loaded by index.html only with
// ?minimap=b|c; normal visitors never load this file. From commit 3bfd740 (web/mock_mm_iv.js; option a only there).
//   b = iso district thumbnail replaces the progress chip (progress line inside), drag / tap to move
//   c = "map" toggle in the control column -> panel top left (#lstack, shared with the #22 in-view box): whole Frankfurt
//       (iso) + district + view box. ?mmopen=1 = open at start.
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
  #prog.mk-off { display: none !important; }
  .mk-hint { color: ${K.mute}; font-size: .78em; white-space: nowrap; }
  /* minimap b / c: thumbnail */
  #mm { top: max(var(--tf-edge, 10px), env(safe-area-inset-top)); right: var(--tf-edge, 10px); padding: 4px; }
  #mm svg.th { display: block; background: ${K.bg}; outline: 2px solid ${K.ink}; cursor: grab; touch-action: none; image-rendering: pixelated; }
  #mm svg.th:active { cursor: grabbing; }
  #mm .pl { display: flex; align-items: baseline; justify-content: space-between; gap: 6px; margin: 5px 1px 0; white-space: nowrap; }
  #mm .bar { display: block; margin: 3px 1px 1px; height: 6px; border: 2px solid ${K.ink}; background: ${K.todo}; box-sizing: border-box; }
  #mm .bar i { display: block; height: 100%; background: ${K.red}; min-width: 2px; }
  html.ph #mm .bar { height: 5px; margin-top: 2px; }
  #lstack #mm { top: auto; right: auto; padding: 4px 4px 5px; }
  #mm .hd { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin: 0 1px 4px; white-space: nowrap; }
  .mk-x { border: 0; background: none; padding: 0 2px; font: 18px/1 "Pixelify Sans", monospace; color: ${K.ink}; cursor: pointer; }
  @media (hover: hover) { .mk-x:hover { color: ${K.red}; } }
  `;
  document.head.append(css);

  const ro = window.ResizeObserver ? new ResizeObserver(() => uiChanged()) : null;
  const leftStack = () => {
    let s = $("lstack");
    if (!s) { s = el("div", { id: "lstack" }); s.style.cssText = "position:fixed;left:var(--tf-edge,10px);top:max(var(--tf-edge,10px),env(safe-area-inset-top));z-index:5;display:flex;flex-direction:column;align-items:flex-start;gap:var(--tf-gap,6px)"; document.body.append(s); }
    if (ro) ro.observe(s);
    return s;
  };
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

  async function minimapB() {
    const d = await until(() => TF.progress), U = d.ui;
    $("prog").classList.add("mk-off");
    const box = el("div", { id: "mm", class: "box" });
    const { svg, g, vb } = citySvg(d), W = vb[2], H = vb[3];
    const fill = t => t.replace("{done}", d.done).replace("{total}", d.total).replace("{pct}", d.pct);
    const pl = el("div", { class: "pl" }), bar = el("span", { class: "bar" }, `<i style="width:${Math.max(0, Math.min(100, +d.pct))}%"></i>`);
    box.append(svg, pl, bar); document.body.append(box);
    // owner 2026-11-17: below the EN | DE switch (#langSw), never over it
    const size = () => { const w = isPh() ? 132 : 232; svg.setAttribute("width", w); svg.setAttribute("height", Math.round(w * H / W));
      const ls = $("langSw"); if (ls && ls.offsetHeight) box.style.top = Math.round(ls.getBoundingClientRect().bottom + 6) + "px";
      pl.innerHTML = isPh() ? `<span>${fill(U.line_phone || U.line)}</span><span class="mk-hint">${d.done}/${d.total}</span>` : `<span>${fill(U.line)}</span><span class="mk-hint">${fill(U.line2 || "")}</span>`; };
    size(); thumbTiles(g, isPh() ? 132 : 232, vb);
    box.title = U.sub;
    const marks = viewMarks(svg, 6);
    const upd = () => marks(vb, [vb[0], vb[1], vb[0] + W, vb[1] + H]);
    map.on("change", upd); upd();
    dragNav(svg, () => vb);
    addEventListener("resize", () => { size(); upd(); });
    if (ro) ro.observe(box);
    uiChanged();
  }

  async function minimapC() {
    const d = await until(() => TF.progress);
    // toggle in the control column (same look as life / labels / lines)
    const btn = el("button", { class: "tb", id: "mmBtn", title: "where in frankfurt: overview map" }, '<i class="dot"></i>map');
    $("labelsBtn").after(btn);
    const box = el("div", { id: "mm", class: "box", hidden: "" });
    box.innerHTML = `<div class="hd"><span>where in frankfurt</span><button class="mk-x" aria-label="close">×</button></div>`;
    const { svg, g, vb } = citySvg(d);
    box.append(svg);
    const legend = el("div", { class: "pl" }, `<span class="mk-hint"><span style="color:${K.red}">■</span> your view</span><span class="mk-hint">${d.done} of ${d.total} squares</span>`);
    box.append(legend);
    leftStack().append(box);
    const size = () => { const w = Math.min(isPh() ? 230 : 260, parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--iv-max")) - 12 || 230);
      svg.setAttribute("width", Math.round(w)); svg.setAttribute("height", Math.round(w * vb[3] / vb[2])); };
    let tiles = false;
    const marks = viewMarks(svg, 7, true);
    const upd = () => { if (!box.hidden) marks(vb, null); };
    const set = on => { box.hidden = !on; btn.classList.toggle("on", on); btn.setAttribute("aria-pressed", on);
      if (on) { size(); if (!tiles) { tiles = true; thumbTiles(g, isPh() ? 230 : 260, vb); } upd(); } uiChanged(); };
    btn.onclick = () => set(box.hidden);
    box.querySelector(".mk-x").onclick = () => set(false);
    map.on("change", upd);
    dragNav(svg, () => vb);
    addEventListener("resize", () => { if (!box.hidden) { size(); upd(); } });
    set(q.get("mmopen") === "1");
  }

  if (MM === "b") minimapB(); else if (MM === "c") minimapC();
})();
