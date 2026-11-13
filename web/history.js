// #23 history layer v2 (data: tiles/<district>_history/ from pipeline/19_history.py). Loaded by index.html unless
// ?history=off.
//   always: a "history" block in the landmark card (hand-checked years: built / originally + rebuilt, short note).
//   ?history=c1 | c2: time slider. Buildings not built yet at the slider year fade out in the map's one GL canvas
//     (map.js FQ mode 4): c1 = to paper with a thin ghost outline, c2 = to the ground colour around them (gone).
//     A building fades in over fade_t of the slider, ending at the year its STANDING structure dates from (a house
//     rebuilt in 1953 appears in 1953), then glows briefly in the pin colour. Buildings with no known year (~93 %) stay
//     visible under a light paper veil (hiding them would claim they did not exist; most are simply undated).
//   Slider scale: not linear in years (most dated buildings are 1850+): position = quantile_mix x share of dated
//     buildings built by then + the rest linear in years, so every stretch shows a similar number of new buildings
//     and the play button runs at an even pace along it.
// GL: the code image (1 byte per 2x2 map px) becomes R8 textures for the blocks with buildings (DECISIONS T31), made
// once in idle slices (T30); c2 adds one small RGB ground texture. Moving the slider changes uniforms only.
"use strict";
window.TinyHistory = (() => {
  const hex = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16) / 255);
  const el = (tag, cls, txt) => { const e = document.createElement(tag); if (cls) e.className = cls; if (txt != null) e.textContent = txt; return e; };
  const cap = s => s ? s[0].toUpperCase() + s.slice(1) : s;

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
      if (performance.now() - t0 > 3 || map.moving) {   // idle slices of <= 3 ms, never while the view moves (T30)
        do await new Promise(res => window.requestIdleCallback ? requestIdleCallback(res, { timeout: 500 }) : setTimeout(res, 16));
        while (map.moving);
        t0 = performance.now();
      }
    }
    const out = { w: im.width, h: im.height, pieces };   // size before close() (a closed ImageBitmap reads 0 x 0)
    if (im.close) im.close();
    return out;
  }

  // ---- landmark card block ------------------------------------------------------------------------------------------
  function cardBlock(h) {
    const box = el("div", "hist");
    const yr = (y, ap) => (ap ? "around " : "") + y;
    const line = h.o && h.o !== h.b ? `originally ${h.o} · rebuilt ${h.r || h.b}`
      : h.r ? `built ${yr(h.b, h.ap)} · ${h.r}` : h.b ? `built ${yr(h.b, h.ap)}` : "history";
    box.append(el("b", null, cap(line)));
    if (h.listed) box.append(el("span", "tag", "listed monument"));
    if (h.note) box.append(el("p", null, h.note));
    return box;
  }

  // ---- slider scale: year <-> position t (0..1) ------------------------------------------------------------------------
  function scale(data, U) {
    const [y0, y1] = U.slider, mix = U.quantile_mix, cy = data.code_years, hist = data.hist;
    const tot = hist.reduce((a, b, i) => a + (i >= 2 ? b : 0), 0) || 1;
    // cdf knots: each code bucket's buildings appear spread over its years
    const kx = [y0], ky = [0];
    let cum = 0;
    for (let v = 2; v < 256; v++) {
      if (!hist[v] || cy[v] == null) continue;
      const a = Math.max(y0, cy[v][0]), b = Math.min(y1, cy[v][1] + 1);
      if (b <= kx[kx.length - 1]) { cum += hist[v]; ky[ky.length - 1] = cum / tot; continue; }
      if (a > kx[kx.length - 1]) { kx.push(a); ky.push(cum / tot); }
      cum += hist[v]; kx.push(b); ky.push(cum / tot);
    }
    kx.push(y1 + 1); ky.push(1);
    const cdf = y => { let i = 1; while (i < kx.length - 1 && kx[i] < y) i++; const f = (y - kx[i - 1]) / Math.max(1e-6, kx[i] - kx[i - 1]); return ky[i - 1] + (ky[i] - ky[i - 1]) * Math.min(1, Math.max(0, f)); };
    const T = y => Math.min(1, Math.max(0, mix * cdf(y) + (1 - mix) * (y - y0) / (y1 - y0)));
    const tab = []; for (let y = y0; y <= y1; y++) tab.push(T(y));
    const yearAt = t => { let lo = 0, hi = tab.length - 1; while (lo < hi) { const m = (lo + hi + 1) >> 1; if (tab[m] <= t + 1e-9) lo = m; else hi = m - 1; } return y0 + lo; };
    // code -> t at which that building is fully there (= its bucket's last year: never before its year)
    const lut = new Float32Array(256);
    for (let v = 0; v < 256; v++) lut[v] = cy[v] ? T(Math.min(y1, cy[v][1] + 1) - 0.5) : 0;
    return { T, yearAt, lut, y0, y1 };
  }

  function init(data, map, o) {
    const U = data.ui, C = U.colours, F = U.fonts, LM = data.landmarks, mode = o.mode;
    const css = el("style");
    css.textContent = `
      #card .hist { margin: 0 0 8px; padding: 5px 7px 6px; border-left: 4px solid ${C.pin}; background: rgba(32,35,43,.06); }
      #card .hist b { font: 400 1.02em/1.25 "${F.label}", ui-monospace, monospace; }
      #card .hist p { margin: 3px 0 0; }
      #card .hist .tag { display: inline-block; margin-left: 6px; padding: 0 4px; border: 1px solid ${C.ink}; font-size: .8em; vertical-align: 1px; }
      #hslider { position: fixed; z-index: 5; box-sizing: border-box; background: ${C.paper}; color: ${C.ink}; border: 2px solid ${C.ink};
        box-shadow: 2px 2px 0 rgba(20,22,28,.55); font: 12px/1.3 "${F.label}", ui-monospace, monospace; padding: 5px 8px 4px; visibility: hidden; }
      #hslider.on { visibility: visible; }
      html.ph.sheet #hslider { display: none; }
      #hslider .top { display: flex; align-items: center; gap: 8px; min-height: 26px; }
      #hslider .yr { font: 400 22px/1 "${F.label}", ui-monospace, monospace; min-width: 2.6em; }
      #hslider .ev { flex: 1; min-width: 0; font-size: 12px; line-height: 1.2; overflow: hidden; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; }
      #hslider button { flex: none; width: 30px; height: 26px; font: 13px/1 "${F.label}", monospace; border: 2px solid ${C.ink}; background: ${C.paper};
        color: ${C.ink}; padding: 0; cursor: pointer; box-shadow: 2px 2px 0 rgba(20,22,28,.55); }
      #hslider button:active { transform: translate(2px, 2px); box-shadow: none; }
      #hslider input { display: block; width: 100%; margin: 6px 0 0; accent-color: ${C.pin}; touch-action: none; }
      #hslider .ticks { position: relative; height: 13px; font-size: 10px; color: ${C.muted}; }
      #hslider .ticks span { position: absolute; top: 0; transform: translateX(-50%); white-space: nowrap; }
      #hslider .ticks span::before { content: ""; position: absolute; left: 50%; top: -3px; width: 1px; height: 3px; background: ${C.muted}; }
      #hslider small { display: block; color: ${C.muted}; font-size: 10px; line-height: 1.25; margin-top: 1px; }
      html.ph #hslider { padding: 4px 6px 3px; } html.ph #hslider small { display: none; }`;
    document.head.append(css);

    const L = o.labels;
    if (L) L.decorate({ card: l => LM[l.n] ? cardBlock(LM[l.n]) : null });
    if (mode !== "c1" && mode !== "c2") return { mode };

    // ---- GL layer ---------------------------------------------------------------------------------------------------
    const S = scale(data, U), K = data.scale, gl = map.gl;
    const paper = hex(U.paper_hex), ink = hex(C.ink), pin = hex(C.pin);
    const lut4 = new Float32Array(256); lut4.set(S.lut);
    const st = { t: S.T(1850), play: 0, playFrom: 0 };
    let pic = null, ground = null;
    const load = () => codeTextures(map, data, `${o.base}/history.png${o.q}`).then(p => { pic = p; map.redraw(); });
    const loadGround = () => mode === "c2" ? map.R.load(`${o.base}/ground.png${o.q}`).then(im => {
      ground = { t: map.R.texture(im, gl.LINEAR), w: im.width, h: im.height }; if (im.close) im.close(); map.redraw(); }) : Promise.resolve();
    Promise.all([load(), loadGround()]).catch(e => console.warn("history:", e));
    map.onRestore(() => { pic = null; ground = null; load(); loadGround(); });
    const uni = (g, P) => {
      const veil = U.veil_alpha * Math.min(1, (1 - st.t) / 0.03);
      g.uniform4fv(P.u_lut, lut4);
      g.uniform4f(P.u_hp, mode === "c2" ? 2 : 1, st.t, U.fade_t, U.pop_t);
      g.uniform4f(P.u_h2, data.ground_cell, U.line_texel_px, U.line_px * (window.devicePixelRatio || 1), 0);
      g.uniform4f(P.u_c, paper[0], paper[1], paper[2], veil);
      g.uniform4f(P.u_c2, ink[0], ink[1], ink[2], U.line_alpha);
      g.uniform4f(P.u_g, pin[0], pin[1], pin[2], U.pop_alpha);
      if (ground) { g.activeTexture(g.TEXTURE1); g.bindTexture(g.TEXTURE_2D, ground.t); g.uniform1i(P.u_t2, 1); g.activeTexture(g.TEXTURE0); }
    };
    map.add({ z: 14, name: "history",
      update(now) {   // play: even speed along the slider (t), play_s from start to today
        if (!st.play) return false;
        const t = Math.min(1, st.playFrom + (now - st.play) / (U.play_s * 1000));
        setT(t, true);
        if (t >= 1) { stop(); return false; }
        return true;
      },
      draw(R) {
        if (!pic || st.t >= 1 || (mode === "c2" && !ground)) return;
        R.image(pic, [0, 0, pic.w * K, pic.h * K], { mode: 4, fade: true, uni });
      } });

    // ---- slider panel -----------------------------------------------------------------------------------------------
    const panel = el("div"); panel.id = "hslider";
    const top = el("div", "top"), playBtn = el("button", null, "▶"), yr = el("span", "yr"), ev = el("span", "ev");
    playBtn.title = "play the years"; playBtn.setAttribute("aria-label", "play the years");
    const inp = el("input"); Object.assign(inp, { type: "range", min: 0, max: 1000, step: 1 });
    inp.setAttribute("aria-label", "year");
    const ticks = el("div", "ticks");
    const cov = data.coverage, undated = Math.round(100 * (1 - cov.dated_share));
    top.append(playBtn, yr, ev);
    panel.append(top, inp, ticks, el("small", null, mode === "c1"
      ? `Outline = not built yet · veiled = year unknown (${undated} %)` : `Gone = not built yet · veiled = year unknown (${undated} %)`));
    document.body.append(panel);
    const events = U.events || [];
    function setT(t, fromPlay) {
      st.t = Math.min(1, Math.max(0, t));
      if (!fromPlay || document.activeElement !== inp) inp.value = Math.round(st.t * 1000);
      const y = S.yearAt(st.t);
      yr.textContent = st.t >= 1 ? "today" : String(y);
      const e = [...events].reverse().find(x => x[0] <= y);
      ev.textContent = e && st.t < 1 ? `${e[0]}: ${e[1]}` : st.t >= 1 ? "Drag back in time, or press play." : "";
      map.redraw();
    }
    const stop = () => { st.play = 0; playBtn.textContent = "▶"; };
    inp.addEventListener("input", () => { stop(); setT(+inp.value / 1000); });
    playBtn.onclick = () => {
      if (st.play) { stop(); return; }
      st.playFrom = st.t >= 1 ? 0 : st.t; st.play = performance.now(); playBtn.textContent = "❚❚"; map.request();
    };
    function drawTicks() {
      ticks.textContent = "";
      const w = inp.clientWidth, thumb = 8, min = U.tick_min_px;
      const pos = t => thumb + t * (w - 2 * thumb);
      const marks = [[U.slider[0], 0], ...U.ticks.filter(y => y > U.slider[0] && y < U.slider[1]).map(y => [y, S.T(y)]), ["today", 1]];
      let last = -1e9;
      const kept = [];
      for (const [lab, t] of marks) {
        const x = pos(t);
        if (x - last < min && lab !== "today") continue;
        if (lab === "today" && kept.length && x - last < min) kept.pop();
        kept.push([lab, x]); last = x;
      }
      kept.forEach(([lab, x], i) => { const s = el("span", null, String(lab)); s.style.left = x + "px";
        if (i === 0) s.style.transform = "translateX(-8px)"; else if (i === kept.length - 1) s.style.transform = "translateX(calc(-100% + 8px))";
        ticks.append(s); });
    }

    // ---- placement: a free spot along the bottom (never over the about box, controls, credits, cards) ---------------
    const OBST = ["title", "ctrl", "credits", "prog", "linecard", "lstack"];
    function place() {
      const ph = TF.isPhone(), edge = ph ? 8 : 10, gap = 8, maxW = 560, minW = ph ? 220 : 300;
      const rects = OBST.map(i => document.getElementById(i)).filter(e => e && !e.hidden && getComputedStyle(e).display !== "none")
        .map(e => e.getBoundingClientRect()).filter(r => r.width && r.height);
      const tryAt = (bottom, h) => {   // widest free x interval in the band [innerHeight - bottom - h, innerHeight - bottom]
        const y1 = innerHeight - bottom, y0 = y1 - h;
        const blk = rects.filter(r => r.bottom > y0 - gap && r.top < y1 + gap).map(r => [r.left - gap, r.right + gap]).sort((a, b) => a[0] - b[0]);
        let best = null, x = edge;
        for (const [a, b] of [...blk, [innerWidth - edge, innerWidth]]) {
          if (a - x > (best ? best[1] - best[0] : 0)) best = [x, a];
          x = Math.max(x, b);
        }
        return best && best[1] - best[0] >= minW ? best : null;
      };
      const h0 = panel.offsetHeight || 80;
      const bottoms = [edge, ...rects.map(r => innerHeight - r.top + gap)].filter(b => b < innerHeight * 0.6).sort((a, b) => a - b);
      for (const b of bottoms) {
        let iv = tryAt(b, h0);
        if (!iv) continue;
        const w = Math.min(maxW, iv[1] - iv[0]);
        panel.style.width = w + "px";
        const h = panel.offsetHeight;
        if (h > h0 && !(iv = tryAt(b, h))) continue;
        panel.style.left = Math.round(iv[0] + (iv[1] - iv[0] - w) / 2) + "px";
        panel.style.bottom = Math.round(b) + "px";
        panel.classList.add("on");
        drawTicks();
        if (L) L.uiChanged();
        return;
      }
      panel.classList.remove("on");   // no room (tiny landscape screen): hidden, map stays as today
    }
    let pq = 0;
    const req = () => { if (!pq) pq = requestAnimationFrame(() => { pq = 0; place(); }); };
    addEventListener("resize", req);
    if (window.ResizeObserver) { const ro = new ResizeObserver(req); for (const i of OBST) { const e = document.getElementById(i); if (e) ro.observe(e); } }
    new MutationObserver(req).observe(document.documentElement, { attributes: true, attributeFilter: ["class", "style"] });
    for (const i of ["linecard", "card"]) { const e = document.getElementById(i); if (e) new MutationObserver(req).observe(e, { attributes: true, attributeFilter: ["hidden"] }); }
    if (document.fonts) document.fonts.ready.then(req);
    setT(st.t);
    place();
    return { mode, st, setT, S, place, get pic() { return pic; } };
  }
  return { init };
})();
