"""Tower overlay guard (#27 hotfix 2026-11-13): towers / light overlays at deep zoom, drawn exactly as the files say.

Run before each deploy:  python pipeline/qa_towers.py --district centre   (exit 1 = a tower looks wrong)
Release 5 changed how overlays reach the GPU (only blocks with visible px, cut with a 2D canvas); a wrong block, offset
or alpha (premultiplied twice, half drawn, ...) shows up as a missing / see-through tower. Per engine (config
qa_towers.engines: Firefox + Edge, DPR 2) the viewer (?off=life,lines,labels, default towers look) jumps to each tower
(towers.json sprites + light.json towers, at most qa_towers.max_towers) at 1 CSS px per map px, waits for the tiles and
screenshots crop px around the screen centre. Reference = what the old viewer (?viewer=old) also draws, made straight
from the files: the deepest DZI tiles + the default light layer (towers_<look>.png) + its tower sprites, alpha-composited.
(A screenshot of the old viewer itself is no good reference: it loads a softer tile level and clamps the camera
differently near the map edge - that noise was larger than a half-transparent tower.) At DPR 2 one map px = 2 x 2
device px, NEAREST, so the screenshot is sampled at each map px centre. Over the px an overlay covers opaquely, the
share differing by more than diff_rgb (sum of RGB) must stay under max_share.
--selftest: a page drawing every overlay at half alpha (the live "see-through tower" look) must fail.
Starts 07_serve on qa_towers.port if nothing listens there. Shots + references + report: out/qa/towers/.
Note: a wrong tower in the data itself (15_light) looks right here; 15_light skips tower parts the Google depth does not
confirm (config light.google_agree, DECISIONS T32).
"""
from __future__ import annotations

import io
import json
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from common import base_args, load_config, path

sys.stdout.reconfigure(errors="replace")
Image.MAX_IMAGE_PIXELS = None
ROOT = Path(__file__).resolve().parents[1]
READY = "!!(window.tinyMap && !document.getElementById('loader'))"
# --selftest: every overlay at half alpha - the check must fail on this page
GHOST = "(()=>{const R=tinyMap.R,f=R.image;R.image=(p,b,o={})=>f(p,b,{...o,alpha:(o.alpha??1)*0.5});tinyMap.redraw()})()"


