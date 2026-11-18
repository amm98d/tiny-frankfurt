// #29 "locate me" (owner 2026-11-17, DECISIONS T44). Phones and desktop (owner 2026-11-18), only when the device time zone is in
// ui.locate.time_zones (a cheap hint that the person may be local). A square button under + / - / recenter. The
// location is asked ONLY on a tap (navigator.geolocation), used only here in the browser: never sent, never stored.
//   inside a drawn square           -> glide there + a pixel "you are here" pin (+ accuracy ring), kept until the next tap
//   in Frankfurt, square not drawn  -> glide so the pin and the nearest drawn edge both show + a short note
//   outside Frankfurt / denied / error -> a short note only (the map does not move)
// lat / lon -> EPSG:25832 (UTM 32N, Krüger series, mm exact) -> map px with config.json "geo" (the 09_life projection,
// z = 0) minus the anchor's origin (poi.json origin_px). Frankfurt = the city line of progress.json (map px), else
// ui.locate.frankfurt_lonlat. Work: none until tapped; then one DOM transform per map "change" while a pin is shown.
"use strict";
window.TinyLocate = (() => {
  function init(map, C, o) {
    const $ = i => document.getElementById(i), btn = $("locate"), G = o.geo, T = C.text || {}, de = document.documentElement;
    const css = document.createElement("style");
    css.textContent = `
      #locate.busy svg { animation: tfloc .8s steps(1) infinite; } @keyframes tfloc { 50% { opacity: .25; } }
      @media (prefers-reduced-motion: reduce) { #locate.busy svg { animation: none; opacity: .5; } }
      #locpin { position: fixed; left: 0; top: 0; z-index: 4; pointer-events: none; will-change: transform; }
      #locpin svg { position: absolute; display: block; shape-rendering: crispEdges; overflow: visible; }
      #locpin .ring { left: 0; top: 0; }
      #locpin .chip { position: absolute; left: 0; bottom: 0; transform: translate(-50%, -14px); padding: 1px 5px 2px; white-space: nowrap;
        background: #d8452f; color: #f6f0df; border: 2px solid #20232b; box-shadow: 2px 2px 0 rgba(20,22,28,.55); font: 12px/1 "Pixelify Sans", ui-monospace, monospace; }
      #locnote { left: var(--tf-edge, 10px); right: var(--tf-edge, 10px); width: fit-content; margin: 0 auto; padding: 4px 8px 5px; z-index: 7;
        pointer-events: none; text-align: center; transition: opacity .25s; }
      /* owner 2026-11-18: the cream note looked buried among the map labels -> dark, bigger, stands apart */
      #locnote.box { background: #20232b; color: #f6f0df; border-color: #20232b; padding: 7px 12px 8px; font-size: 1.15em; box-shadow: 3px 3px 0 rgba(20,22,28,.45); }
      #locnote.off { opacity: 0; } #locnote[hidden] { display: none; }
      @media (prefers-reduced-motion: no-preference) { #locnote:not(.off) { animation: tf-in .25s ease both; } }
    `;
    document.head.append(css);
    // button icon (9 x 9 grid): a crosshair (like Google's "my location") or an arrow; ?locicon=a|b (look choice)
    const IC = { a: "M3 0h3v1h-3zM1 1h2v1h-2zM6 1h2v1h-2zM1 7h2v1h-2zM6 7h2v1h-2zM3 8h3v1h-3zM0 3h1v3h-1zM8 3h1v3h-1zM1 2h1v1h-1zM7 2h1v1h-1zM1 6h1v1h-1zM7 6h1v1h-1zM4 3h1v3h-1zM3 4h3v1h-3z",
                 b: "M7 1h1v1h-1zM5 2h3v1h-3zM3 3h5v1h-5zM1 4h7v1h-7zM4 5h3v1h-3zM4 6h2v1h-2zM4 7h2v1h-2zM4 8h1v1h-1z" };
    const k = new URLSearchParams(location.search).get("locicon"), ic = IC[k] || IC[C.icon] || IC.a;
    btn.querySelector("path").setAttribute("d", ic);
    const tz = (() => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch (e) { return ""; } })();
    const local = (C.time_zones || []).includes(tz) || o.force;
    const can = !!(navigator.geolocation && G && G.A);
    const show = () => { const on = can && local; if (btn.hidden === on) { btn.hidden = !on; if (o.relayout) o.relayout(); } };
    show(); addEventListener("resize", show);

    // ---- lat / lon -> map px ----
    const utm = (lat, lon) => {   // ETRS89 / UTM (Krüger, 3 terms): [E, N] m
      const a = 6378137, f = 1 / 298.257222101, n = f / (2 - f), A = a / (1 + n) * (1 + n * n / 4 + n ** 4 / 64);
      const al = [n / 2 - 2 * n * n / 3 + 5 * n ** 3 / 16, 13 * n * n / 48 - 3 * n ** 3 / 5, 61 * n ** 3 / 240];
      const p = lat * Math.PI / 180, dl = (lon - G.lon0) * Math.PI / 180, c = 2 * Math.sqrt(n) / (1 + n);
      const t = Math.sinh(Math.atanh(Math.sin(p)) - c * Math.atanh(c * Math.sin(p)));
      const xi = Math.atan2(t, Math.cos(dl)), eta = Math.atanh(Math.sin(dl) / Math.sqrt(1 + t * t));
      let E = eta, N = xi;
      for (let j = 1; j <= 3; j++) { E += al[j - 1] * Math.cos(2 * j * xi) * Math.sinh(2 * j * eta); N += al[j - 1] * Math.sin(2 * j * xi) * Math.cosh(2 * j * eta); }
      return [G.e0 + G.k0 * A * E, G.k0 * A * N];
    };
    const toPx = (lat, lon, org) => {
      const [E, N] = utm(lat, lon), x = E - G.origin[0], y = N - G.origin[1], M = G.A;
      return [M[0][0] * x + M[0][1] * y - org[0], M[1][0] * x + M[1][1] * y - org[1]];
    };
    // ground circle of r m around the pin -> map px offsets (an ellipse in the oblique view)
    const ring = r => Array.from({ length: 32 }, (_, i) => { const a = i / 32 * 2 * Math.PI, c = Math.cos(a) * r, s = Math.sin(a) * r, M = G.A;
      return [M[0][0] * c + M[0][1] * s, M[1][0] * c + M[1][1] * s]; });
    const covers = () => (o.city ? o.city.districts : []).flatMap(d => d.cover);
    const drawn = (x, y) => covers().some(c => c[0] <= x && x < c[2] && c[1] <= y && y < c[3]);
    const inPoly = (x, y, rings) => { let inside = false;
      for (const r of rings) for (let i = 0, j = r.length - 2; i < r.length; j = i, i += 2) {
        const xi = r[i], yi = r[i + 1], xj = r[j], yj = r[j + 1];
        if ((yi > y) !== (yj > y) && x < (xj - xi) * (y - yi) / (yj - yi) + xi) inside = !inside;
      }
      return inside; };
    const inFrankfurt = (x, y, lat, lon) => {
      const P = o.progress(), b = C.frankfurt_lonlat;
      if (P && P.city && P.city.length) return inPoly(x, y, P.city);
      return !!b && b[0] <= lon && lon <= b[2] && b[1] <= lat && lat <= b[3];
    };
    // nearest drawn point, edge_in_px inside the drawn square
    const nearest = (x, y) => {
      let best = null, bd = Infinity;
      for (const c of covers()) {
        const m = Math.min(C.edge_in_px ?? 150, (c[2] - c[0]) / 2, (c[3] - c[1]) / 2);
        const px = Math.max(c[0] + m, Math.min(c[2] - m, x)), py = Math.max(c[1] + m, Math.min(c[3] - m, y)), d = Math.hypot(px - x, py - y);
        if (d < bd) { bd = d; best = [px, py]; }
      }
      return best;
    };

    // ---- pin (DOM, follows the map) ----
    const PIN = {   // ?pin=a|b|c (look choice): a = red map pin, b = blue dot, c = red dot + "you are here" chip
      a: { w: 14, h: 18, ax: 7, ay: 17, svg: '<svg width="14" height="18" viewBox="0 0 7 9"><path d="M2 0h3v1h-3zM1 1h1v1h-1zM5 1h1v1h-1zM0 2h1v3h-1zM6 2h1v3h-1zM1 5h1v1h-1zM5 5h1v1h-1zM2 6h1v1h-1zM4 6h1v1h-1zM3 7h1v1h-1z" fill="#20232b"/><path d="M2 1h3v1h-3zM1 2h1v3h-1zM5 2h1v3h-1zM2 5h3v1h-3zM3 6h1v1h-1zM2 4h3v1h-3zM2 2h1v2h-1zM4 2h1v2h-1z" fill="#d8452f"/><path d="M3 2h1v2h-1z" fill="#f6f0df"/><path d="M2 8h3v1h-3z" fill="rgba(20,22,28,.45)"/></svg>' },
      b: { w: 16, h: 16, ax: 8, ay: 8, svg: '<svg width="16" height="16" viewBox="0 0 8 8"><path d="M2 0h4v1h-4zM1 1h1v1h-1zM6 1h1v1h-1zM0 2h1v4h-1zM7 2h1v4h-1zM1 6h1v1h-1zM6 6h1v1h-1zM2 7h4v1h-4z" fill="#20232b"/><path d="M2 1h4v1h-4zM1 2h1v4h-1zM6 2h1v4h-1zM2 6h4v1h-4z" fill="#f6f0df"/><path d="M2 2h4v4h-4z" fill="#3a7bd5"/><path d="M3 2h1v1h-1z" fill="#8fb8f0"/></svg>' },
      c: { w: 12, h: 12, ax: 6, ay: 6, chip: true, svg: '<svg width="12" height="12" viewBox="0 0 6 6"><path d="M1 0h4v1h-4zM0 1h1v4h-1zM5 1h1v4h-1zM1 5h4v1h-4z" fill="#20232b"/><path d="M1 1h4v4h-4z" fill="#d8452f"/><path d="M2 2h2v2h-2z" fill="#f6f0df"/></svg>' },
    };
    const pk = new URLSearchParams(location.search).get("pin"), P = PIN[pk] || PIN[C.pin] || PIN.c;
    let el = null, ringEl = null, at = null, acc = 0, chip = null;
    const chipT = () => { if (chip) chip.textContent = TFL.t(T.here); };
    if (window.TFL) TFL.on(() => { chipT(); });
    const place = () => {
      if (!el || !at) return;
      const p = map.toScreen(at[0], at[1]);
      el.style.transform = `translate(${Math.round(p[0])}px, ${Math.round(p[1])}px)`;
      if (ringEl) { const r = acc * map.s, show = r > P.w * 1.2; ringEl.style.display = show ? "" : "none";
        if (show) ringEl.firstChild.setAttribute("transform", `scale(${map.s})`); }
    };
    map.on("change", place);
    const drop = (x, y, r) => {
      clear();
      at = [x, y]; acc = r && r <= (C.ring_max_m ?? 250) ? r : 0;
      el = document.createElement("div"); el.id = "locpin"; el.setAttribute("aria-hidden", "true");
      if (acc) {   // accuracy ring: ground circle (map px, scaled with the map; 2 px line at any zoom)
        const pts = ring(acc).map(p => p.map(v => v.toFixed(1)).join(",")).join(" ");
        el.insertAdjacentHTML("beforeend", `<svg class="ring" width="1" height="1"><g><polygon points="${pts}" fill="rgba(216,69,47,.12)" stroke="#d8452f" stroke-width="2" stroke-dasharray="4 3" vector-effect="non-scaling-stroke"/></g></svg>`);
        ringEl = el.lastChild; ringEl.style.shapeRendering = "geometricPrecision";
      }
      el.insertAdjacentHTML("beforeend", P.svg);
      const s = el.lastChild; s.style.left = -P.ax + "px"; s.style.top = -P.ay + "px";
      if (P.chip) { chip = document.createElement("span"); chip.className = "chip"; el.append(chip); chipT(); }
      const lb = $("labels"); if (lb) lb.after(el); else document.body.append(el);
      place();
    };
    const clear = () => { if (el) el.remove(); el = ringEl = chip = null; at = null; };

    // ---- note (top centre, below the language switch / in-view box; never blocks the map) ----
    let note = null, nT = 0, nT2 = 0;
    const say = key => {
      if (!note) { note = document.createElement("div"); note.id = "locnote"; note.className = "box"; note.setAttribute("role", "status"); note.setAttribute("aria-live", "polite"); document.body.append(note); }
      const r = i => { const e = $(i); return e && !e.hidden && e.offsetHeight ? e.getBoundingClientRect().bottom : 0; };
      note.style.top = Math.round(Math.max(r("langSw"), r("lstack"), 0) + (TF.L().gap_px ?? 6) + 4) + "px";
      note._k = key; note.textContent = TFL.t(T[key]); note.hidden = false; note.classList.remove("off");
      clearTimeout(nT); clearTimeout(nT2);
      nT = setTimeout(() => { note.classList.add("off"); nT2 = setTimeout(() => { note.hidden = true; }, 300); }, C.note_ms ?? 4500);
    };
    if (window.TFL) TFL.on(() => { if (note && !note.hidden) note.textContent = TFL.t(T[note._k]); });

    // ---- the tap ----
    let busy = false;
    const setBusy = v => { busy = v; btn.classList.toggle("busy", v); btn.setAttribute("aria-busy", v ? "true" : "false"); };
    // glide so the map-px box fills `fit` of the screen below `top` CSS px (the note), at most zoom sMax
    const go = (box, sMax, top = 0) => {
      const bw = Math.max(1, box[2] - box[0]), bh = Math.max(1, box[3] - box[1]);
      const s1 = Math.max(map.minS(), Math.min(map.maxS(), sMax, (C.fit ?? 0.6) * Math.min(map.vw / bw, (map.vh - top) / bh)));
      o.fly(s1, [(box[0] + box[2]) / 2, (box[1] + box[3]) / 2 - top / 2 / s1]);
    };
    const found = pos => {
      setBusy(false);
      const { latitude: lat, longitude: lon, accuracy: r } = pos.coords;
      const org = o.origin();
      if (!org) { say("error"); return; }
      const [x, y] = toPx(lat, lon, org);
      if (drawn(x, y)) {
        drop(x, y, r);
        const rr = acc ? ring(acc) : [[0, 0]], xs = rr.map(p => x + p[0]), ys = rr.map(p => y + p[1]);
        go([Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)], C.scale ?? 1.2);
        return;
      }
      if (!inFrankfurt(x, y, lat, lon)) { clear(); say("outside"); return; }
      const n = nearest(x, y);
      drop(x, y, r); say("undrawn");   // the note first: the glide keeps pin + "you are here" below it
      if (n) go([Math.min(x, n[0]), Math.min(y, n[1]), Math.max(x, n[0]), Math.max(y, n[1])], C.edge_scale ?? 0.8, note.getBoundingClientRect().bottom + (C.chip_room_px ?? 30));
    };
    const failed = e => { setBusy(false); say(e && e.code === 1 ? "denied" : "error"); };
    btn.onclick = () => {
      if (busy) return;
      clear(); setBusy(true);
      if (TF.track) TF.track("locate");   // the tap only: never the position or the result
      // QA only: ?at=lat,lon (or ?at=denied) pretends the browser answered with this position; no permission asked
      const fake = (new URLSearchParams(location.search).get("at") || "").match(/^(-?[\d.]+),(-?[\d.]+)$|^denied$/);
      if (fake) { setTimeout(() => fake[1] ? found({ coords: { latitude: +fake[1], longitude: +fake[2], accuracy: 30 } }) : failed({ code: 1 }), 600); return; }
      try {
        navigator.geolocation.getCurrentPosition(found, failed, { enableHighAccuracy: true, timeout: C.timeout_ms ?? 15000, maximumAge: C.max_age_ms ?? 30000 });
      } catch (e) { failed(e); }
    };
    return { toPx, get pin() { return at; }, show };
  }
  return { init };
})();
