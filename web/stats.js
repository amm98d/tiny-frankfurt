// #10 visitor analytics (Umami Cloud, cookieless; DECISIONS T32, docs/ANALYTICS.md). Loaded by index.html only when
// allowed (config analytics: deployed hosts or ?umami=1, no Do-Not-Track / Global Privacy Control), after the handoff
// and an idle moment. Loads the Umami script (pageview), then sends the events queued in TF.track and all later ones.
// Real-visitor speed (docs/SPEED_METRICS.md): frame times while the map is moved, same rule as web/hud.js (a frame
// counts while the last map input is <= active_ms old; long = > long_ms). Measured through the shared frame loop
// (TF.frame, DECISIONS T28) only while input is recent: no work at all while nobody touches the map. One "perf" event
// per visit after after_s of measured frames, or on page hide (if >= min_frames).
window.TinyStats = (() => {
  const init = (cfg, map) => {
    const A = cfg.analytics || {}, U = A.umami || {}, P = A.perf || {};
    const send = (n, p) => { try { window.umami && umami.track(n, p); } catch (e) {} };
    const s = document.createElement("script");
    s.defer = true; s.src = U.src; s.dataset.websiteId = U.website_id; s.dataset.doNotTrack = "true";
    s.onload = () => { const q = TF.ev || []; TF.ev = null; TF.track = send; for (const [n, p] of q) send(n, p); };
    s.onerror = () => { TF.ev = null; TF.track = () => {}; };
    document.head.append(s);
    if (!(Math.random() < (P.sample ?? 1))) return;

    // ---- perf ----
    const ACTIVE = P.active_ms ?? 1000, LONG = P.long_ms ?? 50, AFTER = (P.after_s ?? 10) * 1000;
    const dts = []; let sum = 0, last = 0, lastInput = -1e9, input = "", sent = false, on = false;
    const tick = t => {
      on = false;
      if (sent) return;
      if (last && t - lastInput < ACTIVE) { const d = t - last; if (d < 1000) { dts.push(d); sum += d; } }
      last = t;
      if (sum >= AFTER) return report();
      if (t - lastInput < ACTIVE) { on = true; TF.frame.request(tick, "stats"); } else last = 0;
    };
    const onInput = e => {
      if (sent) return;
      if (e.type === "pointermove" && e.pointerType === "mouse" && !e.buttons) return;   // hover is not moving the map
      if (e.target && e.target.closest && e.target.closest("button, a, #card, #linecard, #dcard, #title")) return;   // UI, not the map
      input = e.pointerType ? (e.pointerType === "mouse" ? "mouse" : "touch") : e.type.startsWith("touch") ? "touch" : e.type === "keydown" ? input || "keys" : "mouse";
      lastInput = performance.now();
      if (!on) { on = true; TF.frame.request(tick, "stats"); }
    };
    const EV = ["pointerdown", "pointermove", "wheel", "touchstart", "touchmove", "gesturechange", "keydown"];
    for (const t of EV) addEventListener(t, onInput, { capture: true, passive: true });
    const ua = navigator.userAgent;
    const os = /iPhone/.test(ua) ? "iPhone" : /iPad/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1) ? "iPad"
      : /Mac OS X/.test(ua) ? "Mac" : /Android/.test(ua) ? "Android" : /Windows/.test(ua) ? "Windows" : /CrOS/.test(ua) ? "ChromeOS" : /Linux/.test(ua) ? "Linux" : "other";
    const browser = (() => {   // same parsing as web/hud.js
      let m;
      if ((m = ua.match(/(Edg|EdgiOS|OPR|FxiOS|CriOS|Firefox|SamsungBrowser)\/(\d+)/))) return `${{ Edg: "Edge", EdgiOS: "Edge", OPR: "Opera", FxiOS: "Firefox", CriOS: "Chrome", SamsungBrowser: "Samsung" }[m[1]] || m[1]} ${m[2]}`;
      if ((m = ua.match(/Chrome\/(\d+)/))) return `Chrome ${m[1]}`;
      if ((m = ua.match(/Version\/(\d+).*Safari/))) return `Safari ${m[1]}`;
      return /AppleWebKit/.test(ua) ? "WebKit" : "other";
    })();
    const gpu = () => {
      try {   // Firefox exposes RENDERER itself (WEBGL_debug_renderer_info deprecated there); cut to 100 chars
        const gl = map.gl, x = gl.getExtension("WEBGL_debug_renderer_info");
        return String(gl.getParameter(x ? x.UNMASKED_RENDERER_WEBGL : gl.RENDERER) || "").slice(0, 100);
      } catch (e) { return ""; }
    };
    const pct = (a, p) => a[Math.min(a.length - 1, Math.floor(p * a.length))];
    function report() {
      if (sent || dts.length < (P.min_frames ?? 30)) return;
      sent = true;
      for (const t of EV) removeEventListener(t, onInput, { capture: true });
      const a = [...dts].sort((x, y) => x - y), r = x => Math.round(x * 10) / 10;
      TF.track("perf", { p50: r(pct(a, 0.5)), p95: r(pct(a, 0.95)), long: dts.filter(d => d > LONG).length, frames: dts.length,
        browser, os, dpr: Math.round((devicePixelRatio || 1) * 100) / 100, input: input || "?", quality: map.quality ?? -1,
        gpu: gpu(), life: window.tinyLife && tinyLife.on ? "on" : "off", district: cfg.district });
    }
    addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden") report(); });
    addEventListener("pagehide", report);
    return { report, get frames() { return dts.length; } };
  };
  return { init };
})();
