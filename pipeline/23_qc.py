"""#24 quality control: find drawing faults in a district's final mosaic before it goes into the city (config qc).

Owner 2026-11-20: every newly drawn area is checked before 20_city merges it; every flagged spot is fixed (05g_repair)
or accepted (config qc.accept). Reads out/mosaic/<d>_<city.style>.tif + its Z4b / B layers, roadcls, render mask, built
mask, cover. Works on q x q px cells (qc.q), blocks of qc.block cells. Fault types:
  grey     dull grey / grey-blue patch on trees or green (render says tree / grass, picture is grey)
  edge     hard straight box or window edge (long axis-aligned colour step the Z4b input does not have)
  dark     dark slate rectangle on an open field
  fake     invented buildings on an open field (house-like detail where the input is a plain field)
  mush     blurry low-detail area (far less detail than the district's own drawing of that ground class)
  streak   smeared striped area (axis-aligned streaks the input does not have)
  hole     undrawn px (black) inside the cover, not touching the map edge
  ghost    see-through double picture where two districts blend (city overlap, both visible, very different)
Writes out/qa/qc/<d>/faults.json + report.html (count per type, crop + ?at= link per spot) + faults.png (cell mask
per type, read by 05g_repair). Exit 1 with --gate when a fault is neither gone nor accepted.

  .venv/Scripts/python pipeline/23_qc.py --district northeast [--gate] [--no-crops]
"""
from __future__ import annotations

import html
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pyvips
from PIL import Image, ImageDraw

from built_mask import oklab, real_mask
from common import base_args, load_config, path

Image.MAX_IMAGE_PIXELS = None
TYPES = ["grey", "edge", "dark", "fake", "mush", "streak", "hole", "ghost"]


def npy(im: pyvips.Image) -> np.ndarray:
    a = im.numpy()
    return a if a.ndim == 3 else a[..., None]


def bsum(m: np.ndarray, r: int, axis: int | None = None) -> np.ndarray:
    """Box sum with radius r (zero outside), 2D or along one axis."""
    m = m.astype(np.float32)
    axes = [0, 1] if axis is None else [axis]
    for ax in axes:
        c = np.cumsum(np.pad(m, [(r + 1, r) if a == ax else (0, 0) for a in range(m.ndim)]), axis=ax)
        n = m.shape[ax]
        m = np.take(c, np.arange(2 * r + 1, 2 * r + 1 + n), axis=ax) - np.take(c, np.arange(0, n), axis=ax)
    return m


