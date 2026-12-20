"""#24 baked-in ghosts (owner 2026-12-16: see-through / doubled houses inside one area's own drawing). 05b feathers a
window's paste over its neighbours (late windows: 160 px); where the two drew different things (a house in one, trees
in the other) the feather is a cross-fade = a see-through house. A new AI drawing would fade the same way, so this
re-composes the 05b output from its own window pictures instead (local, no GPU): in each mix that qa_baked_ghosts finds
with see-through houses, every px takes ONE of the two pictures - the one closer to the photo layer (05a / Z4b: real
houses vs real trees) - with a blobby cut (no straight edge) and a short feather.

  05i_unghost.py --district north        <d>_AI.tif re-composed (original kept as <d>_AI_preunghost.tif, read from
                                         there on every run = idempotent), mask of changed px <d>_unghostmask.png
Then the district chain from 05a on (city_add.sh steps up to 23_qc), best in a scratch data root (TF_DATA_ROOT with
junctions to data / out and its own out/mosaic copy), and splice its finished picture into the real one:
  05i_unghost.py --district north --splice D:/tiny-frankfurt-work/unghost/root    (TF_DATA_ROOT = the real root)
takes the scratch <d>_<city.style>.tif only inside the mask grown by unghost.splice_px (every other px stays
bit-identical; original kept as <d>_<city.style>_preunghost.tif), copies the re-composed AI mosaic + mask over; then
20_city --district <d>.
"""
from __future__ import annotations

import argparse
import importlib
import json
import shutil
import sys
from pathlib import Path

import numpy as np
import pyvips
from PIL import Image

sys.path.insert(0, str(Path(__file__).parent))
from common import box_sum, load_config, path, photo_tif  # noqa: E402

qbg = importlib.import_module("qa_baked_ghosts")
Image.MAX_IMAGE_PIXELS = None


def blur(a: np.ndarray, r: int) -> np.ndarray:
    return box_sum(a, r, "edge") / (2 * r + 1) ** 2


