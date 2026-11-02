# Task board

Status: `todo` | `doing` | `done` | `blocked`. Who: `AI` = Claude, `H` = owner.
Numbering (owner request 2026-11-02): plain numbers #1, #2, … in the order they happen. New tasks get the next free number. Finished tasks stay where they are, marked `done`. Old IDs (T01…T5M) are kept below as history, because commits and code comments use them.

## Open — test area (4 pilot squares)
- #1 `doing` AI — Detail audit: zoom through the pilot (AIC3 + Z4b) vs Google Earth Frankfurt; picture list of missing / wrong / OK details (rooftops, street markings, tram tracks, footpaths, bike lanes, crossings, lamps, benches, Litfaßsäulen, bridges incl. Eiserner Steg truss + love locks, Holbeinsteg cables, bridge supports, ships, quays, fountains, Schrebergärten, landmarks). Owner picks. deps: —
- #2 `todo` AI — Build the picked details into Z4b (OSM + our 3D objects, reuse B street details) so the AI redraw draws them; regenerate AI + AIC3 for the pilot. deps: #1
- #3 `todo` AI — Add 2–3 skyline squares (banking towers) to the test area; full chain incl. AIC3. deps: #2
- #4 `todo` AI+H — LoRA test: example pairs (owner approves) → train on Modal → pilot again; owner compares with AIC3. deps: #2

## Open — city
- #5 `done` H — Raise Google "3D Tiles renderer requests per day" quota (e.g. 500k); keep root cap 30/day. deps: —
  - Note: owner set renderer cap to 500k/day on 2026-11-02; root cap stays 30/day; $1 budget alert. Per Google docs only root requests are billed (1,000/month free).
- #6 `todo` AI — City centre (~45 squares): data, render, Google, Z4b, AI redraw on Modal, AIC3, stitch, tile. deps: #3, #5
- #7 `todo` AI — Seam check sheet for the whole area (was T53). deps: #6

## Open — online
- #8 `todo` AI — `pipeline/08_deploy.py` (wrangler: R2 + Pages) (was T60). deps: #6
- #9 `todo` H — Cloudflare sign-up + `wrangler login` "Allow" click; deploy (was T61). deps: #8

## Later
- #10 `todo` AI — Animated street life + water in the viewer: cars, trams, boats, people, moving river streaks (was T54). deps: #6
- #11 `todo` AI — Rest of Frankfurt. deps: #6

---
# History (old IDs)

## M0 Setup
- T01 `done` AI — Repo skeleton per ARCHITECTURE folders, `.gitignore` (data/, out/, .venv), `requirements.txt` (pyyaml, pyvips, requests, numpy, pillow, pyproj). deps: —
  - Note: folders `config/ pipeline/blender/ comfy/ web/` (`.gitkeep` until filled), `requirements.txt` (min versions, pip dry-run OK on Py 3.12). `pyvips[binary]` bundles libvips, so no separate libvips install or `vips` CLI needed.
- T02 `done` AI — `config/project.yaml` with all keys from DECISIONS T2–T4, pilot district bbox (2×2 squares around Römer, EPSG:25832). deps: T01
  - Note: `config/project.yaml`. Origin (462000, 5539500), S=700 m → 0.34 m/px. Pilot = `x21_y15, x22_y15, x21_y16, x22_y16` (Römer in x21_y16). Römer coords computed by hand (pyproj not installed yet).
- T03 `done` AI — `pipeline/00_check_env.py`: checks Python ≥3.11, `blender --version`, `import pyvips`, git, nvidia-smi. Prints install hints. deps: T01
  - Note: `pipeline/00_check_env.py`, read-only, exit 1 on any fail, prints winget/pip fix per check. Also checks all `requirements.txt` imports. Finds Blender on PATH or in Program Files. Current run: Python, git, GPU OK; packages + Blender missing (→ T04).
- T04 `done` AI — Install Blender, Python 3.11+ via winget (or official zip). Create private GitHub repo with `gh` (already logged in as amm98d) + push. **Ask owner before creating/pushing the repo.** deps: T03
  - Note: pip packages in `.venv` (main Python kept clean; `00_check_env.py` fails if not in venv). Blender 5.2.3 LTS as portable zip in `%LOCALAPPDATA%/Programs/Blender Foundation/Blender 5.2/` (winget MSI needs UAC, owner is remote). Private repo github.com/amm98d/tiny-frankfurt, `main` pushed. `00_check_env.py` all green.

## M1 Data
- T10 `done` AI — Research Hessen open data download for LoD2 (CityGML) + DOP20: exact URLs/API, tiling scheme, license. Write `docs/DATA_SOURCES.md` + update DECISIONS T1. deps: T02
  - Note: `docs/DATA_SOURCES.md`, DECISIONS T1 updated. No login. Download URLs contain today's date → list via JSON API each run. LoD2 not tiled (per city part); DOP20 is JPEG+jgw, not GeoTIFF.
