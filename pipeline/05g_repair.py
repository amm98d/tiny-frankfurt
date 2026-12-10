"""#24 repair of QC faults (owner 2026-11-20), after 05f_clean and 23_qc, before 20_city (config qc.repair).

Root causes (round 3): 05c takes colours from Z4b, whose forests, orchards and some crop fields are flat dark slate, so
the AI's trees / fields came out dull grey-blue; 05f filled AI fakes with render crowns or Z4b in square patches, and
05b windows that drew different things meet in straight lines. Fixes, all soft (no new box edges):
  slate   every tree / green / open-field px that is grey (low Oklab chroma) gets the district's own green for its
          lightness (fitted on its clean green tree px), its lightness mapped to theirs; weight fades with chroma, so
          nothing switches hard. Shading + ink lines stay (lightness texture is kept).
  fill    QC "fake" + "hole" spots: field px inside the spot -> smooth local field colour (mean of the clean ring)
          + the Z4b input's fine lightness texture, feathered.
  edge    QC "edge" spots: the colour step across the straight line is measured per position along it and spread
          out over ramp_px on both sides (tapered at the ends), so the two sides meet without a box edge.
  sharpen QC "mush" spots: unsharp mask, feathered.
Input kept once as <d>_<style>_prerepair.tif (re-runs read it: idempotent); QC spots are found on it again.

  .venv/Scripts/python pipeline/05g_repair.py --district northeast
"""
from __future__ import annotations

import importlib
import json
import shutil
import sys
from typing import Any

import numpy as np
import pyvips
from PIL import Image

from built_mask import oklab, to_rgb
from common import base_args, box_sum, load_config, path

Image.MAX_IMAGE_PIXELS = None
qc = importlib.import_module("23_qc")


def feather(m: np.ndarray, r: int) -> np.ndarray:
    return np.clip(box_sum(m.astype(np.float32), r, "edge") / (2 * r + 1) ** 2, 0, 1)


def fit_green(cfg: dict[str, Any], D: dict[str, Any]) -> dict[str, np.ndarray]:
    """Per lightness bin: median a, b of the district's clean green px; lightness quantiles grey -> green."""
    s = cfg["qc"]["repair"]["slate"]
    lab = oklab(D["F"])
    L, A, B = lab[..., 0], lab[..., 1], lab[..., 2]
    C = np.hypot(A, B)
    ok = D["cov"] & ~D["black"] & ~D["bm"]
    good = ok & D["tree"] & (C > s["good_c"]) & (A < -0.01) & (B > 0.0)
    grey = ok & D["tree"] & (C < s["c_lo"]) & (L > s["l_min"])
    edges = np.linspace(s["l_min"], 0.95, s["bins"] + 1)
    am, bm_ = np.zeros(s["bins"]), np.zeros(s["bins"])
    gl = L[good]
    for i in range(s["bins"]):
        m = good & (L >= edges[i]) & (L < edges[i + 1])
        if m.sum() > 50:
            am[i], bm_[i] = np.median(A[m]), np.median(B[m])
        else:
            am[i], bm_[i] = np.nan, np.nan
    idx = np.arange(s["bins"])
    v = ~np.isnan(am)
    am, bm_ = np.interp(idx, idx[v], am[v]), np.interp(idx, idx[v], bm_[v])
    qs = np.linspace(0.02, 0.98, 25)
    qg = np.quantile(L[grey], qs) if grey.sum() > 500 else np.quantile(gl, qs)
    return {"edges": edges, "a": am, "b": bm_, "qg": qg, "qt": np.quantile(gl, qs)}


