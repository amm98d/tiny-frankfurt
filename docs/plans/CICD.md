# CI/CD plan (owner-approved model, 2026-11-16)

For the main thread to build. Setup below is already done; the build steps are not.

## The model (owner's words, settled)
- `dev` branch: AI commits and merges helper work here freely. **Every commit on `dev` must be a working state.**
- Every push to `dev` → auto-published to **dev.tinyfrankfurt.de** (hidden from search engines).
- `main`: changes only via a PR `dev → main`. **Only the owner merges it.** The merge auto-publishes **tinyfrankfurt.de**.
- Helpers branch from `dev` and get merged into `dev` by the main thread. Nobody pushes to `main` directly.

## Already done (2026-11-16)
- R2 enabled. Bucket `tinyfrankfurt-tiles`. CORS: tinyfrankfurt.de, www, tinyfrankfurt.pages.dev, **dev.tinyfrankfurt.de**
  (config `deploy.cors_origins` does not list dev yet → add it).
- Live pyramid `centre_AIC3roads5-24105e0b/` uploaded (1,880 files). Upload log: `out/r2_uploaded.json`.
- `tiles.tinyfrankfurt.de` is connected to the bucket (TLS 1.2). Checked: 200, CORS ok, `.webp` cached by Cloudflare (HIT);
  `.dzi` shows `DYNAMIC` (not cached, tiny, optional Cache Rule).
- GitHub secrets: `CLOUDFLARE_API_TOKEN` (token `github-actions`: Pages edit + R2 edit, this account only), `CLOUDFLARE_ACCOUNT_ID`.
- On the PC: wrangler is NOT logged in; it uses `.secrets/cloudflare.env` (source it into env before wrangler).
- Budget alert ($1 email) suggested to owner; no hard spend cap exists on R2.

## To build
1. **Everything generated goes to R2, nothing generated in git.** Not just style pyramids: the data dirs
   (`centre_life` 122 files, `centre_light` 75 MB, `centre_towers`, `centre_ui`) too, each under a content-hashed folder.
2. **Split `08_deploy.py`:**
   - PC step (`--images`): hash + upload new folders to R2 (skips existing), then write a small **manifest in git**
     (e.g. `config/published.json`: district/style/data → hashed folder name). Commit the manifest with the code.
   - CI step: build `site/` from `web/` + config + manifest only (no `out/` needed), then `wrangler pages deploy --branch dev|main`.
   - `deploy.tiles_host: r2` becomes the only mode.
3. **Workflows (`.github/workflows/`):**
   - `check` on every push/PR: Python compiles + config loads, `node --check` on web JS, and **every manifest folder exists
     on tiles.tinyfrankfurt.de** (HEAD the `.dzi`/index file). This is the "every dev commit works" gate.
   - `publish-dev`: on push to `dev` → check → Pages branch `dev`. Add `X-Robots-Tag: noindex` to `_headers` for dev builds.
   - `publish-live`: on push to `main` → check → Pages production (`main`). Write the deployment ID to the job summary.
4. **Owner clicks (give exact steps when ready):** Pages project → Custom domains → add `dev.tinyfrankfurt.de`, then point
   its DNS CNAME to `dev.tinyfrankfurt.pages.dev`. GitHub → branch protection on `main` (PR required, no force push).
5. **Cleanup script** (manual, now and then): list R2 top folders, delete those not in the manifest on `main` or `dev`.
   Keeps us far under 10 GB (all of Frankfurt ≈ 2 GB per style).
6. **Switch-over:** create `dev` from `main`; move running helpers onto `dev`; update memories
   (deploy-only-on-owner-say, parallel-helpers, releases-table) and `docs/DEPLOY.md`; add a `docs/DECISIONS.md` entry.
7. **RELEASES.md:** rows still needed per live release; decide: AI adds the row on `dev` after each `main` publish,
   or use GitHub Releases instead.
