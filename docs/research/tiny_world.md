# tiny-world maps: how they were made

Source list: [PennyroyalTea/tiny-world maps.json](https://github.com/PennyroyalTea/tiny-world/blob/main/maps.json) (30 maps, read 2026-11-01).
"?" = not stated anywhere I could find. X posts mostly say nothing technical.

## Table

| City (map) | Data | How drawn (AI model) | Seams / tiling | Viewer | Cost / notes | Write-up |
|---|---|---|---|---|---|---|
| London ([tiny.london](https://tiny.london/)) | Google 3D Tiles, three.js + Playwright, 0.293 m/px, 45° tilt, 15° turn | Qwen-Image-2.1-Turbo LoRA (ai-toolkit, rank 32, 8k steps, 3h50 on 1 H100). 6,326 pairs, targets drawn by Gemini 3 Pro Image (7,277 calls), auto-checked vs render + OSM water, no hand labels | **One shared latent** for the whole city (MultiDiffusion): 1024 px windows, 768 stride, tent-weight average, shifted grid on odd steps, finished pixels pinned (RePaint); 125 blocks in 4 parity phases | OpenSeadragon, WebP DZI on Cloudflare R2, immutable versioned folders | ~70 H100-h total, 31 h final run | [tiny.london/how](https://tiny.london/how/) |
| New York ([isometric.nyc](https://isometric.nyc/)) | Google 3D Tiles (tried NYC LoD2 CityGML first, dropped) | Qwen-Image-Edit fine-tune on oxen.ai, ~40 pairs, ~4 h, ~$12. Nano Banana alone = "50/50" | 512 px quadrants; infill: new 2x2 block generated next to finished ones (masked training pairs) | OpenSeadragon (React) | Lambda H100 <$3/h; lots of manual water/tree fixes | [cannoneyed.com](https://cannoneyed.com/projects/isometric-nyc), [GitHub](https://github.com/cannoneyed/isometric-nyc) |
| **Berlin ([pixelberlin.com](https://pixelberlin.com/))** | Google 3D Tiles | Qwen-Image-Edit LoRA (fal.ai) + 4-step speed LoRA | 76 blocks of 12x12 tiles, overlapping 1024 px windows blended each step, 4 checkerboard rounds, neighbours' edges fixed | OpenSeadragon | **~$100 total** | [pixelberlin.com/how](https://pixelberlin.com/how) (see below) |
| Istanbul ([isometricistanbul.com](https://isometricistanbul.com/)) | City 3D model "3B İstanbul" + Google imagery + OSM | Qwen ("tiny.london method"); training targets by GPT Image 2.5 | ? | ? | ? | page credits only |
| Warsaw ([warsaw-izo](https://bedirhanyildirim.com/warsaw-izo/)) | GUGiK LoD2 (131,686 bldgs), 1 m LiDAR terrain, orthophoto, 1.93 M GUGiK 3D trees, OSM | **No image AI.** three.js live in browser: half resolution, limited palette, outlines at depth jumps, pixel-snapped. Roof colour sampled from orthophoto. 380 churches templated, ~240 landmarks hand-modelled from photos | none needed (live 3D); 1 km chunks, Brotli binary | three.js | €0 GPU; Claude Code, up to 8 parallel agents | [blog](https://bedirhanyildirim.com/pixel-art-map-of-warsaw/) |
| Seoul ([HypeSeoul](https://hypeseoul.xyz/)) | Own three.js 3D from OSM + Overture + building register (floors) + terrain | **FLUX.2 klein 4B LoRA, 33 pairs**, 6,394 tiles; landmarks/bridges repainted one by one | ? | ? | live subway, day/night | [about](https://hypeseoul.xyz/about/en/), [HN](https://news.ycombinator.com/item?id=50257143) |
| Goiânia ([tinygyn](https://tinygyn.com/)) | City 3D model (2013) + 2026 imagery | OpenAI Codex image calls per tile; editor with notes/photos/feather | feather 64–128 px | ? | WIP | page UI only |
| Rio ([tinyrj](https://tinyrj.com/)) | City 3D model | same tool as Goiânia (Codex) | ? | ? | WIP | page UI only |
| Stockholm ([tinysthlm](https://tinysthlm.com/)) | Google 3D Tiles, one fixed camera | Qwen-Image 2.1 + **tiny.london LoRA** (reused); inner city by gpt-image-2.5 | isometric-nyc method | OpenSeadragon | live SL trains/buses/boats (Trafiklab) | page "About & credits" |
| Detroit ([tinydetroit](https://tinydetroit.com/)) | ? | Qwen LoRA (per maps.json) | ? | ? | ? | none |
| Bengaluru ([tiny.blr](https://blrmini.vercel.app/)) | Google 3D Tiles **via Cesium ion free account** | not drawn yet (stage 1 = renders) | pixel-aligned shots (tiny.london style) | DZI 512 px WebP, URL hash `#lat,lon,scale`, harmonic-field clouds, metro layer | WIP | [GitHub](https://github.com/Rithvik1709/blr_mini) |
| Buenos Aires ([SimCABA](https://caba.nicolaspoore.com/)) | ? | "12,000+ generated images", model ? | ? | ? | ? | none found |
| Neuquén ([pixis](https://neuquen.melendez.com.ar/)) | ? | ? | ? | flight game | ? | none found |
| João Pessoa ([earthToPixels](https://www.earthtopixels.com/joao-pessoa)) | aerial map tiles | fine-tuned open Qwen, trained on hand-made pixel cities | neighbour continuity in pipeline | deep zoom | "compute is expensive" | [HN](https://news.ycombinator.com/item?id=49674973) |
| San Francisco ([Isopolis](https://sf.isopolis.city/)) | Google 3D Tiles, three.js, 22.5° az / 30° el | Qwen-Image-Edit-2511 LoRA r16, **101 pairs** (Nano Banana targets, $4) x15 context patterns = 1,515 samples; Modal H100, 2k steps, $10–15/run | sliding 1024 window, half step, seam planner (67 waves); water stamped | custom canvas | colour: mean-std normalise with water/veg masked | [dev page](https://sf.isopolis.city/dev.html), [HN](https://news.ycombinator.com/item?id=49149966) |
| SF North Beach ([demo](https://justinchavez.github.io/sf-isometric-demo/)) | 3D city views | ? (testing Krea 2, Turbo/Lightning LoRA) | 99 quadrants | custom | 80 tiles | [GitHub](https://github.com/JustinChavez/sf-isometric-demo) |
| León ([SimLeón](https://enrique-am.github.io/simleon/)) | Google 3D Tiles via CesiumJS + Playwright | **Nano Banana Pro** per 700 m square + Gemini Flash judge + SSIM; detect.py finds bad boxes, refine.py redraws only that box | k-means **256-colour palette** over all tiles | OpenSeadragon | ~$0.27–0.54/square; 15 squares $5.75 | [GitHub](https://github.com/enrique-am/simleon) |
| Mexico City ([CDMX](https://cdmxisometrico.com/)) | OSM only | **No AI.** In-browser "baker" with fixed rules (roof colours, pitched roofs, default heights); cars, trees, boats placed by rules | one huge drawing cut to zoom tiles | ? | 20k-file hosting limit | [how-it-is-drawn](https://cdmxisometrico.com/en/how-it-is-drawn) |
| Vancouver ([tinyvancouver](https://tinyvancouver.com/)) | Google Earth, "one real 3D source view" | ? | ? | ? | WIP | none |
| Tashkent ([tinytashkent](https://tinytashkent.uz/)) | OSM (+heights/roofs where known) | ? (missing facades/trees/colours "artistically interpreted") | ? | ? | ? | none |
| Rotterdam ([010](https://010.jjpcodes.com/)) | City 3D Tiles/glTF, BGT/BRT, PDOK | **No AI.** Live ortho WebGL, sunlight, illustrative night windows, instanced trees | live | own | MIT code | [GitHub](https://github.com/joshp123/010) |
| Abidjan ([miniature](https://abidjan.opriel.com/)) | OSM + Google imagery, heights from GHSL | Codex (OpenAI) redraw of own render | ? | ? | ? | page credits |
| Málaga ([isometric-malaga](https://isometric-malaga.pages.dev/)) | ? | Grok bot, "almost fully automated" | ? | OpenSeadragon | 2.4 gigapixels | [X](https://x.com/XiangminF/status/2114285880932274488) |
| Amsterdam ([sezlab](https://sezlab.dev/amsterdam/)) | 3DBAG heights + OSM | centre (163 tiles) by **Grok Imagine** from renders; rest = pixelised 3D; landmarks from Wikimedia photos | ? | own | WIP | page text |
| Warsaw ([Tiny Warsaw](https://tinywarsaw.app/)) | OSM + GUGiK + city tree map | **No AI.** Low-poly 3D, hand-modelled landmarks | live | own 3D | flights, multiplayer | [X](https://x.com/OrestesGaolin/status/2114423799382679687) |
| London ([London, drawn](https://sheets.works/data-viz/london)) | Google 3D | AI, model ? (paywalled); 441 squares of 700 m, 61 redrawn twice, 840 joins measured, "2 days in Photoshop" | ? | ? | ? | paywalled |
| Juiz de Fora ([JF em Pixels](https://jfpx.pages.dev/)) | OSM, Overture, Google Open Buildings 2.5D, Copernicus DEM | ? (no AI credit) | ? | ? | ? | none |
| Belgrade ([tinybelgrade](https://tinybelgrade.com/)) | Google 3D Tiles, 714 overlapping tiles | "an AI image model" (?); each checked by eye, colour-matched to neighbours | colour-match + stitch | ? | ? | page "How it was made" |
| Prague ([tinyprague](https://tinyprague.com/)) | IPR Praha 3D model (real roofs), terrain, OSM | **No AI.** three.js live, vector or pixel mode, day/night, trams | live | three.js | open data only | page About |

Pattern: ~2/3 use Google 3D Tiles + a Qwen LoRA (Isopolis says openly it breaks Google ToS). The open-data ones (Warsaw, Prague, Rotterdam, CDMX, Tiny Warsaw) use no image AI and are rule-based, like ours.

## Berlin deep-dive ([pixelberlin.com/how](https://pixelberlin.com/how))

Author Rupert Hoffschmidt-McDonnell ([rupert.xyz](https://rupert.xyz/)). Muted grey "hand-drawn illustration" look, warm greys, soft greens.

1. **Render**: a Mac script loads Google Photorealistic 3D Tiles in a headless browser and shoots tile by tile. 300 m per image (~30 cm/px), camera 45° down, 15° from north, orthographic. Blurry (low-LOD) shots are auto-detected by measuring fine detail and retaken in a fresh page.
2. **Style model**: Qwen-Image-Edit + a LoRA trained on fal.ai on pairs "3D render → same view as grey hand-drawn illustration". Pair count, steps, how targets were made: not stated (target creation was paid on fal.ai, so likely AI-made). A second LoRA cuts ~40 steps to 4 (~10x faster).
3. **Seams**: city = 76 blocks of 12x12 tiles. Each block drawn as one big picture with overlapping 1024 px windows blended at every denoise step. Blocks done in 4 checkerboard rounds; each block keeps neighbours' finished edges fixed → no seams.
4. **Colour fix**: the LoRA washes out green. A step copies a soft green back from the 3D render; a final grade warms the greys.
5. **Water fix**: the model invented buildings/horizons on big lakes. An automatic pass found those tiles and redrew them with a "calm open water" prompt.
6. **Compute**: up to 4 rented A100 80 GB on Vast.ai; ~33 min per block; whole city < 1 day, ~50 GPU-h.
7. **Output / viewer**: 7,374 tiles of 1024 px (7.7 gigapixels) → ~10,000-file DZI in OpenSeadragon. Clipped to the city border. In-browser search over 375,519 OSM addresses + ~15k streets/places.
8. **Cost**: ~$58 GPU + ~$40 training/pairs = **~$100**. Code written by Claude Opus 5.5.

For us: the look (muted greys + soft green + warm grade) is a palette choice we can copy in the shader, no AI. The seam method and colour-restore step only matter on an AI route. A 20B Qwen does not fit our 8 GB GPU; Berlin needed rented A100s.

## Ideas for tiny-frankfurt (ranked)

1. **"Berlin-muted" palette variant** in the shader: warm desaturated greys for walls/roofs, one soft green for trees/grass, blue-grey water, warm final grade. No AI, deterministic. Show next to B. Effort S (palette + grade in config). → style / T3A.
2. **Roof colour per building from DOP20** (Warsaw does this): median DOP20 colour inside each LoD2 roof polygon, snapped to the palette. We already have DOP20. Effort S–M. → T37.
3. **Landmark overrides** (Warsaw ~240 hand-made, Amsterdam/Seoul repaint one by one, SimLeón box redraw): short list (Römer, Dom, Paulskirche, Alte Oper, Messeturm, Eiserner Steg) with hand-tuned Blender props or a hand-touched sprite pasted over the tile; plus a church template from OSM `building=church`. Effort M. → T38.
4. **Real-position street furniture**: Warsaw uses 46,873 real lamp positions + rule-placed parked cars; CDMX places cars/trees by rules and says so. OSM lamps/benches/fountains where mapped, seeded rules elsewhere. Effort M. → T39.
5. **Timetable trams/U-Bahn/S-Bahn** (Warsaw, Stockholm, Seoul, Prague): open German GTFS (RMV/DELFI) interpolated along OSM tracks, drawn on a canvas over OpenSeadragon. Effort M–L. → T54.
6. **Night mode / lit windows** (Rotterdam, Prague, Seoul): second render pass with our procedural windows emissive + dark grade; viewer swaps pyramids. Effort M. → T54 (or new task).
7. **Local AI route, only if needed: FLUX.2 klein 4B LoRA** (HypeSeoul: 33 pairs, from OSM 3D, no Google). 4B might train/run on 8 GB with quantisation (untested). Inputs = our Blender renders; targets = best shader tiles touched up by hand (no paid teacher model). Seams: tiny.london/Berlin shared-latent windows + pinned neighbours; auto-check vs OSM water. Effort L, uncertain. → M4.
8. **QA helpers** (SimLeón, tiny.london): seam-ratio number on the stitched map; "report a bad box" mode in the viewer → queue file for re-render. Effort S–M. → T5x viewer.
9. **Viewer polish** (Berlin, tiny.london, blr): in-browser OSM address search, view state in URL hash, versioned immutable tile folders, clouds outside the city border. Effort S each. → T5x.
10. **Google 3D Tiles fallback**: those who used it either break ToS or go via Cesium ion's free account (blr_mini). Berlin shows a full city for ~$100 rented GPU, but that is paid and not open data → stays parked unless owner decides. → Google fallback.