def slate_fix(cfg: dict[str, Any], rgb: np.ndarray, zone: np.ndarray, g: dict[str, np.ndarray],
              tr: np.ndarray | None = None) -> np.ndarray:
    s = cfg["qc"]["repair"]["slate"]
    lab = oklab(rgb)
    L, A, B = lab[..., 0], lab[..., 1], lab[..., 2]
    C = np.hypot(A, B)
    w = np.clip((s["c_hi"] - C) / (s["c_hi"] - s["c_lo"]), 0, 1)
    if tr is not None:   # rendered tree crowns: also the grey-BLUE ones with some chroma (Oklab b at / below 0 = not green)
        wb = np.clip((s["tree_b_hi"] - B) / (s["tree_b_hi"] - s["tree_b_lo"]), 0, 1) * (A > -s["tree_a_green"])
        w = np.where(tr, np.maximum(w, wb), w)
    w *= np.clip((L - s["l_min"]) / 0.06, 0, 1) * np.clip((s["l_max"] - L) / 0.05, 0, 1)
    w *= zone
    if not (w > 0.01).any():
        return rgb
    L2 = np.interp(L, g["qg"], g["qt"])
    L2 = L + s["l_gain"] * (L2 - L)
    mid = (g["edges"][:-1] + g["edges"][1:]) / 2
    a2, b2 = np.interp(L2, mid, g["a"]) * s["chroma"], np.interp(L2, mid, g["b"]) * s["chroma"]
    out = np.stack([L + w * (L2 - L), A + w * (a2 - A), B + w * (b2 - B)], -1)
    return to_rgb(out)


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    args = ap.parse_args()
    cfg = load_config()
    rp, st = cfg["qc"]["repair"], cfg["city"]["style"]
    d = args.district
    if d in rp["skip"]:
        print(f"{d}: skipped (qc.repair.skip)")
        return 0
    mos = path(cfg, "mosaic")
    tif, js = mos / f"{d}_{st}.tif", mos / f"{d}_{st}.json"
    pre, pjs = mos / f"{d}_{st}_prerepair.tif", mos / f"{d}_{st}_prerepair.json"
    meta = json.loads(js.read_text("utf-8"))
    if not meta.get("repair"):
        shutil.copy(tif, pre)
        pjs.write_text(json.dumps(meta, indent=1), "utf-8")
    elif not pre.exists():
        print(f"{tif.name} is marked repaired but {pre.name} is missing")
        return 1
    meta = json.loads(pjs.read_text("utf-8"))
    faults, D, _ = qc.find(cfg, d, tif=pre)
    g = fit_green(cfg, D)
    img = pyvips.Image.new_from_file(str(pre))[:3]
    Z = pyvips.Image.new_from_file(str(mos / f"{d}_Z4b.tif"))[:3]
    w, h = img.width, img.height
    names = list(cfg["osm_ground"]["classes"].keys())
    cls_ids = lambda ns: [names.index(n) for n in ns]   # noqa: E731
    rc = np.asarray(Image.open(mos / f"{d}_roadcls.png"))
    tree = (np.asarray(Image.open(mos / f"{d}_{cfg['roads_stamp']['v3']['mask_file']}.png")) & 1) > 0
    bm = qc.render_buildings(cfg, d)
    out = np.lib.format.open_memmap(mos.parent / "city" / f"_05g_{d}.npy", "w+", np.uint8, (h, w, 3))
    sh, ov = cfg["ai_recolour"]["clean"]["stripe_px"], 16
    zr = rp["slate"]["zone_bld_px"]
    for y0 in range(0, h, sh):
        y1 = min(h, y0 + sh)
        a, b = max(0, y0 - ov - zr), min(h, y1 + ov + zr)
        px = np.ndarray(buffer=img.crop(0, a, w, b - a).write_to_memory(), dtype=np.uint8, shape=(b - a, w, 3))
        c = rc[a:b]
        sl = rp["slate"]
        hard = np.isin(c, cls_ids(sl["not_classes"]))
        # crowns: the render's trees, or any non-ground px away from a real structure (the AI also draws trees there)
        crown = tree[a:b] | ((c == 255) & ~(box_sum(bm[a:b], sl["crown_bld_px"], "constant") > 0.5))
        hb_ = (hard | bm[a:b]).astype(np.float32)
        far = 1.0 - 0.5 * (box_sum(hb_, sl["open_far_px"], "constant") > 0.5) - 0.5 * (box_sum(hb_, sl["open_far_px"] // 2, "constant") > 0.5)
        open_ = (np.isin(c, cls_ids(sl["open_classes"])) | (c == 255)) & (far > 0)
        zone = (tree[a:b] | np.isin(c, cls_ids(sl["classes"])) | open_) & ~hard   # paving = base class: only far from roads / rails / houses
        zone &= ~(box_sum(bm[a:b], zr, "constant") > 0.5)
        zl_ = oklab(np.ndarray(buffer=Z.crop(0, a, w, b - a).write_to_memory(), dtype=np.uint8, shape=(b - a, w, 3)))
        # photo input must look like plants here (green, or the dark slate Z4b uses for canopy): never light roofs or
        # grey tracks the 3D data lacks (new buildings are in the photo but not in the render)
        zone &= ((zl_[..., 0] < sl["z_l_max"]) & (zl_[..., 0] > 0.05)) | ((zl_[..., 1] < -0.03) & (zl_[..., 2] > 0.02))
        zone &= ~(box_sum(qc.house_px(zl_, cfg["qc"]["field"]).astype(np.float32), rp["fill"]["photo_house_px"] // 2, "constant") > 0.5)   # photo house
        zhf = box_sum(np.abs(zl_[..., 0] - box_sum(zl_[..., 0], 2, "edge") / 25), 6, "edge") / 169
        zone &= crown | (zhf < sl["z_hf_max"])   # off the render's trees: only where the photo is smooth (field, lawn)
        del zhf
        del zl_
        zone = feather(zone, 2) * np.where(crown | np.isin(c, cls_ids(sl["classes"])), 1.0, far)   # fades near roads / structures
        o = px if d in (rp.get("slate_skip") or []) else slate_fix(cfg, px, zone, g, crown)   # airport: runways are OSM grass
        out[y0:y1] = o[y0 - a:y1 - a]
        print(f"  slate rows {y0}-{y1}", flush=True)
    ox, oy = meta["origin_px"]
    n_ref = reforest(cfg, d, pre, out, tree, w, h, meta)
    del tree
    n = {"fill": 0, "edge": 0, "sharpen": 0, "reforest": n_ref}
    field_ids = cls_ids(cfg["qc"]["field"]["classes"])
    for f in faults:
        x0, y0, x1, y1 = (v - o for v, o in zip(f["box_px"], (ox, oy, ox, oy)))
        if f["type"] in ("fake", "hole"):
            m_ = rp["fill"]["margin_px"]
            a0, b0, a1, b1 = max(0, x0 - m_), max(0, y0 - m_), min(w, x1 + m_), min(h, y1 + m_)
            reg = out[b0:b1, a0:a1].astype(np.float32)
            inbox = np.zeros(reg.shape[:2], bool)
            inbox[y0 - b0:y1 - b0, x0 - a0:x1 - a0] = True
            fld = np.isin(rc[b0:b1, a0:a1], field_ids) & ~(box_sum(bm[b0:b1, a0:a1], rp["fill"]["bld_px"], "constant") > 0.5)
            zlab = oklab(np.ndarray(buffer=Z.crop(a0, b0, a1 - a0, b1 - b0).write_to_memory(), dtype=np.uint8, shape=(b1 - b0, a1 - a0, 3)))
            zh = box_sum(np.abs(zlab[..., 0] - box_sum(zlab[..., 0], 2, "edge") / 25), 6, "edge") / 169
            fld &= (zh < rp["slate"]["z_hf_max"]) & (np.hypot(zlab[..., 1], zlab[..., 2]) > rp["fill"]["z_c_min"])   # photo = field
            zhouse = box_sum(qc.house_px(zlab, cfg["qc"]["field"]).astype(np.float32), rp["fill"]["photo_house_px"], "constant") > 0.5
            fld &= ~zhouse   # the photo shows a house there (real farm outside the 3D data): never filled
            if f["type"] == "hole":
                fld = reg.max(-1) < 8
            labr = oklab(np.clip(reg, 0, 255).astype(np.uint8))
            if f["type"] == "fake":   # only the drawn houses / their outlines (+ a small margin), never the whole field
                hp_ = qc.house_px(labr, cfg["qc"]["field"])
                hp_ = box_sum(hp_.astype(np.float32), rp["fill"]["house_grow_px"], "constant") > 0.5
                mk = inbox & fld & hp_
            else:
                mk = inbox & fld
            if mk.sum() < 100:
                continue
            ll = labr[..., 0]
            busy = box_sum(np.abs(ll - box_sum(ll, 2, "edge") / 25), 6, "edge") / 169 > rp["fill"]["busy"]
            ring = fld & ~busy & ~(box_sum(mk.astype(np.float32), 2, "constant") > 0.5) & (reg.max(-1) >= 8)   # plain field px (no fake-house detail), also inside the spot
            from built_mask import mean_fill
            base = mean_fill(reg, ring, rp["fill"]["radii"])
            has = base.max(-1) > 0
            sb = rp["fill"]["smooth_px"]
            nb = box_sum(has.astype(np.float32), sb, "edge")
            base = np.where(has[..., None], box_sum(base, sb, "edge") / np.maximum(nb, 1)[..., None], 0)   # no blotches
            zt = np.ndarray(buffer=Z.crop(a0, b0, a1 - a0, b1 - b0).write_to_memory(), dtype=np.uint8, shape=(b1 - b0, a1 - a0, 3))
            zl = oklab(zt)[..., 0]
            hp = zl - box_sum(zl, 3, "edge") / 49
            bl_ = oklab(np.clip(base, 0, 255).astype(np.uint8))
            bl_[..., 0] += rp["fill"]["detail"] * np.clip(hp, -rp["fill"]["detail_max"], rp["fill"]["detail_max"])   # grain only (no ghosts)
            fill = to_rgb(bl_).astype(np.float32)
            fp = rp["fill"]["feather_px"]
            al = feather(box_sum(mk.astype(np.float32), fp, "constant") > 0.5, fp) * fld * has   # 1 on the house px, fades outside   # no plain field near: unchanged
            reg = reg * (1 - al[..., None]) + fill * al[..., None]
            out[b0:b1, a0:a1] = np.clip(reg + 0.5, 0, 255).astype(np.uint8)
            n["fill"] += 1
        elif f["type"] == "edge":
            n["edge"] += edge_fix(cfg, out, x0, y0, x1, y1, w, h)
        elif f["type"] == "mush":
            u = rp["sharpen"]
            reg = out[max(0, y0):min(h, y1), max(0, x0):min(w, x1)].astype(np.float32)
            bl_ = box_sum(reg, u["r"], "edge") / (2 * u["r"] + 1) ** 2
            al = feather(np.pad(np.ones((reg.shape[0] - 2 * u["feather_px"], reg.shape[1] - 2 * u["feather_px"]), bool),
                                u["feather_px"]), u["feather_px"])[..., None] if min(reg.shape[:2]) > 2 * u["feather_px"] + 4 else 0
            reg = reg + u["amount"] * (reg - bl_) * al
            out[max(0, y0):min(h, y1), max(0, x0):min(w, x1)] = np.clip(reg + 0.5, 0, 255).astype(np.uint8)
            n["sharpen"] += 1
    from built_mask import draw_pylon
    ps = rp["pylon_strip"]
    for px_, py_, hh in (cfg["ai_recolour"].get("pylons") or {}).get(d) or []:   # 05f's drawn pylons stay on top
        a = max(0, py_ - oy - hh - ps["above_px"])
        b = min(h, py_ - oy + ps["below_px"])
        blk = np.array(out[a:b])
        # 05f's mean fill left a pale smeared column under each pylon: rebuild it from the texture left and right of it
        W_, cx = ps["width_px"], px_ - ox
        x0_, x1_ = cx - W_ // 2, cx + W_ - W_ // 2
        if x0_ - W_ >= 0 and x1_ + W_ <= w:
            t_ = np.linspace(0, 1, W_)[None, :, None]
            # mirrored at each side: continuous with the px right next to the strip
            left, right = blk[:, x0_ - W_:x0_][:, ::-1].astype(np.float32), blk[:, x1_:x1_ + W_][:, ::-1].astype(np.float32)
            new = left * (1 - t_) + right * t_
            fy = np.minimum(np.arange(b - a), (b - a - 1) - np.arange(b - a))
            vy = np.clip(fy / ps["feather_px"], 0, 1)[:, None, None]   # fade in / out at the top and bottom
            blk[:, x0_:x1_] = np.clip(blk[:, x0_:x1_] * (1 - vy) + new * vy + 0.5, 0, 255).astype(np.uint8)
        draw_pylon(blk, px_ - ox, py_ - oy - a, hh, cfg["ai_recolour"]["pylon_style"])
        out[a:b] = blk
    t = cfg["stitch"]["tiff"]
    tmp = tif.with_suffix(".tmp.tif")
    pyvips.Image.new_from_memory(out, w, h, 3, "uchar").copy(interpretation="srgb").tiffsave(
        str(tmp), compression=t["compression"], tile=True, tile_width=t["tile_px"], tile_height=t["tile_px"], bigtiff=True)
    del out
    tmp.replace(tif)
    js.write_text(json.dumps({**meta, "repair": n}, indent=1), "utf-8")
    print(f"{tif.name}: {w}x{h}, repaired {n} ({len(faults)} QC spots on the input)")
    return 0


def reforest(cfg: dict[str, Any], d: str, pre: Any, out: np.ndarray, tree: np.ndarray, w: int, h: int,
             meta: dict[str, Any]) -> int:
    """05f's tree fills (flat render crowns in boxes) -> real AI forest copied from a nearby clean forest patch, per tile,
    feathered. Fill px = where 05f changed the picture (preclean vs its output) on rendered trees."""
    rf = cfg["qc"]["repair"]["reforest"]
    pc = pre.with_name(pre.name.replace("_prerepair", "_preclean"))
    if not rf["enabled"] or not pc.exists():
        return 0
    q, T = rf["q"], rf["tile_px"]
    a_ = pyvips.Image.new_from_file(str(pre))[:3].shrink(q, q).numpy().astype(np.int16)
    b_ = pyvips.Image.new_from_file(str(pc))[:3].shrink(q, q).numpy().astype(np.int16)
    H, W = min(a_.shape[0], h // q), min(a_.shape[1], w // q)
    a_, b_ = a_[:H, :W], b_[:H, :W]
    tc = tree[: H * q, : W * q].reshape(H, q, W, q).mean((1, 3)) > 0.5
    cov = np.zeros((H, W), bool)
    for x0, y0, x1, y1 in meta.get("cover_px") or [[0, 0, w, h]]:
        cov[y0 // q: y1 // q, x0 // q: x1 // q] = True
    diff = np.abs(a_ - b_).max(-1) > rf["diff"]
    diff = box_sum(diff.astype(np.float32), 2, "constant") / 25 > rf["diff_share"]
    fillc = diff & tc & cov
    clean = ~(box_sum(diff.astype(np.float32), rf["clean_far"], "constant") > 0.5) & tc & cov & (a_.max(-1) > 8)
    Tc, R = T // q, rf["search_px"] // q
    offs = sorted({(dy, dx) for dy in range(-R, R + 1, Tc // 2) for dx in range(-R, R + 1, Tc // 2) if (dy, dx) != (0, 0)},
                  key=lambda o: o[0] ** 2 + o[1] ** 2)
    n = 0
    fp = rf["feather_px"]
    for ty in range(0, H, Tc):
        for tx in range(0, W, Tc):
            m = fillc[ty:ty + Tc, tx:tx + Tc]
            if m.mean() < rf["min_share"]:
                continue
            ys, xs = np.nonzero(m)
            best = None
            for dy, dx in offs:
                yy, xx = ys + ty + dy, xs + tx + dx
                if yy.min() < 0 or xx.min() < 0 or yy.max() >= H or xx.max() >= W:
                    continue
                if clean[yy, xx].mean() >= rf["donor_share"]:
                    best = (dy, dx)
                    break
            if best is None:
                continue
            dy, dx = best[0] * q, best[1] * q
            y0, x0 = ty * q - fp, tx * q - fp
            y1, x1 = min(h, (ty + Tc) * q + fp), min(w, (tx + Tc) * q + fp)
            y0, x0 = max(0, y0), max(0, x0)
            if y0 + dy < 0 or x0 + dx < 0 or y1 + dy > h or x1 + dx > w:
                continue
            mm = np.zeros((y1 - y0, x1 - x0), np.float32)
            mf = np.repeat(np.repeat(m, q, 0), q, 1)
            oy_, ox_ = ty * q - y0, tx * q - x0
            mm[oy_:oy_ + mf.shape[0], ox_:ox_ + mf.shape[1]] = mf[: mm.shape[0] - oy_, : mm.shape[1] - ox_]
            al = feather(box_sum(mm, fp // 2, "constant") > 0.5, fp)[..., None]
            dst = out[y0:y1, x0:x1].astype(np.float32)
            src = out[y0 + dy:y1 + dy, x0 + dx:x1 + dx].astype(np.float32)
            out[y0:y1, x0:x1] = np.clip(dst * (1 - al) + src * al + 0.5, 0, 255).astype(np.uint8)
            n += 1
    print(f"  reforest: {n} tiles", flush=True)
    return n


def edge_fix(cfg: dict[str, Any], out: np.ndarray, x0: int, y0: int, x1: int, y1: int, w: int, h: int) -> int:
    """Find the straight colour step in the box (row or column), spread it over ramp_px both sides."""
    e = cfg["qc"]["repair"]["edge"]
    R, k = e["ramp_px"], e["k_px"]
    a0, b0, a1, b1 = max(0, x0 - R), max(0, y0 - R), min(w, x1 + R), min(h, y1 + R)
    reg = out[b0:b1, a0:a1].astype(np.float32)
    if min(reg.shape[:2]) < 2 * k + 8:
        return 0
    drawn = reg.max(-1) >= 8   # undrawn (black, outside the cover) px: never measured, never changed
    if drawn.mean() < 0.5:
        return 0
    best = None
    for ax in (0, 1):
        r = reg if ax == 0 else reg.transpose(1, 0, 2)
        dw = (drawn if ax == 0 else drawn.T).astype(np.float32)
        lo, hi = (y0 - b0, y1 - b0) if ax == 0 else (x0 - a0, x1 - a0)
        prof = (r * dw[..., None]).sum(1) / np.maximum(dw.sum(1), 1)[:, None]   # mean drawn colour per line
        for p in range(max(k, lo), min(r.shape[0] - k, hi)):
            s = np.linalg.norm(prof[p - k:p].mean(0) - prof[p:p + k].mean(0))
            if best is None or s > best[0]:
                best = (s, ax, p)
    if best is None or best[0] < e["min_step"]:
        return 0
    _, ax, p = best
    r = reg if ax == 0 else reg.transpose(1, 0, 2).copy()
    dw = (drawn if ax == 0 else drawn.T).astype(np.float32)
    n_al = r.shape[1]
    nu, nd = dw[p - k:p].sum(0), dw[p:p + k].sum(0)
    up = (r[p - k:p] * dw[p - k:p, :, None]).sum(0) / np.maximum(nu, 1)[:, None]   # per position along the line
    dn = (r[p:p + k] * dw[p:p + k, :, None]).sum(0) / np.maximum(nd, 1)[:, None]
    okp = (nu > k * 0.8) & (nd > k * 0.8)   # both sides drawn there
    sm = e["smooth_px"]
    kern = np.ones(2 * sm + 1) / (2 * sm + 1)
    dd = np.pad(up - dn, ((sm, sm), (0, 0)), mode="edge")
    delta = np.stack([np.convolve(dd[:, i], kern, "valid") for i in range(3)], -1)   # smoothed along the line
    lo_al, hi_al = (x0 - a0, x1 - a0) if ax == 0 else (y0 - b0, y1 - b0)
    pos = np.arange(n_al)
    taper = np.clip(np.minimum(pos - lo_al + e["taper_px"], hi_al + e["taper_px"] - pos) / e["taper_px"], 0, 1)
    taper *= np.convolve(np.pad(okp.astype(np.float32), sm, mode="edge"), kern, "valid")   # fades out where a side is undrawn
    dist = np.arange(r.shape[0]) - p + 0.5
    ramp = np.clip(1 - np.abs(dist) / R, 0, 1)
    side = np.where(dist < 0, -0.5, 0.5)
    r += (side * ramp)[:, None, None] * (delta * taper[:, None])[None] * dw[..., None]   # drawn px only
    reg = r if ax == 0 else r.transpose(1, 0, 2)
    out[b0:b1, a0:a1] = np.clip(reg + 0.5, 0, 255).astype(np.uint8)
    return 1


if __name__ == "__main__":
    sys.exit(main())
