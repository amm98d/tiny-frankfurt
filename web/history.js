// #23 history layer (data: tiles/<district>_history/ from pipeline/19_history.py; DECISIONS T35/T36, docs/HISTORY_AUDIT.md).
//   always: a "history" block in the landmark card (hand-checked years: built / originally + rebuilt, short note).
//   "history" toggle (index.html, off by default): the year slider. Buildings not built yet at the slider year fade to
//     paper with a thin ghost outline in the map's one GL canvas (map.js FQ mode 4). A building fades in up to the year
//     its STANDING structure dates from, then glows briefly; estimated years (undated buildings: district era) fade
//     slowly and never glow; inner-city plots show pale ("an earlier house stood here") until 1944.
//   Slider scale: quantile_mix x share of dated buildings built by then + the rest linear in years (most dated
//     buildings are 1850+), so every stretch shows a similar number of new buildings; ◀ / ▶ = key moments.
// GL (DECISIONS T31, T37): code pictures (RG: year code, plot code + estimated flag; 1 px = 2x2 map px) as RG8 textures:
// a small whole-city lo picture, plus full-res blocks fetched only while visible + zoomed in (LRU); freed when closed.
// Moving the slider changes uniforms only.
"use strict";
window.TinyHistory = (() => {
  const hex = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16) / 255);
  const el = (tag, cls, txt) => { const e = document.createElement(tag); if (cls) e.className = cls; if (txt != null) e.textContent = txt; return e; };
  const cap = s => s ? s[0].toUpperCase() + s.slice(1) : s;
  const tx = (s, v) => window.TFL ? TFL.t(s, v) : s;   // T43 German mode: English -> German (index.html head)
  // pixel icons (9x9 grid, crisp): previous key moment, play, pause, next key moment
  const ICON = { prev: "M1 1h1v7h-1zM7 1h1v7h-1zM6 2h1v5h-1zM5 3h1v3h-1zM4 4h1v1h-1z", play: "M2 1h1v7h-1zM3 2h1v5h-1zM4 3h1v3h-1zM5 4h1v1h-1z",
    pause: "M2 1h2v7h-2zM5 1h2v7h-2z", next: "M1 1h1v7h-1zM2 2h1v5h-1zM3 3h1v3h-1zM4 4h1v1h-1zM7 1h1v7h-1z" };
  const icon = (b, k) => { b.innerHTML = `<svg viewBox="0 0 9 9" aria-hidden="true"><path fill="currentColor" d="${ICON[k]}"/></svg>`; };

  // code pictures (RGB PNG: r = year code, g = plot code + estimated flag) -> RG8 textures (2 bytes / px)
  let scratch = null;
  function rgPieces(map, im, cut) {   // cut = [[x, y, w, h]] in image px -> [{t, x, y, w, h}]
    const gl = map.gl, M = Math.max(...cut.map(c => Math.max(c[2], c[3])));
    if (!scratch || scratch.width < M) scratch = window.OffscreenCanvas ? new OffscreenCanvas(M, M) : Object.assign(document.createElement("canvas"), { width: M, height: M });
    const g = scratch.getContext("2d", { willReadFrequently: true });
    return cut.map(([x, y, w, h]) => {
      g.clearRect(0, 0, w, h); g.drawImage(im, x, y, w, h, 0, 0, w, h);
      const d = g.getImageData(0, 0, w, h).data, r = new Uint8Array(w * h * 2);
      for (let i = 0, n = w * h; i < n; i++) { r[2 * i] = d[i * 4]; r[2 * i + 1] = d[i * 4 + 1]; }
      return { t: map.R.texture(null, gl.NEAREST, w, h, r, gl.RG8), x, y, w, h };
    });
  }

  // ---- landmark card block ------------------------------------------------------------------------------------------
  function cardBlock(h) {
    const box = el("div", "hist");
    const yr = (y, ap) => ap ? tx("around {y}", { y }) : String(y);
    const line = h.o && h.o !== h.b ? tx("originally {o} · rebuilt {r}", { o: h.o, r: h.r ? tx(h.r) : h.b })
      : h.r ? tx("built {y} · {r}", { y: yr(h.b, h.ap), r: tx(h.r) }) : h.b ? tx("built {y}", { y: yr(h.b, h.ap) }) : tx("history");
    const hd = el("div", "hd");
    hd.append(el("b", null, cap(line)));
    if (h.listed) hd.append(el("span", "tag", tx("listed monument")));
    box.append(hd);
    if (h.note) box.append(el("p", null, tx(h.note)));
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
    const U = data.ui, C = U.colours, F = U.fonts, LM = data.landmarks;
    const css = el("style");
    css.textContent = `
      #card .hist { margin: 0 0 8px; padding: 5px 7px 6px; border-left: 4px solid ${C.pin}; background: rgba(32,35,43,.06); }
      #card .hist .hd { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 6px; }
      #card .hist b { font-weight: 700; line-height: 1.3; }   /* card body font (clear digits), not the pixel label font */
      #card .hist p { margin: 4px 0 0; }
      #card .hist .tag { flex: none; padding: 0 4px; border: 1px solid ${C.ink}; font-size: .78em; line-height: 1.4; white-space: nowrap; }
      #hslider { position: fixed; z-index: 5; box-sizing: border-box; background: ${C.paper}; color: ${C.ink}; border: 2px solid ${C.ink};
        box-shadow: 2px 2px 0 rgba(20,22,28,.55); font: 12px/1.3 var(--tf-body, ui-monospace, monospace); padding: 5px 8px 4px; visibility: hidden; }
      #hslider.on { visibility: visible; }
      /* a card slides up over the sheet; it hides once covered (no slide-down/up of its own) and shows again while the card slides away */
      html.ph.sheet:not(.tf-closing) #hslider { visibility: hidden; transition: visibility 0s .2s; }
      /* owner 2026-11-17: phones = the panel is a bottom sheet like the cards (full width, on the credits line, over the
         about box); a card opened in history mode covers it and a "◀ year" tab peeks out above the card (tap = back) */
      html.ph #hslider { left: var(--tf-vl, 0px) !important; width: auto !important; right: var(--tf-vr, 0px); bottom: var(--tf-sheet-b, 0px) !important; z-index: 7;
        border-width: 2px 0 0; box-shadow: none; padding: 6px 10px 4px; }
      #hpeek { display: none; position: fixed; left: calc(8px + var(--tf-vl, 0px)); z-index: 9; bottom: var(--hpeek-b, 0px); align-items: center; gap: 6px; margin: 0;
        padding: 3px 10px 4px 8px; border: 2px solid ${C.ink}; border-bottom: 0; background: ${C.paper}; color: ${C.ink};
        font: 700 14px/1 var(--tf-body, ui-monospace, monospace); font-variant-numeric: tabular-nums; cursor: pointer; -webkit-tap-highlight-color: transparent; }
      html.ph.sheet #hpeek.on { display: flex; }
      #hslider .top { display: flex; align-items: center; gap: 8px; min-height: 26px; }
      #hslider .yr { font: 700 20px/1 var(--tf-body, ui-monospace, monospace); min-width: 2.7em; font-variant-numeric: tabular-nums; }
      #hslider .ev { flex: 1; min-width: 0; font-size: 12px; line-height: 1.2; }   /* full text, never cut (owner 2026-11-17) */
      #hslider button { flex: none; width: 30px; height: 26px; font: 13px/1 var(--tf-body, ui-monospace, monospace); border: 2px solid ${C.ink}; background: ${C.paper};
        color: ${C.ink}; padding: 0; cursor: pointer; box-shadow: 2px 2px 0 rgba(20,22,28,.55); }
      #hslider button:active:not(:disabled) { transform: translate(2px, 2px); box-shadow: none; }
      #hslider button:disabled { opacity: .35; cursor: default; }
      #hslider .nav { display: flex; gap: 4px; flex: none; }
      /* owner 2026-11-17: close button (same as the cards' x) = history toggle off */
      #hslider .top { padding-right: 24px; }
      #hslider button.x { position: absolute; top: 3px; right: 4px; width: auto; height: auto; padding: 2px 4px; border: 0; background: none; box-shadow: none;
        color: ${C.ink}; font: 20px/1 "Pixelify Sans", monospace; }
      html.ph #hslider button.x { top: 6px; right: 8px; width: 34px; height: 34px; font-size: 22px; }
      @media (hover: hover) { #hslider button.x:hover { color: var(--tf-hot); } }
      #hslider button svg { display: block; width: 14px; height: 14px; margin: auto; shape-rendering: crispEdges; }
      html.ph #hslider button svg { width: 16px; height: 16px; }
      html.ph #hslider button { width: 36px; height: 34px; font-size: 15px; }
      #hslider input { display: block; width: 100%; margin: 6px 0 0; accent-color: ${C.pin}; touch-action: none; }
      #hslider .ticks { position: relative; height: 13px; font-size: 10px; color: ${C.muted}; }
      #hslider .ticks span { position: absolute; top: 0; transform: translateX(-50%); white-space: nowrap; }
      #hslider .ticks span::before { content: ""; position: absolute; left: 50%; top: -3px; width: 1px; height: 3px; background: ${C.muted}; }
      #hslider small { display: block; color: ${C.muted}; font-size: 10px; line-height: 1.25; margin-top: 1px; }
      html.ph #hslider { padding: 4px 6px 3px; } html.ph #hslider small { display: none; }
      /* owner 2026-11-17: phones = the moment text gets its own full-width line under the buttons + year (was clipped) */
      html.ph #hslider .top { flex-wrap: wrap; row-gap: 4px; }
      html.ph #hslider .ev { flex: 1 0 100%; font-size: 13px; line-height: 1.25; display: block; overflow: visible; -webkit-line-clamp: unset; min-height: 3.75em; }   /* full text, never cut (owner) */`;
    document.head.append(css);

    const L = o.labels;
    if (L) L.decorate({ card: l => LM[l.n] ? cardBlock(LM[l.n]) : null });
    let slider = null;
    const api = { get slider() { return slider; },
      set(v) { if (v && !slider) slider = buildSlider(); if (slider) slider.set(v); } };
    return api;

    function buildSlider() {

    // ---- GL layer ---------------------------------------------------------------------------------------------------
    const S = scale(data, U), K = data.scale, gl = map.gl;
    const paper = hex(U.paper_hex), ink = hex(C.ink), pin = hex(C.pin);
    const lut4 = new Float32Array(256); lut4.set(S.lut);
    // plot codes (g & 127): 1 + (year - code_from) // 10 -> slider position of the plot year (earlier building)
    const pf = data.code_years[2][0], lutP = new Float32Array(128);
    for (let j = 1; j < 128; j++) lutP[j] = S.T(pf + (j - 1) * 10 + 5);
    const tWar = S.T(U.destroyed + 0.5);
    // key moments (pipeline: config ui.moments + camera boxes); owner 2026-11-16: the slider opens at its first year
    // (left end), ▶ / next then go to the first moment
    const moms = (data.moments || []).map(m => ({ ...m, t: S.T(m.at + 0.5) }));
    const st = { t: 0, play: false, playT: 0 };
    // GPU memory (DECISIONS T37): lo = the whole map at 1 px = lo_factor code px, one texture drawn per block; full-res
    // blocks (512 x 512 RG8, 0.5 MB) only for visible blocks once zoomed in, at most hi_max_blocks (least recently drawn
    // go first). #30 city: lo is coarse (1/16) and a mid level (mid/, 1/mid_factor per block) fills the zooms between.
    // Each block is drawn once, from the finest level it has (no double alpha). Everything is freed when the slider closes.
    const B = data.block_px, LF = data.lo_factor, MF = data.mid_factor || 0, [CW, CH] = data.code_size, BL = B / LF;
    let lo = null, on = false, loading = null, gen = 0, qf = new Float32Array(64 * 8);
    const hi = new Map();   // "h|m bx_by" -> {piece, used} | {pending}
    const free = () => {
      gen++;
      if (lo) { gl.deleteTexture(lo.t); lo = null; }
      for (const v of hi.values()) if (v.piece) gl.deleteTexture(v.piece.t);
      hi.clear();
    };
    const load = () => loading || lo || (loading = (async () => {
      const g0 = gen, im = await map.R.load(`${o.base}/lo.png${o.q}`);
      const w = im.width, h = im.height, [q] = rgPieces(map, im, [[0, 0, w, h]]);
      if (im.close) im.close();
      loading = null;
      if (g0 !== gen || !on) { gl.deleteTexture(q.t); return; }   // closed while loading
      lo = { t: q.t, w, h };
      map.redraw();
    })().catch(e => { loading = null; console.warn("history:", e); }));
    let fetching = 0;
    function fetchHi(key, lv) {   // one block at a time, never while the view moves (T30); lv "h" = full res, "m" = mid
      const id = lv + key;
      hi.set(id, { pending: true });
      const g0 = gen, [bx, by] = key.split("_").map(Number), f = lv === "m" ? MF : 1;
      fetching++;
      map.R.load(`${o.base}/${lv === "m" ? "mid" : "blocks"}/${key}.png${o.q}`).then(im => {
        const run = () => {
          if (map.moving) { setTimeout(run, 120); return; }
          fetching--;
          if (g0 !== gen) { if (im.close) im.close(); return; }
          const [q] = rgPieces(map, im, [[0, 0, im.width, im.height]]);
          if (im.close) im.close();
          q.x = bx * B / f; q.y = by * B / f;
          hi.set(id, { piece: q, used: performance.now() });
          map.redraw();
        };
        run();
      }).catch(() => { fetching--; hi.delete(id); });
    }
    map.onRestore(() => { lo = null; loading = null; hi.clear(); gen++; if (on) load(); });
    const uni = (g, P) => {
      const veil = U.veil_alpha * Math.min(1, (1 - st.t) / 0.03);
      g.uniform4fv(P.u_lut, lut4);
      g.uniform4f(P.u_hp, 1, st.t, U.fade_t, U.pop_t);
      g.uniform4fv(P.u_lut2, lutP);
      g.uniform4f(P.u_h2, 0, U.line_texel_px, U.line_px * (window.devicePixelRatio || 1), tWar);
      g.uniform4f(P.u_h3, U.fade_t_est, U.plot_wash, 0, 0);
      g.uniform4f(P.u_c, paper[0], paper[1], paper[2], veil);
      g.uniform4f(P.u_c2, ink[0], ink[1], ink[2], U.line_alpha);
      g.uniform4f(P.u_g, pin[0], pin[1], pin[2], U.pop_alpha);
    };
    map.add({ z: 14, name: "history", clip: true,
      update(now) {   // a year glide (key moment step, or play going from moment to moment)
        if (!st.glide) return false;
        const gd = st.glide, f = Math.min(1, (now - gd.t0) / gd.ms), e = f < .5 ? 2 * f * f : 1 - (-2 * f + 2) ** 2 / 2;
        setT(gd.a + (gd.b - gd.a) * e, true, gd.ev);
        if (f >= 1) { st.glide = null; if (gd.done) gd.done(); return false; }
        return true;
      },
      draw(R) {
        if (!on || !lo || st.t >= 1) return;
        const box = [0, 0, CW * K, CH * K], d = R.view.sDev * K;
        const lv = d >= U.hi_from_px ? 2 : MF && d * MF >= U.hi_from_px ? 1 : 0;   // finest level wanted at this zoom
        const v = R.view, bm = B * K, x0 = v.mx0, y0 = v.my0, x1 = x0 + map.vw / map.s, y1 = y0 + map.vh / map.s, now = performance.now();
        const his = [], mids = [];
        let n = 0;
        const get = (lvk, key, want) => {   // a loaded piece (marked used), else start its fetch when wanted
          const e = hi.get(lvk + key);
          if (e && e.piece) { e.used = now; return e.piece; }
          if (!e && want && fetching < 2) fetchHi(key, lvk);
          return null;
        };
        for (const [bx, by] of data.blocks) {
          if ((bx + 1) * bm < x0 || (by + 1) * bm < y0 || bx * bm > x1 || by * bm > y1) continue;
          const key = `${bx}_${by}`;
          if (lv >= 1) {
            const p = lv === 2 && get("h", key, true);
            if (p) { his.push(p); continue; }
            const m = MF && get("m", key, lv === 1 || !hi.has("h" + key));
            if (m) { mids.push(m); continue; }
          }
          // lo: this block's part of the one lo texture (code px -> map px; uv in the lo picture)
          const cx1 = Math.min((bx + 1) * B, CW), cy1 = Math.min((by + 1) * B, CH);
          if (qf.length < (n + 1) * 8) { const g = new Float32Array(qf.length * 2); g.set(qf); qf = g; }
          qf.set([bx * bm, by * bm, cx1 * K, cy1 * K, bx * BL / lo.w, by * BL / lo.h, cx1 / LF / lo.w, cy1 / LF / lo.h], n * 8); n++;
        }
        if (n) R.quads([[lo.t, qf, n]], { mode: 4, fade: true, uni });
        if (mids.length) R.image({ w: CW / MF, h: CH / MF, pieces: mids }, box, { mode: 4, fade: true, uni });
        if (his.length) R.image({ w: CW, h: CH, pieces: his }, box, { mode: 4, fade: true, uni });
        // keep at most hi_max_blocks full-res (mid_max_blocks mid) blocks on the GPU: drop the least recently drawn
        for (const [lvk, max] of [["h", U.hi_max_blocks], ["m", U.mid_max_blocks || 64]]) {
          const ks = [...hi.entries()].filter(([k, e]) => k[0] === lvk && e.piece);
          if (ks.length <= max) continue;
          const old = ks.filter(([, e]) => e.used < now).sort((a, b) => a[1].used - b[1].used);
          for (const [k, e] of old.slice(0, ks.length - max)) { gl.deleteTexture(e.piece.t); hi.delete(k); }
        }
      } });

    // ---- slider panel -----------------------------------------------------------------------------------------------
    const panel = el("div"); panel.id = "hslider";
    const peek = el("button"); peek.id = "hpeek"; peek.type = "button";   // phone: "◀ year" tab above a card that covers the panel
    peek.onclick = () => { const x = document.querySelector("#card:not([hidden]) .x, #linecard:not([hidden]) .x"); if (x) x.click(); };
    document.body.append(peek);
    const top = el("div", "top"), playBtn = el("button"), yr = el("span", "yr"), ev = el("span", "ev");
    const inp = el("input"); Object.assign(inp, { type: "range", min: 0, max: 1000, step: 1 });
    const ticks = el("div", "ticks");
    const cov = data.coverage, estd = Math.round(100 * cov.estimated_in_view / Math.max(1, cov.osm_buildings_in_view));
    const nav = el("span", "nav"), prevBtn = el("button"), nextBtn = el("button");
    icon(prevBtn, "prev"); icon(nextBtn, "next"); icon(playBtn, "play");
    nav.append(prevBtn, playBtn, nextBtn);
    top.append(nav, yr, ev);
    const note = el("small");
    const xBtn = el("button", "x", "×"); xBtn.type = "button";
    xBtn.onclick = () => { const b = document.getElementById("historyBtn"); if (b) b.click(); };   // same path as the layers toggle
    panel.append(xBtn, top, inp, ticks, note);
    // T43: every text of the panel (again on a language change)
    const texts = () => {
      const tip = (b, s) => { b.title = tx(s); b.setAttribute("aria-label", tx(s)); };
      tip(playBtn, "play the years"); tip(prevBtn, "previous key moment"); tip(nextBtn, "next key moment"); tip(xBtn, "Close");
      inp.setAttribute("aria-label", tx("year"));
      note.textContent = tx("Outline = not built yet · pale = an earlier house stood here (until 1944) · {p} % of years estimated from the district's building era (slow fade)", { p: estd });
    };
    texts();
    document.body.append(panel);
    function setT(t, fromPlay, pin) {
      st.t = Math.min(1, Math.max(0, t));
      if (!fromPlay || document.activeElement !== inp) inp.value = Math.round(st.t * 1000);
      const y = S.yearAt(st.t);
      yr.textContent = st.t >= 1 ? tx("today") : String(y); peek.textContent = "◀ " + yr.textContent;
      const e = pin || [...moms].reverse().find(x => x.t <= st.t + 1e-6);
      // key-moment buttons: off at the ends
      prevBtn.disabled = !moms.some(x => x.t < st.t - 1e-4);
      nextBtn.disabled = !moms.some(x => x.t > st.t + 1e-4);
      ev.textContent = tx(e && st.t < 1 ? e.text : st.t >= 1 ? "Drag back in time, or press play." : "Press play or ▶| to travel through the key moments.");
      map.redraw();
    }
    if (window.TFL) TFL.on(() => { texts(); setT(st.t, true); if (ticks.childElementCount) drawTicks(); });   // T43
    const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
    const stop = () => { st.play = false; clearTimeout(st.playT); st.glide = null; icon(playBtn, "play"); };
    inp.addEventListener("input", () => { stop(); setT(+inp.value / 1000); });
    // play = visit the key moments one after the other (glide + camera, short rest at each), then glide to today
    function playNext() {
      if (!st.play) return;
      const m = moms.find(x => x.t > st.t + 1e-4);
      if (!m) {   // after the last moment: on to today
        st.glide = { a: st.t, b: 1, t0: performance.now(), ms: reduced ? 1 : U.step_ms, done: stop }; map.request(); return;
      }
      go(m, () => { st.playT = setTimeout(playNext, U.moment_pause_ms); });
    }
    playBtn.onclick = () => {
      if (st.play) { stop(); return; }
      if (st.t >= 1 - 1e-4) setT(0);   // from the start again
      st.play = true; icon(playBtn, "pause");
      const here = moms.find(x => Math.abs(x.t - st.t) < 1e-4);   // standing on a moment: show it first, then move on
      if (here) { fly(here); st.playT = setTimeout(playNext, U.moment_pause_ms); } else playNext();
    };
    // camera to a moment: one landmark = the dice's flight to its label (label lights up); else fit the moment's box
    // (where its buildings change, from the pipeline) and light up its landmarks' labels
    function fly(m) {
      if (!L) return;
      const idx = (m.q || []).map(q => L.lms.findIndex(x => x.l.q === q)).filter(i => i >= 0);
      if (!m.fit && idx.length === 1 && window.tinyGoTo) window.tinyGoTo(idx[0], false);
      else if (window.tinyFlyBox) window.tinyFlyBox(m.box, idx, U.moment_fit);
    }
    function go(m, done) {
      st.glide = { a: st.t, b: m.t, t0: performance.now(), ms: reduced ? 1 : U.step_ms, ev: m, done };
      map.request();
      TF.track("history_step", { year: m.at });
      fly(m);
    }
    function step(dir) {
      const list = dir > 0 ? moms.filter(x => x.t > st.t + 1e-4) : moms.filter(x => x.t < st.t - 1e-4).reverse();
      if (!list[0]) return;
      stop();
      go(list[0]);
    }
    prevBtn.onclick = () => step(-1); nextBtn.onclick = () => step(1);
    inp.addEventListener("keydown", ev2 => {   // ←/→ on the focused slider = key moments (shift: fine steps)
      if (ev2.shiftKey || (ev2.key !== "ArrowLeft" && ev2.key !== "ArrowRight")) return;
      ev2.preventDefault(); ev2.stopPropagation(); step(ev2.key === "ArrowRight" ? 1 : -1);
    });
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
      kept.forEach(([lab, x], i) => { const s = el("span", null, lab === "today" ? tx(lab) : String(lab)); s.style.left = x + "px";
        if (i === 0) s.style.transform = "translateX(-8px)"; else if (i === kept.length - 1) s.style.transform = "translateX(calc(-100% + 8px))";
        ticks.append(s); });
    }

    // ---- placement: a free spot along the bottom (never over the about box, controls, credits, cards) ---------------
    const OBST = ["title", "ctrl", "credits", "prog", "langSw", "linecard", "lstack"];
    let lastTop = -1;
    function place() {
      const ph = TF.isPhone(), edge = ph ? 8 : 10, gap = 8, maxW = 560, minW = ph ? 220 : 300;
      if (ph) {   // bottom sheet (CSS); a card on top: the peek tab sits on the card's top edge
        const cd = document.querySelector("#card:not([hidden]), #linecard:not([hidden])"), de = document.documentElement;
        const sheet = on && cd && !cd.classList.contains("tf-out") && de.classList.contains("sheet");
        peek.classList.toggle("on", !!sheet);
        if (sheet) de.style.setProperty("--hpeek-b", Math.round((TF.vis ? TF.vis().fb : innerHeight) - cd.offsetTop) + "px");   // layout top (not mid-slide)
        panel.classList.add("on");
        drawTicks();
        const t = on && !sheet ? Math.round(panel.getBoundingClientRect().top) : -1;
        if (t !== lastTop) { lastTop = t; if (TF.relayout) TF.relayout(); }   // controls column moves above the sheet
        if (L) L.uiChanged();
        return;
      }
      peek.classList.remove("on");
      const rects = OBST.map(i => document.getElementById(i)).filter(e => e && !e.hidden && getComputedStyle(e).display !== "none")
        .map(e => e.getBoundingClientRect()).filter(r => r.width && r.height);
      // #29 fix: the visible bottom (TF.vis), not one innerHeight read; lb = how far it sits above the CSS "bottom: 0" line
      const V = window.TF && TF.vis ? TF.vis() : null, VH = V ? V.y1 : innerHeight, lb = V ? V.b : 0;
      const tryAt = (bottom, h) => {   // widest free x interval in the band [VH - bottom - h, VH - bottom]
        const y1 = VH - bottom, y0 = y1 - h;
        const blk = rects.filter(r => r.bottom > y0 - gap && r.top < y1 + gap).map(r => [r.left - gap, r.right + gap]).sort((a, b) => a[0] - b[0]);
        let best = null, x = edge;
        for (const [a, b] of [...blk, [innerWidth - edge, innerWidth]]) {
          if (a - x > (best ? best[1] - best[0] : 0)) best = [x, a];
          x = Math.max(x, b);
        }
        return best && best[1] - best[0] >= minW ? best : null;
      };
      const h0 = panel.offsetHeight || 80;
      const bottoms = [edge, ...rects.map(r => VH - r.top + gap)].filter(b => b < VH * 0.6).sort((a, b) => a - b);
      // owner 2026-11-17: prefer the lowest spot where the box can sit centred on the screen (e.g. just above the credits
      // line); else the lowest free spot, as close to the centre as it allows
      const cw = Math.min(maxW, innerWidth - 2 * edge), cx0 = (innerWidth - cw) / 2;
      const centred = bottoms.find(b => { const v = tryAt(b, h0); return v && v[0] <= cx0 && v[1] >= cx0 + cw; });
      for (const b of centred !== undefined ? [centred, ...bottoms] : bottoms) {
        let iv = tryAt(b, h0);
        if (!iv) continue;
        const w = Math.min(maxW, iv[1] - iv[0]);
        panel.style.width = w + "px";
        const h = panel.offsetHeight;
        if (h > h0 && !(iv = tryAt(b, h))) continue;
        // owner 2026-11-17: centred on the screen when that spot is free, else as close to it as the free gap allows
        panel.style.left = Math.round(Math.min(Math.max((innerWidth - w) / 2, iv[0]), iv[1] - w)) + "px";
        panel.style.bottom = Math.round(b + lb) + "px";
        panel.classList.add("on");
        drawTicks();
        if (L) L.uiChanged();
        return;
      }
      panel.classList.remove("on");   // no room (tiny landscape screen): hidden, map stays as today
    }
    let pq = 0;
    const req = () => { if (!pq) pq = requestAnimationFrame(() => { pq = 0; place(); }); };
    addEventListener("resize", req); addEventListener("pageshow", req);
    if (window.visualViewport) visualViewport.addEventListener("resize", req);
    if (window.ResizeObserver) { const ro = new ResizeObserver(req); for (const i of OBST) { const e = document.getElementById(i); if (e) ro.observe(e); } }
    new MutationObserver(req).observe(document.documentElement, { attributes: true, attributeFilter: ["class", "style"] });
    for (const i of ["linecard", "card"]) { const e = document.getElementById(i); if (e) { new MutationObserver(req).observe(e, { attributes: true, attributeFilter: ["hidden"] }); if (window.ResizeObserver) new ResizeObserver(req).observe(e); } }
    if (window.ResizeObserver) new ResizeObserver(req).observe(panel);
    if (document.fonts) document.fonts.ready.then(req);
    setT(st.t);
    place();
    function set(v) {
      on = v;
      if (v) { if (TF.cancelHide) TF.cancelHide(panel); panel.hidden = false; }
      else if (TF.hideSheet) TF.hideSheet(panel, () => { if (!on) { panel.hidden = true; place(); if (TF.relayout) TF.relayout(); } }); else panel.hidden = true;   // phone slide-down
      if (v) { load(); setT(st.t); place(); }
      else { stop(); free(); map.redraw(); place(); if (L) L.uiChanged(); }
    }
    return { set, st, setT, S, place, get pic() { return lo; }, get hiCount() { return [...hi.values()].filter(e => e.piece).length; } };
    }
  }
  return { init };
})();
