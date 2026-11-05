// DEV ONLY (never deployed: deploy.skip_dirs): round 2 UI layout mockups, live. index.html loads this only with ?mock=A|B|C.
// Phone vs desktop: innerWidth < ui.labels phone_px (600, same as the site). &pm=1 = +/- on phone too.
// Hides the real control column (#ctrl) and shows grouped mock controls that click the real (hidden) buttons and mirror
// their on/off state. Restyles the real #title / #credits / #prog / #card in place (real content). Card: desktop =
// popover next to the selected landmark (pixel arrow, follows pan/zoom, flips at the edges); phone = bottom sheet with
// recenter above it. Dev chip (A B C, +/-) switches variants live. Sources: out/qa/round2_mockups/ (stills + sheets).
(() => {
  const INK = "#20232b", RED = "#d8452f", PAP = "#f6f0df", MUT = "#6b6a66", PHONE_PX = 600;
  const q = new URLSearchParams(location.search);
  const st = { v: /^[ABC]$/.test(q.get("mock")) ? q.get("mock") : "A", pm: q.get("pm") === "1", phone: null, lifeOffDone: false };
  const $ = id => document.getElementById(id);
  const svg = d => `<svg width="18" height="18" viewBox="0 0 9 9" aria-hidden="true" style="display:block;shape-rendering:crispEdges"><path d="${d}" fill="currentColor"/></svg>`;
  const DICE = svg("M1 0h7v1h-7zM1 8h7v1h-7zM0 1h1v7h-1zM8 1h1v7h-1zM2 2h1v1h-1zM6 2h1v1h-1zM4 4h1v1h-1zM2 6h1v1h-1zM6 6h1v1h-1z");
  const HOME = svg("M4 0h1v2h-1zM4 7h1v2h-1zM0 4h2v1h-2zM7 4h2v1h-2zM2 2h5v1h-5zM2 6h5v1h-5zM2 3h1v3h-1zM6 3h1v3h-1zM4 4h1v1h-1z");
  // mock button -> real button
  const PROXY = { mLife: "life", mLab: "labelsBtn", mLin: "linesBtn", mD: "dice", mHome: "home", mZin: "zin", mZout: "zout" };

  const css = (P, v) => {
    const E = P ? 12 : 10, S = P ? 40 : 32, TH = P ? 34 : 26;
    let c = `
    #ctrl{display:none!important}
    .mk-b{box-sizing:border-box;display:flex;align-items:center;gap:6px;height:${TH}px;padding:0 ${P ? 10 : 9}px 1px;border:2px solid ${INK};margin:0;
          background:${PAP};color:${INK};box-shadow:2px 2px 0 rgba(20,22,28,.55);font:${P ? 14 : 13}px/1 "Pixelify Sans",monospace;white-space:nowrap;cursor:pointer;
          -webkit-tap-highlight-color:transparent;touch-action:manipulation}
    .mk-b:active{transform:translate(2px,2px);box-shadow:none}
    .mk-b .dot{flex:none;width:6px;height:6px;border:2px solid ${INK};background:${PAP}}
    .mk-b.on .dot{background:${RED}}
    .mk-b.off{color:${MUT}} .mk-b.off .dot{border-color:${MUT}}
    .mk-b[hidden]{display:none}
    .mk-sq{width:${S}px;height:${S}px;padding:0 0 2px;justify-content:center;font-size:${P ? 24 : 22}px}
    .mk-grp{display:flex;flex-direction:column;border:2px solid ${INK};box-shadow:2px 2px 0 rgba(20,22,28,.55);background:${PAP}}
    .mk-grp>.mk-b{border:0;box-shadow:none;width:${S - 4}px;height:${S - 2}px}
    .mk-grp>.mk-b+.mk-b{border-top:2px solid ${INK};height:${S}px}
    .mk-grp>.mk-b:active{transform:none;background:#e6dfcc}
    #mk-root>*{position:fixed;z-index:5}
    #mL{display:flex;gap:6px}
    #title{top:auto!important;left:${E}px!important;padding:3px 6px 4px!important}
    #prog{top:${E}px!important;right:${E}px!important}
    #card .mk-arrow{position:absolute;width:16px;height:26px;shape-rendering:crispEdges;pointer-events:none}
    #labels .lm.sel .chip{outline:2px solid ${RED};outline-offset:2px}
    #mk-dev{position:fixed;z-index:30;display:flex;gap:2px;padding:2px;background:rgba(32,35,43,.8);border:1px dashed ${PAP};font:11px/1 Silkscreen,monospace}
    #mk-dev b{color:${PAP};padding:4px 4px 3px;font-weight:400;opacity:.7}
    #mk-dev button{border:0;margin:0;padding:4px 6px 3px;background:none;color:${PAP};font:inherit;cursor:pointer}
    #mk-dev button.on{background:${PAP};color:${INK}}
    `;
    if (!P) {
      c += `#mk-dev{left:50%;top:4px;transform:translateX(-50%)}
      #card.mk-pop{z-index:6!important}`;
      if (v === "A") c += `#mR{right:${E}px;display:flex;flex-direction:column;align-items:flex-end;gap:16px} #mL{flex-direction:column;align-items:stretch}`;
      else if (v === "B") c += `#mBar{left:50%;transform:translateX(-50%);bottom:${E}px;display:flex;align-items:center;gap:6px;padding:5px 6px;
          background:rgba(246,240,223,.82);border:2px solid ${INK};box-shadow:2px 2px 0 rgba(20,22,28,.55)}
        #mBar .mk-b{box-shadow:none} .mk-sep{width:2px;height:22px;margin:0 6px;background:${INK};opacity:.35}
        #mZ{right:${E}px}`;
      else c += `#mLwrap{left:${E}px;top:${E}px} #mR{right:${E}px;display:flex;flex-direction:column;align-items:flex-end;gap:16px} #mD{height:${S}px}`;
      return c;
    }
    c += `#credits{left:0!important;right:0!important;bottom:0!important;max-width:none!important;padding:2px ${E}px max(3px, env(safe-area-inset-bottom))!important;
          text-align:left!important;font-size:9px!important;background:rgba(32,35,43,.72)!important;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
      #mk-dev{right:0;top:42%;flex-direction:column}
      .mk-b.mk-tg.cta.off{background:${RED};color:${PAP};border-color:${INK}} .mk-b.cta.off .dot{border-color:${PAP};background:${RED}}
      #card.mk-sheet{left:0!important;right:0!important;bottom:0!important;top:auto!important;width:auto!important;border-width:2px 0 0!important;
        box-shadow:0 -3px 0 rgba(20,22,28,.3)!important;padding:24px 16px max(18px, env(safe-area-inset-bottom))!important;z-index:8!important}
      #card.mk-sheet::before{content:"";position:absolute;left:50%;top:8px;width:40px;height:4px;margin-left:-20px;background:#cdc3ab}
      #card.mk-sheet .x{top:10px!important;right:10px!important}
      body.mk-open #title, body.mk-open #credits, body.mk-open .mk-hide-open{visibility:hidden}
      #mZ{right:12px} body.mk-open #mZ{z-index:9}`;
    if (v === "A") c += `#mR{right:${E}px;display:flex;flex-direction:column;align-items:flex-end;gap:12px} #mL{flex-direction:column;align-items:stretch}
      #mLife.off span::before{content:"\\25B6\\00a0"}`;
    else if (v === "B") c += `#prog{left:${E}px!important;right:auto!important} #mLwrap{left:${E}px} #mL{gap:8px}
      #mR{right:${E}px;display:flex;flex-direction:column;align-items:flex-end;gap:12px}
      #mLife{position:relative} #mLife.off::after{content:"TAP";position:absolute;right:-9px;top:-11px;padding:2px 3px 1px;background:${INK};color:${PAP};font:8px/1 Silkscreen,monospace;border:1px solid ${PAP}}`;
    else c += `#mLwrap{left:${E}px;right:${E}px} #mL{gap:8px} #mL>.mk-b{flex:1;justify-content:center}
      #mR{right:${E}px;display:flex;gap:10px;align-items:flex-end}
      .mk-tip{position:absolute;left:0;bottom:${TH + 10}px;padding:4px 7px 5px;background:${INK};color:${PAP};font:12px/1 "Pixelify Sans",monospace;white-space:nowrap;box-shadow:2px 2px 0 rgba(20,22,28,.35)}
      .mk-tip::after{content:"";position:absolute;left:18px;bottom:-6px;border:6px solid transparent;border-bottom:0;border-top-color:${INK}}
      #mLwrap:has(#mLife.on) .mk-tip{display:none}`;
    return c;
  };

  const html = (P, v) => {
    const tg = (id, w, cls = "") => `<button class="mk-b mk-tg off ${cls}" id="${id}"><i class="dot"></i><span>${w}</span></button>`;
    const layers = `<div id="mL">${tg("mLife", "life", P ? "cta" : "")}${tg("mLab", "labels")}${tg("mLin", "lines")}</div>`;
    const txt = !P && v !== "A";
    const dice = `<button class="mk-b ${txt ? "" : "mk-sq"}" id="mD" title="random spot (r)">${DICE}${txt ? "<span>random spot</span>" : ""}</button>`;
    const pm = !P || st.pm ? `<button class="mk-b mk-sq" id="mZin" title="zoom in (+)">+</button><button class="mk-b mk-sq" id="mZout" title="zoom out (-)">&minus;</button>` : "";
    const zoom = `<div class="mk-grp" id="mZ">${pm}<button class="mk-b mk-sq" id="mHome" title="back to start (0)">${HOME}</button></div>`;
    if (!P) return v === "A" ? `<div id="mR">${layers}${dice}${zoom}</div>`
      : v === "B" ? `<div id="mBar">${layers}<div class="mk-sep"></div>${dice}</div>${zoom}`
      : `<div id="mLwrap">${layers}</div><div id="mR">${dice}${zoom}</div>`;
    return v === "A" ? `<div id="mR" class="mk-hide-open">${layers}${dice}</div>${zoom}`
      : v === "B" ? `<div id="mLwrap">${layers}</div><div id="mR" class="mk-hide-open">${dice}</div>${zoom}`
      : `<div id="mLwrap" class="mk-hide-open">${layers}<div class="mk-tip">trams, boats &amp; people: tap!</div></div><div id="mR" class="mk-hide-open">${dice}</div>${zoom}`;
  };

  // real button state -> mock dots (and hide mock buttons whose real one is not there yet)
  const sync = () => {
    for (const [m, r] of Object.entries(PROXY)) {
      const a = $(m), b = $(r); if (!a || !b) continue;
      if (a.classList.contains("mk-tg")) { const on = b.classList.contains("on"); a.classList.toggle("on", on); a.classList.toggle("off", !on); }
      a.hidden = b.style.display === "none" || getComputedStyle(b).display === "none" && !["zin", "zout"].includes(r);
    }
  };

  // bottom offsets from measured boxes (fonts / credits wrap differ per device)
  const layout = () => {
    const P = st.phone, E = P ? 12 : 10, v = st.v;
    const cr = $("credits").getBoundingClientRect(), CB = cr.width ? Math.round(innerHeight - cr.top) : 0;
    const BOT = (P ? CB : 0) + E;
    $("title").style.setProperty("bottom", BOT + "px", "important");
    const set = (id, k, px) => { const e = $(id); if (e) e.style[k] = px + "px"; };
    if (!P) { set("mR", "bottom", CB + 10); set("mZ", "bottom", CB + 10); }
    else {
      set("mR", "bottom", BOT);
      if (!document.body.classList.contains("mk-open")) set("mZ", "bottom", v === "A" ? BOT : BOT);
      const mR = $("mR"), mZ = $("mZ");
      if (v === "A" || v === "B") { if (mR) mR.style.bottom = BOT + (mZ ? mZ.offsetHeight + 12 : 0) + "px"; }
      if (v === "C") {   // tray: dice left of recenter, layer row above the about box
        if (mZ) mZ.style.bottom = BOT + "px";
        if (mR) { mR.style.bottom = BOT + "px"; mR.style.right = (E + (mZ ? mZ.offsetWidth + 10 : 0)) + "px"; }
        const t = $("title").getBoundingClientRect();
        set("mLwrap", "bottom", Math.round(innerHeight - t.top + 10));
      }
      if (v === "B") set("mLwrap", "top", E + $("prog").offsetHeight + 8);
    }
    if (window.tinyLabels) tinyLabels.uiChanged();
    place();
  };

  // card: desktop popover next to the selected landmark (follows the view), phone bottom sheet
  let raf = 0;
  const place = () => {
    const card = $("card"); if (!card) return;
    card.querySelector(".mk-arrow")?.remove();
    card.classList.remove("mk-pop", "mk-sheet");
    if (card.hidden) { st.sheetFor = null; document.body.classList.remove("mk-open"); card.style.cssText = ""; layoutZoomClosed(); return; }
    if (st.phone) {
      card.style.cssText = ""; card.classList.add("mk-sheet"); document.body.classList.add("mk-open");
      const top = card.getBoundingClientRect().top, z = $("mZ"); if (z) z.style.bottom = Math.round(innerHeight - top + 12) + "px";
      // landmark under the sheet (e.g. dice): pan it into the free map above, once per opened card
      const sel = document.querySelector("#labels .lm.sel"), it = sel && tinyLabels.lms.find(i => i.el === sel), ti = tinyViewer.world.getItemAt(0);
      const key = it && it.l.n;
      if (it && ti && key !== st.sheetFor) {
        st.sheetFor = key;
        const a = ti.imageToViewerElementCoordinates(new OpenSeadragon.Point(it.l.x, it.l.y));
        if (a.y > top - 40 || a.y < 60) { const vp = tinyViewer.viewport;
          vp.panBy(vp.deltaPointsFromPixels(new OpenSeadragon.Point(0, a.y - top * 0.6))); vp.applyConstraints(); }
      }
      return;
    }
    card.classList.add("mk-pop");
    const sel = document.querySelector("#labels .lm.sel"), chip = sel && sel.querySelector(".chip");
    let r = chip && sel.style.display !== "none" ? chip.getBoundingClientRect() : null;
    if (!r || !r.width) {   // chip hidden (label layout): point at the landmark's map anchor
      const it = sel && tinyLabels.lms.find(i => i.el === sel), ti = tinyViewer.world.getItemAt(0);
      if (!it || !ti) return;
      const p = ti.imageToViewerElementCoordinates(new OpenSeadragon.Point(it.l.x, it.l.y));
      r = { left: p.x - 4, right: p.x + 4, top: p.y - 4, bottom: p.y + 4, height: 8 };
    }
    const E = 10, W = 300, G = 18, h = card.offsetHeight || 150, tipY = r.top + r.height / 2;
    const right = r.right + G + W <= innerWidth - E || r.left - G - W < E;
    const x = right ? r.right + G : r.left - G - W;
    const top = Math.round(Math.max(E, Math.min(innerHeight - h - E, tipY - 30)));
    Object.assign(card.style, { width: W + "px", bottom: "auto", top: top + "px", left: Math.round(x) + "px" });
    const ay = Math.round(tipY - top - 13);   // arrow (13 art rows x 2 px), only while the tip is beside the card
    if (ay < 2 || ay > h - 28) return;
    let p = "";
    for (let c = 0; c <= 7; c++) for (let y = 0; y < 13; y++) {
      const d = Math.abs(y - 6); if (d > c) continue;
      p += `<rect x="${right ? c : 7 - c}" y="${y}" width="1" height="1" fill="${c < 7 && d === c ? INK : PAP}"/>`;
    }
    card.insertAdjacentHTML("beforeend", `<svg class="mk-arrow" viewBox="0 0 8 13" style="top:${ay - 2}px;${right ? "left:-16px" : "right:-16px"}">${p}</svg>`);
  };
  const layoutZoomClosed = () => {
    if (!st.phone) return;
    const cr = $("credits").getBoundingClientRect(), BOT = (cr.width ? Math.round(innerHeight - cr.top) : 0) + 12, z = $("mZ");
    if (z) z.style.bottom = BOT + "px";
  };
  const req = () => { if (!raf) raf = requestAnimationFrame(() => { raf = 0; place(); if (!st.phone && !$("card").hidden) tinyLabels.uiChanged(); }); };

  const dev = () => {
    $("mk-dev")?.remove();
    const d = document.createElement("div"); d.id = "mk-dev"; d.title = "dev: UI mockup variant (not on the live site)";
    d.innerHTML = `<b>mock</b>` + ["A", "B", "C"].map(v => `<button data-v="${v}" class="${v === st.v ? "on" : ""}">${v}</button>`).join("") +
      (st.phone ? `<button data-pm class="${st.pm ? "on" : ""}">+/-</button>` : "");
    d.onclick = e => {
      const b = e.target.closest("button"); if (!b) return;
      if (b.dataset.v) st.v = b.dataset.v; else st.pm = !st.pm;
      const u = new URL(location.href); u.searchParams.set("mock", st.v);
      if (st.pm) u.searchParams.set("pm", "1"); else u.searchParams.delete("pm");
      history.replaceState(null, "", u); build(true);
    };
    document.body.append(d);
  };

  const build = (force) => {
    const P = innerWidth < PHONE_PX;
    if (!force && P === st.phone) { layout(); return; }
    st.phone = P;
    $("mk-style")?.remove(); $("mk-root")?.remove();
    const s = document.createElement("style"); s.id = "mk-style"; s.textContent = css(P, st.v); document.head.append(s);
    const root = document.createElement("div"); root.id = "mk-root"; root.innerHTML = html(P, st.v); document.body.append(root);
    for (const [m, r] of Object.entries(PROXY)) { const a = $(m); if (a) a.onclick = e => { e.stopPropagation(); if (r === "life") st.lifeOffDone = true; $(r).click(); }; }
    $("title").style.removeProperty("bottom");
    dev(); sync(); layout();
    requestAnimationFrame(layout);
  };

  // phone: street life starts off (the site does that too since life_phone_default; this only covers a stored "on").
  // Dev only: the stored choice is put back, so normal visits are not changed. Runs once, before any user tap.
  const lifeOff = () => {
    if (st.lifeOffDone || !st.phone) return;
    const b = $("life"); if (!b || b.style.display === "none") return;
    st.lifeOffDone = true;
    if (b.classList.contains("on")) { const k = "tf_life", old = localStorage.getItem(k); b.click(); old == null ? localStorage.removeItem(k) : localStorage.setItem(k, old); }
  };

  const start = () => {
    if (!window.tinyLabels || !window.tinyViewer || !$("card")) return setTimeout(start, 200);
    build(true);
    const mo = new MutationObserver(() => { sync(); lifeOff(); });
    for (const r of Object.values(PROXY)) { const b = $(r); if (b) mo.observe(b, { attributes: true, childList: true, subtree: true }); }
    new MutationObserver(() => { req(); }).observe($("card"), { attributes: true, attributeFilter: ["hidden"], childList: true });
    tinyViewer.addHandler("update-viewport", req);
    addEventListener("resize", () => { build(false); });
    addEventListener("orientationchange", () => setTimeout(() => build(false), 300));
    if (window.ResizeObserver) { const ro = new ResizeObserver(() => layout()); for (const i of ["credits", "prog", "title"]) ro.observe($(i)); }
    lifeOff(); setTimeout(() => { st.lifeOffDone = true; }, 3000);   // only a stored "on" at page start
  };
  start();
})();
