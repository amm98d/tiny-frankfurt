# Decisions

## Owner decisions (2026-10-26)
| # | Topic | Decision |
|---|---|---|
| D1 | Coverage | Start small, scale **district by district**. Order chosen by agents (see PLAN). |
| D2 | Zoom depth | Same as tiny.london: ~0.35 m per pixel at max zoom (buildings + roof shapes clear, windows only a few px). |
| D3 | Style | **Modern** pixel art (clean, bright), not strict retro. **Day only** for v1. Night/seasons maybe later. |
| D4 | AI vs shader | Build the Blender pixel shader first. Then test AI redraw on 1–4 squares. Owner picks by looking at both. |
| D5 | Extras | None in v1. Plain zoomable map. |
| D6 | Repo | **Private** GitHub repo. Maybe public later. |
| D7 | Money | **Do not bring up money/monetization.** Pick models/tools purely by quality + €0 cost. License only matters if repo goes public (note it, don't block). |
| D8 | Updates | One-time snapshot. Keep pipeline re-runnable (free anyway), no automation work. |
| D9 | Deploy (2026-10-31) | **No deployments yet.** M6 (T60, T61) on hold until owner says go. Local viewer only. |

## Technical decisions (made by planner, change only with reason)
| # | Topic | Decision |
|---|---|---|
| T1 | 3D source | Hessen open data via gds.hessen.de API (see DATA_SOURCES): LoD2 = whole city-part ZIPs, picked by GML envelope vs bbox. DOP20 = only needed 1 km JPEGs, read out of the 880 MB ZIP with HTTP range requests (originals, no resampling; WCS = fallback). DGM1 skipped in v1 (flat ground). NOT Google 3D Tiles (ToS forbids). |
| T2 | CRS / grid | EPSG:25832 (UTM 32N). Square grid anchored at fixed origin; square ID `x{col}_y{row}`. |
| T3 | Camera | **Frozen (T22, 2026-10-31):** orthographic, yaw -15°, pitch **30°** (owner picked option B of 4 angle tests, `out/qa/angles/`), 0.342 m/px (700 m = 2048 px), 15% overlap. Every square renders an integer pixel window of one global image (`common.render_frame`), so neighbours match pixel-exactly. Checked: Blender projection = pipeline math to 0.01 px; pilot overlaps differ only by edge anti-aliasing (mean 0.5/255). 30° shows more facades (miniature-city feel); cost: towers hide more streets, scenes ~25% bigger. |
| T4 | Square size | ~700 m ground width → 2048 px output. 15% overlap on each side for seam blending. |
| T5 | Steps | Separate idempotent scripts, file-based handoff, no database. |
| T6 | Tiles | Deep Zoom (DZI), 256 px, WebP, made with `vips dzsave`. |
| T7 | Viewer | OpenSeadragon, static HTML, no backend. |
| T8 | Hosting | Cloudflare Pages (site) + R2 (tiles, Pages has 20k file limit). |
| T9 | Local AI | ComfyUI, driven via its HTTP API. Model chosen in M4 by test (SDXL+ControlNet vs FLUX Kontext Q4). |
| T10 | Repro | Fixed seeds; every square's render+style params saved as JSON next to its output. |
| T11 | Style pipeline (T30, 2026-10-31) | Blender only renders passes (multi-part EXR: albedo, diffuse light, normal, depth, surface-class AOV); the pixel-art look is made in Python (`shader_style.py`). Why: deterministic per pixel, tunable in seconds without re-render, same code for every square. Variants live in config `style.variants`, `style.active` is used by 03. |
| T12 | Trees (T32, 2026-11-01) | Stylized 3D trees from the Frankfurt **Baumkataster** CSV (dl-de/by-2.0, attribution needed; DATA_SOURCES) + DOP20 canopy blobs for private/courtyard trees (colour + texture per global 3.2 m JPEG block, config switch, on). Own surface class "tree" + own colours in `shader_style.class_palette`. Why: free, exact positions + crown/height; trees were the biggest "lifeless" gap. All tree variation seeded by tree id / global cell → seams stay tiny. |
| T13 | Facades (T33, 2026-11-01) | Wall colour per building from a config palette (hash of building id); windows procedural in `shader_style.py` (not Blender): world pos from the float32 depth pass, each window a fixed-size pixel rectangle on the global grid, drawn only if it fits on one wall face. Why: crisp pixel-art windows, tunable without re-render, identical in every square. Towers = glass bands; listed churches = sandstone, no windows. |
| T14 | Vivid colours (T34, 2026-11-01) | **Superseded by T15.** Was: active style = **F** (B + `shader_style.vivid_albedo`): ground split into water / lawn / street from the photo, each remapped to a fixed Oklab colour; photo tree tops on the ground painted over; water = config polygon zone (`water.zones`, hand-traced on DOP20) + photo test; roofs warmer, blue haze damped; new fixed palette `vivid`. B kept for comparison. Why: owner wanted vivid but clean; fixed numbers only, so seams stay tiny. |
| T15 | Style B (T35, 2026-11-01) | Owner compared B vs F as maps: **B wins**, F rejected (kept as `--style F` for reference, own EXRs in `out/render/F/`). B = `style.active`, default render path. Next: make B sharp + neat like tiny.london (T36–T39: OSM ground, roof, facade, street detail). |
| T16 | OSM ground (T36, 2026-11-01) | Visible ground in B = **OpenStreetMap** (ODbL, Overpass, 1 cached query per area), not the aerial photo (photo = mottled noise + baked shadows = the "smudge"). Drawn per square **in the render window's pixel grid** (ground z=0 is one affine map of the frozen camera), not as a 0.2 m world texture as first planned: a world texture is foreshortened 2x north-south and filtered by Blender, so 1-px lines/stripes would break up. Class ids from 02, colours + toon bands in `shader_style` (no palette snap, no speckle filter) → pixel-crisp, tunable with `03 --restyle`, identical in overlaps. Photo still used for roof colours + canopy blobs; faint photo hint = config switch, off (brings the smudge back). |
| T17 | Roof detail (T37, 2026-11-01) | Rooftop objects (hvac, stair housings, skylights, solar) are **3D boxes in Blender** (correct occlusion, shadows, outlines), seeded per building face. Roof surface detail is **2D in `shader_style.roof_detail`** from per-pixel normal + world pos (tile rows, ridges, rims, pitched skylights), drawn last outside the palette. Roof colour = photo median pulled to a few material looks (config `roofs.looks`). Why: real geometry where it sticks out, crisp seam-safe pixels where it is paint. |
| T18 | Facade detail (T38, 2026-11-01) | Walls are drawn **2D in `shader_style.facade_detail`** (like roofs, outside the palette) from world pos + per-building **style** (config `facades.styles`) and **seed**, passed from Blender as value AOVs `fk`/`fs`. Style = manual override (OSM name or point) > tower > class from **OSM building tags** (church, historic, residential, office, bridge; second cached Overpass query) > plain. Landmarks are templates, not hand-made models: Fachwerk (Römerberg, Neue Altstadt), Römer, church windows (Dom, Paulskirche, ...), Steg lattice, tower glass. Why: crisp pixel detail, seam-safe, tunable without re-render; OSM tags find churches/historic buildings automatically for new districts. |
