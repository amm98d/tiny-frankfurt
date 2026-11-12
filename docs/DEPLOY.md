# Put the map online (Cloudflare, free)

The script: `.venv/Scripts/python pipeline/08_deploy.py --district pilot`
(`--dry-run` = build `out/site/` and show what would be uploaded, nothing is sent).
Before it: `.venv/Scripts/python pipeline/qa_perf.py --district <d>` (pan/zoom frame times vs config `qa_perf` budgets in Edge + Firefox, WebKit smoke, rule checks: one canvas, no CSS mask/filter/blend on map layers; must say "all ok", DECISIONS T28/T29), then `pipeline/13_share.py --district <d>` (link-preview image `og.jpg` + favicons). Pages text/meta: config `ui.about`, `ui.share`, `deploy.site_url`.
Node + wrangler are already installed (portable, no admin) in `%LOCALAPPDATA%/Programs/nodejs` and `.../wrangler`.

## 1. Cloudflare account (once, free)
1. Go to https://dash.cloudflare.com/sign-up, sign up with email + password, confirm the email.
2. No credit card needed (Pages + R2 free tier; R2 asks for a card only when you enable it, see step 5).

## 2. Log wrangler in (once)
In a terminal on the PC:
```
"%LOCALAPPDATA%/Programs/nodejs/node" "%LOCALAPPDATA%/Programs/wrangler/node_modules/wrangler/bin/wrangler.js" login
```
A browser opens → click **Allow**. Done. (The script never logs in by itself; it tells you when you must.)

## 3. Upload
```
.venv/Scripts/python pipeline/08_deploy.py --district pilot
```
First run creates the Pages project `tinyfrankfurt`. The map is then at https://tinyfrankfurt.pages.dev.
Run it again after any new tiles; unchanged files are not sent again.

## 4. Connect tinyfrankfurt.de (Porkbun → Cloudflare DNS)
Simplest path: let Cloudflare run the DNS. Needed anyway: Pages on the bare domain and the R2 tile domain only work
when the domain is on Cloudflare (Porkbun CNAME only works for `www.`).
1. Cloudflare dashboard → **Add a domain** → `tinyfrankfurt.de` → plan **Free** → continue.
   Cloudflare shows 2 nameservers (like `xxx.ns.cloudflare.com`).
2. Porkbun → Domain Management → `tinyfrankfurt.de` → **DNSSEC**: turn off if on.
   Then **Authoritative Nameservers** → delete the Porkbun ones → paste the 2 Cloudflare ones → save.
3. Wait for Cloudflare's email "your domain is active" (minutes to a few hours).
4. Cloudflare → **Workers & Pages** → `tinyfrankfurt` → **Custom domains** → add `tinyfrankfurt.de`, then also
   `www.tinyfrankfurt.de`. Cloudflare makes the DNS records itself.

## 5. Later: big areas (R2 for tiles)
Pages allows 20,000 files. One square ≈ 60–70 tile files, so Pages holds ~280 squares; Frankfurt is ~500.
The script warns when it gets close. Then:
1. Cloudflare → **R2** → enable (free 10 GB; may ask for a card, you pay nothing inside the free limits).
2. Set `deploy.tiles_host: "r2"` in `config/project.yaml`, run the script (it makes the bucket + uploads tiles).
3. R2 → bucket `tinyfrankfurt-tiles` → **Settings → Custom Domains** → add `tiles.tinyfrankfurt.de`.

## Impressum / Datenschutz (address or email changed)
Edit config `ui.legal` (name, address, email; `analytics: false` removes the Web Analytics paragraph) → run `.venv/Scripts/python pipeline/08_deploy.py --district test`. Pages: `/impressum.html`, `/datenschutz.html`.

## Caching
Nothing to do: every deploy gives changed scripts/data a new `?v=` URL; HTML is always fresh. No hard refresh needed.

## pages.dev redirect
Account Bulk Redirect list `pages_to_domain` (+ rule in phase `http_request_redirect`): `tinyfrankfurt.pages.dev/*` -> 301 `https://tinyfrankfurt.de/*` (path + query kept). Preview URLs (`<hash>.tinyfrankfurt.pages.dev`) are not redirected. Set up 2026-11-05 via API.