- T11 `done` AI — `pipeline/01_fetch_data.py` per DATA_SOURCES, bbox from config, idempotent. deps: T10
  - Note: `pipeline/01_fetch_data.py` + `pipeline/common.py` (config, grid, CLI). Pilot: 12 GMLs (720 MB, bbox = squares + overlap + 150 m) + 9 DOP20 tiles (29 MB) read out of the 880 MB ZIP via HTTP range, ~35 s. Gotchas: API pages are 1-based; `Wald-LoD2` matches because its envelope is huge; GML envelopes cached in `data/raw/lod2/index.json`.
- T12 `done` AI — Render a quick preview image of the downloaded data, look at it, confirm it's the right part of Frankfurt. deps: T11
  - Note: `pipeline/qa_raw_preview.py` → `out/qa/raw_preview_pilot.png` (DOP mosaic 1 m/px + LoD2 footprints + grid + Römer marker, ~4 s). Checked: Main, Eiserner Steg, Alte Brücke, Paulskirche all where expected; footprints sit on roofs. River runs along the y15/y16 border.

## M2 Render
- T20 `done` AI — `pipeline/02_prepare_scene.py`: CityGML LoD2 → glTF/OBJ in local coords (origin from config); DOP20 → ground texture per square. deps: T11
  - Note: `pipeline/02_prepare_scene.py` → `data/scene/<id>/{buildings.obj,.mtl,ground.jpg,meta.json}`, local coords = metres from scene centre, z up. Extent = square + overlap + 150 m (1210 m, ground 6050² px @0.2 m). ~3k buildings / 45k n-gon faces per square, 14 s for pilot. Buildings dropped to z=0 (flat ground). Checked in Blender: imports with `obj_import(forward_axis='Y', up_axis='Z')`, tallest 262 m, footprints match ground photo.
- T21 `done` AI — `pipeline/blender/render_square.py` + `pipeline/03_render.py` wrapper: ortho camera, yaw/pitch from config, square + overlap, 2048 px. deps: T20
  - Note: `pipeline/03_render.py` + `pipeline/blender/render_square.py`, camera math in `common.render_frame` (see ARCHITECTURE Grid). EEVEE, 3124×2390 px window per square, ~9 s each. Scene/fetch extents now come from the camera (02 re-run, +Bezirk 25). Pilot overlaps match: mean diff ~0.5/255. Gotchas: Blender needs `--python-exit-code 1`; bridges come in as LoD2 'buildings'.
- T22 `done` AI — Review camera math + overlap + tall-building offset; freeze camera. deps: T21
  - Note: Camera frozen at yaw -15°, pitch 30° (owner chose option B of 4 test angles; config + DECISIONS T3). Pilot re-rendered, overlaps still mean diff ~0.5/255. Blender `world_to_camera_view` = `common.render_frame` math to 0.01 px (ground + 100 m + 250 m points). Overlap diffs are only AA along edges (`out/qa/overlap_diff.png`). Tall buildings: `max_building_height_m: 300` covers Commerzbank (262 m in LoD2).

## M3 Shader
- T30 `done` AI — Blender pixel-art look: toon shading, limited palette, pixelate, outlines. 3–5 variants on 1 square → `out/qa/style_variants.html`. deps: T22
  - Hints (from M2): current look is placeholder (`render_square.py`: flat Kd colours, sun 4.0 → roofs washed out, weak cast shadows). Bridges are LoD2 'buildings' → solid boxes, maybe own material. Test on `x21_y16` (Römer, Dom, towers, river). Overlap diffs are edge-AA only; keep the shader deterministic (no screen-space noise) so seams stay invisible. Renders: `.venv/Scripts/python pipeline/03_render.py --tiles x21_y16 --force`, ~10 s.
  - Done: Blender writes EXR passes (albedo, sun light, normal, depth, class AOV); `pipeline/shader_style.py` makes the look in numpy (toon bands, geometry outlines, fixed palette, global-grid pixelate). Variants A–E in config `style.variants`, page `pipeline/qa_style_variants.py` → `out/qa/style_variants.html`. Recommended + active: **B**. `03_render.py --restyle` re-styles without Blender.
  - Gotchas: Blender 5 multilayer EXR = multi-part (read every part); EEVEE has no material-index pass (AOV instead). Seams were bad until 02 snapped the ground JPEG crop to a global 16 px grid (JPEG blocks); now x21_y16/x22_y16 overlap mean diff 0.14/255. Sun moved to 240° (150 hid shadows behind buildings).
- T31 `done` H — Pick variant (AI recommends one; owner just says yes or picks another). deps: T30
  - Note: Owner picked **B** (toon + outlines + fixed 42-colour palette, 2026-10-31). `style.active: B`; pilot 2×2 restyled in B.
