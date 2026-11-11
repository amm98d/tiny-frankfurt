"""#15: candidate training pairs for a style LoRA (Qwen-Image-Edit: Z4b window -> AIC3), for owner review.

No training, no Modal, no network. Reads only what 05b / 05c left on disk:
- 05b windows of --district and its ai_base chain (test -> pilot + test): input = ai_map.workdir/<d>/in/<id>_ref.png (exactly what
  05b sent to the model: Z4b crop moved by ai_map.pre_shift_px), target = out/mosaic/<d>_<target_style>.tif cropped
  at the window rect (x0, y0, window_px). ai_base windows (replayed from another district) are skipped.
- extra crops (lora.extra) half a window off the grid: input built the same way from the Z4b mosaic.
Per pair: metrics (OSM water share as in 05b, flat share, AI detail vs input, input edge recall in the target), a score 0-100
and flags (thresholds lora.flags); manual tags/notes from lora.notes ("tags; weak: why" = flag by eye).
Writes out/lora/pairs_<set>/{input,target}_NNN.png + caption_NNN.txt + pairs.json, out/lora/review_<set>_K.png
(numbered rows input | target) and out/lora/review_<set>.html. Skips existing pair PNGs unless --force or older than
the source / target mosaic. Landmark recolours done after the AI (stamp alpha ai_recolour.stamp_recolour.alpha) are taken
from the source mosaic into the 05b input, so input and target agree. Owner decisions lora.drop / lora.pending ->
pairs.json "decision"; targets in lora.repair are recoloured (lora_repair.py), original kept as target_NNN_orig.png.
"""
from __future__ import annotations

import html
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from common import base_args, load_config

Image.MAX_IMAGE_PIXELS = None
ROOT = Path(__file__).resolve().parent.parent


def crop(a: np.ndarray, x0: int, y0: int, n: int) -> np.ndarray:
    """n x n crop, edge padded where it leaves the image (same as 05b)."""
    h, w = a.shape[:2]
    if 0 <= x0 and 0 <= y0 and x0 + n <= w and y0 + n <= h:
        return a[y0:y0 + n, x0:x0 + n].copy()
    pad = n + 32
    p = np.pad(a, [(pad, pad), (pad, pad), (0, 0)], mode="edge")
    return p[y0 + pad:y0 + pad + n, x0 + pad:x0 + pad + n].copy()


def grad(a: np.ndarray) -> np.ndarray:
    g = a.astype(np.float32).mean(2)
    gx = np.zeros_like(g)
    gy = np.zeros_like(g)
    gx[:, 1:] = np.abs(np.diff(g, axis=1))
    gy[1:, :] = np.abs(np.diff(g, axis=0))
    return np.maximum(gx, gy)


def dilate(m: np.ndarray, r: int) -> np.ndarray:
    out = m.copy()
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            out |= np.roll(np.roll(m, dy, 0), dx, 1)
    return out


