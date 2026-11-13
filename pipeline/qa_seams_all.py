"""#21 seam check for a whole district (config qa.seams_all) -> out/qa/seams_all/<district>/.

Finds EVERY seam in the final mosaic, scores each one and writes contact sheets + a ranked list:
- AI seams: 05b draws overlapping windows in checkerboard rounds and a window only paints px no earlier window
  painted (Pixel Berlin). So the final px "owner" = first window (in draw order) that covers it; ai_base
  districts (test, lora_test, and their own bases: pilot) are replayed first exactly like 05b does. Every
  boundary between two owners = one seam (window <-> window, old district AI <-> new AI).
- square seams: 05_stitch frame edges (feathered input, redrawn by the AI; checked anyway).
Score per piece (piece_px long), final AND input (config input, the AI's Z4b source) at the same line: colour step (band means either side) and hard edge (neighbour px diff), each the
max over offsets within +-band_px of the line, divided by the median of the same at control lines (ctrl_px away,
both sides, parallel); the final's ratio is divided by the input's (>= 1), so a bridge / road / bank lying on the
line does not count. 1.0 = like any line nearby; high = the AI made a jump there. A seam's score = its worst piece.
Outputs: overview.png (home-scale map, seams coloured by score, worst 10 numbered), contact_NN.png (one 2x crop per
seam at its worst piece, ranked), worst10.png (1x + 2x + context), seams.csv, worst10.md (viewer links ?at=x,y,s).
Inputs from the data checkout (env TF_DATA_ROOT or config qa.seams_all.data_root, default this repo); reads only.
"""
from __future__ import annotations

import csv
import json
import os
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pyvips
from PIL import Image, ImageDraw

from common import ROOT, base_args, box_sum, load_config, render_frame

Image.MAX_IMAGE_PIXELS = None


# --- owner map (who painted each px) -------------------------------------------------------------


def data_root(cfg: dict[str, Any]) -> Path:
    r = os.environ.get("TF_DATA_ROOT") or cfg["qa"]["seams_all"].get("data_root") or ""
    return Path(r) if r else ROOT


def mos_meta(mos: Path, d: str, style: str) -> dict[str, Any]:
    return json.loads((mos / f"{d}_{style}.json").read_text("utf-8"))


def bases_of(cfg: dict[str, Any], d: str) -> list[str]:
    b = cfg["districts"][d].get("ai_base") or []
    return [b] if isinstance(b, str) else list(b)


def near(m: np.ndarray, r: int) -> np.ndarray:
    """Px within a (2r+1)^2 box of any True px (as 05b's box(old, r) > 0)."""
    return box_sum(m.astype(np.float32), r) > 0.5


def paint(cfg: dict[str, Any], mos: Path, d: str, own: np.ndarray, origin: list[int], labels: list[str],
          seam_px: int = 0) -> None:
    """Paint district d's 05b windows into own (int32, -1 = nobody) placed at its mosaic origin; bases first.
    Mirrors 05b base_canvas / place_bases / run: first painter wins; later bases skip seam_px next to earlier ones."""
    src = cfg["ai_map"]["source_style"]
    n = cfg["ai_map"]["window_px"]
    do = mos_meta(mos, d, src)["origin_px"]
    ox, oy = do[0] - origin[0], do[1] - origin[1]
    dw, dh = mos_meta(mos, d, src)["size_px"]
    view = own[oy:oy + dh, ox:ox + dw]
    for b in bases_of(cfg, d):
        sub = np.full((dh, dw), -1, np.int32)
        paint(cfg, mos, b, sub, do, labels)
        take = (sub >= 0) & (view < 0)
        if seam_px and (view >= 0).any():
            take &= ~near(view >= 0, seam_px)
        view[take] = sub[take]
    wins = json.loads((Path(cfg["ai_map"]["workdir"]) / d / "meta.json").read_text("utf-8"))["windows"]
    for wi in wins:  # meta order = draw order (sorted by round, index)
        if wi.get("base"):
            continue
        labels.append(f"{d}:{wi['id']}")
        k = len(labels) - 1
        x0, y0 = wi["x0"], wi["y0"]
        v = view[y0:y0 + n, x0:x0 + n]
        v[v < 0] = k


def owner_map(cfg: dict[str, Any], mos: Path, d: str, h: int, w: int, origin: list[int]) -> tuple[np.ndarray, list[str]]:
    own = np.full((h, w), -1, np.int32)
    labels: list[str] = []
    seam_px = cfg["districts"][d].get("ai_base_seam_px", 0)
    # top level: same as 05b run (bases placed with seam_px, then this district's own windows)
    src = cfg["ai_map"]["source_style"]
    dw, dh = mos_meta(mos, d, src)["size_px"]
    assert (dw, dh) == (w, h), "final mosaic must match the AI source mosaic"
    paint(cfg, mos, d, own, origin, labels, seam_px)
    return own, labels


