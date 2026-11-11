"""#15: repair LoRA target pairs where the AI turned a blue glass tower near-black (config lora.repair).

Per pair entry: bbox [x0, y0, x1, y1] in pair px around the tower. Tower px = target dark (OKLab L < dark_l) where the input
is blue glass (input L > glass_l_min, OKLab b < glass_b_max), cleaned (close + open). There the colour (a, b) and a mid
lightness come from the input (blurred, so no input pixel blobs), and the target's own lightness detail is laid on top
(gain), so the AI's lines and shading stay; dark line px are pulled to a dark outline tone.
Standalone: repairs out/lora/pairs_<set>/target_NNN.png in place, original kept once as target_NNN_orig.png (always
repaired from _orig, so idempotent); writes out/lora/repair_<set>.png (input | before | after + tower close-ups) and
marks pairs.json with lora.drop / lora.pending. qa_lora_pairs.py calls repair() too, so a regenerated set stays repaired.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

from common import load_config

ROOT = Path(__file__).resolve().parent.parent


def srgb_to_oklab(a: np.ndarray) -> np.ndarray:
    c = a.astype(np.float32) / 255
    c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    lms = c @ np.array([[0.4122214708, 0.2119034982, 0.0883024619], [0.5363325363, 0.6806995451, 0.2817188376],
                        [0.0514459929, 0.1073970566, 0.6299787005]], np.float32)
    lms = np.cbrt(lms)
    return lms @ np.array([[0.2104542553, 1.9779984951, 0.0259040371], [0.7936177850, -2.4285922050, 0.7827717662],
                           [-0.0040720468, 0.4505937099, -0.8086757660]], np.float32)


def oklab_to_srgb(lab: np.ndarray) -> np.ndarray:
    lms = lab @ np.array([[1.0, 1.0, 1.0], [0.3963377774, -0.1055613458, -0.0894841775],
                          [0.2158037573, -0.0638541728, -1.2914855480]], np.float32)
    lms = lms ** 3
    c = lms @ np.array([[4.0767416621, -1.2684380046, -0.0041960863], [-3.3077115913, 2.6097574011, -0.7034186147],
                        [0.2309699292, -0.3413193965, 1.7076147010]], np.float32)
    c = np.clip(c, 0, 1)
    c = np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055)
    return np.clip(np.round(c * 255), 0, 255).astype(np.uint8)


def box_blur(a: np.ndarray, r: int) -> np.ndarray:
    """Mean over a (2r+1)^2 box, edge padded (a: HxW or HxWxC float)."""
    p = np.pad(a, [(r + 1, r), (r + 1, r)] + [(0, 0)] * (a.ndim - 2), mode="edge").astype(np.float64)
    s = p.cumsum(0).cumsum(1)
    k = 2 * r + 1
    out = s[k:, k:] - s[:-k, k:] - s[k:, :-k] + s[:-k, :-k]
    return (out / k / k).astype(np.float32)


def masked_blur(v: np.ndarray, m: np.ndarray, r: int) -> np.ndarray:
    """Blur of v using only px in m (normalised), so outside px don't bleed in."""
    w = np.maximum(box_blur(m.astype(np.float32), r), 1e-4)
    if v.ndim == 3:
        return box_blur(v * m[..., None], r) / w[..., None]
    return box_blur(v * m, r) / w


def morph(m: np.ndarray, r: int, grow: bool) -> np.ndarray:
    out = m.copy()
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            s = np.roll(np.roll(m, dy, 0), dx, 1)
            out = (out | s) if grow else (out & s)
    return out


