"""#12 pixel cursors: draws the cursor options (config `cursor`) to web/cursors/ (PNG 1x + 2x, cursors.css) and a QA sheet.

Art = small fill grids below (1 char = 1 art px); a 1-art-px ink outline is added around every filled px
(S = soft shadow, never outlined). 1 art px = cursor.scale CSS px; the 2x PNG is the same art at 2x (nearest), so
Retina screens get crisp pixels. Viewer: ?cursor=a|b|c|d (index.html adds html.cur-<x>, CSS only, no per-frame JS).
States: page (UI, text), map (idle over the map), drag (while dragging the map), click (links, buttons, labels, lines).
Sheet: one row per option, each state drawn on a map crop, enlarged (nearest) -> out/qa/cursor/sheet.png.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pyvips
from PIL import Image, ImageDraw, ImageFont

from common import base_args, load_config, m_per_px, path, view_axes

Art = list[str]

ARROW: Art = [
    "w.........",
    "ww........",
    "www.......",
    "wwww......",
    "wwwww.....",
    "wwwwww....",
    "wwwwwww...",
    "wwwwwwww..",
    "wwwww.....",
    "ww.ww.....",
    "w...ww....",
    "....ww....",
]
HAND_POINT: Art = [
    "...ww........",
    "...ww........",
    "...ww........",
    "...ww........",
    "...ww.ww.ww..",
    "...ww.ww.ww.w",
    "ww.wwwwwwwwww",
    "wwwwwwwwwwwww",
    ".wwwwwwwwwwww",
    "..wwwwwwwwwww",
    "..wwwwwwwwww.",
    "...wwwwwwwww.",
    "....wwwwwww..",
]
HAND_OPEN: Art = [
    ".....ww.ww....",
    "..ww.ww.ww.ww.",
    "..ww.ww.ww.ww.",
    "..ww.ww.ww.ww.",
    "..ww.ww.ww.ww.",
    "..ww.ww.ww.ww.",
    "..wwwwwwwwwww.",
    "ww.wwwwwwwwww.",
    "wwwwwwwwwwwww.",
    ".wwwwwwwwwwww.",
    "..wwwwwwwwwww.",
    "...wwwwwwwww..",
    "....wwwwwww...",
]
HAND_FIST: Art = [
    "...ww.ww.ww...",
    "..www.ww.ww.ww",
    ".wwwwwwwwwwwww",
    "ww.wwwwwwwwwww",
    "wwwwwwwwwwwwww",
    ".wwwwwwwwwwwww",
    "..wwwwwwwwwww.",
    "...wwwwwwwwww.",
    "....wwwwwwww..",
]
# B: Frankfurt pigeon. Standing = beak up-left (beak tip = hotspot, reads like an arrow); click = wing up (waves);
# drag = flying, seen from above.
PIGEON: Art = [
    "y...........",
    ".gg.........",
    ".gkgg.......",
    "..gggg......",
    "..nppn......",
    "..npnng.....",
    "...gggggd...",
    "...ggggggd..",
    "....gggggdd.",
    ".....ggggddd",
    "......ggg.dd",
    "......r.r...",
    "......r.r...",
]
PIGEON_WAVE: Art = [
    "y.......dd..",
    ".gg....ddd..",
    ".gkgg.ddd...",
    "..ggggdd....",
    "..nppnd.....",
    "..npnng.....",
    "...gggggd...",
    "...ggggggd..",
    "....gggggdd.",
    ".....ggggddd",
    "......ggg.dd",
    "......r.r...",
    "......r.r...",
]
PIGEON_FLY: Art = [
    "......y......",
    ".....ggg.....",
    ".....gkg.....",
    "d....npn....d",
    "dd..ggggg..dd",
    "dddggggggggdd",
    ".dddgggggddd.",
    "..dd.ggg.dd..",
    ".....ggg.....",
    "....ddddd....",
    ".....d.d.....",
]
# C: map pin (labels' red) + magnifier. Lifted pin = dragging (shadow dot = hotspot).
PIN: Art = [
    "..rrrrr..",
    ".rrrrrrr.",
    "rrrwwwrrr",
    "rrrwwwrrr",
    "rrrwwwrrr",
    ".rrrrrrr.",
    "..rrrrr..",
    "...rrr...",
    "....r....",
]
PIN_UP: Art = PIN + [
    ".........",
    ".........",
    "..SSSSS..",
    "...SSS...",
]
MAGNIFIER: Art = [
    "..bbb.......",
    ".bwbbb......",
    "bwbbbbb.....",
    "bbbbbbb.....",
    "bbbbbbb.....",
    ".bbbbbk.....",
    "..bbbkkk....",
    ".....kkrr...",
    "......rrrr..",
    ".......rrrr.",
    "........rrrr",
    ".........rr.",
]
MAGNIFIER_PLUS: Art = [
    "..bbb.......",
    ".bwrbb......",
    "bwbrbbb.....",
    "brrrrrb.....",
    "bbbrbbb.....",
    ".bbrbbk.....",
    "..bbbkkk....",
    ".....kkrr...",
    "......rrrr..",
    ".......rrrr.",
    "........rrrr",
    ".........rr.",
]
HAND_POINT_RED: Art = [r.replace("w", "r") for r in HAND_POINT]

# option -> state -> (art, hotspot in fill px, css fallback keyword, drop shadow?)
OPTIONS: dict[str, dict[str, tuple[Art, tuple[int, int], str, bool]]] = {
    "a": {"page": (ARROW, (0, 0), "default", False), "map": (HAND_OPEN, (7, 6), "grab", False),
          "drag": (HAND_FIST, (7, 4), "grabbing", False), "click": (HAND_POINT, (3, 0), "pointer", False)},
    "b": {"page": (PIGEON, (0, 0), "default", False), "map": (PIGEON, (0, 0), "grab", False),
          "drag": (PIGEON_FLY, (6, 5), "grabbing", False), "click": (PIGEON_WAVE, (0, 0), "pointer", False)},
    "c": {"page": (PIN, (4, 8), "default", False), "map": (PIN, (4, 8), "grab", False),
          "drag": (PIN_UP, (4, 11), "grabbing", False), "click": (MAGNIFIER_PLUS, (3, 3), "pointer", False)},
    "d": {"page": (ARROW, (0, 0), "default", True), "map": (ARROW, (0, 0), "grab", True),
          "drag": (HAND_FIST, (7, 4), "grabbing", False), "click": (HAND_POINT_RED, (3, 0), "pointer", True)},
}
STATES = ["page", "map", "drag", "click"]


def rgba(h: str) -> tuple[int, int, int, int]:
    h = h.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), int(h[6:8], 16) if len(h) == 8 else 255)


def draw_art(art: Art, colors: dict[str, str], shadow: bool, shadow_alpha: float) -> Image.Image:
    """Fill grid -> RGBA art image (1 px per art px) with 1-px ink outline (8-neighbour), optional drop shadow (+1,+1)."""
    w = max(len(r) for r in art) + 2 + (1 if shadow else 0)
    h = len(art) + 2 + (1 if shadow else 0)
    fill = {(x + 1, y + 1): c for y, r in enumerate(art) for x, c in enumerate(r) if c != "."}
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    solid = {p for p, c in fill.items() if c != "S"}
    ink = rgba(colors["k"])
    body = set(solid)
    for (x, y) in solid:
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                q = (x + dx, y + dy)
                if q not in fill:
                    img.putpixel(q, ink)
                    body.add(q)
    for p, c in fill.items():
        img.putpixel(p, rgba(colors[c]))
    if shadow:
        sh = (*ink[:3], round(255 * shadow_alpha))
        for (x, y) in body:
            q = (x + 1, y + 1)
            if q not in body:
                img.putpixel(q, sh)
    return img


def world_px(cfg: dict[str, Any], x: float, y: float, origin: list[int]) -> tuple[int, int]:
    """Ground point (z = 0) -> mosaic px (same map as qa_district_sheet.world_px)."""
    right, up, _ = view_axes(cfg)
    g, m = cfg["grid"], m_per_px(cfg)
    p = (x - g["origin_x"], y - g["origin_y"])
    u, v = p[0] * right[0] + p[1] * right[1], p[0] * up[0] + p[1] * up[1]
    return round(u / m) - origin[0], round(-v / m) - origin[1]


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    args = ap.parse_args()
    cfg = load_config()
    C = cfg["cursor"]
    S, cols = C["scale"], C["colors"]
    web = path(cfg, "web") / "cursors"
    web.mkdir(exist_ok=True)
    css = ["/* #12 generated by pipeline/qa_cursor.py (do not edit). ?cursor=<x> -> html.cur-<x>; mouse only (touch unaffected).",
           "   Each rule: plain 1x url first (fallback), then image-set 1x/2x (Retina) for engines that take it in cursor. */",
           f"@media (hover: hover) and (pointer: fine) {{"]
    sel = {"page": "html.cur-{o}, html.cur-{o} body",
           "map": "html.cur-{o} #map, html.cur-{o} #map canvas",
           "click": ("html.cur-{o} a, html.cur-{o} button:not(:disabled):not(.wait), html.cur-{o} .tb:not(.wait), html.cur-{o} #labels .lm, "
                     "html.cur-{o} #linesw .bd, html.cur-{o} [role=button], html.cur-{o} #map canvas.tf-hot"),
           "drag": ("html.cur-{o}.tf-drag, html.cur-{o}.tf-drag *, html.cur-{o}.tf-drag #map canvas, "
                     "html.cur-{o}.tf-drag #map canvas.tf-hot")}   # beats map + click while dragging
    imgs: dict[str, dict[str, tuple[Image.Image, tuple[int, int]]]] = {}
    for o, states in OPTIONS.items():
        imgs[o] = {}
        for st in ["page", "map", "click", "drag"]:   # css order: drag last
            art, (hx, hy), kw, shadow = states[st]
            a = draw_art(art, cols, shadow, C["shadow_alpha"])
            x1 = a.resize((a.width * S, a.height * S), Image.NEAREST)
            if max(x1.size) > C["max_px"]:
                print(f"{o}/{st}: {x1.size} > {C['max_px']} px")
                return 1
            hot = ((hx + 1) * S + S // 2, (hy + 1) * S + S // 2)
            if hy == 0 and hx == 0:   # arrow-like tip: the outline corner px is the tip
                hot = (S // 2, S // 2)
            name = f"{o}_{st}"
            x1.save(web / f"{name}.png", optimize=True)
            a.resize((a.width * S * 2, a.height * S * 2), Image.NEAREST).save(web / f"{name}@2x.png", optimize=True)
            imgs[o][st] = (x1, hot)
            u1, u2 = f"url({name}.png)", f"url({name}@2x.png)"
            h = f"{hot[0]} {hot[1]}"
            imp = " !important"
            css.append(f"  {sel[st].format(o=o)} {{")
            css.append(f"    cursor: {u1} {h}, {kw}{imp};")
            css.append(f"    cursor: -webkit-image-set({u1} 1x, {u2} 2x) {h}, {kw}{imp};")
            css.append(f"    cursor: image-set({u1} 1x, {u2} 2x) {h}, {kw}{imp}; }}")
    css.append("}")
    (web / "cursors.css").write_text("\n".join(css) + "\n", encoding="utf-8")
    print(f"wrote {len(OPTIONS) * len(STATES) * 2} PNGs + cursors.css to {web}")

    # sheet: option rows x state columns, cursor on a map crop, both enlarged (nearest) = a zoomed screenshot
    q = C["sheet"]
    d = args.district or q["district"]
    mos = path(cfg, "mosaic")
    import json
    origin = json.loads((mos / f"{d}_{q['style']}.json").read_text("utf-8"))["origin_px"]
    full = pyvips.Image.new_from_file(str(mos / f"{d}_{q['style']}.tif"))[0:3]
    cw, ch = q["crop_px"]
    z, pz = q["zoom"], q["map_zoom"]
    cx, cy = world_px(cfg, *q["spot"], origin)
    tile = full.crop(cx - cw // 2, cy - ch // 2, cw, ch)
    base = Image.frombytes("RGB", (cw, ch), tile.write_to_memory()).resize((cw * pz, ch * pz), Image.NEAREST)
    pw, ph = base.width * z, base.height * z
    pad, top, left = 16, 40, 230
    sheet = Image.new("RGB", (left + len(STATES) * (pw + pad) + pad, top + len(OPTIONS) * (ph + pad) + pad), rgba("#ece6d4")[:3])
    dr = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype("arial.ttf", 22)
        small = ImageFont.truetype("arial.ttf", 15)
    except OSError:
        font = small = ImageFont.load_default()
    ink = rgba(cols["k"])[:3]
    for i, st in enumerate(STATES):
        dr.text((left + pad + i * (pw + pad), 10), f"{st}  ({q['state_hint'][st]})", fill=ink, font=font)
    for j, (o, label) in enumerate(C["options"].items()):
        y0 = top + j * (ph + pad)
        dr.text((pad, y0 + 8), f"?cursor={o}", fill=ink, font=font)
        for k, line in enumerate(label.split(" / ")):
            dr.text((pad, y0 + 40 + k * 20), line, fill=ink, font=small)
        for i, st in enumerate(STATES):
            cur, hot = imgs[o][st]
            pan = base.copy().convert("RGBA")
            px, py = base.width // 2 - hot[0], base.height // 2 - hot[1]
            pan.alpha_composite(cur, (px, py))
            pan = pan.resize((pw, ph), Image.NEAREST).convert("RGB")
            # true size inset (1:1 screen px), bottom right
            ins = base.copy().convert("RGBA")
            ins.alpha_composite(cur, (base.width // 2 - hot[0], base.height // 2 - hot[1]))
            ins = ins.crop((base.width // 2 - 40, base.height // 2 - 30, base.width // 2 + 40, base.height // 2 + 30)).convert("RGB")
            pan.paste(ins, (pw - ins.width - 6, ph - ins.height - 6))
            ImageDraw.Draw(pan).rectangle((pw - ins.width - 7, ph - ins.height - 7, pw - 6, ph - 6), outline=ink)
            x0 = left + pad + i * (pw + pad)
            sheet.paste(pan, (x0, y0))
            dr.rectangle((x0 - 1, y0 - 1, x0 + pw, y0 + ph), outline=ink)
    out = path(cfg, "qa") / "cursor"
    out.mkdir(parents=True, exist_ok=True)
    sheet.save(out / "sheet.png", optimize=True)
    print(f"sheet: {out / 'sheet.png'} {sheet.size}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