- T32 `done` AI — Trees from Frankfurt open data: round outlined 3D trees in the render. deps: T31
  - Baumkataster CSV (dl-de/by-2.0, DATA_SOURCES) via 01 → 02 `data/scene/<id>/trees.json` (+ DOP20 canopy blobs for courtyards, `trees.canopy`) → `render_square.py` lobed smooth spheres on short trunks, class `tree` → own toon greens + outlines (`shader_style.tree_palette`, variant key `trees`). x21_y16: 4,857 cadastre + 1,510 canopy trees.
  - Render ~16 s/square (was ~10). Overlap x21_y16/x22_y16 mean diff 0.16/255 (was 0.15). Page `pipeline/qa_before_after.py --page trees` (was qa_trees.py) → `out/qa/trees.html`; before renders kept in `out/qa/trees/<id>_before.png`.
  - Gotchas: cadastre crowns often small vs photo → clamp min 4.5 m; tall thin trees capped to 3 m trunk (else lollipops). Photo canopy still shows faintly on the ground under trees.
- T33 `done` AI — Facades: procedural window rows per storey + varied wall colours. deps: T32
  - Wall colour per building (config `facades.wall_hex`, crc32 of id, Blender albedo); towers (≥40 m, flat roof) = glass bands; churches (`facades.landmarks` points) = sandstone, no windows. Windows drawn in `shader_style.facades()`: world pos from depth, fixed px rectangles per storey/cell, only if fully on one wall face → crisp, seam-safe. Walls have own colours (`class_palette`, variant key `walls`), skip the 3×3 mode filter.
  - ~19 s/square. Overlap x21_y16/x22_y16 mean diff 0.149/255. Page `pipeline/qa_before_after.py --page facades --tiles x21_y16,...` → `out/qa/facades.html` (befores in `out/qa/facades/`). Gotcha: EEVEE AOVs are half floats + colour AOVs zeroed the value AOV `mat` → only small value AOVs (`fh`, `ft`).
- T34 `done` AI — Vivid colours pass (greens, roofs, water) + re-pick palette. deps: T33
  - New variant **F** (active): `shader_style.vivid_albedo` remaps ground to lawn / street / water (water = config `water.zones` polygon + photo test), paints photo tree tops over, warmer roofs (blue haze damped), deeper tree greens (`trees.hue_deg`), palette `vivid` (k-means on F + copper roof + darks). `facades.wall_weights` halves red walls (Blender re-render).
  - Overlap x21_y16/x22_y16 mean diff 0.146/255 (was 0.149). Page `qa_before_after.py --page colours` → `out/qa/colours.html` (befores in `out/qa/colours/`). Gotcha: classify on the raw photo (blue gain makes greys look green); river-bank red bike lanes got dulled (street chroma_keep 0.4).
- T35 `done` H — Owner judges enriched B; then T43 (shader vs AI) or other source. deps: T34
  - Owner compared B vs F as maps (2026-11-01): **B looks better**, F rejected. But B is "smudgy/dull" vs tiny.london's sharp, neat look. Diagnosis: buildings are crisp; the smudge is the ground (aerial photo: mottled noise, baked photo shadows → blue blotches) and flat grey roofs.
  - B is now `style.active`: plain `03_render.py` = B (EXRs in `out/render/`, PNG in `out/render/` + `out/styled/B/`), reproduces the old B pixel-exactly. F kept for reference: `--style F` (own EXRs in `out/render/F/`, `blender:` override = T34 wall_weights).
- T36 `done` AI — Clean ground from OpenStreetMap: flat drawn roads/sidewalks/plazas/grass/water, lane markings, crosswalks, tram tracks. deps: T35
  - OSM via Overpass (ODbL, DATA_SOURCES) → `01` caches `data/raw/osm/`; `02` (`--osm-only` = fast redo) draws `pipeline/osm_ground.py` classes straight into each square's render window → `data/scene/<id>/ground_osm.png`; `shader_style` colours them (variant key `osm_ground`, colours/widths/rules in config `osm_ground`). Roads by type/width/lanes, kerbs, dashed centre/lane lines, zebras, plazas, cobbles, grass, water, piers, platforms, tram + rail tracks. No Blender re-render needed.
  - Overlap x21_y16/x22_y16 mean diff 0.133/255 (was ~0.15). Pilot map B rebuilt (05+06), F tiles untouched. Page `qa_before_after.py --tiles x21_y16,x21_y15,x22_y15,x22_y16 --page ground` → `out/qa/ground.html`. Viewer credit + labels need a `07_serve.py` restart.
  - Gotchas: >256 colours → ground drawn outside the P image; photo hint (`photo_hint`) tested, brings back smudge → off. Courtyards without OSM tags stay plain paving.
  - Owner compared before/after maps (2026-11-01): after (OSM ground) looks better.
