"""Link preview + icons (#6 launch): og.jpg from the map + pixel favicons.

- out/tiles/<district>_ui/<ui.share.og.file>: 1200x630 picture of the map with a pixel title chip. og.source "shots":
  screenshots of the live city map (og.views, Playwright) put together as og.variants[og.pick]; "mosaic": crop of the
  <og.style> mosaic (og.crop_px). The chip (title, tagline, site address). Linked by og:image / twitter:image (pipeline/pages.py) + about page hero.
- web/favicon.ico (16/32/48), web/icons/icon-<n>.png, icon.svg (crisp rects), apple-touch-icon.png from the 16x16 grid
  in config ui.share.icon (small files, kept in git like the rest of web/).
Fonts: the vendored woff2 files, decoded with fontTools (needs brotli). Skips work when inputs did not change.
"""
from __future__ import annotations

import hashlib
import io
import json
import sys
from pathlib import Path
from typing import Any

from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont

from common import base_args, load_config, path, resolve_squares


def font(web: Path, name: str, px: int) -> ImageFont.FreeTypeFont:
    f = TTFont(web / "vendor" / "fonts" / name)
    f.flavor = None
    buf = io.BytesIO()
    f.save(buf)
    buf.seek(0)
    return ImageFont.truetype(buf, px)


def hexrgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


# ---------- icons ----------

def icon_image(ic: dict[str, Any]) -> Image.Image:
    grid = ic["grid"]
    im = Image.new("RGBA", (len(grid[0]), len(grid)), (0, 0, 0, 0))
    for y, row in enumerate(grid):
        for x, ch in enumerate(row):
            if ch in ic["colours"]:
                im.putpixel((x, y), (*hexrgb(ic["colours"][ch]), 255))
    return im


def icon_svg(ic: dict[str, Any]) -> str:
    grid = ic["grid"]
    rects = []
    for y, row in enumerate(grid):   # one rect per horizontal run of the same colour
        x = 0
        while x < len(row):
            ch, x0 = row[x], x
            while x < len(row) and row[x] == ch:
                x += 1
            if ch in ic["colours"]:
                rects.append(f'<rect x="{x0}" y="{y}" width="{x - x0}" height="1" fill="{ic["colours"][ch]}"/>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {len(grid[0])} {len(grid)}" shape-rendering="crispEdges">'
            + "".join(rects) + "</svg>\n")


def write_if_changed(p: Path, data: bytes) -> bool:
    if p.exists() and p.read_bytes() == data:
        return False
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return True


def png_bytes(im: Image.Image, **kw: Any) -> bytes:
    b = io.BytesIO()
    im.save(b, **kw)
    return b.getvalue()