# --- seam segments --------------------------------------------------------------------------------


def runs(mask_xy: tuple[np.ndarray, np.ndarray], a: np.ndarray, b: np.ndarray, min_len: int) -> list[tuple]:
    """Boundary px (fixed coord f, running coord t) with owner pair (a, b) -> runs [(f, t0, t1, a, b)]."""
    f, t = mask_xy
    if not len(f):
        return []
    lo, hi = np.minimum(a, b), np.maximum(a, b)
    order = np.lexsort((t, hi, lo, f))
    f, t, lo, hi = f[order], t[order], lo[order], hi[order]
    brk = np.ones(len(f), bool)
    brk[1:] = (f[1:] != f[:-1]) | (lo[1:] != lo[:-1]) | (hi[1:] != hi[:-1]) | (t[1:] != t[:-1] + 1)
    starts = np.flatnonzero(brk)
    ends = np.r_[starts[1:], len(f)] - 1
    return [(int(f[s]), int(t[s]), int(t[e]) + 1, int(lo[s]), int(hi[s])) for s, e in zip(starts, ends)
            if t[e] + 1 - t[s] >= min_len]


def ai_segments(own: np.ndarray, min_len: int) -> list[dict[str, Any]]:
    segs = []
    # vertical lines: boundary between column x and x+1 (line at x + 0.5, scored at x)
    m = (own[:, :-1] != own[:, 1:]) & (own[:, :-1] >= 0) & (own[:, 1:] >= 0)
    y, x = np.nonzero(m)
    for f, t0, t1, a, b in runs((x, y), own[y, x], own[y, x + 1], min_len):
        segs.append({"o": "v", "f": f, "t0": t0, "t1": t1, "a": a, "b": b})
    m = (own[:-1] != own[1:]) & (own[:-1] >= 0) & (own[1:] >= 0)
    y, x = np.nonzero(m)
    for f, t0, t1, a, b in runs((y, x), own[y, x], own[y + 1, x], min_len):
        segs.append({"o": "h", "f": f, "t0": t0, "t1": t1, "a": a, "b": b})
    return segs


def square_segments(cfg: dict[str, Any], squares: list[str], origin: list[int], h: int, w: int,
                    min_len: int) -> list[dict[str, Any]]:
    """05_stitch frame edges that lie inside another square's frame (= a real join), clipped to the mosaic."""
    fr = {}
    for s in squares:
        x0, y0, fw, fh = render_frame(cfg, s)["px_window"]
        fr[s] = (x0 - origin[0], y0 - origin[1], x0 - origin[0] + fw, y0 - origin[1] + fh)
    segs = []
    for s, (x0, y0, x1, y1) in fr.items():
        for o, f, t0, t1 in (("v", x0, y0, y1), ("v", x1 - 1, y0, y1), ("h", y0, x0, x1), ("h", y1 - 1, x0, x1)):
            lim = w if o == "v" else h
            if not 0 < f < lim - 1:
                continue
            for s2, (a0, b0, a1, b1) in fr.items():
                if s2 == s:
                    continue
                inside = a0 < f < a1 - 1 if o == "v" else b0 < f < b1 - 1
                lo, hi = (max(t0, b0), min(t1, b1)) if o == "v" else (max(t0, a0), min(t1, a1))
                lo, hi = max(lo, 0), min(hi, h if o == "v" else w)
                if inside and hi - lo >= min_len:
                    segs.append({"o": o, "f": f, "t0": lo, "t1": hi, "sq": f"{s}|{s2}"})
    merged: list[dict[str, Any]] = []  # one segment per frame edge line (several squares overlap the same edge)
    for sg in sorted(segs, key=lambda g: (g["o"], g["f"], g["t0"])):
        m = merged[-1] if merged else None
        if m and m["o"] == sg["o"] and m["f"] == sg["f"] and sg["t0"] <= m["t1"]:
            m["t1"] = max(m["t1"], sg["t1"])
        else:
            merged.append(dict(sg))
    return merged


# --- scoring --------------------------------------------------------------------------------------


def profile(img: np.ndarray, o: str, f: int, t0: int, t1: int, r: int) -> np.ndarray | None:
    """Pixels across the line: (L, 2r, 3) float, index r-1 | r = the two px either side of the line."""
    h, w = img.shape[:2]
    if o == "v":
        if f - r + 1 < 0 or f + r + 1 > w:
            return None
        return img[t0:t1, f - r + 1:f + r + 1].astype(np.float32)
    if f - r + 1 < 0 or f + r + 1 > h:
        return None
    return img[f - r + 1:f + r + 1, t0:t1].astype(np.float32).transpose(1, 0, 2)