- T37 `done` AI — Roof detail: ridges, tile/slate hatching, flat-roof edges, rooftop boxes/skylights, solar panels. deps: T36
  - Blender (`render_square.roof_objects`, config `roofs.objects`): 3D hvac boxes, stair housings, skylights, solar arrays on big flat faces, seeded by crc32(building id/face), AOV `ro` → class roofobj (own colours). 2D (`shader_style.roof_detail`, variant key `roof_detail`): photo colour pulled to a material look (slate/tiles/brown/copper/gravel/bitumen/green), tile rows from world z, light ridges/hips, light flat-roof rim, pitched skylights. ~30 s/square.
  - Overlap x21_y16/x22_y16 mean diff 0.140/255 (was 0.133). Map: 8001 = B1 (frozen pre-T37), 8002 = B; restart `07_serve.py`. Page `qa_before_after.py --page roofs` → `out/qa/roofs.html`.
  - Gotchas: AOV class is anti-aliased (roof 2 + box 5 blended = wall/tree at edges) → boxes write mat=roof + own AOV `ro`; new bpy meshes are smooth by default (boxes looked like blobs) → `shade_flat()`; YAML `on:` = True.
- T38 `done` AI — Facade detail: cornice/storey lines, balconies, varied window patterns, half-timber (Fachwerk) for Altstadt/Römer. deps: T37
  - Walls drawn last in `shader_style.facade_detail` (variant key `facade_detail`): per-building style (AOVs `fk` style, `fs` seed) → plinth, storey lines, cornice rows, window size/pairs/arched/pointed tops, sills, shutters, stair bays, balconies, ribbon windows, church tiers (image-grid columns, work on curved Paulskirche), Fachwerk, Eiserner Steg lattice, tower mullions. Styles from OSM building tags (new cached query `data/raw/osm/buildings_*.json`, 02 → `facade_styles.json`) + overrides by OSM name / point (config `facades.overrides`, `styles`, `detail`). Roofs: look `match` twins + `dehaze_ab` → pitched ~50% slate / 22% tiles / 28% brown (was 90% slate), darker slate.
  - Overlap x21_y16/x22_y16 0.141/255 (was 0.140). Map: 8001 = B2 (frozen pre-T38), 8002 = B; restart `07_serve.py`. Page `qa_before_after.py --tiles x21_y16,... --page facades2` → `out/qa/facades2.html`.
  - Gotchas: LoD2 merges Römer + Neue Altstadt houses into blocks → name overrides also hit the smallest LoD2 hull around the named house; Fachwerk plaster varies per 7 m segment. East-facing walls (Römer front) are invisible at yaw -15°. Steg/churches/Fachwerk: no T37 roof boxes.
- T39 `done` AI — Static street details: parked cars, lamps, benches, fountains, market parasols, moored boats (from OSM where possible, deterministic). Moving traffic is NOT baked in (see T54). deps: T38
  - `pipeline/osm_street.py` places everything once per cached OSM file (3rd Overpass query `street_*.json` + ground + buildings), crc32-seeded -> 02 `street.json`. 3D in Blender (AOV `so`, class street, rim pixels take the nearest pure colour, silhouette outline): cars (OSM `parking:*` + lots + sparse fallback), shelters, ad columns, parasols (cafes `outdoor_seating`, Römerberg/Paulsplatz edge band), boats (piers + `street.boats.moorings`, snapped to the quay). 2D depth-tested sprites in `shader_style.street_sprites`: lamps (OSM + every 32 m fallback), benches, bins, bollards, bike racks. Fountain rims in `osm_ground`. Config `street`.
  - x21_y16: 3,314 cars, 2,285 lamps, 177 parasols, 37 shelters, 56 columns, 12 boats, ~970 small sprites. ~35 s/square. Overlap x21_y16/x22_y16 0.146/255 (was 0.141), 5 of 25.6k object px differ. Map: 8001 = B3 (pre-T39), 8002 = B; restart `07_serve.py`. Page `qa_before_after.py --page street` -> `out/qa/street.html`.
  - Gotchas: cars are mostly hidden by buildings/trees in the dense Altstadt (30° pitch); AA rims mixed with the photo ground = speckle -> rim fill. Bash heredocs with triple quotes break in the agent shell.
- T3A `superseded (owner chose AIC3)` H — Owner judges detailed B on the map. deps: T39

## M4 AI test
- T40 `done` AI — Install ComfyUI (portable Windows) + needed models. deps: T22
  - ComfyUI v0.43.0 portable (torch 2.14.1+cu130, sm_120 ok) in `%LOCALAPPDATA%/Programs/ComfyUI/ComfyUI_windows_portable` (14 GB incl. models). Models (all ungated HF): SDXL base 1.0 (openrail++), xinsir controlnet-union-sdxl promax (Apache-2.0), nerijs pixel-art-xl LoRA (openrail-m), madebyollin sdxl-vae-fp16-fix (MIT).
  - `tools.start_comfy/stop_comfy`, config `comfy:` (port 8189). `pipeline/qa_comfy_smoke.py`: 1024² txt2img+LoRA in 31 s, peak ~6 GB VRAM for ComfyUI → `out/qa/comfy_smoke.png`.
  - FLUX Kontext (not downloaded): QuantStack `flux1-kontext-dev-Q4_K_M.gguf` (~7 GB, FLUX-dev non-commercial licence) + ComfyUI-GGUF node + t5xxl/clip_l + ae VAE (BFL repo gated → use Comfy-Org repackaged copy).
