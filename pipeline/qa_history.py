"""#23 history v2 QA: the slider panel must not overlap any control, on desktop + phone sizes, in Firefox + Edge (DPR 2).

Needs a running viewer (07_serve.py --district <d> --port N). For each browser x viewport x variant (?history=0 cards
only, 1 = slider on):
checks #hslider against every visible control box (about box, control column, credits, progress chip, station card) and
the phone sheet, and saves shots: whole view + the old town zoomed at a few slider years + a landmark card.
Output: out/qa/history/<browser>_<w>x<h>_<variant>_*.png + report.json (overlaps = failures). Exit 1 on any overlap.
"""
from __future__ import annotations

import json
import sys
from typing import Any

from playwright.sync_api import sync_playwright

from common import base_args, load_config, path

OBST = ["title", "ctrl", "credits", "prog", "linecard", "lstack"]
JS_RECTS = """(ids) => { const r = e => { const b = e.getBoundingClientRect(); return [b.left, b.top, b.right, b.bottom]; };
  const out = {}; for (const i of ids) { const e = document.getElementById(i); if (e && !e.hidden && getComputedStyle(e).display !== 'none' && getComputedStyle(e).visibility !== 'hidden' && e.getBoundingClientRect().width) out[i] = r(e); }
  const s = document.getElementById('hslider'); out.hslider = s && s.classList.contains('on') && getComputedStyle(s).display !== 'none' ? r(s) : null;
  return out; }"""


def overlaps(a: list[float], b: list[float]) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def wait(pg: Any, js: str, errs: list[str], ms: int = 90000) -> bool:
    try:
        pg.wait_for_function(js, timeout=ms)
        return True
    except Exception:
        errs.append(f"timeout: {js}")
        return False


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--browsers", default="firefox,msedge")
    ap.add_argument("--variants", default="0,1", help="?history= values: 0 = cards only, 1 = slider on")
    ap.add_argument("--quick", action="store_true", help="overlap checks only, no zoomed shots")
    args = ap.parse_args()
    cfg = load_config()
    qa = path(cfg, "qa") / "history"
    qa.mkdir(parents=True, exist_ok=True)
    poi = json.loads((path(cfg, "tiles") / f"{args.district or 'centre'}_ui" / "poi.json").read_text("utf-8"))
    rom = next(l for l in poi["labels"] if l.get("q") == "Q195146")
    sizes = [(1600, 900), (1280, 800), (390, 844), (360, 780)]
    rep: list[dict[str, Any]] = []
    bad = 0
    with sync_playwright() as p:
        for br in args.browsers.split(","):
            b = p.firefox.launch() if br == "firefox" else p.chromium.launch(channel=br)
            for w, h in sizes:
                ctx = b.new_context(viewport={"width": w, "height": h}, device_scale_factor=2, has_touch=w < 600)
                pg = ctx.new_page()
                errs: list[str] = []
                pg.on("pageerror", lambda e: errs.append(str(e)))
                pg.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
                for v in args.variants.split(","):
                    tag = f"{br}_{w}x{h}_{v}"
                    pg.goto(f"http://127.0.0.1:{args.port}/?history={v}&intro=0")
                    wait(pg, "window.tinyHistory && window.tinyLabels", errs)
                    if v != "0":
                        wait(pg, "window.tinyHistory.slider && window.tinyHistory.slider.pic", errs)
                    pg.wait_for_timeout(1200)
                    r = pg.evaluate(JS_RECTS, OBST)
                    hit = [k for k in OBST if r.get(k) and r.get("hslider") and overlaps(r["hslider"], r[k])]
                    miss = v != "0" and not r.get("hslider")
                    bad += len(hit) + int(miss)
                    rep.append({"case": tag, "slider": r.get("hslider"), "overlaps": hit, "slider_missing": miss, "errors": errs[:5]})
                    pg.screenshot(path=str(qa / f"{tag}_view.png"))
                    if args.quick:
                        continue
                    if v != "0":
                        for yr in (1500, 1900, 1950, 1990):
                            pg.goto(f"http://127.0.0.1:{args.port}/?history={v}&intro=0&at={rom['x']:.0f},{rom['y']:.0f},1.6")
                            wait(pg, "window.tinyHistory && window.tinyHistory.slider && window.tinyHistory.slider.pic", errs)
                            pg.evaluate(f"tinyHistory.slider.setT(tinyHistory.slider.S.T({yr}))")
                            pg.wait_for_timeout(1500)
                            pg.screenshot(path=str(qa / f"{tag}_oldtown_{yr}.png"))
                    else:
                        pg.goto(f"http://127.0.0.1:{args.port}/?history=0&intro=0&at={rom['x']:.0f},{rom['y']:.0f},0.8")
                        wait(pg, "window.tinyHistory && window.tinyLabels", errs)
                        i = pg.evaluate("tinyLabels.lms.findIndex(x => x.l.q === 'Q195146')")
                        pg.evaluate(f"tinyLabels.open({i})")
                        pg.wait_for_timeout(1200)
                        pg.screenshot(path=str(qa / f"{tag}_card.png"))
                    errs.clear()
                ctx.close()
            b.close()
    (qa / "report.json").write_text(json.dumps(rep, indent=1), "utf-8")
    for x in rep:
        print(f"{x['case']:32s} slider {'-' if not x['slider'] else [round(v) for v in x['slider']]} overlaps {x['overlaps']}"
              f"{' MISSING' if x['slider_missing'] else ''}{' ERR ' + '; '.join(x['errors'])[:160] if x['errors'] else ''}")
    print("overlap failures:", bad)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
