# Releases

Every version live on tinyfrankfurt.de (Cloudflare Pages project `tinyfrankfurt`). Times are Frankfurt time. Add a row on every deploy.
Roll back: Cloudflare dashboard → Pages → tinyfrankfurt → Deployments → the row's ID → "Rollback".

| # | Date | Deploy ID | Commit | What |
|---|---|---|---|---|
| 12 | 2026-12-24 19:27 | 64ed79e5 | 6544805 | Four visitor fixes: map extended into Ober-Eschbach (7 new squares); Industriepark Höchst redrawn + label and card; 12 quarter names moved to their real centres (Bockenheim ...); church on Eschersheimer Landstr. redrawn, ghost tower gone; sunset for all of them. Merged by the owner ([PR #7](https://github.com/amm98d/tiny-frankfurt/pull/7), run [51643634674](https://github.com/amm98d/tiny-frankfurt/actions/runs/51643634674)) |
| 11 | 2026-12-21 20:59 | 7cfe2ab9 | e6aac4f | About: tiny-world link goes to tiny.london/world (EN + DE). Merged by the owner ([PR #6](https://github.com/amm98d/tiny-frankfurt/pull/6), run [50886327404](https://github.com/amm98d/tiny-frankfurt/actions/runs/50886327404)) |
| 10 | 2026-12-21 20:06 | 5780e43b | 6a51185 | README with screenshot; no site changes. Merged by the owner ([PR #5](https://github.com/amm98d/tiny-frankfurt/pull/5), run [50876307202](https://github.com/amm98d/tiny-frankfurt/actions/runs/50876307202)) |
| 9 | 2026-12-20 11:09 | 61ce8bb2 | caa7595 | Phones: the dice stays above an open info panel, so you can keep hopping (T72). Merged by the owner ([PR #4](https://github.com/amm98d/tiny-frankfurt/pull/4), run [50611459726](https://github.com/amm98d/tiny-frankfurt/actions/runs/50611459726)) |
| 8 | 2026-12-20 08:54 | dfabb97c | 091580f | Launch version: sunset S4 on the whole map; street life everywhere (per-neighbourhood, Autobahns 20 / km); feedback button; About page (new tagline, credits, EN|DE) + Impressum / Datenschutz; see-through + ghost fixes; inner quarter names; history layer + work in progress box removed; link preview without corner map. Merged by the owner ([PR #3](https://github.com/amm98d/tiny-frankfurt/pull/3), run [50598752104](https://github.com/amm98d/tiny-frankfurt/actions/runs/50598752104)) |
| 7 | 2026-12-10 20:44 | 8f2c357e | 97da42e | All of Frankfurt (584 squares incl. airport + Stadtwald); map edge = paper sketch + cut-out outline (shows with the first tiles), coming-soon grid dropped; airport ghost/glass fixes + clean runways; new towers + labels (Höchster Schloss, Zollturm, Bonames, Weißer Turm, Berger Warte, Nieder-Erlenbach, Harheim); district names once; tiles stream ahead of the screen (no paper flashes). Sunset for the new areas not yet (built once at the end). Merged by the owner ([PR #2](https://github.com/amm98d/tiny-frankfurt/pull/2)) |
| 6 | 2026-11-18 08:12 | f583803a | 23e6027 | City map (227 squares); Hbf trains (real types/liveries on the real tracks, always moving); street life on phones too; German mode; history slider + phone sheet; sunset button; layers menu; locate me; phone loader 6 s -> ~1.6 s; Firefox Android bottom-UI fix. Merged by Claude with the owner's one-time OK |
| 5 | 2026-11-13 17:06 | ba7ede94 | fd1fef4 | Hotfix: black map tiles when zoomed in on Firefox/Mac (tower overlay held 260 MB of GPU memory and was cut with buggy Firefox crops; now only blocks with visible px, ~300 MB total instead of 681); tile cache keeps drawn tiles, GPU out-of-memory fallback |
| 4 | 2026-11-13 15:12 | 2fd08c2c | 8e3bf9a | New one-canvas WebGL2 viewer (#27): Firefox 123 → 17 ms p95, Safari unusable → 22 ms p95 (owner's Mac M5 Pro), Edge 91 → 18 ms; city centre district (#20, 41 squares, roads v5 / AIC3roads5) with life, labels, lines, towers |
| 3 | 2026-11-11 17:08 | 2674b924 | f6b3aba | Roads v5 (cleaner roads, continuous OSM bike lanes, red smears removed, greener island trees); IG Metall tower drawn like the real one (terracotta, window grid, glass side, logo) |
| 2 | 2026-11-11 08:17 | 9cfb06f8 | c45262d | Round 2 UI (#18): new controls (life/lines/labels toggles, dice, +/−/recenter), click-anchored cards + phone sheet, red hover + tap flash; tram + bus lines with tooltips; faster life loading; new towers (glossy Commerzbank sprite, towers C look) |
| 1 | 2026-11-03 02:19 | b7c12b3e | 23dfc24 | Launch on tinyfrankfurt.de (#8) |

## Dev (dev.tinyfrankfurt.de)

Only dev pushes that change the map pictures. Rollback = push the old published.json entry.

| Date | Run | Commit | What |
|---|---|---|---|
| 2026-12-19 | [50470518517](https://github.com/amm98d/tiny-frankfurt/actions/runs/50470518517), deploy 6a2487e6 | 2db07cb | Sunset S4 on the whole map (#32, owner OK): city_sunset-05608c04 -> city_sunset-e476314b (7,274 files, 591 MiB) |
| 2026-12-19 | [50546607002](https://github.com/amm98d/tiny-frankfurt/actions/runs/50546607002), deploy 503e4d62 | 3ff03a1 | Street life on big roads + whole map (#34, DECISIONS T69, owner OK): 45 `*_life` folders (15 areas rebuilt + 30 new patch pieces) on R2 with web/life.js + city.js |
| 2026-12-20 | [50598328434](https://github.com/amm98d/tiny-frankfurt/actions/runs/50598328434) | 0f58c47 | Link preview + About picture without the corner map (T71): centre_ui-d845b5c8 -> centre_ui-993692ba |
| 2026-12-20 | [50610996223](https://github.com/amm98d/tiny-frankfurt/actions/runs/50610996223) | 6a90fdc | Phone: dice stays above the open panel, each tap swaps the panel (#36, T72) |
| 2026-12-21 | [50885663293](https://github.com/amm98d/tiny-frankfurt/actions/runs/50885663293) | 13c7a94 | About: tiny-world link goes to tiny.london/world (EN + DE) |
| 2026-12-24 | [51636401007](https://github.com/amm98d/tiny-frankfurt/actions/runs/51636401007) | 2fabc07 | Four feedback fixes (T73-T77): 12 quarter names moved (Bockenheim ...), ghost tower gone + church redrawn at Eschersheimer Landstr., Industriepark Höchst redrawn + label, new area Ober-Eschbach; sunset for all of them. city_AIC3roads5-a5eb69cc -> 8871ffbc, city_sunset-e476314b -> 380f6ca2, city_ui-f37cf504 -> 86b8b960, city_districts-644218d1 -> b75286e8, centre_light-df5a094d -> 165fb2da, centre_ui-993692ba -> 43af1051, new ober_eschbach_life-b9b82ed5 |
