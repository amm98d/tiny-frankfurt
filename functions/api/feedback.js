// POST /api/feedback (Cloudflare Pages Function): the feedback box behind the heart in the title card (web/feedback.js).
// Checks Turnstile, rate-limits per salted IP hash (the IP itself is never stored), cleans the text and stores one KV entry.
// Numbers come from wrangler.toml [vars] (= config/project.yaml feedback.server; ci_check compares them).
// Bindings: FEEDBACK (KV namespace), secrets TURNSTILE_SECRET + FEEDBACK_SALT (Pages project settings, not in git).

const json = (status, body) => new Response(JSON.stringify(body), {
  status, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });

// plain text only: drop tags, control characters (keep line breaks), collapse long blank runs
export function clean(s, max) {
  if (typeof s !== "string") return "";
  s = s.replace(/<[^>]*>?/g, "").replace(/[\u0000-\u0009\u000b\u000c\u000e-\u001f\u007f\u200b-\u200f\u202a-\u202e\u2066-\u2069]/g, "");
  s = s.replace(/\r\n?/g, "\n").replace(/\n{3,}/g, "\n\n").trim();
  return [...s].length > max ? null : s;   // null = too long (counted in code points, like the textarea)
}

// "Chrome 131 / Android" style: enough to reproduce a bug, not a fingerprint
export function shortUA(ua) {
  ua = String(ua || "");
  const os = /Android/.test(ua) ? "Android" : /iPhone|iPad|iPod/.test(ua) ? "iOS" : /Mac OS X/.test(ua) ? "macOS"
    : /Windows/.test(ua) ? "Windows" : /Linux/.test(ua) ? "Linux" : "other";
  const apps = [["Instagram", /Instagram/], ["Facebook", /FBAN|FBAV/], ["LinkedIn", /LinkedInApp/], ["X", /Twitter/]];
  const app = apps.find(a => a[1].test(ua));
  // first hit in this order (Edge / Opera / Samsung UAs also say Chrome, Chrome UAs also say Safari)
  const names = [["Edg", "Edge"], ["OPR", "Opera"], ["SamsungBrowser", "Samsung"], ["FxiOS", "Firefox"], ["Firefox", "Firefox"],
    ["CriOS", "Chrome"], ["Chrome", "Chrome"], ["Version", "Safari"]];
  let br = "other";
  for (const [k, n] of names) { const m = ua.match(new RegExp(k + "\\/(\\d+)")); if (m) { br = n + " " + m[1]; break; } }
  return `${br} / ${os}${app ? " / " + app[0] + " app" : ""}`;
}

async function sha256(s) {
  const b = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s));
  return [...new Uint8Array(b)].map(x => x.toString(16).padStart(2, "0")).join("");
}

export async function onRequestPost({ request, env }) {
  const n = k => Number(env[k]);
  const ip = request.headers.get("CF-Connecting-IP") || "";
  let d;
  try {
    if (Number(request.headers.get("content-length") || 0) > n("FB_MAX_BODY")) return json(413, { error: "too_long" });
    d = await request.json();
  } catch { return json(400, { error: "bad_request" }); }
  if (!d || typeof d !== "object") return json(400, { error: "bad_request" });
  if (d.website) return json(200, { ok: true });   // honeypot field: bots fill it, people never see it

  const message = clean(d.message, n("FB_MAX_MESSAGE")), name = clean(d.name ?? "", n("FB_MAX_NAME"));
  if (message === null || name === null) return json(400, { error: "too_long" });
  if (!message) return json(400, { error: "empty" });
  const lang = d.lang === "de" ? "de" : "en";
  const at = typeof d.at === "string" && /^[\w.,:\-]{1,80}$/.test(d.at) ? d.at : "";

  // Turnstile first (cheap for us, stops bots before they touch the rate counter)
  const form = new FormData();
  form.append("secret", env.TURNSTILE_SECRET);
  form.append("response", String(d.token || "").slice(0, 2048));
  if (ip) form.append("remoteip", ip);
  let ts;
  try {
    ts = await (await fetch("https://challenges.cloudflare.com/turnstile/v0/siteverify", { method: "POST", body: form })).json();
  } catch { return json(502, { error: "check_failed" }); }
  if (!ts.success) return json(403, { error: "check_failed" });

  // rate limit: KV counter per salted IP hash, expires after the window (KV is eventually consistent: a soft limit)
  const rk = "rl:" + (await sha256(env.FEEDBACK_SALT + "|" + ip)).slice(0, 32);
  const win = n("FB_RATE_WINDOW_S"), now = Date.now();
  const rl = (await env.FEEDBACK.get(rk, "json")) || { c: 0, t: now };
  if (now - rl.t > win * 1000) { rl.c = 0; rl.t = now; }
  if (rl.c >= n("FB_RATE_MAX")) return json(429, { error: "rate" });
  rl.c += 1;
  const left = Math.max(60, Math.ceil(win - (now - rl.t) / 1000));   // KV's shortest TTL is 60 s

  // newest first in a KV list: the key counts down from a far-future time
  const key = "m:" + String(9e15 - now).padStart(16, "0") + "-" + crypto.randomUUID().slice(0, 8);
  const host = new URL(request.url).hostname;
  const rec = { time: new Date(now).toISOString(), message, name, lang, at, ua: shortUA(request.headers.get("user-agent")), host };
  await Promise.all([
    env.FEEDBACK.put(rk, JSON.stringify(rl), { expirationTtl: left }),
    env.FEEDBACK.put(key, JSON.stringify(rec), { expirationTtl: n("FB_KEEP_DAYS") * 86400 }),
  ]);
  return json(200, { ok: true });
}

export const onRequest = () => json(405, { error: "method" });
