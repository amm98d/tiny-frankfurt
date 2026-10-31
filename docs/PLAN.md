# Plan — milestones

Each milestone ends at a **checkpoint**: owner looks at the result. Start a fresh thread for the next milestone.

## M0 Setup (~1 h)
Repo skeleton, `config/project.yaml`, `.gitignore`, install check script (Python, Blender, vips, git).
✅ `python pipeline/00_check_env.py` prints all green.

## M1 Data (~half day)
Find exact Hessen download sources for LoD2 + DOP20 (verify license, write it in DECISIONS). Fetch for **pilot area: 2×2 squares around Römer/Paulskirche**.
✅ Files in `data/raw/`, opened once, look right.

## M2 Render (~1 day)  — checkpoint: camera frozen
CityGML → mesh, Blender headless scene, ortho camera, render pilot 2×2.
✅ 4 renders line up when placed side by side. Camera params frozen in config.

## M3 Shader style (~1 day) — checkpoint: owner picks look
Modern pixel-art look in Blender (toon shading, limited palette, pixelate, outline). Make 3–5 variants on 1 square.
✅ Owner picked one. Pilot 2×2 rendered in it.

## M4 AI style test (~1 day) — checkpoint: owner picks shader vs AI
ComfyUI install, SDXL+ControlNet workflow (and FLUX Kontext Q4 if time). Run on same pilot square.
✅ Side-by-side page: shader vs AI. Owner decides (D4).
Fallback if off-the-shelf AI looks weak: fine-tune an image-edit model (e.g. Qwen-Image-Edit, local) on ~40 render → pixel-art pairs, like isometric.nyc. Not planned yet (owner OK'd, 2026-10-31).

## M5 Stitch + tile + viewer (~1 day)
05–07 on the pilot. Local viewer works.
✅ Can zoom/pan pilot in browser locally, no visible seams at normal zoom.

## M6 Deploy pilot (~1 h, owner logs in to Cloudflare once)
✅ Public URL on `*.pages.dev`.

## M7+ Scale district by district
Order: Altstadt/Innenstadt → Bahnhofsviertel → Westend-Süd → Sachsenhausen-Nord → Nordend/Bornheim/Ostend → Gallus/Europaviertel → rest.
Per district: fetch → render → style → QA sheet → re-roll worst → stitch → tile → deploy.
✅ District visible online, QA sheet reviewed.