- T41 `done` AI — `comfy/sdxl_pixel.json` + `pipeline/04_style.py` (ComfyUI API, fixed seed). deps: T40
  - `pipeline/04_style.py` + `comfy/sdxl_pixel.json`, config `ai_style:`. SDXL img2img from the B render + union ControlNet (depth = height above ground from EXR, fixed scale; line = shader outline mask), tiles on the global grid, feather-blended, seed = hash(seed, tile global xy). `--qa` = only crop tiles → `out/qa/ai_crops_<id>.png`.
  - Best (of 6 tried): no pixel LoRA (its ~8 px fake pixels are too coarse), gen_scale 2 (512 px tiles drawn at 1024), denoise 0.55, depth 0.7, line 0.8. x21_y16: 40 tiles, **16.5 min**, peak VRAM 7.6 GB (scale 1 = 8 tiles, ~3–4 min, but blobby).
  - Verdict: buildings stay in place, adds trees/detail on squares + river banks, but softer outlines and same washed colours as B; not clearly better than B. Deterministic (re-run = identical).
- T42 `done` AI — Side-by-side page shader vs AI → `out/qa/compare.html`. deps: T31, T41
  - `pipeline/qa_compare.py --tiles x21_y16` → `out/qa/compare.html` (+ crops in `out/qa/compare/`): B vs AI, 2 columns, spots Paulskirche, Towers, Dom, Tree square, River bank (config `qa.compare_crops`), 2× zoom rows (Paulskirche, Dom), overview. Never runs Blender/AI.
  - Owner verdict so far: AI adds trees/detail but building outlines get worse; far from a nice modern pixel-art look. Final call = T43.
- T43 `superseded (owner chose AIC3)` H — Decide shader vs AI (D4). AI recommends; owner says yes or no. deps: T42
  - Paused until T35 (owner first enriches the open data: trees, facades, colours). Still paused (T36–T3A first).

## M5 Stitch / tile / viewer
- T50 `done` AI — `pipeline/05_stitch.py` (pyvips, feather overlap). deps: T43
  - Owner (T35): "put it in the map, compare before vs after" → B vs F as two maps. `03_render.py --style X` writes `out/styled/X/<id>.png` (T41 AI `out/styled/<id>.png` untouched). B = pre-T34 look: variant key `blender:` (old uniform `wall_weights`) → own EXRs in `out/render/B/` (Blender ~75 s for 4); matches `out/qa/colours/*_before.png` pixel-exactly.
  - `05_stitch.py --district pilot --style B|F` → `out/mosaic/pilot_<style>.tif` (+.json), 4572×2594 px, ~1 s. Weight ramp over `stitch.feather_px` from window edges; crop = largest rectangle covered by windows. Overlap mean diff 0.15–0.19/255, no visible seams.
- T51 `done` AI — `pipeline/06_tile.py` (vips dzsave, WebP 256). deps: T50
  - `06_tile.py --district pilot --style B|F` → `out/tiles/pilot_<style>/pilot_<style>.dzi` + `_files/`, 14 levels, 284 WebP tiles (~5.5 MB) per style, <1 s.
- T52 `done` AI — `web/index.html` OpenSeadragon viewer, local test server. deps: T51
  - OSD 6.1.1 vendored in `web/vendor/` (+ licence). `07_serve.py --district pilot` serves web/ + tiles, one port per style (config `viewer.ports`: B 8001, F 8002, host 127.0.0.1); `?style=X` overrides; tap the label = switch style keeping the view. Pixelated zoom (no smoothing, max 4×), credits bottom right.
  - Phone access: host `0.0.0.0` needs a firewall rule / tunnel → owner decides.
