"""Tile streaming check (prefetch ring + whole-map coarse copy, web/map.js): empty-paper flashes while zooming out and
panning fast, frame times, bytes downloaded, GPU tile cache. Measures a running viewer (07_serve / a preview URL).

python pipeline/qa_prefetch.py --url http://127.0.0.1:8340 [--label after] [--browsers chromium,firefox,webkit]
    [--cases desk,hidpi,phone]
Per browser x case (config qa_prefetch.cases; phone = CPU throttle + network throttle, Chromium only) two fresh pages:
  zoom: start close (qa_prefetch.start), wait load_s (bytes "first 10 s"), wait until loaded + idle_s, then wheel
        notches out to the whole map (qa_prefetch.zoom_notches every zoom_step_ms), hold hold_s.
  pan:  same start, then fast mouse drags (qa_prefetch.pan_drags of pan_share of the screen in pan_ms each), hold.
A frame with a flash = a rAF sample where map.blank() > 0 (a view grid tile with no tile at any level: empty paper).
-> out/qa/prefetch/<label>.json + a table. Just measures (idempotent).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

sys.stdout.reconfigure(errors="replace")

from common import ROOT, load_config

INIT = """(() => {
  try { performance.setResourceTimingBufferSize(100000); } catch (e) {}
  const Q = window.__qa = { on: false, t: [], b: [], mb: 0 };
  const tick = t => {
    if (Q.on) { const m = window.tinyMap; Q.t.push(t); Q.b.push(m && m.blank ? m.blank() : 0); if (m) Q.mb = Math.max(Q.mb, m.stats.mb); }
    requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
})();"""
BYTES = """(a => { let n = 0; for (const e of performance.getEntriesByType("resource"))
  if (e.startTime >= a[0] && e.startTime < a[1]) n += e.transferSize || e.encodedBodySize || 0; return n; })"""


def pct(v: list[float], p: float) -> float:
    if not v:
        return 0.0
    v = sorted(v)
    return round(v[min(len(v) - 1, int(len(v) * p))], 1)


def window_stats(pg: Any, t0: float, long_ms: float) -> dict[str, Any]:
    q = pg.evaluate("(() => { const Q = __qa; Q.on = false; const r = { t: Q.t, b: Q.b, mb: Q.mb }; Q.t = []; Q.b = []; Q.mb = 0; return r; })()")
    t, b = q["t"], q["b"]
    dt = [t[i] - t[i - 1] for i in range(1, len(t))]
    now = pg.evaluate("performance.now()")
    return {"frames": len(t), "flash_frames": sum(1 for x in b if x > 0), "flash_tiles_max": max(b or [0]),
            "p95_ms": pct(dt, 0.95), "long": sum(1 for d in dt if d > long_ms),
            "kb": round(pg.evaluate(BYTES, [t0, now + 1]) / 1024), "gpu_mb_max": q["mb"]}


def open_page(br: Any, c: dict[str, Any], name: str, url: str, Q: dict[str, Any]) -> tuple[Any, Any, list[str]]:
    opts: dict[str, Any] = {"viewport": {"width": c["w"], "height": c["h"]}, "device_scale_factor": c["dpr"]}
    if c.get("touch") and name != "firefox":
        opts.update(is_mobile=True, has_touch=True)
    ctx = br.new_context(**opts)
    ctx.add_init_script(INIT)
    pg, errs = ctx.new_page(), []
    pg.on("pageerror", lambda x: errs.append(str(x)[:160]))
    if name == "chromium" and (c.get("cpu", 1) > 1 or c.get("net")):
        s = ctx.new_cdp_session(pg)
        if c.get("cpu", 1) > 1:
            s.send("Emulation.setCPUThrottlingRate", {"rate": c["cpu"]})
        if c.get("net"):
            n = Q["networks"][c["net"]]
            s.send("Network.enable")
            s.send("Network.emulateNetworkConditions", {"offline": False, "latency": n["latency_ms"],
                   "downloadThroughput": n["down_kbps"] * 128, "uploadThroughput": n["up_kbps"] * 128})
    pg.goto(url + Q["start"], wait_until="domcontentloaded")
    return ctx, pg, errs


def settle(pg: Any, Q: dict[str, Any]) -> dict[str, Any]:
    pg.wait_for_function("window.tinyMap && tinyMap.blank", timeout=60000)
    t_nav = time.time()
    pg.wait_for_timeout(Q["load_s"] * 1000)
    first = round(pg.evaluate(BYTES, [0, Q["load_s"] * 1000]) / 1024)
    try:
        pg.wait_for_function("tinyMap.fullyLoaded", timeout=Q["loaded_timeout_s"] * 1000)
    except Exception:
        pass
    pg.wait_for_timeout(Q["idle_s"] * 1000)
    return {"first_kb": first, "ready_s": round(time.time() - t_nav, 1), "gpu_mb": pg.evaluate("tinyMap.stats.mb")}


def run_case(br: Any, name: str, cname: str, c: dict[str, Any], url: str, Q: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    ctx, pg, errs = open_page(br, c, name, url, Q)
    try:
        out["load"] = settle(pg, Q)
        cx, cy = c["w"] / 2, c["h"] / 2
        pg.mouse.move(cx, cy)
        t0 = pg.evaluate("(__qa.on = true, performance.now())")
        wheel = not (name == "webkit" and c.get("touch"))   # mobile WebKit has no mouse wheel: the same animated x1.6 steps by script
        for _ in range(Q["zoom_notches"]):
            if wheel:
                pg.mouse.wheel(0, 100)
            else:
                pg.evaluate(f"tinyMap.zoomAt(1 / 1.6, {cx}, {cy}, false)")
            pg.wait_for_timeout(Q["zoom_step_ms"])
        pg.wait_for_timeout(Q["hold_s"] * 1000)
        out["zoom"] = window_stats(pg, t0, Q["long_ms"])
        out["zoom"]["s_end"] = round(pg.evaluate("tinyMap.s"), 4)
    finally:
        ctx.close()
    ctx, pg, errs2 = open_page(br, c, name, url, Q)
    try:
        settle(pg, Q)
        w, h = c["w"], c["h"]
        t0 = pg.evaluate("(__qa.on = true, performance.now())")
        dx = w * Q["pan_share"]
        for i in range(Q["pan_drags"]):
            vert = i % 2 == 1
            x0, y0 = (w / 2, h / 2 + h * Q["pan_share"] / 2) if vert else (w / 2 + dx / 2, h / 2)
            x1, y1 = (x0, y0 - h * Q["pan_share"]) if vert else (x0 - dx, y0)
            pg.mouse.move(x0, y0)
            pg.mouse.down()
            steps = max(2, Q["pan_ms"] // 16)
            for k in range(1, steps + 1):
                pg.mouse.move(x0 + (x1 - x0) * k / steps, y0 + (y1 - y0) * k / steps)
                pg.wait_for_timeout(16)
            pg.mouse.up()
            pg.wait_for_timeout(Q["pan_gap_ms"])
        pg.wait_for_timeout(Q["hold_s"] * 1000)
        out["pan"] = window_stats(pg, t0, Q["long_ms"])
        out["gpu_mb_end"] = pg.evaluate("tinyMap.stats.mb")
    finally:
        ctx.close()
    out["errors"] = (errs + errs2)[:5]
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", required=True, help="viewer base URL (no query)")
    ap.add_argument("--label", default="run")
    ap.add_argument("--browsers", default="chromium,firefox,webkit")
    ap.add_argument("--cases", help="comma list of qa_prefetch.cases (default: all)")
    args = ap.parse_args()
    cfg = load_config()
    Q = cfg["qa_prefetch"]
    from playwright.sync_api import sync_playwright
    cases = {k: v for k, v in Q["cases"].items() if not args.cases or k in args.cases.split(",")}
    res: dict[str, Any] = {}
    with sync_playwright() as pw:
        for name in args.browsers.split(","):
            if name == "chromium":
                br = pw.chromium.launch(channel=Q.get("chromium_channel") or None, headless=True,
                                        args=["--enable-gpu-rasterization", "--ignore-gpu-blocklist"])
            else:
                br = getattr(pw, name).launch(headless=True)
            for cname, c in cases.items():
                if name != "chromium" and c.get("chromium_only"):
                    continue
                print(f"{args.label} {name} {cname} ...", flush=True)
                try:
                    res[f"{name}/{cname}"] = run_case(br, name, cname, c, args.url.rstrip("/") + "/", Q)
                except Exception as e:
                    res[f"{name}/{cname}"] = {"error": str(e)[:300]}
            br.close()
    od = ROOT / "out" / "qa" / "prefetch"
    od.mkdir(parents=True, exist_ok=True)
    (od / f"{args.label}.json").write_text(json.dumps(res, indent=1), "utf-8")
    print(f"{'case':22} {'first10s KB':>11} | zoom: flash fr  p95  long   KB  gpuMB | pan: flash fr  p95  long   KB  gpuMB")
    for k, r in res.items():
        if "error" in r:
            print(f"{k:22} ERROR {r['error'][:120]}")
            continue
        z, p = r["zoom"], r["pan"]
        print(f"{k:22} {r['load']['first_kb']:>11} | {z['flash_frames']:>8}/{z['frames']:<4} {z['p95_ms']:>5} {z['long']:>4} {z['kb']:>5} {z['gpu_mb_max']:>5}"
              f" | {p['flash_frames']:>7}/{p['frames']:<4} {p['p95_ms']:>5} {p['long']:>4} {p['kb']:>5} {p['gpu_mb_max']:>5}"
              + (f"  errors: {r['errors']}" if r["errors"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
