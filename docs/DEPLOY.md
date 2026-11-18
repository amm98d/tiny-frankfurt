# Put the map online (Cloudflare, free) — CI/CD (DECISIONS T40)

Branches: work goes to `dev`; every push to `dev` publishes **dev.tinyfrankfurt.de** (hidden from search).
`main` changes only through a PR `dev → main`, **merged by the owner**; the merge publishes **tinyfrankfurt.de**.
Images (tiles, data) are on R2 (`tiles.tinyfrankfurt.de`); the site on Pages is `web/` + config + `config/published.json`.

## New images (PC, after rendering / data scripts)
Before: `pipeline/qa_perf.py --district <d>` must say "all ok" (DECISIONS T28/T29); `13_share.py --district <d>` for og image.
```
.venv/Scripts/python pipeline/08_deploy.py --images --district centre      # --dry-run = only show
```
Uploads only new folders (`<name>-<hash>/`, already-complete ones are skipped), writes `config/published.json`.
Commit that file with the code and push to `dev` → dev site updates by itself.
Needs `.secrets/cloudflare.env` (CLOUDFLARE_API_TOKEN + CLOUDFLARE_ACCOUNT_ID); never commit it.
Published folders: config `deploy.styles` (pyramids) + `deploy.data_kinds` (ui, life, light, towers, history).

## Text / code only (about text, Impressum, viewer JS)
Edit, commit, push to `dev`. No `--images` needed. Impressum/Datenschutz text: config `ui.legal`.

## What the workflows do (`.github/workflows/`)
- `check` (every push / PR; also inside the two below): `pipeline/ci_check.py` = Python compiles, config + manifest load,
  `node --check` on web JS, every manifest folder complete on tiles.tinyfrankfurt.de, site builds. Run it locally the same way.
- `publish-dev` (push to `dev`): check → `08_deploy.py --publish dev` → Pages branch `dev`.
- `publish-live` (push to `main`): check → `08_deploy.py --publish main` → Pages production; deployment ID in the job summary.
Secrets: `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID` (repo secrets). Local site build only: `08_deploy.py --site`.

## Clean old images off R2 (now and then)
```
.venv/Scripts/python pipeline/r2_cleanup.py            # lists what would go
.venv/Scripts/python pipeline/r2_cleanup.py --delete   # deletes it
```
Keeps folders in the manifest on `origin/main` + `origin/dev` (+ this checkout) and anything uploaded in the last 7 days.

## Owner clicks (once)
1. Cloudflare → Workers & Pages → `tinyfrankfurt` → Custom domains → add `dev.tinyfrankfurt.de` (DNS CNAME → `dev.tinyfrankfurt.pages.dev`).
2. GitHub → Settings → Branches → rule for `main`: require a PR, no force push.

## Caching
Nothing to do: R2 folders carry a content hash (cached forever); scripts get `?v=<hash>`; HTML + config.json are always fresh.

## pages.dev redirect
Account Bulk Redirect list `pages_to_domain` (+ rule in phase `http_request_redirect`): `tinyfrankfurt.pages.dev/*` -> 301 `https://tinyfrankfurt.de/*` (path + query kept). Preview URLs (`<hash>.tinyfrankfurt.pages.dev`) are not redirected. Set up 2026-11-05 via API.

## Domain setup (done 2026-11, for reference)
tinyfrankfurt.de DNS is on Cloudflare (Porkbun nameservers → Cloudflare). Pages custom domains: tinyfrankfurt.de, www.
R2 bucket `tinyfrankfurt-tiles` custom domain: tiles.tinyfrankfurt.de; CORS origins = config `deploy.cors_origins` (set by `--images`).
