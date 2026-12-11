"""#32 sunset load time: tap -> look fully in (TF.marks.sunset_on), cold cache, per spot x case (config qa_sunset_load).

python pipeline/qa_sunset_load.py --url https://tinyfrankfurt.de [--label before] [--runs 2] [--modes cold,rested,warm] [--spots start,whole]
Per case (desk / phone: viewport, DPR, CPU + network throttle via CDP, Chromium) and spot (?at=): a fresh browser context
(empty cache), open, wait until the map is sharp + settle_s, tap the sunset button (before the quiet prefetch would run),
wait until the look is on. Modes: cold (tap settle_ms after sharp), rested (tap rested_ms after sharp: the quiet
prefetch has run), warm (the same spot visited + sunset on before in this context: HTTP cache warm). Reports ms tap ->
first sunset on screen (fade starts) and -> fully on, sunset bytes + files fetched, map tiles failed (404). Just measures.
-> out/qa/sunset_load/<label>.json + a table.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Any

from common import load_config, path

sys.stdout.reconfigure(errors="replace")


def one(pw: Any, Q: dict[str, Any], url: str, case: dict[str, Any], spot: str, mode: str = "cold") -> dict[str, Any]:
    # direct: a local build whose tiles come straight from the tile host (it allows only the site's origins -> CORS off)
    br = pw.chromium.launch(channel=Q.get("chromium_channel") or None,
                            args=["--ignore-gpu-blocklist"] + (["--disable-web-security"] if Q.get("direct") else []))
    try:
        ctx = br.new_context(viewport={"width": case["w"], "height": case["h"]}, device_scale_factor=case["dpr"],
                             is_mobile=bool(case.get("mobile")), has_touch=bool(case.get("mobile")))
        pg = ctx.new_page()
        cdp = ctx.new_cdp_session(pg)
        cdp.send("Network.enable")
        net: dict[str, Any] = {"urls": {}, "bytes": 0, "files": 0, "bad": 0, "on": False}   # sunset files after the tap (CDP: cross-origin sizes too)
        cdp.on("Network.responseReceived", lambda e: net["urls"].__setitem__(e["requestId"], (e["response"]["url"], e["response"]["status"])))

        def fin(e: dict[str, Any]) -> None:
            u = net["urls"].get(e["requestId"])
            if net["on"] and u and "_sunset" in u[0] and ".webp" in u[0]:
                net["bytes"] += e["encodedDataLength"]; net["files"] += 1; net["bad"] += u[1] >= 400
        cdp.on("Network.loadingFinished", fin)
        cdp.send("Network.setCacheDisabled", {"cacheDisabled": False})
        n = case.get("net")
        if n:
            cdp.send("Network.emulateNetworkConditions", {"offline": False, "latency": n["rtt_ms"],
                     "downloadThroughput": n["down_kbps"] * 1024 / 8, "uploadThroughput": n["up_kbps"] * 1024 / 8})
        if case.get("cpu"):
            cdp.send("Emulation.setCPUThrottlingRate", {"rate": case["cpu"]})
        sep = "&" if "?" in url else "?"
        full = f"{url}{sep}{spot.lstrip('?')}" if spot else url

        def open_() -> None:
            pg.goto(full, wait_until="domcontentloaded", timeout=Q["timeout_s"] * 1000)
            pg.wait_for_function("window.TF && TF.sharp && window.tinyLooks && tinyLooks.sunset", timeout=Q["timeout_s"] * 1000)
            pg.evaluate("TF.sharp")
            pg.wait_for_function("window.tinySunset && window.tinyMap && !tinyMap.animating", timeout=Q["timeout_s"] * 1000)
        open_()
        if mode == "warm":   # visit once with the sunset on (HTTP cache filled), then a fresh page load in the same context
            pg.evaluate("document.getElementById('sunsetBtn').click()")
            pg.wait_for_function("tinyLooks.sunset.state === 'on'", timeout=Q["timeout_s"] * 1000, polling=100)
            pg.wait_for_function("tinyMap.auxReady", timeout=Q["timeout_s"] * 1000, polling=100)
            open_()
        pg.wait_for_timeout(Q.get("rested_ms", 5000) if mode == "rested" else Q["settle_ms"])
        net["on"] = True
        pg.evaluate("document.getElementById('sunsetBtn').click()")
        pg.wait_for_function("tinyLooks.sunset.state === 'on' || (!tinyLooks.sunset.want && tinyLooks.sunset.state === 'off')",
                             timeout=Q["timeout_s"] * 1000, polling=50)
        st = pg.evaluate("({ state: tinyLooks.sunset.state, on: TF.marks.sunset_on, in_: TF.marks.sunset_in, dbg: tinyMap.auxDbg ? tinyMap.auxDbg() : null })")
        pg.wait_for_timeout(300)
        shot = Q.get("shots")
        out = {"ok": st["state"] == "on", "ms": round(st["on"] or 0), "wait_ms": round(st["in_"] or 0), "mode": mode,
               "kb": round(net["bytes"] / 1024), "files": net["files"], "bad": net["bad"]}
        if shot:
            p = Path(shot) / f"{case['name']}_{mode}_{spot.replace('?at=', '').replace(',', '_') or 'start'}.png"
            p.parent.mkdir(parents=True, exist_ok=True)
            pg.screenshot(path=str(p))
        return out
    finally:
        br.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", required=True)
    ap.add_argument("--label", default="run")
    ap.add_argument("--runs", type=int, default=0, help="runs per spot x case (default config)")
    ap.add_argument("--cases", default="", help="comma list of case names (default all)")
    ap.add_argument("--settle-ms", type=int, default=0, help="wait this long before the tap (rested: the quiet prefetch has run)")
    ap.add_argument("--shots", action="store_true", help="screenshot each run when the look is on")
    ap.add_argument("--modes", default="cold", help="comma list: cold, rested, warm")
    ap.add_argument("--direct", action="store_true", help="local build fetching tiles straight from the tile host (CORS check off)")
    ap.add_argument("--spots", default="", help="comma list of spot names (default all)")
    args = ap.parse_args()
    cfg = load_config()
    Q = cfg["qa_sunset_load"]
    Q["direct"] = args.direct
    if args.settle_ms:
        Q["settle_ms"] = args.settle_ms
    out_dir = path(cfg, "qa") / "sunset_load"
    if args.shots:
        Q["shots"] = str(out_dir / f"shots_{args.label}")
    from playwright.sync_api import sync_playwright
    runs = args.runs or Q["runs"]
    cases = [c for c in Q["cases"] if not args.cases or c["name"] in args.cases.split(",")]
    spots = {k: v for k, v in Q["spots"].items() if not args.spots or k in args.spots.split(",")}
    modes = args.modes.split(",")
    res: dict[str, Any] = {"url": args.url, "label": args.label, "runs": []}
    with sync_playwright() as pw:
        for c in cases:
            for name, spot in spots.items():
                for mode in modes:
                  for i in range(runs):
                    try:
                        r = one(pw, Q, args.url, c, spot, mode)
                    except Exception as e:   # timeout etc.: count as a failed run
                        r = {"ok": False, "err": str(e)[:200]}
                    r.update(case=c["name"], spot=name, i=i, mode=mode)
                    res["runs"].append(r)
                    print(json.dumps(r), flush=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{args.label}.json").write_text(json.dumps(res, indent=1), "utf-8")
    print(f"\n{args.label} ({args.url}): ms tap -> first sunset on screen / fully on (median of ok runs), KB + files fetched after the tap")
    for c in cases:
        for name in spots:
            for mode in modes:
                rs = [r for r in res["runs"] if r["case"] == c["name"] and r["spot"] == name and r["mode"] == mode]
                ok = [r for r in rs if r.get("ok")]
                med = lambda k: round(statistics.median(r[k] for r in ok)) if ok else "-"
                print(f"  {c['name']:6} {name:8} {mode:6} {med('wait_ms'):>6} / {med('ms'):>6} ms  {med('kb'):>6} KB  {med('files'):>4} files  ok {len(ok)}/{len(rs)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
