// #13 minimap + #22 "in view" list: MOCKUPS (owner picks the look first). Loaded by index.html only with
// ?minimap=a|b|c and / or ?inview=a|b|c. All DOM (SVG + <image> for the thumbnail): no extra canvas, no CSS filter /
// blend (DECISIONS T29). Work per map frame: one small attribute / transform write (minimap), 57 toScreen checks +
// a DOM rebuild only when the set of landmarks in view changes (in-view list). Nothing runs while nothing moves.
//   minimap a = progress chip outline (north up) bigger + red view footprint (merges into the chip)
//   minimap b = iso district thumbnail replaces the chip (progress line inside), drag / tap to move
//   minimap c = "map" toggle in the control column -> panel top left: whole Frankfurt (iso) + district + view box
//   inview  a = box top left: "in view 7" + list (phone: collapsed pill, tap to open)
//   inview  b = chip strip top left (label-style chips, scrolls sideways)
//   inview  c = "in view" toggle with count in the control column -> popover (desktop) / bottom sheet (phone)
"use strict";
(() => {
  const q = new URLSearchParams(location.search), MM = q.get("minimap"), IV = q.get("inview");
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
  const edge = () => TF.L().edge_px ?? 10, gap = () => TF.L().gap_px ?? 6;

  const css = el("style");
  css.textContent = `
  #lstack { position: fixed; left: var(--tf-edge, 10px); top: max(var(--tf-edge, 10px), env(safe-area-inset-top)); z-index: 5; display: flex;
            flex-direction: column; align-items: flex-start; gap: var(--tf-gap, 6px); max-width: var(--mk-lmax, 60vw); }
  #lstack:empty { display: none; }
  #lstack > .box { position: relative; max-width: 100%; }
  #prog.mk-off { display: none !important; }
  .mk-hint { color: ${K.mute}; font-size: .78em; white-space: nowrap; }
  /* minimap a: overlay on the chip's outline */
  .mmA { position: relative; display: block; flex: none; cursor: pointer; }
  .mmA svg { display: block; } .mmA svg.ov { position: absolute; left: 0; top: 0; overflow: visible; }
  /* minimap b / c: thumbnail */
  #mm { top: max(var(--tf-edge, 10px), env(safe-area-inset-top)); right: var(--tf-edge, 10px); padding: 4px; }
  #mm svg.th { display: block; background: ${K.bg}; outline: 2px solid ${K.ink}; cursor: grab; touch-action: none; image-rendering: pixelated; }
  #mm svg.th:active { cursor: grabbing; }
  #mm .pl { display: flex; align-items: baseline; justify-content: space-between; gap: 6px; margin: 5px 1px 0; white-space: nowrap; }
  #mm .bar { display: block; margin: 3px 1px 1px; height: 6px; border: 2px solid ${K.ink}; background: ${K.todo}; box-sizing: border-box; }
  #mm .bar i { display: block; height: 100%; background: ${K.red}; min-width: 2px; }
  html.ph #mm .bar { height: 5px; margin-top: 2px; }
  #lstack #mm { top: auto; right: auto; padding: 4px 4px 5px; }
  #mm .hd, #iv .hd, #ivpop .hd { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin: 0 1px 4px; white-space: nowrap; }
  .mk-x { border: 0; background: none; padding: 0 2px; font: 18px/1 "Pixelify Sans", monospace; color: ${K.ink}; cursor: pointer; }
  @media (hover: hover) { .mk-x:hover { color: ${K.red}; } }
  /* count badge */
  .mk-n { display: inline-grid; place-items: center; min-width: 10px; height: 14px; padding: 0 3px; background: ${K.ink}; color: ${K.paper};
          font: 700 10px/1 "Silkscreen", ui-monospace, monospace; }
  /* in-view rows */
  .ivl { display: flex; flex-direction: column; }
  .ivr { display: flex; align-items: center; gap: 6px; width: 100%; box-sizing: border-box; margin: 0; padding: 2px 4px 3px; border: 0; background: none;
         font: inherit; color: inherit; text-align: left; cursor: pointer; white-space: nowrap; -webkit-tap-highlight-color: transparent; }
  .ivr > span { overflow: hidden; text-overflow: ellipsis; min-width: 0; }
  .ivr .pin { flex: none; width: 6px; height: 6px; border: 2px solid ${K.ink}; background: ${K.red}; }
  @media (hover: hover) { .ivr:hover { background: ${K.ink}; color: ${K.paper}; } .ivr:hover .pin { border-color: ${K.paper}; } }
  .ivr:active, .ivr:focus-visible { background: ${K.red}; color: ${K.paper}; outline: none; }
  .ivr.two { align-items: flex-start; padding: 4px 4px 5px; } .ivr.two .pin { margin-top: 4px; }
  .ivr.two span { display: flex; flex-direction: column; gap: 1px; } .ivr.two small { color: ${K.mute}; font-size: .8em; overflow: hidden; text-overflow: ellipsis; }
  @media (hover: hover) { .ivr.two:hover small { color: ${K.todo}; } }
  .ivr + .ivr { border-top: 1px dashed ${K.todo}; }
  .ivm { padding: 3px 4px 0; color: ${K.mute}; font-size: .8em; white-space: nowrap; }
  #labels .lm.ivhl .chip { background: ${K.ink}; color: ${K.paper}; }
  /* in view a */
  #iv.ivA { padding: 4px 4px 4px; width: var(--mk-ivw, 210px); }
  #iv.ivA .hd { cursor: pointer; margin: 0; padding: 0 2px; }
  #iv.ivA .hd b { font-weight: 400; }
  #iv.ivA .car { width: 10px; height: 10px; flex: none; shape-rendering: crispEdges; }
  #iv.ivA.closed { width: auto; } #iv.ivA.closed .ivl, #iv.ivA.closed .ivm { display: none; }
  #iv.ivA:not(.closed) .hd { margin-bottom: 3px; padding-bottom: 3px; border-bottom: 2px solid ${K.ink}; }
  /* in view b: chip strip */
  #iv.ivB { all: unset; position: relative; display: flex; align-items: center; gap: 6px; max-width: 100%; overflow-x: auto; overflow-y: hidden;
            scrollbar-width: none; padding: 0 3px 3px 0; box-sizing: border-box; touch-action: pan-x; }
  #iv.ivB::-webkit-scrollbar { display: none; }
  #iv.ivB .tag { flex: none; padding: 2px 5px 3px; background: ${K.ink}; color: ${K.paper}; font: 700 10px/1.2 "Silkscreen", ui-monospace, monospace; display: flex; gap: 5px; align-items: center; }
  #iv.ivB .tag .mk-n { background: ${K.red}; height: 12px; }
  #iv.ivB .ch { flex: none; padding: 1px 6px 3px; border: 2px solid ${K.ink}; background: ${K.paper}; color: ${K.ink}; box-shadow: 2px 2px 0 rgba(20,22,28,.55);
                font: 400 var(--mk-chfs, 14px)/1.1 "Pixelify Sans", ui-monospace, monospace; cursor: pointer; white-space: nowrap; -webkit-tap-highlight-color: transparent; }
  @media (hover: hover) { #iv.ivB .ch:hover { background: ${K.ink}; color: ${K.paper}; } }
  #iv.ivB .ch:active { background: ${K.red}; color: ${K.paper}; transform: translate(2px, 2px); box-shadow: none; }
  #iv.ivB .more { flex: none; color: ${K.ink}; font: 12px/1 "Pixelify Sans", monospace; background: rgba(246,240,223,.85); padding: 3px 5px; white-space: nowrap; }
  /* in view c: toggle with count + popover / sheet */
  #tools #ivBtn { color: ${K.ink}; } #tools #ivBtn .mk-n { min-width: 8px; }
  #tools #ivBtn.on .mk-n { background: ${K.red}; }
  #ivpop { position: fixed; z-index: 7; box-sizing: border-box; width: var(--mk-popw, 280px); padding: 7px 8px 8px; background: ${K.paper}; color: ${K.ink};
           border: 2px solid ${K.ink}; box-shadow: 3px 3px 0 ${K.ink}; font: 14px/1.3 "Pixelify Sans", ui-monospace, monospace; }
  #ivpop[hidden] { display: none; }
  #ivpop .hd { padding-bottom: 4px; border-bottom: 2px solid ${K.ink}; font-size: 15px; }
  #ivpop .ivl { max-height: min(52vh, 380px); overflow-y: auto; overscroll-behavior: contain; }
  html.ph #ivpop { left: 0; right: 0; top: auto; bottom: var(--tf-sheet-b, 0px); width: auto; border-width: 2px 0 0; box-shadow: 0 -3px 0 rgba(20,22,28,.3); padding: 22px 14px 10px; }
  html.ph #ivpop::before { content: ""; position: absolute; left: 50%; top: 8px; width: 40px; height: 4px; margin-left: -20px; background: ${K.todo}; }
  html.ph #ivpop .ivl { max-height: 42vh; }
  html.ph.ivsheet #tools, html.ph.ivsheet #dice, html.ph.ivsheet #title, html.ph.ivsheet #zoom { display: none; }
  `;
  document.head.append(css);

  // top-left stack (minimap c panel, in-view a / b); its width stops before the progress chip (phone) / is capped (desktop)
  let lstack = null;
  const ro = window.ResizeObserver ? new ResizeObserver(() => { fitLeft(); uiChanged(); }) : null;
  const fitLeft = () => {
    const pg = $("prog"), mm = $("mm"), r = [pg, MM === "b" ? mm : null].filter(e => e && !e.hidden && e.offsetWidth && !e.classList.contains("mk-off")).map(e => e.getBoundingClientRect());
    const right = r.length ? Math.min(...r.map(b => b.left)) : innerWidth - edge();
    const max = Math.max(120, right - edge() - gap() * 2);
    document.documentElement.style.setProperty("--mk-lmax", (isPh() ? max : Math.min(max, innerWidth * 0.6)) + "px");
  };
  const leftStack = () => {
    if (!lstack) { lstack = el("div", { id: "lstack" }); document.body.append(lstack); if (ro) { ro.observe(lstack); ro.observe($("prog")); } addEventListener("resize", fitLeft); fitLeft(); }
    return lstack;
  };
  const view = () => { const a = map.toMap(0, 0), b = map.toMap(map.vw, map.vh); return [a[0], a[1], b[0], b[1]]; };

  // ---------------------------------------------------------------------------------------------- minimap
  // the district thumbnail as <image> tiles of one DZI level, in map px (viewBox = map px)
  const thumbTiles = (g, cssW) => {
    const S = TF.source; if (!S) return;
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

  async function minimapA() {
    const d = await until(() => TF.progress), U = d.ui, box = $("prog");
    U.cell_px = 3; U.cell_px_phone = 2;   // bigger outline than today (2 / 1)
    tinyProgress.mini();
    const base = box.querySelector("svg"), wrap = el("span", { class: "mmA", title: "tap: go there" });
    base.before(wrap); wrap.append(base);
    const m = d.mini, ov = sv("svg", { class: "ov", viewBox: `0 0 ${m.cols} ${m.rows}` });
    const quad = sv("path", { fill: "rgba(216,69,47,.28)", stroke: K.red, "stroke-width": 1.5, "vector-effect": "non-scaling-stroke", "stroke-linejoin": "miter" });
    const dot = sv("path", { fill: K.ink });
    ov.append(quad, dot); wrap.append(ov);
    // affine mini (u, v) -> map px, least squares over the city ring points (same ring in both: mini.rings + city)
    const P = [];
    m.rings.forEach((r, k) => { const c = d.city[k]; if (c && c.length === r.length * 2) r.forEach(([u, v], i) => P.push([u, v, c[2 * i], c[2 * i + 1]])); });
    const N = [[0, 0, 0], [0, 0, 0], [0, 0, 0]], bx = [0, 0, 0], by = [0, 0, 0];
    for (const [u, v, x, y] of P) { const a = [u, v, 1]; for (let i = 0; i < 3; i++) { bx[i] += a[i] * x; by[i] += a[i] * y; for (let j = 0; j < 3; j++) N[i][j] += a[i] * a[j]; } }
    const det3 = M => M[0][0] * (M[1][1] * M[2][2] - M[1][2] * M[2][1]) - M[0][1] * (M[1][0] * M[2][2] - M[1][2] * M[2][0]) + M[0][2] * (M[1][0] * M[2][1] - M[1][1] * M[2][0]);
    const solve = b => { const D = det3(N); return [0, 1, 2].map(c => det3(N.map((row, i) => row.map((v, j) => j === c ? b[i] : v))) / D); };
    const [a1, b1, c1] = solve(bx), [a2, b2, c2] = solve(by), D = a1 * b2 - b1 * a2;
    const toMini = (x, y) => [(b2 * (x - c1) - b1 * (y - c2)) / D, (-a2 * (x - c1) + a1 * (y - c2)) / D];
    const toMapPx = (u, v) => [a1 * u + b1 * v + c1, a2 * u + b2 * v + c2];
    const sync = () => { ov.setAttribute("width", base.getAttribute("width")); ov.setAttribute("height", base.getAttribute("height")); };
    sync(); addEventListener("resize", () => setTimeout(() => { sync(); upd(); }, 0));
    const upd = () => {
      const [x0, y0, x1, y1] = view(), c = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]].map(([x, y]) => toMini(x, y));
      quad.setAttribute("d", "M" + c.map(p => p[0].toFixed(2) + " " + p[1].toFixed(2)).join("L") + "z");
      const w = Math.hypot(c[1][0] - c[0][0], c[1][1] - c[0][1]);
      const [mx, my] = toMini(map.cx, map.cy), u = Math.floor(mx), v = Math.floor(my);   // tiny view: ink cross on its cell
      dot.setAttribute("d", w < 2.5 ? `M${u - 1} ${v}h3v1h-3zM${u} ${v - 1}h1v3h-1z` : "");
    };
    map.on("change", upd); upd();
    wrap.addEventListener("click", e => { const r = ov.getBoundingClientRect(), u = (e.clientX - r.left) / r.width * m.cols, v = (e.clientY - r.top) / r.height * m.rows;
      const [x, y] = toMapPx(u, v); map.animTo(map.target().s, x, y); });
    box.style.cursor = "default";
  }

  async function minimapB() {
    const d = await until(() => TF.progress), U = d.ui;
    $("prog").classList.add("mk-off");
    const box = el("div", { id: "mm", class: "box" });
    const W = map.W, H = map.H, svg = sv("svg", { class: "th", viewBox: `0 0 ${W} ${H}` });
    const g = sv("g"); svg.append(g);
    const fill = t => t.replace("{done}", d.done).replace("{total}", d.total).replace("{pct}", d.pct);
    const pl = el("div", { class: "pl" }), bar = el("span", { class: "bar" }, `<i style="width:${Math.max(0, Math.min(100, +d.pct))}%"></i>`);
    box.append(svg, pl, bar); document.body.append(box);
    const size = () => { const w = isPh() ? 132 : 232; svg.setAttribute("width", w); svg.setAttribute("height", Math.round(w * H / W));
      pl.innerHTML = isPh() ? `<span>${fill(U.line_phone || U.line)}</span><span class="mk-hint">${d.done}/${d.total}</span>` : `<span>${fill(U.line)}</span><span class="mk-hint">${fill(U.line2 || "")}</span>`; };
    size(); thumbTiles(g, isPh() ? 132 : 232);
    box.title = U.sub;
    const vb = [0, 0, W, H], marks = viewMarks(svg, 6);
    const upd = () => marks(vb, [0, 0, W, H]);
    map.on("change", upd); upd();
    dragNav(svg, () => vb);
    addEventListener("resize", () => { size(); upd(); });
    if (ro) ro.observe(box);
    fitLeft(); uiChanged();
  }

  async function minimapC() {
    const d = await until(() => TF.progress);
    // toggle in the control column (same look as life / labels / lines)
    const btn = el("button", { class: "tb", id: "mmBtn", title: "where in frankfurt: overview map" }, '<i class="dot"></i>map');
    $("labelsBtn").after(btn);
    const box = el("div", { id: "mm", class: "box", hidden: "" });
    box.innerHTML = `<div class="hd"><span>where in frankfurt</span><button class="mk-x" aria-label="close">×</button></div>`;
    // whole city (iso, map px): soon squares + city line + the district thumbnail
    const xs = [], ys = [];
    for (const r of d.city) for (let i = 0; i < r.length; i += 2) { xs.push(r[i]); ys.push(r[i + 1]); }
    const pad = 600, vb = [Math.min(...xs, 0) - pad, Math.min(...ys, 0) - pad, 0, 0];
    vb[2] = Math.max(...xs, map.W) + pad - vb[0]; vb[3] = Math.max(...ys, map.H) + pad - vb[1];
    const svg = sv("svg", { class: "th", viewBox: vb.join(" ") });
    svg.append(sv("path", { fill: K.todo, d: d.soon.map(p => "M" + p.join(" ").replace(/(\S+ \S+) /g, "$1L") + "z").join("") }));
    svg.append(sv("path", { fill: "none", stroke: "#8a806a", "stroke-width": 2, "vector-effect": "non-scaling-stroke", d: d.city.map(p => "M" + p.join(" ").replace(/(\S+ \S+) /g, "$1L") + "z").join("") }));
    const g = sv("g"); svg.append(g);
    box.append(svg);
    const legend = el("div", { class: "pl" }, `<span class="mk-hint"><span style="color:${K.red}">■</span> your view</span><span class="mk-hint">${d.done} of ${d.total} squares</span>`);
    box.append(legend);
    leftStack().append(box);
    const size = () => { const w = Math.min(isPh() ? 230 : 260, parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--mk-lmax")) - 12 || 230);
      svg.setAttribute("width", Math.round(w)); svg.setAttribute("height", Math.round(w * vb[3] / vb[2])); };
    let tiles = false;
    const marks = viewMarks(svg, 7, true);
    const upd = () => { if (!box.hidden) marks(vb, null); };
    const set = on => { box.hidden = !on; btn.classList.toggle("on", on); btn.setAttribute("aria-pressed", on);
      if (on) { size(); if (!tiles) { tiles = true; thumbTiles(g, (isPh() ? 230 : 260) * map.W / vb[2]); } upd(); } uiChanged(); };
    btn.onclick = () => set(box.hidden);
    box.querySelector(".mk-x").onclick = () => set(false);
    map.on("change", upd);
    dragNav(svg, () => vb);
    addEventListener("resize", () => { if (!box.hidden) { size(); upd(); } });
    set(q.get("mmopen") === "1");
  }

  // ---------------------------------------------------------------------------------------------- in view
  // landmarks whose anchor is on screen, in rank order (curated first); tap = what tapping the label does (open card)
  async function inview() {
    const L = await until(() => window.tinyLabels);
    let last = "", cur = [];
    const listeners = [];
    const calc = () => {
      const m = 8, out = [];
      for (let i = 0; i < L.lms.length; i++) { const l = L.lms[i].l, [x, y] = map.toScreen(l.x, l.y); if (x > m && x < map.vw - m && y > m && y < map.vh - m) out.push(i); }
      const key = out.join(",");
      if (key !== last) { last = key; cur = out; for (const f of listeners) f(cur); }
    };
    const hl = (i, on) => { const it = L.lms[i]; if (it) it.el.classList.toggle("ivhl", on); };
    const open = i => { for (const it of L.lms) it.el.classList.remove("ivhl"); L.open(i); };
    const row = (i, two) => {
      const l = L.lms[i].l, b = el("button", { class: "ivr" + (two ? " two" : ""), type: "button" });
      if (two) { b.innerHTML = `<i class="pin"></i><span><b style="font-weight:400"></b><small></small></span>`; b.querySelector("b").textContent = l.n; b.querySelector("small").textContent = l.d || ""; }
      else { b.innerHTML = `<i class="pin"></i><span></span>`; b.querySelector("span").textContent = l.n; }
      b.onclick = () => open(i);
      b.onpointerenter = e => { if (e.pointerType === "mouse") hl(i, true); };
      b.onpointerleave = () => hl(i, false);
      return b;
    };
    const api = { on: f => { listeners.push(f); f(cur); }, row, open, L };
    map.on("change", calc); calc();
    if (IV === "a") inviewA(api); else if (IV === "b") inviewB(api); else inviewC(api);
  }

  function inviewA({ on, row }) {
    const box = el("div", { id: "iv", class: "box ivA" });
    const car = open => `<svg class="car" viewBox="0 0 5 5" aria-hidden="true"><path fill="currentColor" d="${open ? "M0 1h5v1h-5zM1 2h3v1h-3zM2 3h1v1h-1z" : "M1 0h1v5h-1zM2 1h1v3h-1zM3 2h1v1h-1z"}"/></svg>`;
    const hd = el("div", { class: "hd", role: "button", tabindex: "0" }), list = el("div", { class: "ivl" }), more = el("div", { class: "ivm" });
    box.append(hd, list, more); leftStack().append(box);
    let closed = isPh(), n = 0;
    const head = () => { hd.innerHTML = `<b>in view</b><span style="display:flex;gap:6px;align-items:center"><span class="mk-n">${n}</span>${car(!closed)}</span>`; box.classList.toggle("closed", closed); hd.setAttribute("aria-expanded", !closed); };
    hd.onclick = () => { closed = !closed; head(); uiChanged(); };
    hd.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); hd.onclick(); } };
    on(ids => {
      n = ids.length; head();
      const max = isPh() ? 6 : 8;
      list.replaceChildren(...ids.slice(0, max).map(i => row(i)));
      more.textContent = ids.length > max ? `+${ids.length - max} more · zoom in` : ids.length ? "" : "no landmark here · zoom out";
      more.style.display = more.textContent ? "" : "none";
    });
  }

  function inviewB({ on, open, L }) {
    const strip = el("div", { id: "iv", class: "ivB" });
    leftStack().append(strip);
    on(ids => {
      const max = isPh() ? 12 : 16;
      const tag = el("span", { class: "tag" }, `in view <span class="mk-n">${ids.length}</span>`);
      const chips = ids.slice(0, max).map(i => { const c = el("button", { class: "ch", type: "button" }); c.textContent = L.lms[i].l.n; c.onclick = () => open(i);
        c.onpointerenter = e => { if (e.pointerType === "mouse") L.lms[i].el.classList.add("ivhl"); }; c.onpointerleave = () => L.lms[i].el.classList.remove("ivhl"); return c; });
      const rest = ids.length > max ? [el("span", { class: "more" }, `+${ids.length - max} more`)] : ids.length ? [] : [el("span", { class: "more" }, "no landmark here")];
      strip.replaceChildren(tag, ...chips, ...rest);
      strip.scrollLeft = 0;
    });
    document.documentElement.style.setProperty("--mk-chfs", isPh() ? "13px" : "14px");
  }

  function inviewC({ on, row }) {
    const btn = el("button", { class: "tb", id: "ivBtn", title: "landmarks in the current view" }, '<span class="mk-n">0</span>in view');
    $("tools").append(btn);
    const pop = el("div", { id: "ivpop", hidden: "" });
    pop.innerHTML = `<div class="hd"><span>in view <span class="mk-n">0</span></span><button class="mk-x" aria-label="close">×</button></div><div class="ivl"></div><div class="ivm"></div>`;
    document.body.append(pop);
    const list = pop.querySelector(".ivl"), more = pop.querySelector(".ivm");
    let ids = [];
    const place = () => {   // desktop: popover left of the control column, bottom on the button's bottom; phone: sheet (CSS)
      if (isPh()) { pop.style.left = pop.style.top = pop.style.right = pop.style.bottom = ""; return; }
      const t = $("tools").getBoundingClientRect(), b = btn.getBoundingClientRect();
      pop.style.right = Math.round(innerWidth - t.left + 12) + "px"; pop.style.left = "auto"; pop.style.top = "auto";
      pop.style.bottom = Math.max(edge(), Math.round(innerHeight - b.bottom)) + "px";
    };
    const fillList = () => {
      if (pop.hidden) return;
      list.replaceChildren(...ids.slice(0, 40).map(i => row(i, true)));
      more.textContent = ids.length ? "" : "no landmark here · zoom out"; more.style.display = more.textContent ? "" : "none";
    };
    const set = open => { pop.hidden = !open; btn.classList.toggle("on", open); btn.setAttribute("aria-pressed", open);
      document.documentElement.classList.toggle("ivsheet", open && isPh()); if (open) { place(); fillList(); } uiChanged(); };
    btn.onclick = () => set(pop.hidden);
    pop.querySelector(".mk-x").onclick = () => set(false);
    list.addEventListener("click", e => { if (e.target.closest(".ivr")) set(false); }, true);   // tap a row: list closes, card opens
    addEventListener("keydown", e => { if (e.key === "Escape") set(false); });
    addEventListener("resize", () => { if (!pop.hidden) place(); });
    let sy = null;   // phone sheet: swipe down = close
    pop.addEventListener("touchstart", e => { sy = e.target.closest(".ivl") ? null : e.touches[0].clientY; }, { passive: true });
    pop.addEventListener("touchend", e => { if (sy != null && e.changedTouches[0].clientY - sy > 40) set(false); sy = null; }, { passive: true });
    on(v => { ids = v; for (const n of [btn.querySelector(".mk-n"), pop.querySelector(".hd .mk-n")]) n.textContent = v.length; fillList(); });
    if (q.get("ivopen") === "1") set(true);
  }

  if (MM === "a") minimapA(); else if (MM === "b") minimapB(); else if (MM === "c") minimapC();
  if (/^[abc]$/.test(IV || "")) inview();
})();