def line_vals(p: np.ndarray, c: int, band: int, w: int) -> tuple[float, float]:
    """Max colour step + max hard edge for lines at c + k, |k| <= band (c = index of the px left of the line)."""
    cm = p.mean(axis=0)                                           # (2r, 3) column means along the line
    cs = np.vstack([np.zeros((1, 3)), np.cumsum(cm, axis=0)])
    edge = np.linalg.norm(p[:, 1:] - p[:, :-1], axis=2).mean(axis=0)   # edge between i and i+1
    st, ed = 0.0, 0.0
    for k in range(-band, band + 1):
        i = c + k
        left = (cs[i + 1] - cs[i + 1 - w]) / w
        right = (cs[i + 1 + w] - cs[i + 1]) / w
        st = max(st, float(np.linalg.norm(left - right)))
        ed = max(ed, float(edge[i]))
    return st, ed


def score_piece(img: np.ndarray, o: str, f: int, t0: int, t1: int, q: dict[str, Any]) -> dict[str, float] | None:
    band, w = q["band_px"], q["step_w_px"]
    ctrl = q["ctrl_px"]
    r = max(ctrl) + band + w + 2
    p = profile(img, o, f, t0, t1, r)
    if p is None:  # near the mosaic edge: use the controls on the side that fits
        r2 = band + w + 2
        p = profile(img, o, f, t0, t1, r2)
        if p is None:
            return None
        r = r2
    s0, e0 = line_vals(p, r - 1, band, w)
    cs, ce = [], []
    for d in ctrl:
        for sgn in (-1, 1):
            c = r - 1 + sgn * d
            if c - band - w + 1 >= 0 and c + band + w + 1 < p.shape[1]:
                s, e = line_vals(p, c, band, w)
                cs.append(s)
                ce.append(e)
    if len(cs) < q["min_ctrl"]:
        lo = max(0, f - max(ctrl) - band - w - 2)
        # fall back: one-sided controls from a wider window clipped at the edge
        hi_lim = img.shape[1] if o == "v" else img.shape[0]
        hi = min(hi_lim, f + max(ctrl) + band + w + 3)
        sl = img[t0:t1, lo:hi] if o == "v" else img[lo:hi, t0:t1].transpose(1, 0, 2)
        p2 = sl.astype(np.float32)
        cl = f - lo
        for d in ctrl:
            for sgn in (-1, 1):
                c = cl + sgn * d
                if c - band - w + 1 >= 0 and c + band + w + 1 < p2.shape[1]:
                    s, e = line_vals(p2, c, band, w)
                    cs.append(s)
                    ce.append(e)
    if len(cs) < q["min_ctrl"]:
        return None
    ms, me = float(np.median(cs)), float(np.median(ce))
    rs, re_ = s0 / (ms + q["eps_step"]), e0 / (me + q["eps_edge"])
    return {"step": s0, "edge": e0, "ctrl_step": ms, "ctrl_edge": me, "r_step": rs, "r_edge": re_,
            "score": max(rs, re_)}


def pieces(seg: dict[str, Any], n: int) -> list[tuple[int, int]]:
    t0, t1 = seg["t0"], seg["t1"]
    k = max(1, round((t1 - t0) / n))
    cuts = [t0 + round(i * (t1 - t0) / k) for i in range(k + 1)]
    return list(zip(cuts[:-1], cuts[1:]))


# --- sheets ---------------------------------------------------------------------------------------


