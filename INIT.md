# tiny.frankfurt — START HERE

Isometric pixel-art map of Frankfurt, like https://tiny.london (which follows https://isometric.nyc).
Weekend hobby project. **Goal: fun, €0, no maintenance promise.**

## Read in this order
1. `AGENTS.md` — rules every agent follows
2. `docs/DECISIONS.md` — what the owner already decided (do not re-ask)
3. `docs/ARCHITECTURE.md` — pipeline, grid, formats, folders
4. `docs/PLAN.md` — milestones + acceptance criteria
5. `TASKS.md` — the task board. Pick the first `todo` task you are allowed to do.

## Setup
All Python runs in `.venv` (never main Python):
```
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
.venv/Scripts/python pipeline/00_check_env.py
```
Blender: portable zip in `%LOCALAPPDATA%/Programs/Blender Foundation/Blender 5.2/` (no admin needed).
ComfyUI (M4): portable 7z (`ComfyUI_windows_portable_nvidia.7z`, GitHub Comfy-Org/ComfyUI releases) extracted with
standalone `7zr.exe` to `%LOCALAPPDATA%/Programs/ComfyUI/ComfyUI_windows_portable/` (no admin). Models: see `comfy:` in
`config/project.yaml` (HF download URLs in the T40 note). Test: `.venv/Scripts/python pipeline/qa_comfy_smoke.py`.

## One-line pipeline
Hessen open 3D buildings (LoD2) + aerial photos → Blender headless isometric render per square
→ pixel-art style (shader first, optional local AI redraw) → stitch + seam blend → Deep Zoom tiles
→ own one-canvas WebGL2 viewer (`web/map.js`, DECISIONS T29) on Cloudflare Pages + R2.

## Machine
Windows 11, RTX 5060 8 GB VRAM, 16 GB RAM. All GPU work runs locally.

## History
Planning chat (reasoning behind all decisions): [planning thread](t3-thread://v1/97364dd9-d058-4d2e-9400-e6617126ed99)