- T53 `→ #7` AI — `pipeline/qa_contact_sheet.py` + seam score. deps: T50
- T54 `→ #10` AI — Animated street life (later, owner idea 2026-11-01): moving cars on OSM roads, trams on tram tracks, boats on the Main, walking people — small pixel sprites drawn as an overlay in the viewer (canvas on top of OpenSeadragon, positions projected with common.render_frame math), not baked into tiles. deps: T52, T39
  - Owner idea 2026-11-02: animated water. AI draws faint white streaks on the river; animate moving highlights/streaks as a viewer overlay on the OSM water mask (keep baked streaks subtle so they don't clash).
- T55 `done` AI — Google 3D tiles colour test, part A: fetch Google Photorealistic 3D Tiles for 1 square (x21_y15), render them with our frozen camera to an aligned colour image (`pipeline/google_tiles.py`, `pipeline/blender/render_google.py`). Key in `.secrets/google_maps_key.txt` (gitignored). Owner set quotas: 30 root req/day, 20k renderer req/day. deps: T39
  - Note: `google_tiles.py --tiles x21_y15` -> out/google/<id>.png, _depth.exr (Depth.Z like ours), _overlay.png, _align.json, _preview.png. 1571 leaf tiles (finest = geomErr 2.0 m), cached in data/google/. ECEF -> ITRF2020@2026.8 -> ETRF2000 -> UTM32 + GCG2016, minus terrain from LoD2 base heights (we flatten); + 0.38 m constant shift (config `google.shift_m`). Align 0.16 px global; local height windows up to ~±4 px.
  - Gotcha: each root.json gives different child paths -> keep the first root.json as cache key (done), never re-root for paths.
  - Pilot (x21_y16, x22_y15, x22_y16): same script, cache reused (new: 1 root + 5.3k tile req incl. json). Align global 0.46 / 0.26 / 0.15 px. Deleted the T55 duplicate download (3158 orphan files, 262 MB); cache now 598 MB. terrain() skips LoD2 files not downloaded (Bezirk 23/26, pad only).
- T56 `done` AI — Google colour test, part B: per-building wall/roof colour from the aligned Google image -> our shader; before/after page. deps: T55
  - Note: building id AOVs `bh`/`bl` + `out/render/<id>_bid.json` (render_square.py; other passes unchanged, B PNG identical apart from known AOV jitter). `pipeline/google_colours.py` (depth check, AA erode, shadow/blowout cut, lit percentile, median; `--standin` = fake test image) -> `out/google/<id>_colours.json`; variant G (`03_render.py --restyle --style G`, config `google_colour`); page `qa_google_colour.py` -> `out/qa/google_colour.html` + `_preview.png`.
  - Real Google data x21_y15: walls 83 %, roofs 75 % of visible buildings coloured. Colours are a per-square sample: for many squares merge per gid across squares first (seams). Glass towers keep invented colours.
- T57 `done` AI — B vs G vs G+ maps over pilot: G+ (`GP`) = Google colours without the blue cast, more vivid; per-building colours merged across squares (no seams); stitch + tile B, G, GP, viewer ports 8001-8003. deps: T56
  - Note: GP = merged Google colours, per-square roof haze cast (low-chroma median, b ~ -0.02) removed, cool hues damped/capped, mauve -> brick red, L contrast + soft chroma lift (config `google_colour.vivid`). `google_colours.py` now merges all squares -> `out/google/merged_colours.json` (px-weighted Oklab median per gid); all 4 pilot squares have Google data. Overlap mean diff /255: B 0.13-0.18, G 0.52-0.91 (1.08 unmerged), GP 0.65-1.15; left-over = 1-px building edges (AA differs per square), no colour jumps. `07_serve.py --district pilot` -> B 8001, G 8002, GP 8003.
- T58 `done` AI — Test style Z: pixel art made directly from the aligned Google render (no LoD2/OSM), pilot map on port 8004. deps: T57
  - Note: `pipeline/google_pixel.py` (called by `03_render.py --restyle --style Z`; own CLI only `--make-palette`): de-haze (fixed veil), Oklab grade (`google_grade`, one part `all`), Kuwahara r2, fixed 32-colour k-means palette `google32` (made once over pilot), 2x 3x3 majority filter, outlines from Google depth (jumps + creases of depth normals). Tunables: `style.variants.Z`. No new Google requests.
  - Overlap mean diff /255: 0.91-1.11 (GP 0.65-1.15). Verdict: looks like a posterized photo, not crisp pixel art - lumpy mesh edges, wobbly outlines, baked shadows become flat slate blobs, trees = dark green mush. Preview `out/qa/t58_B_GP_Z_preview.png`.
- T59 `done` AI — Style Z2 "Google look, clean edges": Z's real Google colours on our clean B structure, pilot map on port 8005. deps: T58
  - Note: `pipeline/google_clean.py` (called from `shader_style.stylize` when variant has `z2`; config `style.variants.Z2.z2`). Walls = GP (Google colour + our facade windows). Roofs (per building + face direction) and ground (per OSM class) = region colour (GP / graded Google district ref, ground mixed with B's OSM colour) + posterized Google texture only where Google depth matches ours; baked shadows lifted; our toon light, trees, street objects, water, markings, outlines; fixed palette `z2_48`, 3x3 majority per region. District refs `out/google/z2_regions.json` (auto-rebuilt when params change).
  - Overlap mean diff /255: 0.62-1.09 (GP 0.65-1.15). Verdict: crisp like B/GP, roofs + ground get real mottled Google texture; much closer to GP than to Z. Preview `out/qa/t59_B_GP_Z_Z2_preview.png`.
- T5A `done` AI — Style Z3 "Z colours, sharp": Z's per-pixel Google colours (same de-haze, grade, google32 palette) snapped to our clean regions, pilot map on port 8006. deps: T59
  - Note: `pipeline/google_sharp.py` (called from `shader_style.stylize` when variant has `z3`; config `style.variants.Z3.z3`). Regions = building x wall/roof x face direction, OSM ground class, trees. Samples = Google px with matching depth, 2 px inside the region; region-limited mean (r 2), holes filled from the same region's lit samples (40 px), then district ref (z2 region file, Z grade); baked shadows kept but never spread; 2 tones per face, 3x3 majority per region; our outlines. Trees = Google canopy green x our light; water = district ref. Markings, rails, kerbs, street objects stay B. No new Google requests.
  - Overlap mean diff /255: 1.63-2.30 (Z 0.91-1.11): fills + per-square tones near square edges. Verdict: Z's palette and colour variation, crisp B geometry; walls keep blotchy Google window dots. Preview `out/qa/t5A_Z_Z3_preview.png`.
- T5B `done` AI — Styles Z4a / Z4b: Z's exact pixels, only sharper (no new colours), pilot maps on ports 8007 / 8008. deps: T5A
  - Note: `pipeline/google_z4.py` (called from `google_pixel.style_google` when variant has `z4`; config `style.variants.Z4a/Z4b.z4`). Z4a = Z with its Google-depth outlines off + OUR outlines (B's `outline_mask`; none on our trees / street / rooftop objects or on Z's tree greens), darkened + snapped to the drawn google32 like Z. Z4b = Z4a + region tidy before the outlines (regions = building x wall/roof x face bin, OSM ground class): border-band px whose colour is rare in its own region but common next door -> own region's nearby mode; then 2x 3x3 same-region majority. Only palette indices move. `style_google` refactor keeps Z pixel-identical.
  - Colours: 32 = Z's 32, 0 new; histogram moved 2.9 % (max 0.8 pp per colour). Overlap mean diff /255: Z 0.91-1.11, Z4a 0.89-1.10, Z4b 1.26-1.69 (tidy amplifies Z's per-square noise; our face-bin regions differ ~3 % at borders between squares). Verdict: same colours + shadows as Z, buildings now read as crisp boxes; Z4b only slightly cleaner edges than Z4a (Google window blotches and mush inside faces stay). Preview `out/qa/t5B_Z_Z4a_Z4b_preview.png`.
- T5C `done` AI — Local AI redraw test: Qwen-Image-Edit-2509 (GGUF, free) redraws Z4b crops into a clean illustrated isometric look (Pixel Berlin / tiny.london), style ref via multi-image input. deps: T5B
  - Note: `pipeline/qa_t5c_redraw.py` + `comfy/qwen_edit_redraw.json`, config `ai_redraw` -> `out/qa/t5C_ai_redraw.html`, `out/qa/t5C_preview.png`. RTX 5060 8 GB / 16 GB RAM: Qwen-Image-Edit-2509 Q3_K_M GGUF (partly offloaded) + Qwen2.5-VL-7B Q4_K_M (+mmproj) + Lightning 4-step LoRA, ComfyUI-GGUF node; 17 GB models (not in git). ~123 s per 1024² tile (sampling 34 s; rest = model load, ComfyUI restarted per job because the 2nd job crashes on the GGUF model swap), peak VRAM 7.2 GB.
  - Result: text-only prompt gives a real illustrated look (crisp outlines, clean faces, windows, cartoon trees), buildings stay put (edge match ~0.75 vs 0.50 chance), constant ~5 px shift. Style ref images do NOT work: copied (denoise 1.0) or ignored (0.75). Gotchas: invents things (rail yard -> river, a pond), water colour varies; overlapping windows differ (41.7/255) -> needs Berlin-style shared-latent blending. Estimate: pilot ~24 windows ~50 min; Frankfurt ~500 squares ~3000 windows ~100 h (~40 h if warm).
- T5E `done` AI — Modal cloud GPU test of the T5C redraw (speed, $ and quality vs local Q3). deps: T5C
  - Note: `pipeline/modal_redraw.py` (ComfyUI v0.43.0 headless, fp8 unet + fp8 Qwen2.5-VL, Lightning 4-step, prompt_ink, seed 42), config `ai_redraw.modal`; weights (~31 GB) cached in Volume `tf-qwen-weights` (download 3.4 min on CPU). Out: `out/qa/t5E/`, `out/qa/t5E_preview.png` (input | local Q3 | Modal).
  - L40S: 6.0 s per 1024² tile warm (1.06 s/step), cold start 74 s (ComfyUI 12 s + first job 30 s). Whole test ~$0.13 metered. Quality ~same as local Q3 (edges 0.74 vs 0.78), slightly crisper, but adds white streaks on water ("lane markings"). Volume 31 GB: inside 1 TiB free, else $2.6/month.
  - Estimate (~$0.004/tile incl. CPU/RAM): pilot 48 tiles ~6 min ~$0.25; Frankfurt 6000 tiles ~10 GPU-h ~$25 (+retries); LoRA training 1-2 h L40S ~$2-5.
- T5D `done` AI — AI map: Qwen redraw of the whole pilot (Z4b) as zoomable style `AI` on port 8009; one ComfyUI session for many tiles, checkerboard seams, hallucination checks, models on E:. deps: T5C
  - Note: `pipeline/05b_ai_redraw.py --district pilot` (config `ai_map`, workflows `comfy/qwen_edit_encode.json` + `qwen_edit_inpaint.json`, node `comfy/custom_nodes/tf_cond_io.py` auto-copied) -> `out/mosaic/pilot_AI.tif` -> `06_tile.py --style AI`; work files in `E:/tiny-frankfurt-work/ai/pilot/` (meta.json = all numbers). 18 windows (6x3), 4 checkerboard rounds; one ComfyUI session (encode all -> /free -> diffuse all), 0 crashes. Preview `out/qa/t5D_preview.png` (`qa_t5d_ai_map.py`).
  - Speed: 37.5 s/window steady, mean 43 s incl. occasional reloads (+6 s encode); pilot 24 min incl. 12 seam-test windows. Overlap diff /255: alone 42.8 -> checkerboard 6.3. Reference moved (-4, +1) px fixes Qwen's shift (left-over 0-3 px). Windows without OSM water get `prompt_dry` (the word "river" made ponds); invented-water check + seed retry + blob redraw never needed after that. All water = one colour from OSM + Z4b mask at the end (AI drew one river window white). Gotcha: thin white halo where our bridge differs from Google's.
  - Models: Qwen set on C: SSD (on E: HDD = 92 s/window), SDXL set moved to `E:/tiny-frankfurt-models` via `extra_model_paths.yaml`. Full Frankfurt (~500 squares, ~2700 windows): ~35 h GPU.
- T5F `dropped (Modal is 20× faster)` AI — Speed test: Qwen-Image-Edit Q2_K vs Q3_K_M on the T5C crops (s/tile + side-by-side for owner). deps: T5D
- T5G `dropped (Modal is 20× faster)` AI — Overlap test: smaller tile overlap on pilot, measure tile count saved + seam score, show owner. deps: T5D
- T5H `done (owner added card, spend limit $1)` H — Owner adds a card on Modal + spending limit (EUR 10); unblocks T5E. deps: -
- T5I `→ #4` AI — Train style LoRA on Modal (example pairs from best AI outputs; owner approves pairs first). deps: T5E, T5H
- T5J `→ #4` AI — Pilot AI map again with the LoRA; owner compares. deps: T5I
- T5K `→ #6` AI — Full-city run (data, render, Z4b, AI redraw on PC + Modal, stitch, tile). deps: T5J
- T5L `done` AI — Style `AIC` "AI-C: AI sharpness + Z4b colours": AI map's lines/detail recoloured with Z4b's colours (owner: AI too white, Z4b/G feel like Frankfurt). No new AI run. deps: T5D
  - `pipeline/05c_ai_recolour.py --district pilot` (config `ai_recolour`, ~26 s) -> `out/mosaic/pilot_AIC.tif` + `pilot_AIC2.tif` (a bit more vivid) -> `06_tile.py`; ports 8010 / 8011. Preview `out/qa/aic_preview_pilot.png` (Z4b | AI | AIC | AIC2, 2x nearest).
  - Method (picked from 3 on crops): AI image cut into flat-colour regions (quantized Oklab + pyvips labelregions); each region gets Z4b's median colour, AI's lightness detail on top; small regions (lines, windows) take neighbours' colour; AI water kept. Lab high-pass and guided filter gave colour smears + dark halos at the river.
  - Gotchas: Z4b's red bike lanes / odd patches show as red streaks on some streets; trees take Z4b's brighter greens.
- T5M `done` AI — Style `AIC3` "AI-C3: AIC2 + Z4b water": AIC2, but water in Z4b's colour; AI ripples kept as faint lightness (animation idea). deps: T5L
  - `05c_ai_recolour.py` variant flag `src_water` (config `ai_recolour.src_water`) -> `out/mosaic/pilot_AIC3.tif` -> tiles, port 8012. Preview `out/qa/aic3_preview_pilot.png` (Z4b | AIC2 | AIC3, 3 river spots).
  - Mask = 05b's OSM water alpha, applied as a colour shift (bank AA px keep their land part) + AI water outside it on Z4b water + AI's white rims (bridge piers) -> water. Water mean = Z4b (50,60,73), ripple std ~3.

## M6 Deploy — on hold (DECISIONS D9)
- T60 `→ #8` AI — `pipeline/08_deploy.py` (wrangler: R2 upload + Pages). deps: T52
- T61 `→ #9` AI — Run `wrangler login` + deploy. Owner only signs up / clicks "Allow" in the browser once. deps: T60