def blocks(m: np.ndarray, b: int) -> np.ndarray:
    h, w = m.shape[:2]
    return m[: h // b * b, : w // b * b].reshape(h // b, b, w // b, b, *m.shape[2:])


def metrics(inp: np.ndarray, tgt: np.ndarray, water: float, c: dict[str, Any]) -> dict[str, float]:
    ei = grad(inp) > c["edge_grad"]
    et = grad(tgt) > c["edge_grad"]
    bt = blocks(tgt.astype(np.float32), c["flat_block_px"])
    flat = (bt.std(axis=(1, 3)).max(-1) < c["flat_std"])
    hit = ei & dilate(et, c["edge_dilate_px"])
    bi, bh = blocks(ei, c["block_px"]).mean((1, 3)), blocks(hit, c["block_px"]).sum((1, 3))
    bn = blocks(ei, c["block_px"]).sum((1, 3))
    busy = bi >= c["block_edge_min"]
    recall = float((bh[busy] / bn[busy]).mean()) if busy.any() else 1.0
    return {"water": round(water, 3), "flat": round(float(flat.mean()), 3),
            "detail": round(float(et.mean() / max(ei.mean(), 1e-6)), 2), "recall": round(recall, 3)}


def score(m: dict[str, float], f: dict[str, float]) -> tuple[int, list[str]]:
    flags = []
    if m["water"] > f["water_max"]:
        flags.append("mostly water")
    if m["flat"] > f["flat_max"]:
        flags.append("many flat areas")
    if m["recall"] < f["recall_min"]:
        flags.append("target lost input shapes")
    if m["detail"] < f["detail_min"]:
        flags.append("target smudged (less detail)")
    s = 100 * (0.4 * min(1.0, m["recall"] / 0.85) + 0.3 * min(1.0, m["detail"] / 1.0)
               + 0.3 * (1 - max(m["water"], m["flat"])))
    return int(round(s)), flags


def candidates(cfg: dict[str, Any], district: str) -> list[dict[str, Any]]:
    am, lc = cfg["ai_map"], cfg["lora"]
    n = am["window_px"]
    sx, sy = am["pre_shift_px"]
    out = []
    chain = [district]
    while cfg["districts"][chain[0]].get("ai_base"):
        chain.insert(0, cfg["districts"][chain[0]]["ai_base"])
    for d in chain:
        work = Path(am["workdir"]) / d
        meta = json.loads((work / "meta.json").read_text("utf-8"))
        for wi in sorted(meta["windows"], key=lambda q: q["index"]):
            if wi.get("base"):
                continue
            out.append({"source": f"{d}:{wi['id']}", "district": d, "x0": wi["x0"], "y0": wi["y0"], "size": n,
                        "water": wi["water"],
                        "prompt": wi["prompt"], "input_from": str(work / "in" / f"{wi['id']}_ref.png")})
    e = lc["extra"]
    d = e["district"]
    cls = np.asarray(Image.open(ROOT / "out" / "mosaic" / f"{d}_{am['class_style']}.tif").convert("RGB"))
    from importlib import import_module
    wm = import_module("05b_ai_redraw").water_mask(cls, am["checks"]["water_in"])
    for y in e["ys"]:
        for x in e["xs"]:
            water = float(wm[y:y + n, x:x + n].mean())
            out.append({"source": f"{d}:mid_x{x}_y{y}", "district": d, "x0": x, "y0": y, "size": n, "water": water,
                        "prompt": "prompt_dry" if water < am["dry_water_max"] else am["prompt"],
                        "input_from": f"{d}_{am['source_style']}.tif shifted by pre_shift_px {[sx, sy]}"})
    return out


def font(px: int) -> ImageFont.ImageFont:
    for f in ("arialbd.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(f, px)
        except OSError:
            pass
    return ImageFont.load_default()


def sheets(pairs: list[dict[str, Any]], od: Path, lroot: Path, set_: str, sc: dict[str, Any]) -> list[Path]:
    cell, k = sc["cell_px"], sc["per_sheet"]
    head, gap = 70, 12
    f1, f2 = font(54), font(26)
    paths = []
    for si in range(0, len(pairs), k):
        grp = pairs[si:si + k]
        W = 2 * cell + 3 * gap
        H = len(grp) * (head + cell + gap) + gap
        im = Image.new("RGB", (W, H), (245, 243, 238))
        d = ImageDraw.Draw(im)
        y = gap
        for p in grp:
            col = (190, 40, 30) if p["flags"] else (30, 30, 30)
            d.text((gap, y + 6), f"{p['n']}", font=f1, fill=col)
            d.text((gap + 110, y + 4), f"{p['district']} {p['source'].split(':')[1]}  score {p['score']}",
                   font=f2, fill=(30, 30, 30))
            d.text((gap + 110, y + 36), ("! " + ", ".join(p["flags"])) if p["flags"] else ", ".join(p["tags"]),
                   font=f2, fill=col)
            y += head
            for j, key in enumerate(("input", "target")):
                t = Image.open(od / p[key]).convert("RGB").resize((cell, cell), Image.LANCZOS)
                im.paste(t, (gap + j * (cell + gap), y))
            y += cell + gap
        pth = lroot / f"review_{set_}_{si // k + 1}.png"
        im.save(pth, optimize=True)
        paths.append(pth)
    return paths


def page(pairs: list[dict[str, Any]], set_: str, thumb: int) -> str:
    rows = []
    for p in pairs:
        fl = f"<b class=f>! {html.escape(', '.join(p['flags']))}</b><br>" if p["flags"] else ""
        rows.append(
            f"<div class=r><label><input type=checkbox class=k value={p['n']}> <b class=n>{p['n']}</b> drop</label>"
            f" <span>{html.escape(p['source'])} | score {p['score']} | {html.escape(', '.join(p['tags']))}</span><br>{fl}"
            f"<span class=m>{html.escape(p['notes'])}</span><div class=i>"
            f"<a href='pairs_{set_}/{p['input']}'><img loading=lazy src='pairs_{set_}/thumbs/{p['input'][:-4]}.jpg'></a>"
            f"<a href='pairs_{set_}/{p['target']}'><img loading=lazy src='pairs_{set_}/thumbs/{p['target'][:-4]}.jpg'></a>"
            f"</div></div>")
    return f"""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>LoRA pairs {set_}</title><style>body{{font:15px sans-serif;margin:8px;background:#f5f3ee}}
.r{{margin:0 0 18px}}.n{{font-size:22px}}.f{{color:#b0281e}}.m{{color:#555}}.i{{display:flex;gap:4px}}
.i a{{flex:1}}.i img{{width:100%;max-width:{thumb}px}}#o{{position:sticky;top:0;background:#fff;padding:6px;
border:1px solid #ccc;z-index:2}}</style>
<div id=o>Left = Z4b input (what the model gets), right = AIC3 target. Tick to drop: <b id=t>none</b></div>
{''.join(rows)}
<script>const t=document.getElementById('t');document.addEventListener('change',()=>{{const v=[...document.
querySelectorAll('.k:checked')].map(e=>e.value);t.textContent=v.length?'drop '+v.join(', '):'none'}})</script>
"""


def main() -> int:
    ap = base_args(__doc__.split("\n")[0])
    args = ap.parse_args()
    cfg = load_config()
    sys.path.insert(0, str(Path(__file__).parent))
    from lora_repair import decision, repair
    am, lc = cfg["ai_map"], cfg["lora"]
    n = am["window_px"]
    sx, sy = am["pre_shift_px"]
    lroot = ROOT / "out" / "lora"
    od = lroot / f"pairs_{lc['set']}"
    (od / "thumbs").mkdir(parents=True, exist_ok=True)
    mos = ROOT / "out" / "mosaic"
    cache: dict[str, np.ndarray] = {}

    def mosaic(name: str) -> np.ndarray:
        if name not in cache:
            cache[name] = np.asarray(Image.open(mos / f"{name}.tif").convert("RGB"))
        return cache[name]

    def post_ai(d: str, x0: int, y0: int, n: int) -> np.ndarray | None:
        """Mask of the stamp mosaic's recolour px (ai_recolour.stamp_recolour.alpha) in this crop, None if none."""
        stamp = cfg["style"]["variants"][am["source_style"]].get("z4", {}).get("details", {}).get("stamp_style")
        f = mos / f"{d}_{stamp}.png"
        if not stamp or not f.exists():
            return None
        key = f"{d}_{stamp}"
        if key not in cache:
            cache[key] = np.asarray(Image.open(f).convert("RGBA"))[..., 3] == cfg["ai_recolour"]["stamp_recolour"]["alpha"]
        m = crop(cache[key][..., None], x0, y0, n)[..., 0]
        return m if m.any() else None

    prompts = cfg["ai_redraw"]
    pairs = []
    for i, c in enumerate(candidates(cfg, args.district), 1):
        d = c["district"]
        tgt = crop(mosaic(f"{d}_{lc['target_style']}"), c["x0"], c["y0"], n)
        src_tif, tgt_tif = mos / f"{d}_{am['source_style']}.tif", mos / f"{d}_{lc['target_style']}.tif"
        if c["input_from"].endswith(".png"):
            inp = np.asarray(Image.open(c["input_from"]).convert("RGB"))
            post = post_ai(d, c["x0"] - sx, c["y0"] - sy, n)   # landmark recolours done after the AI (05c): source px there
            if post is not None:
                inp = np.where(post[..., None], crop(mosaic(f"{d}_{am['source_style']}"), c["x0"] - sx, c["y0"] - sy, n), inp)
        else:
            inp = crop(mosaic(f"{d}_{am['source_style']}"), c["x0"] - sx, c["y0"] - sy, n)
        newest = max(src_tif.stat().st_mtime, tgt_tif.stat().st_mtime)
        m = metrics(inp, tgt, c["water"], lc["metrics"])
        s, flags = score(m, lc["flags"])
        note = lc["notes"].get(c["source"], "")
        tags, _, txt = note.partition(";")
        txt = txt.strip()
        if txt.startswith("weak:"):  # looked at by eye: flag, don't drop
            txt = txt[5:].strip()
            flags.append(txt)
            txt = ""
        pr = prompts[c["prompt"]]
        p = {"n": i, **{k: c[k] for k in ("source", "district", "x0", "y0", "size", "prompt", "input_from")},
             "pre_shift_px": [sx, sy], "input": f"input_{i:03d}.png", "target": f"target_{i:03d}.png",
             "caption_file": f"caption_{i:03d}.txt", "caption": f"{lc['trigger']}. {pr}",
             "tags": [t.strip() for t in tags.split(",") if t.strip()], "notes": txt.strip(),
             "score": s, "flags": flags, "metrics": m, "decision": decision(i, lc)}
        rp = lc.get("repair", {}).get("pairs", {}).get(i)
        if rp:  # AI turned a glass tower black: recolour from input, original kept as target_NNN_orig.png
            p["target_orig"] = f"target_{i:03d}_orig.png"
            op = od / p["target_orig"]
            if args.force or not op.exists() or op.stat().st_mtime < newest:
                Image.fromarray(tgt).save(op)
            tgt = repair(inp, tgt, rp, lc["repair"])[0]
        for key, a in (("input", inp), ("target", tgt)):
            fp = od / p[key]
            if args.force or not fp.exists() or fp.stat().st_mtime < newest:
                Image.fromarray(a).save(fp)
            tp = od / "thumbs" / f"{p[key][:-4]}.jpg"
            if args.force or not tp.exists() or tp.stat().st_mtime < newest:
                Image.fromarray(a).resize((lc["sheet"]["thumb_px"],) * 2, Image.LANCZOS).save(tp, quality=85)
        (od / p["caption_file"]).write_text(p["caption"] + "\n", "utf-8")
        pairs.append(p)
        print(f"{i:3d} {c['source']:22s} score {s:3d} {m} {flags}", flush=True)
    (od / "pairs.json").write_text(json.dumps({"set": lc["set"], "target_style": lc["target_style"],
                                               "window_px": n, "trigger": lc["trigger"], "pairs": pairs},
                                              indent=1), "utf-8")
    sp = sheets(pairs, od, lroot, lc["set"], lc["sheet"])
    (lroot / f"review_{lc['set']}.html").write_text(page(pairs, lc["set"], lc["sheet"]["thumb_px"]), "utf-8")
    print(f"{len(pairs)} pairs -> {od}; sheets {[q.name for q in sp]}; flagged "
          f"{[p['n'] for p in pairs if p['flags']]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
