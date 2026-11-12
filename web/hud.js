// Perf HUD (T28 Safari check, /lab/). Viewer: ?hud=1 loads it; /lab/ pages load it always (?hud=0 = off).
// Frame time = time between animation frames, counted only while the map is being moved (input in the last ACTIVE_MS).
// Window = the last WIN_MS of such frames. Shows p50 / p95, long frames (> LONG_MS), devicePixelRatio, canvas backing
// size (MP), browser + map drawer. Badge: green = p95 <= GOOD_MS. window.TFHUD.stats() for scripts.
// Test run (owner, 2026-11-12): the first map input after load/"restart" starts a RUN_MS countdown; frames are counted
// only during the run, then frozen ("DONE - screenshot now"). Two fields (browser, input device) are remembered per viewer.
(() => {
  if (window.TFHUD || new URLSearchParams(location.search).get("hud") === "0") return;
  const WIN_MS = 5000, ACTIVE_MS = 1000, LONG_MS = 50, GOOD_MS = 20, MIN_N = 30, RUN_MS = 10000;
  let dts = [], sum = 0, last = 0, lastInput = -1e9, longAll = 0, runAt = 0, state = "idle";   // idle | run | done
  let el;
  const input = e => {
    if (el && el.contains(e.target)) return;                       // typing / clicking in the box is not map input
    if (e.type === "pointermove" && e.pointerType === "mouse" && !e.buttons) return;
    lastInput = performance.now();
    if (state === "idle") { state = "run"; runAt = lastInput; dts = []; sum = 0; longAll = 0; }
  };
  for (const t of ["pointerdown", "pointermove", "wheel", "touchstart", "touchmove", "gesturechange", "keydown"])
    addEventListener(t, input, { capture: true, passive: true });
  const loop = t => {
    if (state === "run" && t - runAt >= RUN_MS) state = "done";
    if (last && t - lastInput < ACTIVE_MS && state !== "done") {
      const d = t - last; dts.push(d); sum += d; if (d > LONG_MS) longAll++;
      if (state !== "run") while (sum > WIN_MS && dts.length > 1) sum -= dts.shift();   // whole run kept while timing
    }
    last = t; requestAnimationFrame(loop);
  };
  requestAnimationFrame(loop);
  const ua = navigator.userAgent;
  const browser = (() => {
    const os = /iPhone/.test(ua) ? "iPhone" : /iPad/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1) ? "iPad"
      : /Mac OS X/.test(ua) ? "Mac" : /Android/.test(ua) ? "Android" : /Windows/.test(ua) ? "Windows" : /Linux/.test(ua) ? "Linux" : "?";
    let m;
    if ((m = ua.match(/(Edg|EdgiOS|OPR|FxiOS|CriOS|Firefox)\/(\d+)/))) return `${{ Edg: "Edge", EdgiOS: "Edge", OPR: "Opera", FxiOS: "Firefox", CriOS: "Chrome" }[m[1]] || m[1]} ${m[2]} · ${os}`;
    if ((m = ua.match(/HeadlessChrome\/(\d+)/))) return `HeadlessChrome ${m[1]} · ${os}`;
    if ((m = ua.match(/Chrome\/(\d+)/))) return `Chrome ${m[1]} · ${os}`;
    if ((m = ua.match(/Version\/([\d.]+).*Safari/))) return `Safari ${m[1]} · ${os}`;
    return (/AppleWebKit/.test(ua) ? "WebKit" : "?") + " · " + os;
  })();
  const pct = (s, p) => s.length ? s[Math.min(s.length - 1, Math.floor(p * s.length))] : 0;
  const canvases = () => {
    const list = [...document.querySelectorAll("canvas")].filter(c => c.offsetWidth || c.offsetHeight);
    const v = window.tinyViewer, rc = v && v.drawer && v.drawer._renderingCanvas;   // OSD WebGL drawer: off-DOM GL canvas
    if (rc && !list.includes(rc)) list.push(rc);
    return list;
  };
  const stats = () => {
    const s = [...dts].sort((a, b) => a - b), cs = canvases(), v = window.tinyViewer;
    const big = cs.reduce((a, c) => (c.width * c.height > (a ? a.width * a.height : 0) ? c : a), null);
    return { n: s.length, secs: +(sum / 1000).toFixed(1), p50: +pct(s, 0.5).toFixed(1), p95: +pct(s, 0.95).toFixed(1),
             long: dts.filter(d => d > LONG_MS).length, longAll, dpr: devicePixelRatio || 1,
             mp: +(cs.reduce((a, c) => a + c.width * c.height, 0) / 1e6).toFixed(2), canvases: cs.length,
             biggest: big ? `${big.width}x${big.height}` : "-", browser,
             drawer: window.TFHUD_drawer || (v && v.drawer && v.drawer.getType ? v.drawer.getType() : "-"), page: window.TFHUD_page || (window.TF && TF.off ? `${window.tinyMap ? "N · new 1-canvas viewer" : "D · old OSD viewer"}, off: ${[...TF.off].join(",") || "none"}` : document.title) };
  };
  el = document.createElement("div");
  el.style.cssText = "position:fixed;left:max(6px,env(safe-area-inset-left));top:max(6px,env(safe-area-inset-top));z-index:2147483647;" +
    "padding:6px 8px;background:rgba(20,22,28,.85);color:#fff;font:12px/1.35 ui-monospace,Menlo,Consolas,monospace;" +
    "max-width:calc(100vw - 24px);white-space:pre-wrap;contain:content;-webkit-user-select:none;user-select:none";
  const badge = document.createElement("div"), txt = document.createElement("div");
  badge.style.cssText = "display:inline-block;white-space:pre-line;padding:2px 10px;margin-bottom:4px;font:700 20px/1.2 system-ui,sans-serif;color:#fff";
  const store = (k, v) => { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (e) {} return null; };
  const field = (key, ph, val) => {
    const f = document.createElement("input"); f.placeholder = ph; f.value = store(key) || val;
    f.style.cssText = "display:block;width:230px;margin:3px 0;padding:3px 5px;font:13px system-ui,sans-serif;color:#000;background:#fff;border:0;border-radius:3px";
    f.oninput = () => store(key, f.value); return f;
  };
  const fBrowser = field("tfhud.browser", "browser (e.g. Safari)", browser), fInput = field("tfhud.input", "mouse or trackpad?", "");
  const btn = document.createElement("button"); btn.textContent = "restart 10 s test";
  btn.style.cssText = "margin-top:4px;padding:4px 10px;font:13px system-ui,sans-serif;cursor:pointer";
  el.append(badge, txt, fBrowser, fInput, btn);
  const reset = () => { dts = []; sum = 0; longAll = 0; state = "idle"; };
  for (const t of ["pointerdown", "wheel", "touchstart", "keydown"]) el.addEventListener(t, e => e.stopPropagation());
  btn.addEventListener("click", reset);
  const show = () => {
    const s = stats(), ok = s.n >= MIN_N && s.p95 <= GOOD_MS, verdict = `${ok ? "SMOOTH" : "SLOW"} p95 ${s.p95} ms`;
    const left = Math.max(0, Math.ceil((RUN_MS - (performance.now() - runAt)) / 1000));
    badge.textContent = `TEST ${s.page.split(" ")[0]} · ` + (state === "idle" ? "zoom + drag to start (10 s)" : state === "run" ? `${left} s left - keep moving`
      : s.n < MIN_N ? "DONE - too few frames, restart" : `DONE - screenshot now
${verdict}`);
    badge.style.background = state === "run" ? "#2a5bd0" : state === "idle" || s.n < MIN_N ? "#666" : ok ? "#1f9d3a" : "#d0302a";
    txt.textContent = `${s.page}\np50 ${s.p50} · p95 ${s.p95} ms (${s.n} frames, ${s.secs} s)\n` +
      `long >${LONG_MS}ms: ${s.long} (since reset ${s.longAll})\nDPR ${s.dpr} · canvas ${s.mp} MP (${s.canvases}, max ${s.biggest})\n${s.browser} · drawer ${s.drawer}` +
      (window.tinyMap ? `\nquality step ${tinyMap.quality} · backing ${tinyMap.bs}x · level ${tinyMap.stats.level} · tiles ${tinyMap.stats.tiles} (${tinyMap.stats.mb} MB)` : "");
  };
  const start = () => { document.body.append(el); show(); setInterval(show, 250); };
  if (document.body) start(); else addEventListener("DOMContentLoaded", start);
  window.TFHUD = { stats, reset };
})();