def crop_at(img: np.ndarray, cx: int, cy: int, cw: int, ch: int) -> tuple[np.ndarray, int, int]:
    h, w = img.shape[:2]
    x0 = min(max(cx - cw // 2, 0), w - cw)
    y0 = min(max(cy - ch // 2, 0), h - ch)
    return img[y0:y0 + ch, x0:x0 + cw], x0, y0


def tile(img: np.ndarray, s: dict[str, Any], cw: int, ch: int, z: int, ticks: bool = True) -> Image.Image:
    a, x0, y0 = crop_at(img, s["cx"], s["cy"], cw, ch)
    im = Image.fromarray(a).resize((cw * z, ch * z), Image.NEAREST)
    if ticks:  # seam position: short ticks on the crop border, never over the picture
        d = ImageDraw.Draw(im)
        if s["o"] == "v":
            x = (s["f"] + 1 - x0) * z
            d.line([(x, 0), (x, 5)], fill=(255, 0, 255), width=2)
            d.line([(x, im.height - 6), (x, im.height)], fill=(255, 0, 255), width=2)
        else:
            y = (s["f"] + 1 - y0) * z
            d.line([(0, y), (5, y)], fill=(255, 0, 255), width=2)
            d.line([(im.width - 6, y), (im.width, y)], fill=(255, 0, 255), width=2)
    return im


def sheet(cells: list[tuple[str, Image.Image]], ncol: int, label_h: int = 26, gap: int = 6) -> Image.Image:
    cw = max(im.width for _, im in cells)
    ch = max(im.height for _, im in cells) + label_h
    nrow = (len(cells) + ncol - 1) // ncol
    out = Image.new("RGB", (ncol * (cw + gap) + gap, nrow * (ch + gap) + gap), (30, 30, 30))
    d = ImageDraw.Draw(out)
    for i, (lab, im) in enumerate(cells):
        x, y = gap + (i % ncol) * (cw + gap), gap + (i // ncol) * (ch + gap)
        for j, line in enumerate(lab.split("\n")[:2]):
            d.text((x + 2, y + 1 + j * 12), line, fill=(240, 240, 240))
        out.paste(im, (x, y + label_h))
    return out


def colour(sc: float, lo: float, hi: float) -> tuple[int, int, int]:
    t = min(max((sc - lo) / (hi - lo), 0.0), 1.0)
    return (int(60 + 195 * t), int(220 - 190 * t), 60)


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    args = ap.parse_args()
    if not args.district:
        print("qa_seams_all needs --district")
        return 1
    cfg = load_config()
    q = cfg["qa"]["seams_all"]
    d = args.district
    root = data_root(cfg)
    mos = root / cfg["paths"]["mosaic"]
    out = root / cfg["paths"]["qa"] / q["out_dir"] / d
    final = q["final"]
    tif = mos / f"{d}_{final}.tif"
    done = out / "seams.csv"
    if done.exists() and not args.force and done.stat().st_mtime > tif.stat().st_mtime:
        print(f"{done} is newer than {tif.name}: nothing to do (--force to redo)")
        return 0
    out.mkdir(parents=True, exist_ok=True)
    meta = mos_meta(mos, d, final)
    origin = meta["origin_px"]
    v = pyvips.Image.new_from_file(str(tif))[0:3]
    img = np.ndarray(buffer=v.write_to_memory(), dtype=np.uint8, shape=(v.height, v.width, 3))
    h, w = img.shape[:2]
    vs = pyvips.Image.new_from_file(str(mos / f"{d}_{q['input']}.tif"))[0:3]
    src = np.ndarray(buffer=vs.write_to_memory(), dtype=np.uint8, shape=(vs.height, vs.width, 3))
    assert src.shape == img.shape, "input mosaic must match the final mosaic"
    print(f"{tif.name}: {w}x{h}", flush=True)

    own, labels = owner_map(cfg, mos, d, h, w, origin)
    segs = ai_segments(own, q["min_len_px"])
    for s in segs:
        la, lb = labels[s["a"]], labels[s["b"]]
        s["kind"] = "ai" if la.split(":")[0] == lb.split(":")[0] == d else "base"
        s["pair"] = f"{la}|{lb}"
    if q["squares"]:
        for s in square_segments(cfg, meta["squares"], origin, h, w, q["min_len_px"]):
            s["kind"], s["pair"] = "square", s.pop("sq")
            segs.append(s)
    print(f"{len(labels)} painted windows, {len(segs)} seam segments "
          f"({sum(s['kind'] == 'ai' for s in segs)} ai, {sum(s['kind'] == 'base' for s in segs)} base, "
          f"{sum(s['kind'] == 'square' for s in segs)} square)", flush=True)

    # score every piece of every segment
    rows = []
    for i, s in enumerate(segs):
        best = None
        for t0, t1 in pieces(s, q["piece_px"]):
            r = score_piece(img, s["o"], s["f"], t0, t1, q)
            ri = score_piece(src, s["o"], s["f"], t0, t1, q)
            if r is None or ri is None:
                continue
            r["in_step"], r["in_edge"] = ri["r_step"], ri["r_edge"]
            r["r_step"] /= max(ri["r_step"], 1.0)
            r["r_edge"] /= max(ri["r_edge"], 1.0)
            r["score"] = max(r["r_step"], r["r_edge"])
            r.update(t0=t0, t1=t1)
            if best is None or r["score"] > best["score"]:
                best = r
        if best is None:
            continue
        tm = (best["t0"] + best["t1"]) // 2
        cx, cy = (s["f"], tm) if s["o"] == "v" else (tm, s["f"])
        rows.append({"id": i, **{k: s[k] for k in ("kind", "o", "f", "t0", "t1", "pair")}, "cx": cx, "cy": cy,
                     **{k: round(best[k], 3) for k in ("score", "r_step", "r_edge", "in_step", "in_edge", "step", "edge", "ctrl_step", "ctrl_edge")},
                     "len": s["t1"] - s["t0"]})
    rows.sort(key=lambda r: -r["score"])
    for rank, r in enumerate(rows, 1):
        r["rank"] = rank
        r["link"] = q["link"].format(x=r["cx"], y=r["cy"], s=q["link_scale"])

    with done.open("w", newline="", encoding="utf-8") as fh:
        wr = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        wr.writeheader()
        wr.writerows(rows)

    # contact sheets: one crop per seam at its worst piece, ranked
    cw, ch = q["crop_px"]
    z = q["zoom"]
    per = q["per_sheet"]
    for old in out.glob("contact_*.png"):
        old.unlink()
    ns = 0
    for k in range(0, len(rows), per):
        cells = [(f"#{r['rank']} {r['kind']} s={r['score']:.2f} (st {r['r_step']:.1f} ed {r['r_edge']:.1f})\n"
                  f"x={r['cx']} y={r['cy']} {r['o']} len {r['len']}", tile(img, r, cw, ch, z)) for r in rows[k:k + per]]
        ns += 1
        sheet(cells, q["sheet_cols"]).save(out / f"contact_{ns:02d}.png")

    # worst 10: context (home-ish), 1x, 2x
    top = rows[:q["worst_n"]]
    cells = []
    for r in top:
        cw1, ch1 = q["worst_crop_px"]
        ctx = Image.fromarray(crop_at(img, r["cx"], r["cy"], cw1 * 4, ch1 * 4)[0]).resize((cw1, ch1), Image.LANCZOS)
        lab = f"#{r['rank']} {r['kind']} s={r['score']:.2f}  x={r['cx']} y={r['cy']}"
        cells += [(lab + "\ncontext 1/4", ctx), ("1x", tile(img, r, cw1, ch1, 1)),
                  ("2x", tile(img, r, cw1 // 2, ch1 // 2, 2))]
    sheet(cells, 3).save(out / "worst10.png")

    # overview: whole mosaic at home scale, seams coloured by score, worst numbered
    sw, sh_ = q["overview_px"]
    k = min(sw / w, sh_ / h)
    ov = Image.fromarray(img).resize((round(w * k), round(h * k)), Image.BILINEAR)
    ov = Image.eval(ov, lambda c: int(c * q["overview_dim"]))
    dr = ImageDraw.Draw(ov)
    lo, hi = q["colour_range"]
    for r in sorted(rows, key=lambda r: r["score"]):
        if r["o"] == "v":
            ln = [(r["f"] * k, r["t0"] * k), (r["f"] * k, r["t1"] * k)]
        else:
            ln = [(r["t0"] * k, r["f"] * k), (r["t1"] * k, r["f"] * k)]
        dr.line(ln, fill=colour(r["score"], lo, hi), width=2 if r["kind"] != "square" else 1)
    for r in top:
        x, y = r["cx"] * k, r["cy"] * k
        dr.ellipse([x - 9, y - 9, x + 9, y + 9], outline=(255, 255, 255), width=2)
        dr.text((x + 11, y - 6), str(r["rank"]), fill=(255, 255, 255))
    ov.save(out / "overview.png")

    with (out / "worst10.md").open("w", encoding="utf-8") as fh:
        fh.write(f"# Worst {len(top)} seams, {d} {final} ({len(rows)} seams scored)\n\n"
                 "| # | kind | score | step / edge ratio | x, y (map px) | pair | link |\n|---|---|---|---|---|---|---|\n")
        for r in top:
            fh.write(f"| {r['rank']} | {r['kind']} | {r['score']:.2f} | {r['r_step']:.2f} / {r['r_edge']:.2f} | "
                     f"{r['cx']}, {r['cy']} | {r['pair']} | {r['link']} |\n")
    kinds = {kd: sum(r["kind"] == kd for r in rows) for kd in ("ai", "base", "square")}
    print(f"{len(rows)} seams scored {kinds}; {ns} contact sheets\n{out}")
    for r in top:
        print(f"#{r['rank']:2d} {r['kind']:6s} s={r['score']:.2f} st={r['r_step']:.2f} ed={r['r_edge']:.2f} "
              f"({r['cx']},{r['cy']}) {r['pair']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
