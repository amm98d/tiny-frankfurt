# How to make a "tiny <city>" map (any city)

A zoomable isometric pixel-art map of a real city, like https://tiny.london, https://isometric.nyc
and our tiny.frankfurt. This is the general recipe, learned while building Frankfurt.

## 1. The idea in one line
Real 3D city data → render from a fixed tilted camera, square by square → make it look like
pixel art (shader and/or AI) → glue squares into one huge image → cut into zoom tiles → static web viewer.

## 2. Pick the city's data first (decides everything)
Search for each item; write down URL, license, CRS, file format.

| Need | What to look for | Frankfurt used |
|---|---|---|
| Buildings 3D | Government **LoD2 / CityGML** ("3D-Gebäudemodelle", "3D city model"), else OSM building heights | Hessen LoD2 (free) |
| Aerial photo | Government orthophoto (DOP, 10–20 cm/px) | Hessen DOP20 |
| Ground (roads, water, parks) | **OpenStreetMap** via Overpass (works everywhere) | OSM |
| Trees | City tree cadastre ("Baumkataster", "street trees open data") | Frankfurt CSV |
| Real colours (optional) | Google Photorealistic 3D Tiles (API key; **read the ToS** before using for a public map) | used for colours |

Tips:
- Germany/NL/Nordics/many US cities have free LoD2. If none: OSM buildings + `height`/`building:levels`.
- Use the local metric CRS (UTM zone of the city), not lat/lon.
- Note every license now; add credits in the viewer ("© OpenStreetMap contributors" etc.).

## 3. No 3D data for the city? (e.g. Rawalpindi)
Still doable. Build simple boxes and let the AI redraw add the detail.

- **Skip photogrammetry**: needs thousands of overlapping drone/oblique photos. Drones need permits
  (and some areas are military, e.g. in Rawalpindi); stereo satellite images cost money.
- **Check Google Earth first**: if the city shows real 3D buildings, Google 3D Tiles exist = best option (mind the ToS).
- **Building outlines** (free):
  - **Microsoft Global ML Building Footprints** – covers Pakistan (checked 2026-11: ~451k outlines in the
    Rawalpindi tile), but **no heights** there. Index: `minedbuildings.z5.web.core.windows.net/global-buildings/dataset-links.csv`.
  - OpenStreetMap buildings.
  - Google Open Buildings – does **not** cover Pakistan (fine for India, Bangladesh, Africa, …).
- **Heights** (pick what exists, best first):
  1. OSM `height` / `building:levels` (often sparse).
  2. **GHSL built-up height** (EU, free, worldwide, average height per 100 m cell) → area-wise heights.
  3. Guess per area (e.g. 2–4 floors × 3 m), hand-set heights for landmarks.
- **3D** = extrude each outline to its height → boxes with flat roofs (fits flat-roof cities well).
  Add a little seeded height variation so blocks don't look like one slab.
- **Detail** (windows, water tanks, signs, clutter) comes from the AI redraw step on top of the boxes.
- **Ground** = OSM as usual. Expect less accuracy than with real 3D data; at pixel-art scale it's fine.

## 4. Decide these early, then freeze them
- **Grid**: fixed origin SW of the city, square size ~700 m, square ID `x{col}_y{row}`.
- **Scale**: ~0.35 m per pixel at max zoom (700 m → 2048 px).
- **Camera**: orthographic, fixed yaw + pitch (we use yaw -15°, pitch 30°). Test 3–4 angles on one
  square and pick by eye. **Changing it later = re-render everything.**
- **Overlap**: 15% per side, so neighbours can be blended.
- Key trick: all squares are windows of **one global image** (same camera math) → neighbours line up
  pixel-exactly, no warping.

## 5. Pipeline (one small script per step)
Each step reads from disk, writes to disk, skips work already done, takes `--district` / `--tiles`.

1. `check_env` – Python 3.11+, Blender, pyvips, git, GPU.
2. `fetch_data` – download only what the bbox needs; cache raw files.
3. `prepare_scene` – CityGML → mesh, OSM → ground classes, trees, street objects.
4. `render` – Blender headless (`blender -b -P`), output passes (colour, light, normal, depth, class).
5. `style` – pixel-art look in Python/numpy from those passes (fast to tweak, no re-render).
6. `ai_redraw` (optional) – image-edit model redraws overlapping windows of the stitched mosaic.
7. `stitch` – paste squares on the global canvas, feather the overlaps.
8. `tile` – `vips dzsave` → Deep Zoom tiles (256 px, WebP).
9. `serve` / `deploy` – static page (own WebGL2 viewer, `web/map.js`); host on Cloudflare Pages + R2 (free tier).
10. `life` (optional) – animated cars, trams, boats, people as a canvas overlay from OSM paths.

All tunable numbers in one `config/project.yaml`. Fixed seeds everywhere.

## 6. Making it look good (the hard part)
- Start with a **2×2 pilot** around the most famous spot. Do everything on the pilot first.
- Make 3–4 style variants side by side, pick by eye. Judge at the **default zoom first** –
  if a detail is invisible at a glance, it does not matter.
- What worked for us:
  - Ground from **OSM drawn crisp in pixel space**, not the aerial photo (photo = smudge).
  - Outlines from depth/normal edges, small fixed palette, toon light bands.
  - Windows, roof tiles, facade patterns drawn procedurally from world position (seam-safe).
  - Real colours sampled from Google 3D Tiles, then cleaned.
  - **AI redraw** (Qwen-Image-Edit via ComfyUI) for the final illustrated look, then put the
    original colours back on top (AI alone was too white).
  - Tiny details (lamps, benches, signs, rails) stamped **after** the AI – AI drops thin lines.
- Seams: deterministic styles = no seams. AI = run windows in a **checkerboard** (draw half,
  then the rest using drawn neighbours as fixed context). Measure overlap diff; fix the worst.

## 7. Hardware + cost
- Works on a gaming PC (we have RTX 5060 8 GB, 16 GB RAM). Use pyvips for big images (never load a full mosaic in RAM).
- AI redraw locally is slow; a rented cloud GPU (Modal) was ~20× faster, cents per small area.
- Data, tools, hosting can all be €0. Set hard spending caps on any paid API.

## 8. Order of work
1. Data sources + licenses for the city.
2. Pilot 2×2: fetch → render → freeze camera.
3. Style tests on 1 square → pick look → pilot map in local viewer.
4. Fix details/seams on the pilot until happy.
5. Scale district by district (centre first), check seams per district.
6. Deploy, add extras (labels, transit lines, minimap, street life).
