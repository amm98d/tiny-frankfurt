// Feedback box (owner 2026-12-18): the ❤ in "made with ❤ by" (title card), the "say hi" link next to it and the speech-bubble
// button in the right-hand column (all [data-fb]; link + button = config ui.feedback.link / button) open a small paper box:
// message, optional name, Send. Loaded by index.html on the first tap; Turnstile (invisible unless it needs a click) loads
// with it. POST config ui_feedback.endpoint (functions/api/feedback.js). Esc / x / tap outside closes; focus goes back to
// what opened it.
window.TFFeedback = (function () {
  "use strict";
  let C, map, box, form, ta, nm, hp, msg, send, tsBox, wid = null, token = null, tsState = "idle", trigger = null, busy = false, shutT = 0;
  const T = k => TFL.t(C.text[k]);
  const el = (tag, props, ...kids) => { const e = Object.assign(document.createElement(tag), props || {}); e.append(...kids); return e; };

  const CSS = `
  #fb { z-index: 30; width: min(var(--fb-w), calc(100vw - 20px)); padding: 6px 8px 8px; }
  #fb[hidden] { display: none; }
  #fb .fbhd { display: flex; align-items: center; gap: 8px; margin-bottom: 5px; }
  #fb h2 { flex: 1; margin: 0; font: 700 1em/1.2 "Pixelify Sans", ui-monospace, monospace; }
  #fb .fbx { flex: none; width: 20px; height: 20px; padding: 0; border: 0; background: #20232b; color: #f6f0df; font: 700 14px/20px "Pixelify Sans", ui-monospace, monospace; cursor: pointer; }
  #fb textarea, #fb input { display: block; box-sizing: border-box; width: 100%; margin: 0 0 5px; padding: 4px 5px; border: 2px solid #20232b; border-radius: 0;
    background: #fffaf0; color: #20232b; font: inherit; font-size: max(1em, 13px); resize: none; -webkit-appearance: none; appearance: none; }
  html.ph #fb textarea, html.ph #fb input { font-size: 16px; }   /* iOS zooms into fields under 16 px */
  #fb textarea:focus-visible, #fb input:focus-visible, #fb button:focus-visible { outline: 2px solid #d8452f; outline-offset: 1px; }
  #fb ::placeholder { color: #8a857a; opacity: 1; }
  #fb .fbhp { position: absolute; left: -9999px; width: 1px; height: 1px; opacity: 0; }
  #fb .fbts:empty { display: none; } #fb .fbts { margin: 0 0 5px; }
  #fb .fbft { display: flex; align-items: center; gap: 8px; }
  #fb .fbmsg { flex: 1; min-height: 1.2em; color: #6b6a66; font-size: .9em; line-height: 1.2; }
  #fb .fbmsg.err { color: #b3311d; }
  #fb .fbs { flex: none; padding: 3px 10px; border: 2px solid #20232b; background: #20232b; color: #f6f0df; font: inherit; cursor: pointer; box-shadow: 2px 2px 0 rgba(20,22,28,.35); }
  #fb .fbs:active { transform: translate(1px, 1px); box-shadow: 1px 1px 0 rgba(20,22,28,.35); }
  #fb .fbs:disabled { opacity: .55; cursor: default; }`;

  function build() {
    document.head.append(el("style", { textContent: CSS }));
    box = el("div", { id: "fb", className: "box", hidden: true });
    box.setAttribute("role", "dialog"); box.setAttribute("aria-labelledby", "fbT");
    box.style.setProperty("--fb-w", (C.width_px || 280) + "px");
    const x = el("button", { type: "button", className: "fbx", textContent: "×" });
    ta = el("textarea", { id: "fbM", rows: C.rows || 4, maxLength: C.max_message, required: true });
    nm = el("input", { id: "fbN", type: "text", maxLength: C.max_name, autocomplete: "name" });
    hp = el("input", { className: "fbhp", type: "text", tabIndex: -1, autocomplete: "off", name: "website" });
    hp.setAttribute("aria-hidden", "true");
    tsBox = el("div", { className: "fbts" });
    msg = el("span", { className: "fbmsg" }); msg.setAttribute("role", "status"); msg.setAttribute("aria-live", "polite");
    send = el("button", { type: "submit", className: "fbs" });
    form = el("form", { noValidate: true }, ta, nm, hp, tsBox, el("div", { className: "fbft" }, msg, send));
    box.append(el("div", { className: "fbhd" }, el("h2", { id: "fbT" }), x), form);
    document.body.append(box);
    const texts = () => {
      box.querySelector("h2").textContent = T("title");
      x.setAttribute("aria-label", T("close")); x.title = T("close");
      ta.placeholder = T("message"); ta.setAttribute("aria-label", T("message"));
      nm.placeholder = T("name"); nm.setAttribute("aria-label", T("name"));
      send.textContent = busy ? T("sending") : T("send");
    };
    texts(); TFL.on(texts);
    x.addEventListener("click", () => close(true));
    form.addEventListener("submit", e => { e.preventDefault(); submit(); });
    ta.addEventListener("input", () => { if (msg.classList.contains("err")) say(""); });
    // the map must not see what happens in the box: no wheel zoom, no arrow / + / - keys
    box.addEventListener("wheel", e => e.stopPropagation(), { passive: true });
    box.addEventListener("keydown", e => { if (e.key === "Escape") { e.preventDefault(); close(true); } e.stopPropagation(); });
    document.addEventListener("pointerdown", e => {
      if (!box.hidden && !box.contains(e.target) && !(e.target.closest && e.target.closest("[data-fb]"))) close(false);
    }, true);
    addEventListener("resize", place); if (window.visualViewport) visualViewport.addEventListener("resize", place);
  }

  // desktop: right above the title card, or (opened from the column button) left of the button column, bottoms in line;
  // phone: top of the screen (the keyboard covers the bottom)
  function place() {
    if (!box || box.hidden) return;
    const s = box.style, t = document.getElementById("title"), ph = document.documentElement.classList.contains("ph");
    if (ph || !t) { s.left = "50%"; s.right = ""; s.transform = "translateX(-50%)"; s.top = "max(10px, env(safe-area-inset-top))"; s.bottom = ""; return; }
    s.transform = ""; s.top = "";
    const col = trigger && trigger.closest && trigger.closest("#ctrl");
    if (col && trigger.offsetWidth) {
      const c = col.getBoundingClientRect(), b = trigger.getBoundingClientRect();
      s.left = ""; s.right = Math.round(innerWidth - c.left + 8) + "px";
      s.bottom = Math.round(Math.min(innerHeight - b.bottom, innerHeight - 10 - box.offsetHeight)) + "px";
      return;
    }
    const r = t.getBoundingClientRect();
    s.right = ""; s.left = Math.max(10, Math.round(r.left)) + "px"; s.bottom = Math.round(innerHeight - r.top + 8) + "px";
  }

  function say(text, err) { msg.textContent = text; msg.classList.toggle("err", !!err); }

  function turnstile() {
    if (tsState !== "idle") return;
    tsState = "loading"; box.dataset.ts = "loading";
    const go = () => {
      try {
        wid = window.turnstile.render(tsBox, { sitekey: C.sitekey, appearance: "interaction-only", size: form.clientWidth >= 300 ? "flexible" : "compact",   // flexible needs 300 px
          language: TFL.lang, action: "feedback", "refresh-expired": "auto",
          callback: t => { token = t; box.dataset.ts = "token"; },
          "expired-callback": () => { token = null; box.dataset.ts = "expired"; },
          // Turnstile retries on its own; the code goes to data-ts for QA (returning true = no console error)
          "error-callback": c => { token = null; box.dataset.ts = "error " + c; return true; } });
        tsState = "ready";
      } catch { tsState = "error"; }
      box.dataset.ts = tsState;
    };
    if (window.turnstile) return go();
    const s = el("script", { src: C.turnstile_js, async: true });
    s.onload = go; s.onerror = () => { tsState = "error"; box.dataset.ts = "load failed"; };
    document.head.append(s);
  }

  // the callback's token, else the widget's own answer (some browsers fill the widget without calling back)
  const tokenNow = () => { try { return token || (wid !== null && window.turnstile && window.turnstile.getResponse(wid)) || null; } catch { return token; } };
  const waitToken = ms => new Promise(res => {
    const t0 = performance.now(), tick = () => (tokenNow() || tsState === "error" || performance.now() - t0 > ms) ? res(tokenNow()) : setTimeout(tick, 150);
    tick();
  });

  function at() {
    if (!map) return "";
    return `${Math.round(map.cx)},${Math.round(map.cy)},${(+map.s).toFixed(3)}`;
  }

  async function submit() {
    if (busy) return;
    const m = ta.value.trim();
    if (!m) { say(T("empty"), true); ta.focus(); return; }
    if ([...m].length > C.max_message) { say(T("too_long"), true); return; }
    busy = true; send.disabled = true; send.textContent = T("sending"); say("");
    if (tsState === "error" && wid === null) { tsState = "idle"; turnstile(); }   // script never loaded: try once more
    const tok = await waitToken(15000);
    let code = "error";
    if (!tok) code = "check";
    else {
      try {
        const r = await fetch(C.endpoint, { method: "POST", headers: { "content-type": "application/json" },
          body: JSON.stringify({ message: m, name: nm.value.trim(), lang: TFL.lang, at: at(), token: tok, website: hp.value }) });
        const j = await r.json().catch(() => ({}));
        code = r.ok && j.ok ? "ok" : ({ rate: "rate", too_long: "too_long", empty: "empty", check_failed: "check" })[j.error] || "error";
      } catch { code = "error"; }
      token = null;   // a token works once: ask for a fresh one
      if (wid !== null && window.turnstile) try { window.turnstile.reset(wid); } catch { /* next open renders again */ }
    }
    busy = false; send.disabled = false; send.textContent = T("send");
    if (code !== "ok") { say(T(code), true); return; }
    ta.value = ""; nm.value = ""; say(T("thanks"));
    send.disabled = true;
    shutT = setTimeout(() => close(true), C.thanks_ms || 2200);
  }

  function open(btn) {
    if (!box) build();
    if (!box.hidden && (!btn || btn === trigger)) { close(true); return; }   // the same trigger again = close
    if (trigger && btn && btn !== trigger) trigger.setAttribute("aria-expanded", "false");   // another trigger: the box moves to it
    trigger = btn || trigger;
    clearTimeout(shutT); send.disabled = busy;
    if (!busy) say("");
    box.hidden = false; place();
    if (trigger) trigger.setAttribute("aria-expanded", "true");
    turnstile();
    ta.focus({ preventScroll: true });
  }

  function close(refocus) {
    if (!box || box.hidden) return;
    clearTimeout(shutT); box.hidden = true;
    if (trigger) { trigger.setAttribute("aria-expanded", "false"); if (refocus) trigger.focus({ preventScroll: true }); }
  }

  return { init(cfg, m) { C = cfg; map = m; return this; }, open, close, at };   // at: the view sent (also for QA)
})();