def repair(inp: np.ndarray, tgt: np.ndarray, e: dict[str, Any], c: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    """Recoloured target + tower mask (full pair size)."""
    x0, y0, x1, y1 = e["bbox"]
    li, lt = srgb_to_oklab(inp[y0:y1, x0:x1]), srgb_to_oklab(tgt[y0:y1, x0:x1])
    glass = (li[..., 0] > c["glass_l_min"]) & (li[..., 2] < c["glass_b_max"])
    glass = morph(morph(glass, c["clean_px"], True), c["clean_px"], False)        # close input noise holes
    m = (lt[..., 0] < c["dark_l"]) & glass
    m = morph(morph(m, c["clean_px"], True), c["clean_px"], False)                 # close (keep line px inside)
    m = morph(morph(m, c["clean_px"], False), c["clean_px"], True) & glass         # open (drop specks)
    ref = masked_blur(li, glass, c["blur_px"])                                     # input colour, no blobs
    med = masked_blur(lt[..., 0], m, c["blur_px"])                                 # target's local body tone
    d = lt[..., 0] - med                                                           # AI detail (lines < 0)
    out = np.empty_like(lt)
    out[..., 0] = ref[..., 0] * c["mid_l"] + c["gain"] * d
    line = np.clip(-d / c["line_dl"], 0, 1)                                        # 1 = clear dark line
    out[..., 0] = out[..., 0] * (1 - line) + c["line_l"] * line
    chroma = 1 - line * (1 - c["line_chroma"])
    out[..., 1:] = ref[..., 1:] * chroma[..., None]
    soft = box_blur(m.astype(np.float32), c["feather_px"]) * m                     # fade at the mask rim
    new = lt * (1 - soft[..., None]) + out * soft[..., None]
    res = tgt.copy()
    res[y0:y1, x0:x1] = oklab_to_srgb(new)
    full = np.zeros(tgt.shape[:2], bool)
    full[y0:y1, x0:x1] = m
    return res, full


def decision(n: int, lc: dict[str, Any]) -> str:
    return "drop" if n in lc.get("drop", []) else "pending" if n in lc.get("pending", []) else \
        "repaired" if n in lc.get("repair", {}).get("pairs", {}) else "keep"


def sheet(rows: list[tuple[int, list[np.ndarray], tuple[int, int, int, int]]], path: Path, cell: int, zoom: int) -> None:
    from qa_lora_pairs import font
    gap, head = 12, 50
    f = font(30)
    W = 3 * cell + 4 * gap
    crops = []
    for _, ims, (x0, y0, x1, y1) in rows:
        crops.append([Image.fromarray(a[y0:y1, x0:x1]).resize(((x1 - x0) * zoom, (y1 - y0) * zoom), Image.NEAREST)
                      for a in ims])
    H = gap + sum(head + cell + gap + max(c.height for c in cc) + gap for cc in crops)
    im = Image.new("RGB", (max(W, gap + 3 * (crops[0][0].width + gap)), H), (245, 243, 238))
    d = ImageDraw.Draw(im)
    y = gap
    for (n, ims, _), cc in zip(rows, crops):
        d.text((gap, y + 8), f"{n}: input | target before | target after (+ tower close-up x{zoom})", font=f,
               fill=(30, 30, 30))
        y += head
        for j, a in enumerate(ims):
            im.paste(Image.fromarray(a).resize((cell, cell), Image.LANCZOS), (gap + j * (cell + gap), y))
        y += cell + gap
        for j, c in enumerate(cc):
            im.paste(c, (gap + j * (c.width + gap), y))
        y += max(c.height for c in cc) + gap
    im.save(path, optimize=True)


def main() -> int:
    cfg = load_config()
    sys.path.insert(0, str(Path(__file__).parent))
    lc = cfg["lora"]
    rc = lc["repair"]
    lroot = ROOT / "out" / "lora"
    od = lroot / f"pairs_{lc['set']}"
    rows = []
    for n, e in rc["pairs"].items():
        n = int(n)
        tp, op = od / f"target_{n:03d}.png", od / f"target_{n:03d}_orig.png"
        if not op.exists():
            tp.replace(op)
        inp = np.asarray(Image.open(od / f"input_{n:03d}.png").convert("RGB"))
        before = np.asarray(Image.open(op).convert("RGB"))
        after, m = repair(inp, before, e, rc)
        Image.fromarray(after).save(tp)
        Image.fromarray(after).resize((lc["sheet"]["thumb_px"],) * 2, Image.LANCZOS).save(
            od / "thumbs" / f"target_{n:03d}.jpg", quality=85)
        rows.append((n, [inp, before, after], tuple(e["close_up"])))
        print(f"{n}: {int(m.sum())} tower px recoloured", flush=True)
    pj = od / "pairs.json"
    data = json.loads(pj.read_text("utf-8"))
    for p in data["pairs"]:
        p["decision"] = decision(p["n"], lc)
        if p["decision"] == "repaired":
            p["target_orig"] = f"target_{p['n']:03d}_orig.png"
    pj.write_text(json.dumps(data, indent=1), "utf-8")
    sp = lroot / f"repair_{lc['set']}.png"
    sheet(rows, sp, rc["sheet_cell_px"], rc["zoom"])
    print(f"-> {sp}; drop {lc['drop']}, pending {lc['pending']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