def splice(cfg: dict, d: str, src_root: Path) -> int:
    am, u = cfg["ai_map"], cfg["unghost"]
    st = cfg["city"]["style"]
    mos, smos = path(cfg, "mosaic"), src_root / "out" / "mosaic"
    fin, pre = mos / f"{d}_{st}.tif", mos / f"{d}_{st}_preunghost.tif"
    j = lambda p: json.loads(p.read_text("utf-8"))  # noqa: E731
    fo, so = j(mos / f"{d}_{st}.json"), j(smos / f"{d}_{st}.json")
    if fo["origin_px"] != so["origin_px"] or fo["size_px"] != so["size_px"]:
        print(f"{d}: scratch picture frame {so['origin_px']} {so['size_px']} != {fo['origin_px']} {fo['size_px']}")
        return 1
    if not pre.exists():
        shutil.copy2(fin, pre)
    M = pyvips.Image.new_from_file(str(pre))
    N = pyvips.Image.new_from_file(str(smos / f"{d}_{st}.tif"))
    W, H = M.width, M.height
    mk = np.asarray(Image.open(smos / f"{d}_unghostmask.png")) > 0
    ax, ay = j(smos / f"{d}_{am['out_style']}.json")["origin_px"]
    dx, dy = ax - fo["origin_px"][0], ay - fo["origin_px"][1]     # mask (AI frame) -> picture frame
    full = np.zeros((H, W), bool)
    xa, ya, xb, yb = max(dx, 0), max(dy, 0), min(dx + mk.shape[1], W), min(dy + mk.shape[0], H)
    full[ya:yb, xa:xb] = mk[ya - dy:yb - dy, xa - dx:xb - dx]
    del mk
    r, f = u["splice_px"], 8
    out = np.ndarray((H, W, 3), np.uint8, M.write_to_memory()).copy()
    changed, outside = 0, 0
    for y0 in range(0, H, 2048):
        y1 = min(y0 + 2048, H)
        m0, m1 = max(y0 - r - f - 2, 0), min(y1 + r + f + 2, H)
        if not full[m0:m1].any():
            continue
        g = box_sum(full[m0:m1].astype(np.float32), r) > 0
        a = np.clip(box_sum(g.astype(np.float32), f) / (2 * f + 1) ** 2 * 2, 0, 1)[y0 - m0:y0 - m0 + (y1 - y0)]
        a[~g[y0 - m0:y0 - m0 + (y1 - y0)]] = 0
        nn = np.ndarray((y1 - y0, W, 3), np.uint8, N.crop(0, y0, W, y1 - y0).write_to_memory()).astype(np.float32)
        mm = out[y0:y1].astype(np.float32)
        outside += int(((np.abs(nn - mm).max(-1) > 2) & (a == 0)).sum())
        new = np.clip(mm + a[..., None] * (nn - mm) + 0.5, 0, 255).astype(np.uint8)
        changed += int((new != out[y0:y1]).any(-1).sum())
        out[y0:y1] = new
    t = cfg["stitch"]["tiff"]
    img = pyvips.Image.new_from_memory(out.tobytes(), W, H, 3, "uchar").copy(interpretation="srgb")
    tmp = fin.with_suffix(".tmp.tif")
    img.tiffsave(str(tmp), compression=t["compression"], tile=True, tile_width=t["tile_px"], tile_height=t["tile_px"], bigtiff=True)
    tmp.replace(fin)
    ai, aipre = mos / f"{d}_{am['out_style']}.tif", mos / f"{d}_{am['out_style']}_preunghost.tif"
    if not aipre.exists():
        ai.replace(aipre)
    for n in (f"{d}_{am['out_style']}.tif", f"{d}_unghostmask.png", f"{d}_unghost.json"):
        shutil.copy2(smos / n, mos / n)
    print(f"{d}: spliced {changed} px into {fin.name} (scratch differed by > 2 on {outside} px outside the grown mask: "
          f"kept as they were)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--district", required=True)
    ap.add_argument("--force", action="store_true", help="re-compose even if the mask is newer than the inputs")
    ap.add_argument("--splice", help="scratch data root whose finished <d>_<city.style>.tif is spliced in (see above)")
    args = ap.parse_args()
    cfg = load_config()
    if args.splice:
        return splice(cfg, args.district, Path(args.splice))
    u, g, am = cfg["unghost"], cfg["qa_ghosts"], cfg["ai_map"]
    d = args.district
    mos = path(cfg, "mosaic")
    ai = mos / f"{d}_{am['out_style']}.tif"
    pre = mos / f"{d}_{am['out_style']}_preunghost.tif"
    mp = mos / f"{d}_unghostmask.png"
    if not pre.exists():
        shutil.copy2(ai, pre)
    if mp.exists() and not args.force and mp.stat().st_mtime > pre.stat().st_mtime:
        print(f"{d}: already done ({mp.name}); --force to redo")
        return 0
    c = qbg.Ctx(cfg, d, pre)
    if not c.ok:
        print(f"{d}: run frame != AI mosaic frame, skipped")
        return 1
    W, H = c.F.width, c.F.height
    F = np.ndarray((H, W, 3), np.uint8, c.F.write_to_memory()).copy()
    S = pyvips.Image.new_from_file(str(photo_tif(cfg, d)))
    mask = np.zeros((H, W), np.uint8)
    wat = np.array(am["water_rgb"], np.float32)
    rep = []
    for wi in c.wins:
        x0, y0 = wi["x0"], wi["y0"]
        x1, y1 = min(x0 + c.n, W), min(y0 + c.n, H)
        Fc = F[y0:y1, x0:x1].astype(np.float32)
        A, _, pairs = c.window(wi, Fc)
        if sum(h for *_, h in pairs) < g["baked_house_px"]:
            continue
        Sc = np.ndarray((y1 - y0, x1 - x0, 3), np.uint8, S.crop(x0, y0, x1 - x0, y1 - y0).write_to_memory()).astype(np.float32)
        keep = (Fc.max(-1) == 0) | (blur(np.abs(Fc - wat).mean(-1), 2) < u["water_tol"])   # outside the cover / final water
        eA = blur(np.abs(A - Sc).mean(-1), u["src_blur_px"])
        done = []
        for name, B, m, h in pairs:
            if h < g["baked_min_px"]:
                continue
            eB = blur(np.abs(B - Sc).mean(-1), u["src_blur_px"])
            lab = blur((eA < eB).astype(np.float32), u["blob_px"]) > 0.5      # blobby: follows houses / tree groups
            lf = blur(lab.astype(np.float32), u["feather_px"])[..., None]
            new = B + lf * (A - B)
            al = np.clip(blur(m.astype(np.float32), u["grow_px"]) * 2, 0, 1)
            al[keep] = 0
            Fc += al[..., None] * (new - Fc)
            mask[y0:y1, x0:x1] = np.maximum(mask[y0:y1, x0:x1], (al * 255).astype(np.uint8))
            done.append({"with": name, "px": int(m.sum()), "house_px": h, "took_window": round(float(lab[m].mean()), 2)})
        if done:
            F[y0:y1, x0:x1] = np.clip(Fc + 0.5, 0, 255).astype(np.uint8)
            rep.append({"window": wi["id"], "late": wi["id"] in c.late, "pairs": done})
            print(f"{wi['id']}: {done}", flush=True)
    del c
    t = cfg["stitch"]["tiff"]
    img = pyvips.Image.new_from_memory(F.tobytes(), W, H, 3, "uchar").copy(interpretation="srgb")
    tmp = ai.with_suffix(".tmp.tif")
    img.tiffsave(str(tmp), compression=t["compression"], tile=True, tile_width=t["tile_px"], tile_height=t["tile_px"], bigtiff=True)
    tmp.replace(ai)
    Image.fromarray(mask).save(mp)
    (mos / f"{d}_unghost.json").write_text(json.dumps(rep, indent=1), "utf-8")
    print(f"{d}: {len(rep)} windows re-composed, {int((mask > 0).sum())} px changed -> {ai.name}, {mp.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