def blocks(m: np.ndarray, b: int) -> np.ndarray:
    """Mean of m over b x b cell blocks (partial blocks padded with 0)."""
    h, w = m.shape
    H, W = -(-h // b), -(-w // b)
    p = np.zeros((H * b, W * b), np.float32)
    p[:h, :w] = m
    return p.reshape(H, b, W, b).mean((1, 3))


def components(m: np.ndarray) -> list[tuple[int, int, int, int, int]]:
    """8-connected components of a small bool grid -> (y0, x0, y1, x1, n)."""
    seen = np.zeros_like(m, bool)
    out = []
    H, W = m.shape
    for y, x in zip(*np.nonzero(m)):
        if seen[y, x]:
            continue
        st, seen[y, x] = [(y, x)], True
        y0, x0, y1, x1, n = y, x, y, x, 0
        while st:
            cy, cx = st.pop()
            n += 1
            y0, x0, y1, x1 = min(y0, cy), min(x0, cx), max(y1, cy), max(x1, cx)
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    ny, nx = cy + dy, cx + dx
                    if 0 <= ny < H and 0 <= nx < W and m[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        st.append((ny, nx))
        out.append((int(y0), int(x0), int(y1) + 1, int(x1) + 1, n))
    return out


def grow(m: np.ndarray, r: int) -> np.ndarray:
    return bsum(m, r) > 0.5


def render_buildings(cfg: dict[str, Any], d: str) -> np.ndarray:
    """Real buildings / structures = px the 3D render shows above ground that are not trees (roadcls 255, render mask
    bit 1 off). built_mask() marks everything outside Frankfurt as built (no-fake guard), so it can't be used here."""
    mos = path(cfg, "mosaic")
    rc = np.asarray(Image.open(mos / f"{d}_roadcls.png")) == 255
    rm = np.asarray(Image.open(mos / f"{d}_{cfg['roads_stamp']['v3']['mask_file']}.png"))
    del rc, rm   # "not ground and not tree" also hits the gaps between tree crowns: the render's own structure px only
    return real_mask(cfg, d)


def load(cfg: dict[str, Any], d: str, q: int, tif: Path | None = None) -> dict[str, Any]:
    """District layers at q x q cells (colour = box mean; classes / masks = any / nearest)."""
    mos, st = path(cfg, "mosaic"), cfg["city"]["style"]
    meta = json.loads((mos / f"{d}_{st}.json").read_text("utf-8"))
    F = pyvips.Image.new_from_file(str(tif or mos / f"{d}_{st}.tif"))[:3]
    Z = pyvips.Image.new_from_file(str(mos / f"{d}_Z4b.tif"))[:3]
    w, h = F.width, F.height
    H, W = h // q, w // q
    out: dict[str, Any] = {"meta": meta, "w": w, "h": h, "H": H, "W": W}

    def detail(im: pyvips.Image) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        L = im.colourspace("b-w")[0].cast("float")
        hf = (L - L.gaussblur(1.2)).abs().shrink(q, q)
        gx = L.conv(pyvips.Image.new_from_array([[-1.0, 0.0, 1.0]])).abs().shrink(q, q)
        gy = L.conv(pyvips.Image.new_from_array([[-1.0], [0.0], [1.0]])).abs().shrink(q, q)
        return (npy(hf)[:H, :W, 0], npy(gx)[:H, :W, 0], npy(gy)[:H, :W, 0])

    out["F"] = npy(F.shrink(q, q).cast("uchar"))[:H, :W]
    out["Z"] = npy(Z.shrink(q, q).cast("uchar"))[:H, :W]
    out["hf"], out["gx"], out["gy"] = detail(F)
    out["zhf"], out["zgx"], out["zgy"] = detail(Z)
    black = (F.bandor() < 8).cast("uchar").shrink(q, q)   # share of black px per cell
    out["black"] = npy(black)[:H, :W, 0] > 200   # cell (almost) all black px, not ink outlines
    rc = np.asarray(Image.open(mos / f"{d}_roadcls.png"))
    out["cls"] = rc[: H * q: q, : W * q: q][:H, :W]
    rm = np.asarray(Image.open(mos / f"{d}_{cfg['roads_stamp']['v3']['mask_file']}.png"))
    out["tree"] = ((rm & 1) > 0)[: H * q, : W * q].reshape(H, q, W, q).mean((1, 3)) > 0.5
    del rm
    bm = render_buildings(cfg, d)
    out["bm"] = bm[: H * q, : W * q].reshape(H, q, W, q).any((1, 3))
    del bm
    cov = np.zeros((H, W), bool)
    for a, b, c, e in meta.get("cover_px") or [[0, 0, w, h]]:
        cov[b // q: e // q, a // q: c // q] = True
    out["cov"] = cov
    return out


def find(cfg: dict[str, Any], d: str, tif: Path | None = None) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, np.ndarray]]:
    c = cfg["qc"]
    q, B = c["q"], c["block"]
    D = load(cfg, d, q, tif)
    H, W = D["H"], D["W"]
    names = list(cfg["osm_ground"]["classes"].keys()) if "osm_ground" in cfg else []
    cid = {n: i for i, n in enumerate(names)}

    def ids(ns: list[str]) -> np.ndarray:
        return np.isin(D["cls"], [cid[n] for n in ns if n in cid])

    lab = oklab(D["F"])
    L, A, Bb = lab[..., 0], lab[..., 1], lab[..., 2]
    C = np.hypot(A, Bb)
    zl = oklab(D["Z"])
    drawn = D["cov"] & ~D["black"] & (D["F"].max(-1) > 0)
    inner = ~grow(~D["cov"], c["edge_margin_cells"]) & drawn   # away from the map edge (owner: edge look unchanged)
    water = ids(c["water_classes"])
    veg = (D["tree"] | ids(c["veg_classes"])) & ~D["bm"] & ~water
    nearb = grow(D["bm"], c["field"]["bld_far_cells"])
    field = ids(c["field"]["classes"]) & ~D["tree"] & ~nearb & ~water
    masks = {t: np.zeros((-(-H // B), -(-W // B)), bool) for t in TYPES}

    def bl(m: np.ndarray) -> np.ndarray:
        return blocks(m, B)

    # grey: tree / green px drawn grey or grey-blue
    g = c["grey"]
    grey_px = (C < g["c_max"]) & (L > g["l_min"]) & (L < g["l_max"]) & veg & inner
    vb = bl(veg & inner)
    masks["grey"] = (bl(grey_px) > g["share"] * np.maximum(vb, 1e-6)) & (vb > g["veg_share"])
    # dark slate field + fake buildings on fields
    f = c["field"]
    fb = bl(field & inner)
    dark_px = field & inner & (L < f["dark_l"]) & (C < f["dark_c"])
    masks["dark"] = (bl(dark_px) > f["dark_share"] * np.maximum(fb, 1e-6)) & (fb > f["share"])
    house = house_px(lab, f) & field & inner & ~grow(house_px(zl, f), 2)   # not where the photo has a house too   # wall white / roof red on open land the render has no building on
    masks["fake"] = (bl(house) > f["fake_share"] * np.maximum(fb, 1e-6)) & (fb > f["share"]) &         (bl(D["hf"] * field * inner) / np.maximum(fb, 1e-6) > f["fake_hf"]) &         (bl(D["zhf"] * field * inner) / np.maximum(fb, 1e-6) < f["fake_zhf"])   # the photo input there is a plain field
    # mush: far less detail than the district's own drawing of the same ground group
    m = c["mush"]
    hb, zb = bl(D["hf"] * inner), bl(D["zhf"] * inner)
    ib = bl(inner)
    groups = {"tree": D["tree"] & ~D["bm"], "garden": ids(m["garden_classes"]) & ~D["tree"], "built": D["bm"]}
    for gname, gm in groups.items():
        gb = bl(gm & inner)
        ok = gb > m["share"]
        if ok.sum() < 20:
            continue
        hfg = bl(D["hf"] * (gm & inner)) / np.maximum(gb, 1e-6)
        zfg = bl(D["zhf"] * (gm & inner)) / np.maximum(gb, 1e-6)
        med = float(np.median(hfg[ok]))
        masks["mush"] |= ok & (hfg < m["ratio"] * med) & (zfg > m["z_ratio"] * float(np.median(zfg[ok])))
    del hb, zb
    # streak: axis-aligned smear (gradient almost only along one axis) the input does not have
    s = c["streak"]
    ex, ey, zx, zy = bl(D["gx"] * inner), bl(D["gy"] * inner), bl(D["zgx"] * inner), bl(D["zgy"] * inner)
    en = (ex + ey) / np.maximum(ib, 1e-6)
    rat, zrat = ey / np.maximum(ex + ey, 1e-6), zy / np.maximum(zx + zy, 1e-6)
    masks["streak"] = (ib > 0.8) & (en > s["e_min"]) & (np.abs(rat - 0.5) > s["aniso"]) & (np.abs(zrat - 0.5) < s["z_aniso"])
    # hole: black px inside the cover, not connected to the outside
    hb_ = D["black"] & D["cov"]
    hk = bl(hb_) > c["hole"]["share"]
    out_b = bl(~D["cov"]) > 0
    masks["hole"] = hk
    # edge: long straight horizontal / vertical colour steps (window / patch boxes)
    e = c["edge"]
    k = e["k_cells"]
    labw = np.concatenate([lab[..., :1], lab[..., 1:] * e["ab_w"]], -1) * inner[..., None]
    zlw = np.concatenate([zl[..., :1], zl[..., 1:] * e["ab_w"]], -1) * inner[..., None]
    for ax in (0, 1):
        def step(x: np.ndarray, wm: np.ndarray) -> np.ndarray:
            """|mean of the k cells before - mean of the k cells after| each position along ax (weights wm)."""
            def cs0(v: np.ndarray) -> np.ndarray:
                p = np.pad(v, [(k, k) if a == ax else (0, 0) for a in range(v.ndim)])
                c_ = np.cumsum(p, axis=ax)
                return np.concatenate([np.zeros_like(np.take(c_, [0], axis=ax)), c_], axis=ax)
            n = x.shape[ax]
            i = np.arange(n)
            sx, sw = cs0(x), cs0(wm)
            def seg(v: np.ndarray, lo: int, hi: int) -> np.ndarray:
                return np.take(v, i + hi, axis=ax) - np.take(v, i + lo, axis=ax)
            sb, cb = seg(sx, 0, k), seg(sw, 0, k)
            sa, ca = seg(sx, k, 2 * k), seg(sw, k, 2 * k)
            ok = (cb >= k * 0.9) & (ca >= k * 0.9)
            dv = sb / np.maximum(cb, 1)[..., None] - sa / np.maximum(ca, 1)[..., None]
            return dv * ok[..., None]
        wm = inner.astype(np.float32)
        oth = 1 - ax
        R = e["run_cells"] // 2

        def along(v: np.ndarray) -> np.ndarray:  # signed step averaged along the edge line: texture cancels, a box edge stays
            return np.linalg.norm(np.stack([bsum(v[..., i], R, axis=oth) for i in range(3)], -1), axis=-1) / (2 * R + 1)
        sf, sz = along(step(labw, wm)), along(step(zlw, wm))
        ec = (sf > e["t"]) & (sf > e["z_mult"] * sz + e["z_add"]) & ~grow(water, 2) & ~grow(D["bm"], e["bld_cells"])
        # a block counts only if one line of it (row for a horizontal edge, column for a vertical one) is mostly edge
        Hb, Wb = -(-H // B), -(-W // B)
        pe = np.zeros((Hb * B, Wb * B), bool)
        pe[:H, :W] = ec
        r4 = pe.reshape(Hb, B, Wb, B)
        line = (r4.sum(3).max(1) if ax == 0 else r4.sum(1).max(2)) >= e["line_share"] * B
        edge_blk = line if ax == 0 else edge_blk | line
    masks["edge"] = edge_blk
    # ghost: city overlap with another district, both blended in (20_city feather), very different pictures
    masks["ghost"] = ghost_blocks(cfg, d, D, q, B)
    for t in masks:
        if t != "hole":
            masks[t] &= bl(inner) > 0.3
    faults = []
    ox, oy = D["meta"]["origin_px"]
    ax0, ay0 = anchor(cfg)
    accept = set((c.get("accept") or {}).get(d) or []) | set(accepted_file(cfg).get(d, {}))
    for t in TYPES:
        mb = masks[t]
        for y0, x0, y1, x1, n in components(mb):
            if t == "hole":
                ring = out_b[max(0, y0 - 1):y1 + 1, max(0, x0 - 1):x1 + 1]
                if ring.any():
                    continue   # touches the map edge (edge look stays as it is)
            if n < c["min_blocks"].get(t, c["min_blocks"]["default"]):
                continue
            px = [x0 * B * q + ox, y0 * B * q + oy, x1 * B * q + ox, y1 * B * q + oy]
            cx, cy = (px[0] + px[2]) // 2, (px[1] + px[3]) // 2
            key = f"{t}@{round(cx - ax0, -2)},{round(cy - ay0, -2)}"
            faults.append({"key": key, "type": t, "district": d, "box_px": px, "blocks": n,
                           "at": f"{cx - ax0},{cy - ay0},0.5", "accepted": key in accept})
    return faults, D, masks


def house_px(lab: np.ndarray, f: dict[str, Any]) -> np.ndarray:
    """Px drawn like a house: light wall (high L, low chroma) or a red / terracotta roof."""
    L, A, B = lab[..., 0], lab[..., 1], lab[..., 2]
    C = np.hypot(A, B)
    return ((L > f["wall_l"]) & (C < f["wall_c"])) | ((A > f["roof_a"]) & (C > f["roof_c"]))


def accepted_file(cfg: dict[str, Any]) -> dict[str, dict[str, str]]:
    """config qc.accept_file: {district: {fault key: reason}} (spots looked at and accepted as they are)."""
    import yaml
    from common import ROOT
    f = ROOT / cfg["qc"]["accept_file"]
    return (yaml.safe_load(f.read_text("utf-8")) or {}) if f.exists() else {}


def anchor(cfg: dict[str, Any]) -> tuple[int, int]:
    a = cfg["city"]["anchor"]
    m = json.loads((path(cfg, "mosaic") / f"{a}_{cfg['city']['style']}.json").read_text("utf-8"))
    return tuple(m["origin_px"])  # type: ignore[return-value]


def ghost_blocks(cfg: dict[str, Any], d: str, D: dict[str, Any], q: int, B: int) -> np.ndarray:
    g = cfg["qc"]["ghost"]
    H, W = D["H"], D["W"]
    res = np.zeros((-(-H // B), -(-W // B)), bool)
    mos, st = path(cfg, "mosaic"), cfg["city"]["style"]
    ox, oy = D["meta"]["origin_px"]
    fe = cfg["city"]["feather_px"] // q
    lab = oklab(D["F"])

    def ramp(cov: np.ndarray) -> np.ndarray:
        # 20_city weight ~ min(dist to cover edge, feather) / feather along rows x columns
        wx = np.minimum(bsum(cov, fe, axis=1) / (2 * fe + 1), 1)
        wy = np.minimum(bsum(cov, fe, axis=0) / (2 * fe + 1), 1)
        return np.clip((wx - 0.5) * 2, 0, 1) * np.clip((wy - 0.5) * 2, 0, 1) * cov
    wa = ramp(D["cov"])
    for o in cfg["city"]["districts"]:
        if o == d or o in (cfg["qc"].get("not_in_city") or []):
            continue
        tf, js = mos / f"{o}_{st}.tif", mos / f"{o}_{st}.json"
        if not (tf.exists() and js.exists()):
            continue
        mo = json.loads(js.read_text("utf-8"))
        (px, py), (pw, ph) = mo["origin_px"], mo["size_px"]
        x0, y0 = max(ox, px), max(oy, py)
        x1, y1 = min(ox + W * q, px + pw), min(oy + H * q, py + ph)
        if x1 - x0 < 4 * q * B or y1 - y0 < 4 * q * B:
            continue
        cov = np.zeros((H, W), bool)
        for a, b, c_, e in mo.get("cover_px") or [[0, 0, pw, ph]]:
            ca, cb, cc, ce = (a + px - ox) // q, (b + py - oy) // q, (c_ + px - ox) // q, (e + py - oy) // q
            cov[max(0, cb):max(0, ce), max(0, ca):max(0, cc)] = True
        both = cov & D["cov"]
        if not both.any():
            continue
        wb = ramp(cov)
        order = cfg["city"]["districts"]
        if cfg["city"].get("priority"):   # #24 round 4: 20_city lets the earlier district win (later ones fill its ramp)
            if order.index(o) < order.index(d):
                vb, va = wb, (1 - wb) * wa
            else:
                va, vb = wa, (1 - wa) * wb
            share = vb / np.maximum(va + vb, 1e-6)
        else:
            share = wb / np.maximum(wa + wb, 1e-6)
        mix = both & (share > g["mix_lo"]) & (share < g["mix_hi"])
        if mix.sum() < B * B:
            continue
        ys, xs = np.nonzero(mix)
        r0, r1, c0, c1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
        oi = pyvips.Image.new_from_file(str(tf))[:3]
        cx0, cy0 = ox + c0 * q - px, oy + r0 * q - py
        cw, ch = (c1 - c0) * q, (r1 - r0) * q
        ax0, ay0 = max(0, cx0), max(0, cy0)
        ax1, ay1 = min(oi.width, cx0 + cw), min(oi.height, cy0 + ch)
        if ax1 <= ax0 or ay1 <= ay0:
            continue
        sub = np.zeros((r1 - r0, c1 - c0, 3), np.uint8)
        part = npy(oi.crop(ax0, ay0, ax1 - ax0, ay1 - ay0).shrink(q, q).cast("uchar"))
        sy, sx = (ay0 - cy0) // q, (ax0 - cx0) // q
        hh, ww = min(part.shape[0], sub.shape[0] - sy), min(part.shape[1], sub.shape[1] - sx)
        sub[sy:sy + hh, sx:sx + ww] = part[:hh, :ww]
        olab = oklab(sub)
        r = g["lp_cells"]
        n = bsum(np.ones(sub.shape[:2]), r)
        la = np.stack([bsum(lab[r0:r1, c0:c1, i], r) for i in range(3)], -1) / n[..., None]
        lb = np.stack([bsum(olab[..., i], r) for i in range(3)], -1) / n[..., None]
        diff = np.linalg.norm((la - lb) * np.array([1, 2, 2]), axis=-1)
        bad = np.zeros((H, W), bool)
        bad[r0:r1, c0:c1] = (diff > g["t"]) & mix[r0:r1, c0:c1] & (sub.max(-1) > 8)
        res |= (blocks(bad, B) > g["share"]) & (blocks(mix, B) > 0.5)
    return res


def report(cfg: dict[str, Any], d: str, faults: list[dict[str, Any]], masks: dict[str, np.ndarray], crops: bool) -> Path:
    qd = path(cfg, "qa") / "qc" / d
    qd.mkdir(parents=True, exist_ok=True)
    c = cfg["qc"]
    (qd / "faults.json").write_text(json.dumps(faults, indent=1), "utf-8")
    # mask picture: one bit per type at block resolution (05g_repair reads it)
    bits = np.zeros(next(iter(masks.values())).shape, np.uint8)
    for i, t in enumerate(TYPES):
        bits |= masks[t].astype(np.uint8) << i
    Image.fromarray(bits).save(qd / "faults.png")
    counts = {t: sum(1 for f in faults if f["type"] == t) for t in TYPES}
    site = c["site"]
    overview(cfg, d, faults, qd / "overview.jpg")
    rows = []
    if crops:
        mos, st = path(cfg, "mosaic"), cfg["city"]["style"]
        im = pyvips.Image.new_from_file(str(mos / f"{d}_{st}.tif"))[:3]
        meta = json.loads((mos / f"{d}_{st}.json").read_text("utf-8"))
        ox, oy = meta["origin_px"]
        for i, f in enumerate(faults):
            x0, y0, x1, y1 = f["box_px"]
            pad = max(c["crop_pad_px"], (x1 - x0) // 2, (y1 - y0) // 2)
            a, b = max(0, x0 - ox - pad), max(0, y0 - oy - pad)
            e, g = min(im.width, x1 - ox + pad), min(im.height, y1 - oy + pad)
            sc = min(0.5, c["crop_max_px"] / max(e - a, g - b))
            p = Image.fromarray(npy(im.crop(a, b, e - a, g - b).resize(sc))[..., :3])
            dr = ImageDraw.Draw(p)
            dr.rectangle([(x0 - ox - a) * sc, (y0 - oy - b) * sc, (x1 - ox - a) * sc, (y1 - oy - b) * sc], outline=(255, 0, 0), width=2)
            p.save(qd / f"f{i:03d}.jpg", quality=85)
    for i, f in enumerate(faults):
        img = f'<img src="f{i:03d}.jpg" loading="lazy">' if crops else ""
        st_ = "accepted" if f["accepted"] else "open"
        rows.append(f'<div class="f"><b>{i} {f["type"]}</b> ({st_}) <a href="{site}?at={f["at"]}">?at={f["at"]}</a><br>{img}</div>')
    cs = " · ".join(f"{t} {n}" for t, n in counts.items() if n)
    (qd / "report.html").write_text(
        f'<!doctype html><meta charset="utf-8"><title>QC {html.escape(d)}</title><style>body{{font:14px sans-serif;margin:16px}}'
        f'.f{{display:inline-block;margin:6px;vertical-align:top}}img{{max-width:420px;display:block}}</style>'
        f'<h1>QC {html.escape(d)}: {len(faults)} spots</h1><p>{cs}</p>' + "".join(rows), "utf-8")
    return qd


COL = {"grey": (0, 160, 255), "edge": (255, 0, 0), "dark": (255, 0, 255), "fake": (255, 140, 0), "mush": (255, 255, 0),
       "streak": (0, 255, 255), "hole": (255, 255, 255), "ghost": (140, 0, 255)}


def overview(cfg: dict[str, Any], d: str, faults: list[dict[str, Any]], out: Path) -> None:
    """Whole district at qc.overview_px wide with one box per spot (colour = type)."""
    mos, st = path(cfg, "mosaic"), cfg["city"]["style"]
    im = pyvips.Image.new_from_file(str(mos / f"{d}_{st}.tif"))[:3]
    ox, oy = json.loads((mos / f"{d}_{st}.json").read_text("utf-8"))["origin_px"]
    sc = cfg["qc"]["overview_px"] / im.width
    p = Image.fromarray(npy(im.resize(sc))[..., :3])
    dr = ImageDraw.Draw(p)
    for i, f in enumerate(faults):
        x0, y0, x1, y1 = f["box_px"]
        bx = [(x0 - ox) * sc, (y0 - oy) * sc, (x1 - ox) * sc, (y1 - oy) * sc]
        dr.rectangle(bx, outline=COL[f["type"]], width=2)
        dr.text((bx[0] + 2, bx[1] + 1), str(i), fill=COL[f["type"]])
    p.save(out, quality=85)


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--gate", action="store_true", help="exit 1 if a spot is neither gone nor accepted (before 20_city)")
    ap.add_argument("--no-crops", action="store_true", help="skip the crop pictures in the report")
    args = ap.parse_args()
    cfg = load_config()
    ds = cfg["city"]["districts"] if args.district == "all" else [args.district]
    bad = 0
    for d in ds:
        if not (path(cfg, "mosaic") / f"{d}_{cfg['city']['style']}.tif").exists() or d in (cfg["qc"].get("skip") or []):
            continue
        faults, _, masks = find(cfg, d)
        qd = report(cfg, d, faults, masks, not args.no_crops)
        open_ = [f for f in faults if not f["accepted"]]
        counts = {t: sum(1 for f in faults if f["type"] == t) for t in TYPES}
        print(f"{d}: {len(faults)} spots ({len(open_)} open) {counts} -> {qd / 'report.html'}", flush=True)
        bad += len(open_)
    if args.gate and bad:
        print(f"QC gate: {bad} open spots (fix with 05g_repair or accept in config qc.accept)")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
