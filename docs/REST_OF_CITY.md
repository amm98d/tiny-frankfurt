# #24 Rest of Frankfurt: plan (2026-11-13)

584 city squares (11_progress rule) = `centre` 41 (done) + 543 in 14 batches. Each batch is a district in
`config/project.yaml` (`districts.north` … `districts.airport`); order + runner settings in `fetch_batch`.

Numbers come from #20: Google ~1,100 requests per new square, .glb cache 87 MB per square, Modal $1.63 per 30 new
squares (~$0.054 each) + ~$0.10 per run start. Disk = whole chain kept (cache, out/google, out/render, scene,
styled, mosaic) ~0.44 GB per square; the 1.1 GB/square `mesh/` dir is deleted after the Google render.

| batch | squares | Google requests | .glb GB | disk GB (whole chain) | Modal |
|---|---|---|---|---|---|
| north (Nordend, Westend-Nord, Campus) | 28 | 30.8k | 2.4 | 12 | $1.62 |
| west (Gallus, Europaviertel, Bockenheim) | 25 | 27.5k | 2.2 | 11 | $1.46 |
| east (Bornheim, Ostend, Osthafen, Fechenheim) | 34 | 37.4k | 3.0 | 15 | $1.95 |
| south (Sachsenhausen-Süd, Niederrad, Oberrad) | 37 | 40.7k | 3.2 | 16 | $2.11 |
| northwest (Ginnheim, Hausen, Praunheim) | 29 | 31.9k | 2.5 | 13 | $1.68 |
| north2 (Eschersheim, Eckenheim, Preungesheim) | 33 | 36.3k | 2.9 | 15 | $1.89 |
| northeast (Seckbach, Bergen-Enkheim) | 52 | 57.2k | 4.5 | 23 | $2.93 |
| west2 (Rödelheim, Griesheim, Nied, Höchst) | 50 | 55.0k | 4.3 | 22 | $2.82 |
| southwest (Schwanheim, Goldstein) | 30 | 33.0k | 2.6 | 13 | $1.73 |
| farnorth_w (Niederursel, Kalbach, Riedberg) | 39 | 42.9k | 3.4 | 17 | $2.22 |
| farnorth_e (Bonames, Harheim, Nieder-Erlenbach) | 40 | 44.0k | 3.5 | 18 | $2.27 |
| farwest (Unterliederbach, Zeilsheim, Sindlingen) | 35 | 38.5k | 3.0 | 15 | $2.00 |
| **core (12 batches)** | **432** | **475k** | **38** | **190** | **$24.7** |
| stadtwald (optional, 49 of 64 nearly empty) | 64 | 70.4k | 5.6 | 28 | $3.58 |
| airport (optional) | 47 | 51.7k | 4.1 | 21 | $2.65 |
| **all** | **543** | **597k** | **47** | **239** | **$30.9** |

Google quota is not the limit: 495k tile requests/day usable -> core in 1 day, all in 2. Roots: 1 per hour-long
session. The limits are disk, Modal money and the viewer (below).

## Daily download job (Sonnet, main checkout)
```
.venv\Scripts\python pipeline\19_fetch_batch.py --dry-run
.venv\Scripts\python pipeline\19_fetch_batch.py
```
Per square: 01 Hessen data (once per batch) -> terrain -> Google selection -> .glb download. No mesh, no Blender.
Report the last line `RESULT {...}` (stop, squares_done_now, requests_today, free_gb, batches, notes). Exit code:
- 0 all core batches fetched -> tell owner, pause the job. 10 quota / 12 render backlog (`max_ahead` = 2 batches
  fetched, not rendered) -> normal, try tomorrow.
- 11 disk below `min_free_gb` (20) / 14 key or billing (HTTP 401/403) -> stop the job, tell owner.
- 13 download errors, 1 other -> retry tomorrow once; twice in a row -> tell owner.
Never `--force`, never `--optional` unless the owner says so, never run 03 / google_tiles / 05b / Modal, never edit config.

## Blockers
1. **Disk**: ~190 GB (core) vs free E: 44 GB, C: 21 GB. Lasts ~3 batches. Owner: more disk. Help: delete a finished
   batch's .glb cache + EXRs (re-downloadable / re-renderable), old pilot/test mosaics.
2. **Modal**: $10/month cap, $8.20 used -> $1.80 left in November (not even one batch safely). Need ~$25 (core).
   Either raise the cap to $30 once for December, or keep $10 and do ~5 batches per month (~3 months).
3. **One district per site does not scale.** 05b/05c/15/17 load the whole district mosaic in 16 GB RAM (centre:
   87 Mpx, 1.8 GB light AOV); 14x will not fit. So batches stay separate districts (AI seams via `ai_base`), and a new
   "city mode" is needed before the first new batch goes live: merge batch mosaics into one global pyramid (05_stitch
   crops each batch to a rectangle -> gaps at batch borders, so the merge must use the uncropped, feathered mosaics),
   deploy + viewer take several districts, overlays (life, light 76 MB for centre alone, towers, lines, poi, history)
   load per visible chunk (DECISIONS T30/T31), and qa_perf `gpu_mb` 400 must hold city-wide.
4. **Hosting**: ~46 tile files per square -> ~27k for the city > Pages 20k files -> R2 (`deploy.tiles_host: r2`,
   ~0.7 GB). Owner: create the R2 bucket (Cloudflare wants a payment method on file).
5. **Per batch data**: 01 (done by 19_fetch_batch), then 09, 10, 14, 16, 15, 13, 12 as for centre. Before the drawing:
   09 / 10 / 14 / 19_history need only the render JSONs (crop = `common.planned_crop`, same rule as 05_stitch) + the
   Google depth, so they run as soon as 03 + google_tiles are done. After the drawing: 15_light, 16_towers, 17_roads
   (and 13_share for the og picture). Overpass is often full: rerun later, it skips what is cached.
   Water: `water.zones` has Main / Nidda zones for north + west (from OSM river polygons); add zones for later batches.
   Background: one city-wide picture (`12_sketch.py --district centre --city`, config `sketch.city`) instead of one
   per district; viewer loads its blocks by view (DECISIONS T39).
6. Render time per square is not measured yet (03 + google_tiles + style); measure on batch `north` first.