def make_icons(cfg: dict[str, Any]) -> list[Path]:
    ic, web = cfg["ui"]["share"]["icon"], path(cfg, "web")
    base = icon_image(ic)
    n = base.width
    out: dict[Path, bytes] = {}
    sizes = [s for s in ic["sizes"] if s % n == 0]
    for s in sizes:
        out[web / "icons" / f"icon-{s}.png"] = png_bytes(base.resize((s, s), Image.NEAREST), format="PNG")
    big = base.resize((max(sizes), max(sizes)), Image.NEAREST)
    out[web / "favicon.ico"] = png_bytes(big, format="ICO", sizes=[(s, s) for s in sizes])
    out[web / "icons" / "icon.svg"] = icon_svg(ic).encode()
    t = ic["touch"]
    touch = Image.new("RGBA", (t["px"], t["px"]), (*hexrgb(t["bg"]), 255))
    g = base.resize((n * t["scale"], n * t["scale"]), Image.NEAREST)
    touch.alpha_composite(g, ((t["px"] - g.width) // 2, (t["px"] - g.height) // 2))
    out[web / "icons" / "apple-touch-icon.png"] = png_bytes(touch.convert("RGB"), format="PNG")
    return [p for p, d in out.items() if write_if_changed(p, d)]


# ---------- og image ----------
# og.source "shots" (city, 2026-12-10): screenshots of the live map (Playwright, UI hidden, ?at= views) put together per
# variant (config og.variants: main view + optional whole-city inset + title chip); og.pick goes to og.jpg.
# --og-variants <dir> writes every variant + thumbnails + a comparison sheet there (owner picks). "mosaic" = the old
# crop of one district mosaic (og.crop_px).

def chip(pic: Image.Image, cfg: dict[str, Any], ch: dict[str, Any]) -> None:
    """Pixel title chip (title, tagline, site address) in corner ch['corner'] (t/b + l/r)."""
    a, C, web = cfg["ui"]["about"], cfg["ui"]["colours"], path(cfg, "web")
    W, H = pic.size
    d = ImageDraw.Draw(pic)
    d.fontmode = "1"   # pixel fonts: no anti-aliasing
    f_t = font(web, "silkscreen-700.woff2", ch["title_px"])
    f_g = font(web, "pixelify-sans.woff2", ch["tagline_px"])
    f_u = font(web, "silkscreen-400.woff2", ch["url_px"])
    url = cfg["deploy"]["site_url"].split("://", 1)[-1]
    lines = [(a["title"].upper(), f_t, C["ink"]), (ch.get("tagline") or a["tagline"], f_g, C["muted"]), (url, f_u, C["pin"])]
    lines = lines[:1] + lines[2:] if ch.get("no_tagline") else lines
    gap = ch["pad_px"] // 2
    boxes = [d.textbbox((0, 0), t, font=f) for t, f, _ in lines]
    cw = max(b[2] - b[0] for b in boxes) + 2 * ch["pad_px"]
    chh = sum(b[3] - b[1] for b in boxes) + gap * (len(lines) - 1) + 2 * ch["pad_px"]
    x0 = W - ch["margin_px"] - cw - ch["shadow_px"] if ch["corner"][1] == "r" else ch["margin_px"]
    y0 = H - ch["margin_px"] - chh - ch["shadow_px"] if ch["corner"][0] == "b" else ch["margin_px"]
    s, bw = ch["shadow_px"], ch["border_px"]
    d.rectangle([x0 + s, y0 + s, x0 + cw + s, y0 + chh + s], fill=(20, 22, 28))
    d.rectangle([x0, y0, x0 + cw, y0 + chh], fill=C["paper"], outline=C["ink"], width=bw)
    ty = y0 + ch["pad_px"]
    for (t, f, col), b in zip(lines, boxes):
        d.text((x0 + ch["pad_px"] - b[0], ty - b[1]), t, font=f, fill=col)
        ty += b[3] - b[1] + gap


def shots(cfg: dict[str, Any], og: dict[str, Any], force: bool) -> dict[str, Path]:
    """One screenshot per variant view (+ the inset view), cached in qa/<shots.dir> by view key."""
    sh = og["shots"]
    W, H = og["size"]
    url = sh.get("url") or cfg["deploy"]["site_url"].rstrip("/") + "/"
    views = {k: v for k, v in og["views"].items()}
    out_dir = path(cfg, "qa") / sh["dir"]
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {}
    todo = []
    for k, v in views.items():
        q = f"at={v['at'][0]},{v['at'][1]},{v['at'][2]}&{sh['query']}" + ("&sunset_qa=1" if v.get("sunset") else "")
        h = hashlib.sha1(json.dumps([url, q, W, H, sh["dpr"]]).encode()).hexdigest()[:10]
        files[k] = out_dir / f"{k}_{h}.png"
        if force or not files[k].exists():
            todo.append((k, url + "?" + q))
    if todo:
        import time
        from playwright.sync_api import sync_playwright
        hide = ",".join("#" + i for i in sh["hide_ids"]) + "{display:none!important}"
        with sync_playwright() as p:
            br = p.chromium.launch(headless=True, **({"channel": sh["channel"]} if sh.get("channel") else {}))
            for k, u in todo:
                pg = br.new_page(viewport={"width": W, "height": H}, device_scale_factor=sh["dpr"])
                pg.goto(u, wait_until="networkidle", timeout=sh["timeout_s"] * 1000)
                pg.add_style_tag(content=hide)
                time.sleep(sh["settle_s"] + (sh["sunset_extra_s"] if views[k].get("sunset") else 0))
                pg.screenshot(path=str(files[k]))
                pg.close()
                print(f"shot {k}: {files[k]}")
            br.close()
    return files


def to_px(v: dict[str, Any], W: int, H: int, mx: float, my: float) -> tuple[float, float]:
    """Map px -> CSS px of a W x H screenshot made with ?at=x,y,s."""
    x, y, s = v["at"]
    return W / 2 + (mx - x) * s, H / 2 + (my - y) * s


def variant(cfg: dict[str, Any], og: dict[str, Any], name: str, files: dict[str, Path]) -> Image.Image:
    W, H = og["size"]
    va, V = og["variants"][name], og["views"]
    pic = Image.open(files[va["view"]]).convert("RGB").resize((W, H), Image.LANCZOS)
    ins = va.get("inset")
    if ins:   # whole city, cropped to the city box (+ margin), framed like the chip, red box = the main view
        C, iv = cfg["ui"]["colours"], V[ins["view"]]
        bx = ins["box"]
        x0, y0 = to_px(iv, W, H, bx[0], bx[1])
        x1, y1 = to_px(iv, W, H, bx[2], bx[3])
        city = Image.open(files[ins["view"]]).convert("RGB")
        k = city.width / W
        city = city.crop((int(x0 * k), int(y0 * k), int(x1 * k), int(y1 * k)))
        iw = ins["w_px"]
        ih = round(iw * city.height / city.width)
        city = city.resize((iw, ih), Image.LANCZOS)
        d = ImageDraw.Draw(city)
        mv = V[va["view"]]
        hw, hh = W / 2 / mv["at"][2], H / 2 / mv["at"][2]
        r0 = to_px(iv, W, H, mv["at"][0] - hw, mv["at"][1] - hh)
        r1 = to_px(iv, W, H, mv["at"][0] + hw, mv["at"][1] + hh)
        sc = iw / (x1 - x0)
        d.rectangle([(r0[0] - x0) * sc, (r0[1] - y0) * sc, (r1[0] - x0) * sc, (r1[1] - y0) * sc],
                    outline=C["pin"], width=ins["mark_px"])
        m, bw, s = ins["margin_px"], ins["border_px"], ins["shadow_px"]
        px = W - m - iw - 2 * bw - s if ins["corner"][1] == "r" else m
        py = H - m - ih - 2 * bw - s if ins["corner"][0] == "b" else m
        dd = ImageDraw.Draw(pic)
        dd.rectangle([px + s, py + s, px + iw + 2 * bw + s, py + ih + 2 * bw + s], fill=(20, 22, 28))
        dd.rectangle([px, py, px + iw + 2 * bw - 1, py + ih + 2 * bw - 1], fill=C["ink"])
        pic.paste(city, (px + bw, py + bw))
    chip(pic, cfg, {**og["chip"], **va.get("chip", {})})
    return pic


def save_jpg(pic: Image.Image, dst: Path, q: int) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    pic.save(dst, quality=q, optimize=True, progressive=True)


def og_sheet(cfg: dict[str, Any], og: dict[str, Any], files: dict[str, Path], out: Path) -> None:
    """Every variant: og_<v>.jpg + thumbnails (og.thumbs) + one comparison sheet (full | thumbnails, one row each)."""
    W, H = og["size"]
    C = cfg["ui"]["colours"]
    f_l = font(path(cfg, "web"), "silkscreen-700.woff2", 28)
    rows, g = [], 24
    for n in og["variants"]:
        pic = variant(cfg, og, n, files)
        f = out / f"og_{n}.jpg"
        save_jpg(pic, f, og["quality"])
        full = Image.open(f)
        th = [full.resize(tuple(t), Image.LANCZOS) for t in og["thumbs"]]
        for t, im in zip(og["thumbs"], th):
            im.save(out / f"og_{n}_{t[0]}.png")
        rows.append((n, full, th, f.stat().st_size))
        print(f"variant {n}: {f} ({f.stat().st_size // 1024} KB)")
    tw = max(t[0] for t in og["thumbs"])
    sheet = Image.new("RGB", (g + W + g + tw + g, g + len(rows) * (H + 48 + g)), C["paper"])
    d = ImageDraw.Draw(sheet)
    d.fontmode = "1"
    y = g
    for n, full, th, size in rows:
        d.text((g, y), f"{n.upper()}  {og['variants'][n]['note']}  ({size // 1024} KB)"
               + ("  <- PICK" if n == og["pick"] else ""), font=f_l, fill=C["ink"])
        y += 48
        sheet.paste(full, (g, y))
        ty = y
        for im in th:
            sheet.paste(im, (g + W + g, ty))
            ty += im.height + g
        y += H + g
    sheet.save(out / "og_compare.png", optimize=True)
    print(f"comparison: {out / 'og_compare.png'}")


def make_og(cfg: dict[str, Any], district: str, force: bool, variants_dir: Path | None = None) -> Path | None:
    sh, a, ui = cfg["ui"]["share"], cfg["ui"]["about"], cfg["ui"]
    og, C = sh["og"], ui["colours"]
    dst = path(cfg, "tiles") / f"{district}_ui" / og["file"]
    meta = dst.with_name(dst.stem + "_meta.json")
    W, H = og["size"]
    if og.get("source") == "shots":
        files = shots(cfg, og, force)
        if variants_dir:
            variants_dir.mkdir(parents=True, exist_ok=True)
            og_sheet(cfg, og, files, variants_dir)
        key = hashlib.sha1(json.dumps([og, a["title"], a["tagline"], cfg["deploy"]["site_url"], C,
                                       sorted(str(f) for f in files.values())]).encode()).hexdigest()[:12]
        if not force and dst.exists() and meta.exists() and json.loads(meta.read_text())["key"] == key:
            print(f"og image up to date: {dst}")
            return None
        save_jpg(variant(cfg, og, og["pick"], files), dst, og["quality"])
        meta.write_text(json.dumps({"key": key, "size": [W, H]}))
        print(f"og image ({og['pick']}): {dst} ({dst.stat().st_size // 1024} KB)")
        return dst
    import pyvips
    src = path(cfg, "mosaic") / f"{district}_{og['style']}.tif"
    if not src.exists():
        raise SystemExit(f"no mosaic {src}: run 05_stitch.py --district {district} --style {og['style']}")
    key = hashlib.sha1(json.dumps([og, a["title"], a["tagline"], cfg["deploy"]["site_url"], C,
                                   src.stat().st_size, src.stat().st_mtime_ns]).encode()).hexdigest()[:12]
    if not force and dst.exists() and meta.exists() and json.loads(meta.read_text())["key"] == key:
        print(f"og image up to date: {dst}")
        return None
    x, y, w, h = og["crop_px"]
    im = pyvips.Image.new_from_file(str(src)).crop(x, y, w, h)
    im = im.resize(W / w, vscale=H / h, kernel="lanczos3")
    pic = Image.fromarray(im.numpy()[:H, :W, :3]).convert("RGB")
    if pic.size != (W, H):
        pic = pic.resize((W, H), Image.LANCZOS)
    chip(pic, cfg, og["chip"])
    save_jpg(pic, dst, og["quality"])
    meta.write_text(json.dumps({"key": key, "size": [W, H]}))
    print(f"og image: {dst} ({dst.stat().st_size // 1024} KB)")
    return dst


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--og-variants", type=Path, help="also write every og variant + comparison sheet into this folder")
    args = ap.parse_args()
    if not args.district:
        print("13_share needs --district (the preview shows one district's map)")
        return 1
    cfg = load_config()
    resolve_squares(cfg, args)
    changed = make_icons(cfg)
    print(f"icons: {len(changed)} written" if changed else "icons up to date")
    make_og(cfg, args.district, args.force, args.og_variants)
    return 0


if __name__ == "__main__":
    sys.exit(main())
