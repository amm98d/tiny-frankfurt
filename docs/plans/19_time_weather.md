# #19 Time mode + weather — plan (for owner OK)

Mockup sheets (centre, 4 looks each; top = default zoom, bottom = zoomed 2x):
`out/qa/time_weather/{night,sun,rain,snow}.png` — made by `pipeline/qa_time_weather.py` (numpy relights of the live
AIC3roads5 mosaic + render AOVs; config `qa.time_weather`). Cheap fakes: the real thing runs in the GL shader.

## The one idea behind all phases: a "light data" tile set
Today every light look (sun2, sunset states) is a big pre-baked full-map PNG overlay. That does not scale to many
times of day x weather x 584 squares, and it already hit the GPU limit once (T31).

New: **one extra tile set** next to the colour tiles, same DZI grid, same tile manager (same level, LRU, culling):
- R,G = surface normal (2 bytes, octahedral) — from the render AOV `n` (we have it for every square).
- B = class: ground / street / walkway / green / water / roof / wall / tree + "window" bit + 3-bit random seed
  (from AOV `mat`, `roadcls`, tree green test, window detection on the AI art).
- A = baked sun share `s` (where the art already has sun / shade).

The map's tile shader reads colour + light data and computes the look from a few numbers (sun direction + colour,
moon, night amount, wet, snow, lights). **No extra canvas, no CSS filter, no new full-screen images.** Any time of day
is just new uniforms → smooth, no downloads per state. Mips of the window bit = "how many lit windows here", which gives
the far-zoom glow for free.

Pipeline: new `pipeline/19_aux.py` (per square / district, idempotent, `--district`, numbers in config) →
`06_tile` for `<d>_aux` (lossless WebP). Uses only data every square already has (render EXR, roadcls, AIC3 art).

## Phases

| # | Phase | Visitor sees | Effort | Per frame (DPR 2) | GPU memory |
|---|---|---|---|---|---|
| 1 | Night + lights | Moonlit blue city, lit windows, street lamps, blinking mast lights; far-zoom glow so it reads at default zoom | M (aux tiles + shader = the base for all) | +1 texture read + ~30 ops per px in the tile shader: ~0.3 ms desktop, ~1–2 ms phone | aux tile cache = own cap, e.g. 64 MB Retina (on screen ~40 MB) |
| 2 | Sun cycle | Sunrise → day → golden hour → blue hour → night, follows real Frankfurt time | S–M (only uniforms + timeline; reuses sunset.js clock) | same as 1 | 0 new (sunset shadow PNGs ~could go away) |
| 3 | Rain | Grey, less colour, dark wet streets with sky sheen, puddles, falling rain; at night lamp reflections | M | + rain streaks in one screen pass ~0.3 ms, but map redraws at ~15 fps while raining | 0 new |
| 4 | Snow | White flat roofs + parks, bare grey trees, slushy roads, flakes; snowy night = cosiest look | S–M (after 1 + 3) | as 3 | 0 new |

### 1 Night + tower lights
- **Sees:** sheet `night.png`. A = moon only, B + windows, C + street lamps, **D = C + far-zoom glow (pick)**.
  At default zoom only D reads (A–C look like "dark map"); zoomed in B–D all look good.
- **Made from:** normals (moon relight, cool), `s` (flatten the baked afternoon sun), window px = wall px darker than
  their wall (works on the AI art itself, so lights sit on the drawn windows), lit share per storey x bay, lamps =
  seeded points on footpath px next to roads (or OSM `highway=street_lamp` where mapped), mast lights exist (towers.js).
- **Drawn:** tile shader night term; window/lamp glow from aux mips x zoom gain (as life's game scale, T22); masts as now.
- **Risk:** AI art is 0–3 px off the render → light edges may halo (fix: same grow/shrink as 15_light). Lamp layout
  is a guess where OSM has none.

### 2 Sun cycle
- **Sees:** sheet `sun.png`: A sunrise (sun from east), B midday, C golden hour (= today's `?sunset=1`), D blue hour.
- **Made from:** same aux data; sun direction from the NOAA formula (already in sunset.js); timeline from sunrise to
  night in config.
- **Big catch:** shadows are **painted into the AI art from the WSW (240°)**. A sun from the east (A) lights the wrong
  walls next to west-side shadows — it looks off zoomed in. So: keep the sun between ~200° and 260° all day (only height
  and colour change), real morning = soft pink/gold without a new direction. Longer shadows only at sunset (the 3 states
  we have).
- **Risk:** midday looks the same as now (fine: it is the normal map).

### 3 Rain
- **Sees:** sheet `rain.png`: A drizzle, B steady, C downpour, D rain at night. At default zoom you notice it by the grey
  tone + streaks; puddles/sheen only zoomed in.
- **Made from:** aux class (street / walkway / water), seeded puddle cells.
- **Drawn:** shader wet term; drops = procedural streaks in one screen-space pass (no sprites, no canvas).
- **Cost:** constant animation → map redraws ~15 fps while it rains (adaptive quality can drop drops first).

### 4 Snow
- **Sees:** sheet `snow.png`: A dusting, B full snow, C snowfall, D snowy night.
- **Made from:** roof flatness from normal z (the "roof mask"), green + tree class, trees go bare grey.
- **Drawn:** shader snow term + flakes in the rain pass.
- **Risk:** snow on facade-AI details (balconies) can't be placed; steep roofs stay dark (looks right).

## Auto mode vs toggle
- **Time:** auto from the visitor's clock in Frankfurt time (sun + moon from small formulas, no API, nothing sent).
  Toggle button plays the day in ~60 s (as the sunset toggle does today).
- **Weather:** start with a toggle only. Auto later from **Bright Sky** (DWD open data, free, no key) or Open-Meteo.
  Privacy: a browser call shows each visitor's IP to that service → better one tiny Cloudflare Pages Function that
  fetches Frankfurt weather every 15–30 min and caches it (visitors only talk to our site). That is new infra →
  owner decides.

## Scaling to all 584 squares (#24)
`19_aux` runs per square from data each square already has; tiles grow by roughly the colour tile count (lossless,
mostly flat → small). R2 hosting (T24). Runtime cost depends only on what is on screen (T30). No per-state PNGs.

## GPU memory (T31: 400 MB)
Colour tiles on screen at DPR 2 ≈ 40 MB, aux the same. Aux gets its own LRU cap (e.g. 64 MB Retina, 96 MB desktop).
The old full-map light PNGs (`sun_*`, `ss_*`) are replaced, which frees more than aux costs. `qa_perf` gpu check stays the guard;
measure live before building.

## Recommendation
**Phase 1 (night + lights) first, look D.** Why: (1) it builds the aux tile set every other phase reuses; (2) biggest
change at default zoom; (3) in Frankfurt winter it is dark from ~16:30, so auto mode shows night to many visitors;
(4) no baked-shadow problem (the moon is soft). Phase 2 next (cheap after 1), then snow (Christmas), then rain.

## Owner decisions needed
1. OK to start Phase 1 with look D?
2. Sun cycle: OK to keep the sun in the west-ish range (no true east sunrise)?
3. Weather auto later via a Pages Function proxy, or toggle only?