def listening(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


class Truth:
    """The map as the files say: deepest DZI level + overlays (light layer of the tower look, then its sprites)."""

    def __init__(self, cfg: dict[str, Any], district: str, style: str, look: str, city: str | None = None) -> None:
        tiles = path(cfg, "tiles")
        self.dzi = tiles / f"{district}_{style}" / f"{district}_{style}_files"
        self.ts, self.px, self.py, self.dx, self.dy = 256, 0, 0, 0, 0   # tile size, pyramid origin + district offset (map px)
        if city:   # #24 city mode (DECISIONS T34): the city pyramid (map px = global px - anchor origin)
            key = f"{city}_{style}"
            man = json.loads((tiles / key / f"{key}.json").read_text("utf-8"))
            d = next((x for x in man["districts"] if x["name"] == district), None)
            if d is None:
                raise SystemExit(f"{district} is not in the city {city}")
            anchor = json.loads((path(cfg, "mosaic") / f"{man['anchor']}_{style}.json").read_text("utf-8"))["origin_px"]
            self.dzi, self.ts = tiles / key / f"{key}_files", man["tile"]
            self.px, self.py = man["frame"][0] - anchor[0], man["frame"][1] - anchor[1]
            self.dx, self.dy = d["origin"]
        self.level = max(int(p.name) for p in self.dzi.iterdir() if p.name.isdigit())
        self.layers: list[tuple[Image.Image, list[int]]] = []
        lj = json.loads((tiles / f"{district}_light" / "light.json").read_text("utf-8"))
        L = lj["layers"].get(f"towers_{look}")
        if L and L.get("scale", 1) == 1:
            self.layers.append((Image.open(tiles / f"{district}_light" / L["file"]).convert("RGBA"), L["box"]))
        self.towers = lj.get("towers", [])
        self.sprites: list[dict[str, Any]] = []
        tj = tiles / f"{district}_towers" / "towers.json"
        if tj.exists():
            T = json.loads(tj.read_text("utf-8"))
            only = lj["towers_cfg"].get(look, {}).get("sprites")
            for S in T["layers"]:
                if (S["file"].removesuffix(".png") in only) if only is not None else not S.get("variant"):
                    self.layers.append((Image.open(tiles / f"{district}_towers" / S["file"]).convert("RGBA"), S["box"]))
            self.sprites = T.get("towers", [])

    def crop(self, x0: int, y0: int, w: int, h: int) -> tuple[np.ndarray, np.ndarray]:
        """RGB (h, w, 3) of map px [x0, x0 + w) x [y0, y0 + h) and a mask of the px an overlay covers opaquely."""
        im = Image.new("RGBA", (w, h), (0, 0, 0, 255))
        ts, qx, qy = self.ts, x0 - self.px, y0 - self.py   # pyramid px of the crop
        for ty in range(max(0, qy // ts), (qy + h - 1) // ts + 1):
            for tx in range(max(0, qx // ts), (qx + w - 1) // ts + 1):
                f = self.dzi / str(self.level) / f"{tx}_{ty}.webp"
                if f.exists():
                    t = Image.open(f).convert("RGBA")
                    im.paste(t, (tx * ts - qx, ty * ts - qy), t)   # city tiles may be see-through outside every district
        cover = np.zeros((h, w), bool)
        for ov, (bx, by, _, _) in self.layers:
            bx, by = bx + self.dx, by + self.dy
            part = ov.crop((x0 - bx, y0 - by, x0 - bx + w, y0 - by + h))   # outside the image = transparent
            im.alpha_composite(part)
            cover |= np.asarray(part)[..., 3] == 255
        return np.asarray(im.convert("RGB"), np.int32), cover

    def points(self, n: int) -> list[tuple[str, float, float]]:
        """(name, map x, map y): sprite towers (box centre) first, then light towers (a bit below the top)."""
        dx, dy = self.dx, self.dy
        out = [(t["key"], (t["box"][0] + t["box"][2]) / 2 + dx, (t["box"][1] + t["box"][3]) / 2 + dy) for t in self.sprites]
        out += [(t["name"], t["top"][0] + dx, t["top"][1] + 150 + dy) for t in self.towers]
        seen: set[str] = set()
        return [p for p in out if not (p[0] in seen or seen.add(p[0]))][:n]


def shoot(br: Any, url: str, pts: list[tuple[str, float, float]], Q: dict[str, Any], e: dict[str, Any],
          js: str = "") -> list[tuple[bytes, list[float]]]:
    """Per point: screenshot of the crop (device px) + the map px at the crop's top-left corner."""
    pg = br.new_page(viewport={"width": e["w"], "height": e["h"]}, device_scale_factor=e["dpr"])
    pg.goto(url)
    pg.wait_for_function(READY, timeout=90000)
    time.sleep(Q["warm_s"])
    if js:
        pg.evaluate(js)
    cw, ch = Q["crop"]
    cx, cy = (e["w"] - cw) // 2, (e["h"] - ch) // 2
    out = []
    for _, x, y in pts:
        for _ in range(2):   # twice: a view set while the intro glide still runs can be taken back by it
            pg.evaluate(f"tinyMap.set(1,{x},{y})")
            time.sleep(1.0)
            ok = 0
            for _ in range(int(Q["load_s"] * 4)):   # loaded on 3 checks in a row
                time.sleep(0.25)
                ok = ok + 1 if pg.evaluate("tinyMap.fullyLoaded") else 0
                if ok >= 3:
                    break
        time.sleep(Q["settle_s"])
        m0 = pg.evaluate(f"tinyMap.toMap({cx},{cy})")
        out.append((pg.screenshot(clip={"x": cx, "y": cy, "width": cw, "height": ch}), m0))
    pg.close()
    return out


def check(shot: bytes, m0: list[float], truth: Truth, dpr: float, Q: dict[str, Any]) -> tuple[float, int, Image.Image]:
    """Share of overlay px whose colour on screen differs from the files; overlay px count; reference picture."""
    A = np.asarray(Image.open(io.BytesIO(shot)).convert("RGB"), np.int32)
    H, W = A.shape[:2]
    x0, y0 = int(np.ceil(m0[0])) + 1, int(np.ceil(m0[1])) + 1        # whole map px well inside the crop
    w, h = int(W / dpr - (x0 - m0[0])) - 2, int(H / dpr - (y0 - m0[1])) - 2
    ref, cover = truth.crop(x0, y0, w, h)
    xs = np.floor((np.arange(w) + x0 + 0.5 - m0[0]) * dpr).astype(int)   # device px at each map px centre
    ys = np.floor((np.arange(h) + y0 + 0.5 - m0[1]) * dpr).astype(int)
    got = A[ys[:, None], xs[None, :]]
    bad = np.abs(got - ref).sum(axis=2) > Q["diff_rgb"]
    n = int(cover.sum())
    return (round(float(bad[cover].mean()), 4) if n else 0.0), n, Image.fromarray(ref.astype(np.uint8))


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--url", help="viewer base URL instead of starting 07_serve")
    ap.add_argument("--engines", help="comma list of qa_towers.engines to run (default: all)")
    ap.add_argument("--selftest", action="store_true", help="also check that half-transparent overlays fail")
    ap.add_argument("--city", help="#24: the viewer is a city site (08_deploy city build) with this city name (e.g. city)")
    args = ap.parse_args()
    if not args.district:
        print("qa_towers needs --district")
        return 1
    cfg = load_config()
    Q = cfg["qa_towers"]
    style = cfg["deploy"]["styles"][0]
    truth = Truth(cfg, args.district, style, Q["look"], args.city)
    pts = truth.points(Q["max_towers"])
    if not pts:
        print("no towers (run 15_light / 16_towers)")
        return 1
    out = ROOT / "out" / "qa" / "towers"
    out.mkdir(parents=True, exist_ok=True)
    server = None
    url = args.url or f"http://127.0.0.1:{Q['port']}/"
    if not args.url and not listening(Q["port"]):
        server = subprocess.Popen([sys.executable, str(ROOT / "pipeline" / "07_serve.py"), "--district", args.district,
                                   "--styles", style, "--port", str(Q["port"])], cwd=ROOT,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            if listening(Q["port"]):
                break
            time.sleep(0.2)
    from playwright.sync_api import sync_playwright
    q = "?" + Q["query"]
    report: dict[str, Any] = {}
    fails: list[str] = []
    try:
        with sync_playwright() as pw:
            for eng, e in Q["engines"].items():
                if args.engines and eng not in args.engines.split(","):
                    continue
                kind = pw.firefox if eng == "firefox" else pw.chromium
                br = kind.launch(headless=not e.get("headed", True), **({"channel": e["channel"]} if e.get("channel") else {}))
                try:
                    shots = shoot(br, url + q, pts, Q, e)
                    ghost = shoot(br, url + q, pts, Q, e, GHOST) if args.selftest else None
                finally:
                    br.close()
                for i, (name, _, _) in enumerate(pts):
                    tag = f"{eng}_{i:02d}"
                    d, n, ref = check(*shots[i], truth, e["dpr"], Q)
                    (out / f"{tag}_shot.png").write_bytes(shots[i][0])
                    ref.save(out / f"{tag}_ref.png")
                    r: dict[str, Any] = {"tower": name, "overlay_px": n, "diff": d}
                    line = f"  {eng:8s} {name[:30]:30s} diff {d:6.1%} of {n} overlay px"
                    if n < Q["min_px"]:
                        fails.append(f"{eng} {name}: only {n} overlay px in the crop -> out/qa/towers/{tag}_*.png")
                    elif d > Q["max_share"]:
                        fails.append(f"{eng} {name}: {d:.1%} of overlay px differ from the files (max {Q['max_share']:.0%})"
                                     f" -> out/qa/towers/{tag}_*.png")
                    if ghost is not None:
                        r["ghost"] = check(*ghost[i], truth, e["dpr"], Q)[0]
                        line += f"   half-alpha page: {r['ghost']:.1%}"
                        if r["ghost"] <= Q["max_share"]:
                            fails.append(f"selftest {eng} {name}: half-transparent overlays still pass ({r['ghost']:.1%})")
                    report[tag] = r
                    print(line)
    finally:
        if server:
            server.terminate()
            server.wait()
    (out / f"qa_towers{'_' + args.engines.replace(',', '_') if args.engines else ''}.json").write_text(json.dumps({"points": pts, "results": report, "fails": fails}, indent=1), "utf-8")
    for f in fails:
        print("FAIL", f)
    print("qa_towers:", "FAIL" if fails else "ok")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
