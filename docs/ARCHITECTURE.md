# Architecture

## Pipeline
```
01_fetch_data      Hessen LoD2 (CityGML) + DOP20 (JPEG) for a bbox,        → data/raw/
                   Frankfurt tree cadastre CSV (whole city), OSM via Overpass (ground + buildings + street, 1 query each/area)
02_prepare_scene   CityGML → mesh (OBJ), ortho → ground texture,           → data/scene/
                   trees.json (cadastre + photo canopy blobs),
                   ground_osm.png (OSM ground class ids in the render window, T36),
                   facade_styles.json (building id -> facade style from OSM tags + overrides, T38),
                   street.json (cars, lamps, benches, shelters, parasols, boats, ... from OSM + seeded rules, T39)
03_render          Blender headless, ortho camera → passes EXR, then        → out/render/{id}.exr + .png
                   shader_style.py (numpy) makes the pixel look from it
                   --style X: variant X → out/styled/X/{id}.png (variant `blender:` key = own EXRs in out/render/X/)
04_style           A: shader already in 03 (pass-through)                  → out/styled/{id}.png
                   B: ComfyUI img2img via API, fixed seed
05_stitch          place squares on global canvas, feather-blend overlaps,  → out/mosaic/{district}_{style}.tif
                   crop to largest fully covered rectangle
06_tile            vips dzsave → DZI pyramid, WebP                         → out/tiles/{district}_{style}/
07_serve           local server: web/ (own WebGL2 viewer web/map.js, T29) + tiles, 1 port/style → http://127.0.0.1:8001 …
08_deploy          --images: out/ → R2 + config/published.json (PC); --publish: web + manifest → Pages (CI)
24_edge            map edge outline: city outline traced from the city pyramid → out/tiles/city_ui/edge.json (web/edge.js draws the line)
25_city_history     #30 history of every area merged into one city layer → out/tiles/city_history/ (web/history.js)
20_sunset          #19 sunset look: --mosaic per district → out/sunset/{d}_sunset.tif; 20_city --look sunset → out/tiles/city_sunset/
09_life            OSM roads/trams/paths/river → paths in mosaic px + occlusion mask → out/tiles/{district}_life/ (viewer animates it, #9)
qa_style_variants  all style variants on one square, side by side           → out/qa/style_variants.html
qa_contact_sheet   grid of squares + seam crops for human/vision review    → out/qa/
qa_before_after    before/after phone page (--page <key> in qa.before_after) → out/qa/<page>.html
qa_comfy_smoke     start ComfyUI headless, 1 SDXL txt2img via API          → out/qa/comfy_smoke.png
```

## Folders
```
config/project.yaml   all numbers: origin, square size, overlap, camera, districts bboxes, style params
pipeline/             NN_*.py scripts (+ blender/ for bpy scripts run via `blender -b -P`)
comfy/                ComfyUI workflow JSONs (API format)
web/                  viewer
data/  out/           gitignored
```

## Grid
- Origin: fixed EPSG:25832 point SW of Frankfurt (set in config, never change after M2).
- Square `x{c}_y{r}` covers ground `[origin + c*S, origin + (c+1)*S]`, S ≈ 700 m.
- Ortho camera = one linear map world → ONE global image (`common.render_frame`). Each square's
  render is an integer pixel window `[x0, y0, w, h]` in that image, centred on the square's projected
  centre (+15% overlap). Neighbours overlap pixel-exactly → stitch = paste + feather, no warping.
- Because of yaw, ground squares become parallelograms in the image: windows are 3124×1870 px and
  the mosaic has stair-step edges (crop in 05).
- Scene extent per square = ground seen by its window, incl. buildings up to `max_building_height_m`
  leaning in from the south. 01 and 02 both use this extent.
- A district = list of square IDs (from bbox in config).

## Seams (main risk)
- Render each square with 15% overlap margin.
- Shader path: deterministic (fixed palette, pixel blocks on the global grid, ground JPEG crop on a
  global 16 px grid) → seams almost invisible, just crop. Pilot overlap: mean diff 0.14/255.
- AI path: generate with overlap, feather-blend in 05. Optionally inpaint seam strip with neighbours as context.
- `qa_contact_sheet` scores seams (pixel diff across border) and lists worst N for re-roll.

## Hardware limits
- ComfyUI runs from `tools.start_comfy` (embedded Python, `--listen 127.0.0.1`, port in config `comfy.port`), stopped after each job.
- 8 GB VRAM: SDXL fine; FLUX Kontext only as GGUF Q4 with offload (slow). Never run Blender GPU render and ComfyUI at the same time.
- 16 GB RAM: never load a full mosaic into numpy; use pyvips (streaming).
