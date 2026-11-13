// #23 MOCKUP history layer, loaded only with ?history=a|b|c (web/index.html). Data: tiles/<district>_history/
// (pipeline/19_history.py): history.json (eras, landmark notes, coverage) + history.png (grey code per 2x2 map px:
// 0 = no building, 1 = building of unknown age, 2.. = year bucket).
//   a: year on every landmark chip + a "history" block in the landmark card (DOM only, no GL work)
//   b: "history" toggle: dated buildings tinted by build era in the map's one GL canvas + a small legend
//   c: time slider: buildings built after the year fade to paper, undated ones fade lightly; event captions, play button
// GL (b, c): the code image becomes one R8 texture per block with building px (DECISIONS T31: only blocks with px),
// made once in idle slices (T30); drawing = one textured quad per visible block, the colour comes from the shader
// (map.js FQ mode 4). Moving the slider only changes a uniform (no new textures, no 2D canvas at run time).
"use strict";
window.TinyHistory = (() => {
  const hex = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16) / 255);
  const el = (tag, cls, txt) => { const e = document.createElement(tag); if (cls) e.className = cls; if (txt != null) e.textContent = txt; return e; };

  // the code image -> R8 textures per block (one-time, in slices so no frame waits long)
  async function codeTextures(map, data, url) {
    const im = await map.R.load(url), B = data.block_px, gl = map.gl;
    const oc = window.OffscreenCanvas ? new OffscreenCanvas(B, B) : Object.assign(document.createElement("canvas"), { width: B, height: B });
    const g = oc.getContext("2d", { willReadFrequently: true }), pieces = [];
    let t0 = performance.now();
    for (const [bx, by] of data.blocks) {
      const x = bx * B, y = by * B, w = Math.min(B, im.width - x), h = Math.min(B, im.height - y);
      if (w <= 0 || h <= 0) continue;
      g.clearRect(0, 0, B, B); g.drawImage(im, x, y, w, h, 0, 0, w, h);
      const d = g.getImageData(0, 0, w, h).data, r = new Uint8Array(w * h);
      for (let i = 0; i < r.length; i++) r[i] = d[i * 4];
      pieces.push({ t: map.R.texture(null, gl.NEAREST, w, h, r, gl.R8), x, y, w, h });
      // idle slices of <= 3 ms, never while the view moves (T30: one-time setup must not cost frames)
      if (performance.now() - t0 > 3 || map.moving) {
        do await new Promise(res => window.requestIdleCallback ? requestIdleCallback(res, { timeout: 500 }) : setTimeout(res, 16));
        while (map.moving);
        t0 = performance.now();
      }
    }
    const out = { w: im.width, h: im.height, pieces };   // size before close() (a closed ImageBitmap reads 0 x 0)
    if (im.close) im.close();
    return out;
  }

  function init(data, map, o) {
    const mode = o.mode, U = data.ui, C = U.colours, F = U.fonts, eras = data.eras, K = data.scale, LM = data.landmarks;
    const css = el("style");
    css.textContent = `
      #labels .chip .hy { margin-left: .4em; padding: 0 .25em; background: ${C.pin}; color: ${C.paper}; }
      #labels .lm:hover .chip .hy, #labels .lm.sel .chip .hy { background: ${C.paper}; color: ${C.ink}; }
      #card .hist { margin: 0 0 8px; padding: 5px 7px 6px; border-left: 4px solid ${C.pin}; background: rgba(32,35,43,.06); }
      #card .hist b { font: 400 1.05em/1.2 "${F.label}", ui-monospace, monospace; }
      #card .hist p { margin: 3px 0 0; }
      #card .hist .de { opacity: .75; font-size: .9em; }
      #card .hist .tag { display: inline-block; margin-left: 6px; padding: 0 4px; border: 1px solid ${C.ink}; font-size: .8em; }
      .hpanel { position: fixed; z-index: 5; background: ${C.paper}; color: ${C.ink}; border: 2px solid ${C.ink}; box-shadow: 3px 3px 0 ${C.ink};
        font: 13px/1.35 "${F.label}", ui-monospace, monospace; padding: 7px 9px 8px; box-sizing: border-box; }
      .hpanel h4 { margin: 0 0 4px; font: 400 14px/1.1 "${F.district}", ui-monospace, monospace; text-transform: uppercase; letter-spacing: .08em; }
      .hpanel .sw { display: inline-block; width: 12px; height: 12px; margin-right: 6px; vertical-align: -2px; border: 1px solid ${C.ink}; }
      .hpanel .row { white-space: nowrap; }
      .hpanel small { display: block; margin-top: 4px; color: ${C.muted}; font-size: 11px; line-height: 1.3; }
      #hlegend { left: 12px; bottom: 30px; max-width: 220px; }
      #hslider { left: 50%; bottom: 30px; transform: translateX(-50%); width: min(560px, calc(100vw - 24px)); }
      #hslider .top { display: flex; align-items: baseline; gap: 10px; }
      #hslider .yr { font: 400 28px/1 "${F.label}", ui-monospace, monospace; min-width: 3.2em; }
      #hslider .ev { flex: 1; font-size: 13px; }
      #hslider input { width: 100%; margin: 6px 0 2px; accent-color: ${C.pin}; }
      #hslider button { font: 14px/1 "${F.label}", monospace; border: 2px solid ${C.ink}; background: ${C.paper}; color: ${C.ink}; padding: 3px 8px; cursor: pointer; }
      #hslider .ticks { display: flex; justify-content: space-between; font-size: 10px; color: ${C.muted}; }
      html.ph #hlegend { bottom: 26px; left: 8px; font-size: 11px; }
      html.ph #hslider { bottom: 26px; }`;
    document.head.append(css);

    // ---- card + chips (a: chips + card; b, c: card only) ----------------------------------------------------------
    const L = o.labels;
    if (L) L.decorate({
      chip: mode === "a" ? l => { const h = LM[l.n]; return h && h.y ? el("span", "hy", String(h.y)) : null; } : null,
      card: l => {
        const h = LM[l.n]; if (!h) return null;
        const box = el("div", "hist"), head = el("b", null, h.y ? `Built ${h.ap ? "around " : ""}${h.y}` : "History");
        box.append(head);
        if (h.listed) head.after(el("span", "tag", "listed monument"));
        if (h.note) box.append(el("p", null, h.note));
        else if (h.de) box.append(el("p", "de", "Monument list (German): " + h.de));
        return box;
      },
    });
    if (mode === "a") return { mode };

    // ---- GL layer (b, c) ------------------------------------------------------------------------------------------
    const eraArr = new Float32Array(32);
    for (let i = 0; i < 8; i++) { const e = eras[Math.min(i, eras.length - 1)]; eraArr.set([...hex(e.hex), i < eras.length ? e.to : 1e5], i * 4); }
    const ghost = hex(U.ghost_hex), [y0, y1] = U.slider;
    const st = { on: true, year: mode === "c" ? 1850 : y1, play: 0 };
    let pic = null;
    const load = () => codeTextures(map, data, `${o.base}/history.png${o.q}`).then(p => { pic = p; map.redraw(); });
    load().catch(e => console.warn("history:", e));
    map.onRestore(() => { pic = null; load(); });
    const uni = (gl, P) => {
      gl.uniform4fv(P.u_era, eraArr); gl.uniform4f(P.u_hp, mode === "c" ? 1 : 0, st.year, U.tint_alpha, U.ghost_alpha);
      gl.uniform4f(P.u_c, ghost[0], ghost[1], ghost[2], 1); gl.uniform4f(P.u_c2, data.code_from, data.code_step, 0, 0);
    };
    map.add({ z: 14, name: "history",
      update(now) {   // c: play = years run from the slider start to today in play_s
        if (!st.play) return false;
        const t = (now - st.play) / 12000;
        setYear(Math.round(y0 + (y1 - y0) * Math.min(1, t)));
        if (t >= 1) { st.play = 0; playBtn.textContent = "▶"; return false; }
        return true;
      },
      draw(R) {
        if (!st.on || !pic || (mode === "c" && st.year >= y1)) return;
        R.image(pic, [0, 0, pic.w * K, pic.h * K], { mode: 4, fade: true, uni });
      } });

    const cov = data.coverage;
    if (mode === "b") {
      const panel = el("div", "hpanel"); panel.id = "hlegend";
      panel.append(el("h4", null, "Built in"));
      for (const e of eras) { const r = el("div", "row"), sw = el("span", "sw"); sw.style.background = e.hex; r.append(sw, e.label); panel.append(r); }
      panel.append(el("small", null, `${cov.dated_buildings} of ${cov.osm_buildings_in_view} buildings dated (listed monuments + OSM). Undated ones are faded.`));
      document.body.append(panel);
      // toggle in the layer column (same look as life / lines / labels)
      const btn = el("button", "tb on"); btn.id = "historyBtn"; btn.title = "colour buildings by the year they were built";
      const show = () => { btn.innerHTML = '<i class="dot"></i>'; btn.append("history"); btn.classList.toggle("on", st.on); btn.setAttribute("aria-pressed", st.on); panel.hidden = !st.on; };
      btn.onclick = () => { st.on = !st.on; show(); map.redraw(); if (L) L.uiChanged(); };
      show();
      if (o.tools) o.tools.prepend(btn);
      if (L) L.uiChanged();
      return { mode, st, get pic() { return pic; } };
    }

    // c: slider
    const panel = el("div", "hpanel"); panel.id = "hslider";
    const top = el("div", "top"), yr = el("span", "yr"), ev = el("span", "ev"), playBtn = el("button", null, "▶");
    playBtn.title = "play the years";
    const inp = el("input"); Object.assign(inp, { type: "range", min: y0, max: y1, step: 1, value: st.year });
    const ticks = el("div", "ticks");
    for (const t of [y0, 1400, 1600, 1800, 1945, y1]) ticks.append(el("span", null, String(t)));
    top.append(yr, ev, playBtn);
    panel.append(top, inp, ticks, el("small", null, "Faded = built later or age unknown. Dated: listed monuments (LfDH) + OSM."));
    document.body.append(panel);
    const events = U.events || [];
    function setYear(y) {
      st.year = y; inp.value = y; yr.textContent = y >= y1 ? "today" : String(y);
      const e = [...events].reverse().find(x => x[0] <= y);
      ev.textContent = e ? `${e[0]}: ${e[1]}` : "";
      map.redraw();
    }
    inp.oninput = () => { st.play = 0; playBtn.textContent = "▶"; setYear(+inp.value); };
    playBtn.onclick = () => {
      if (st.play) { st.play = 0; playBtn.textContent = "▶"; return; }
      const start = st.year >= y1 ? y0 : st.year;
      st.play = performance.now() - (start - y0) / (y1 - y0) * 12000; playBtn.textContent = "❚❚"; map.request();
    };
    setYear(st.year);
    if (L) L.uiChanged();
    return { mode, st, setYear, get pic() { return pic; } };
  }
  return { init };
})();
