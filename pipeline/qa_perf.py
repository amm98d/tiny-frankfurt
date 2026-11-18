"""Perf guard (DECISIONS T28): frame times while panning / zooming the viewer, checked against config qa_perf.budget.

Run before each deploy:  python pipeline/qa_perf.py --district test   (exit 1 = over budget)
Starts 07_serve on qa_perf.port if nothing listens there (stopped at the end), opens headless Edge (real GPU) per case
(config qa_perf.cases: screen size, DPR, CPU throttle, URL query), waits qa_perf.warm_s, then per phase (qa_perf.phase_s):
  zoompan = viewport zoom + pan changed every frame by script (no input lag in the numbers), pan = mouse drags,
  deep = wheel-like deep zoom in / out (animated steps x1.6, 3 times; ~5 s).
Per phase: rAF frame p50 / p95 / long frames (> qa_perf.long_ms), our JS per frame (TF.frame.stats jobs + map-canvas
layers), slowest job. -> out/qa/perf/qa_perf.json + a table. Idempotent: just measures (no --force needed).
#27 (DECISIONS T29) rule checks on every page: exactly ONE canvas, no CSS mask / filter / mix-blend-mode on map-sized or
map-moving elements (config qa_perf.rules). Hotfix 2026-11-13: zoomed in (rules.zoom_s) the screen must not be black
(rules.max_dark_share: lost tiles) and all WebGL textures together stay under rules.gpu_mb. Viewer = web/map.js (window.tinyMap).
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

sys.stdout.reconfigure(errors="replace")   # Windows console (cp1252): never die on a character

from common import base_args, load_config, path

ROOT = Path(__file__).resolve().parents[1]
# scripted zoom + pan: every frame a small zoom (in and out, sine) and a small pan, applied at once (no springs)
ZOOMPAN = """(()=>{const m=tinyMap;let n=0;window.__qa=true;
(function st(){if(!__qa)return;n++;m.zoomAt(Math.pow(1.012,Math.cos(n/40)),m.vw/2,m.vh/2,true);
const k=m.W*m.s;m.moveBy(0.002*Math.sin(n/25)*k,0.001*Math.cos(n/31)*k,true);requestAnimationFrame(st)})()})()"""
# deep zoom like a mouse wheel: 8 animated steps x1.6 in, hold, 8 out, hold; 3 times (springs, new tile levels)
DEEP = """(async()=>{const m=tinyMap,w=t=>new Promise(r=>setTimeout(r,t)),x=m.vw*0.55,y=m.vh*0.45;
for(let c=0;c<3;c++){for(let i=0;i<8;i++){m.zoomAt(1.6,x,y,false);await w(30)}await w(500);
for(let i=0;i<8;i++){m.zoomAt(1/1.6,x,y,false);await w(30)}await w(500)}})()"""
READY = "!!(window.tinyMap && !document.getElementById('loader'))"
# T29 rules: canvases on the page; elements with a CSS mask / filter / blend that are map-sized (> rules.big_share of the
# screen) or map layers (moved with the map). Returns {canvases, bad: [..]}.
RULES = """(()=>{const A=innerWidth*innerHeight,bad=[];for(const e of document.querySelectorAll('body *')){const c=getComputedStyle(e);
const m=(c.maskImage&&c.maskImage!=='none')||(c.webkitMaskImage&&c.webkitMaskImage!=='none'),f=c.filter&&c.filter!=='none',b=c.mixBlendMode&&c.mixBlendMode!=='normal';
if(!(m||f||b))continue;const r=e.getBoundingClientRect();if(r.width*r.height>A*__SHARE__||e.closest('#map,#lifew,#linesw,#labels,#soonw'))
bad.push((e.id||e.tagName)+':'+(m?'mask ':'')+(f?'filter ':'')+(b?'blend':''))}
return {canvases:document.querySelectorAll('canvas').length,bad}})()"""
FRAMES = "window.__f=[];(function l(t){__f.push(t);requestAnimationFrame(l)})(0);"
# hotfix 2026-11-13 (live tiles went black on a Mac: GPU out of memory): bytes of all WebGL textures the page holds
# #23: data uploads count their real format (R8 1 byte, RG8 2, else 4 per px); __tex4 = the old count (4 bytes always)
# #27 GPU budget: __texL = bytes per layer (the outermost web/<layer>.js in the upload's JS stack, before the first async frame:
# Firefox lists who asked for the frame there; none = map tiles)
TEXMEM = """(()=>{const P=WebGL2RenderingContext.prototype,tb=new WeakMap(),t4=new WeakMap(),tl=new WeakMap();let cur=null;window.__tex=0;window.__tex4=0;window.__texL={};
const LAY=/\\/(towers|light|sunset|background|life|history|lines|labels|hud)\\.js/g;
const who=()=>{const s=(new Error().stack||'').split(/\\n/),i=s.findIndex(l=>l.includes('async')),m=[...(i<0?s:s.slice(0,i)).join('\\n').matchAll(LAY)];return m.length?m[m.length-1][1]:'tiles'};
const ob=P.bindTexture;P.bindTexture=function(t,x){cur=x;return ob.call(this,t,x)};
window.__texLmax={};const add=(b,b4=b)=>{__tex+=b;__tex4+=b4;const l=who();__texL[l]=(__texL[l]||0)+b;__texLmax[l]=Math.max(__texLmax[l]||0,__texL[l]);if(cur){tb.set(cur,(tb.get(cur)||0)+b);t4.set(cur,(t4.get(cur)||0)+b4);tl.set(cur,l)}};
const dt=P.deleteTexture;P.deleteTexture=function(t){const b=tb.get(t)||0;__tex-=b;__tex4-=t4.get(t)||0;const l=tl.get(t);if(l)__texL[l]-=b;tb.delete(t);t4.delete(t);tl.delete(t);return dt.call(this,t)};
const bpp=f=>f===0x8229||f===0x1906||f===0x1909?1:f===0x822B?2:4;
const t2=P.texImage2D;P.texImage2D=function(...a){if(a[1]===0){if(a.length>=9)add(a[3]*a[4]*bpp(a[2]),a[3]*a[4]*4);else add(a[5].width*a[5].height*bpp(a[2]),a[5].width*a[5].height*4)}return t2.apply(this,a)};
const s3=P.texStorage3D;P.texStorage3D=function(t,l,f,w,h,d){add(w*h*d*4);return s3.apply(this,arguments)};
const s2=P.texStorage2D;P.texStorage2D=function(t,l,f,w,h){add(w*h*bpp(f),w*h*4);return s2.apply(this,arguments)}})();"""
# zoomed-in look: zoom to s at the screen centre, wait until the tiles are in (or 15 s), then the screenshot is checked
ZOOM_TO = "tinyMap.zoomAt(__S__/tinyMap.s, tinyMap.vw/2, tinyMap.vh/2, true)"


def dark_share(png: bytes) -> float:
    """Share of near-black px (sum of RGB < 30): missing map tiles draw black on a lost / out-of-memory texture."""
    import io
    import numpy as np
    from PIL import Image
    a = np.asarray(Image.open(io.BytesIO(png)).convert("RGB").reduce(4), dtype=np.int32)
    return round(float((a.sum(axis=2) < 30).mean()), 3)


# #27 per-view GPU memory (DECISIONS T38): layer (web/<layer>.js, "tiles" = map.js) -> its viewer.render.gpu budget keys
GPU_KEYS = {"tiles": ["tiles_mb"], "light": ["light_mb", "light_mid_mb", "light_lo_mb"], "background": ["background_mb"],
            "life": ["life_mb"], "history": ["history_mb"], "towers": ["towers_mb"], "sunset": ["sunset_mb"]}


def gpu_budget(cfg: dict[str, Any], dpr: float, look: bool = False) -> dict[str, Any]:
    """{"total": MB for this DPR, "layers": {layer: MB}} from viewer.render.gpu (total: dpr1 below 2, else dpr2).
    look = a #19 sunset case: map tiles hold 2 textures per tile (tiles budget = look_tiles_mb)."""
    G = dict(cfg["viewer"].get("render", {}).get("gpu", {}))
    if look and "look_tiles_mb" in G:
        G["tiles_mb"] = G["look_tiles_mb"]
    tot = G.get("total_mb", {})
    per = lambda x: x.get("dpr2" if dpr >= 2 else "dpr1") if isinstance(x, dict) else x   # a number or {dpr1, dpr2}
    return {"total": tot.get("dpr2" if dpr >= 2 else "dpr1"),
            "layers": {k: sum(per(G[x]) for x in v) for k, v in GPU_KEYS.items() if all(x in G for x in v)}}


def map_check(ev: Any, wait: Any, shot: Any, R: dict[str, Any], gb: dict[str, Any] | None = None) -> dict[str, Any]:
    """Zoom in at the screen centre to each R['zoom_s'] (CSS px per map px); after the tiles are in: dark share of the
    screen + MB of GPU textures. ev(js) -> value, wait(ms), shot() -> png bytes. gb = gpu_budget (total + per layer)."""
    out: dict[str, Any] = {"dark": []}
    for zs in R["zoom_s"]:
        ev(ZOOM_TO.replace("__S__", str(zs)))
        for _ in range(60):
            wait(250)
            if ev("tinyMap.fullyLoaded"):
                break
        wait(500)
        out["dark"].append(dark_share(shot()))
        # #27 fix 2026-11-13: at rest, life sprites must be made for this zoom (no huge scaled blocks). Polled: adaptive
        # quality may step the backing size up at rest (sprites of the old step stand in until life holds steady again)
        t, sc = 0, 99.0
        while t < R["life_rest_ms"]:
            wait(250); t += 250
            sc = round(ev("window.tinyLife ? tinyLife.stats.maxScale : 1") or 1, 2)
            if sc <= R["life_max_scale"] and t >= 1000:
                break
        out.setdefault("life_scale", []).append(sc)
    # #27 GPU budget: then a long zoom session (rules.tour: [x share, y share, s] stops all over the district, home at the
    # end); textures are read at every stop, gpu_mb = the highest (per layer: at that stop)
    mb = lambda: (round((ev("window.__tex||0") or 0) / 1048576), ev("window.__texL||{}") or {})
    peak = mb()
    for fx, fy, ts in R.get("tour", []):
        ev(f"tinyMap.set({ts}, tinyMap.W*{fx}, tinyMap.H*{fy})")
        for _ in range(40):
            wait(250)
            if ev("tinyMap.fullyLoaded"):
                break
        wait(R.get("tour_settle_ms", 1500))
        now = mb()
        out.setdefault("tour_mb", []).append(now[0])
        if now[0] > peak[0]:
            peak = now
    if R.get("tour"):
        ev("tinyMap.home(true)"); wait(R.get("tour_settle_ms", 1500)); out["home_mb"] = mb()[0]
    out["gpu_mb"] = peak[0]
    out["gpu_mb_x4"] = round((ev("window.__tex4||0") or 0) / 1048576)   # old count (every px 4 bytes), for comparison
    out["gpu_layers_mb"] = {k: round(v / 1048576, 1) for k, v in sorted(peak[1].items(), key=lambda x: -x[1]) if v > 0}
    out["gpu_max_mb"] = (gb or {}).get("total") or R["gpu_mb"]
    out["bad"] = [k for k, v in (("dark", max(out["dark"]) > R["max_dark_share"]), ("gpu_mb", out["gpu_mb"] > out["gpu_max_mb"]),
                                 ("life_scale", max(out["life_scale"]) > R["life_max_scale"])) if v]
    # per layer: its highest MB over the whole check (not just at the total's peak) vs its budget
    lmax = {k: round(v / 1048576, 1) for k, v in (ev("window.__texLmax||{}") or {}).items()}
    out["gpu_layers_max_mb"] = lmax
    out["bad"] += [f"gpu:{k}" for k, mb in (gb or {}).get("layers", {}).items() if lmax.get(k, 0) > mb]
    return out


class Browser:
    """Minimal Chrome DevTools Protocol client (one page, blocking calls)."""

    def __init__(self, exe: str, w: int, h: int, dpr: float, port: int) -> None:
        self.prof = tempfile.mkdtemp(prefix="tfperf_")
        self.p = subprocess.Popen([exe, "--headless=new", f"--remote-debugging-port={port}", f"--user-data-dir={self.prof}",
                                   "--enable-gpu-rasterization", "--ignore-gpu-blocklist", f"--window-size={w},{h}",
                                   f"--force-device-scale-factor={dpr}", "about:blank"],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        tabs: list[dict[str, Any]] = []
        for _ in range(100):
            try:
                tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json"))
                break
            except Exception:
                time.sleep(0.2)
        ws = [t for t in tabs if t["type"] == "page"][0]["webSocketDebuggerUrl"]
        host, wpath = ws[5:].split("/", 1)
        self.s = socket.create_connection((host.split(":")[0], int(host.split(":")[1])))
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.send(f"GET /{wpath} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                    f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
        b = b""
        while b"\r\n\r\n" not in b:
            b += self.s.recv(4096)
        self.buf, self.i, self.events = b.split(b"\r\n\r\n", 1)[1], 0, []
        self.call("Emulation.setDeviceMetricsOverride", {"width": w, "height": h, "deviceScaleFactor": dpr, "mobile": False})

    def _send(self, obj: dict[str, Any]) -> None:
        d, m = json.dumps(obj).encode(), os.urandom(4)
        n = len(d)
        hdr = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else bytes([0xFE]) + n.to_bytes(2, "big") if n < 65536
                               else bytes([0xFF]) + n.to_bytes(8, "big"))
        self.s.send(hdr + m + bytes(c ^ m[k % 4] for k, c in enumerate(d)))

    def _recv(self, timeout: float | None = None) -> dict[str, Any]:
        self.s.settimeout(timeout)

        def need(n: int) -> None:
            while len(self.buf) < n:
                self.buf += self.s.recv(1 << 20)
        need(2)
        n, o = self.buf[1] & 127, 2
        if n == 126:
            need(4); n = int.from_bytes(self.buf[2:4], "big"); o = 4
        elif n == 127:
            need(10); n = int.from_bytes(self.buf[2:10], "big"); o = 10
        need(o + n)
        d, self.buf = self.buf[o:o + n], self.buf[o + n:]
        return json.loads(d)

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self.i += 1
        self._send({"id": self.i, "method": method, "params": params or {}})
        while True:
            r = self._recv()
            if r.get("id") == self.i:
                return r
            if "method" in r:
                self.events.append(r)

    def pump(self, secs: float) -> None:
        end = time.time() + secs
        while time.time() < end:
            try:
                r = self._recv(timeout=max(0.01, end - time.time()))
                if "method" in r:
                    self.events.append(r)
            except (socket.timeout, TimeoutError):
                break
        self.s.settimeout(None)

    def ev(self, expr: str) -> Any:
        return self.call("Runtime.evaluate", {"expression": expr, "returnByValue": True})["result"]["result"].get("value")

    def close(self) -> None:   # Edge on Windows: the launcher pid is not the browser -> close via CDP + kill the tree
        try:
            self.i += 1
            self._send({"id": self.i, "method": "Browser.close", "params": {}})
            time.sleep(0.3)
        except Exception:
            pass
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.p.pid)], capture_output=True)
        self.p.kill(); self.p.wait()
        shutil.rmtree(self.prof, ignore_errors=True)


def pct(v: list[float], p: float) -> float:
    if not v:
        return 0.0
    v = sorted(v)
    return v[min(len(v) - 1, int(p / 100 * len(v)))]


def drag_pan(b: Browser, w: int, h: int, secs: float) -> None:
    t0, k = time.time(), 0
    while time.time() - t0 < secs - 0.4:
        k += 1
        sx, x0, y0 = (1 if k % 2 else -1), w / 2, h / 2
        x0 -= sx * min(200, w / 3)
        b.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x0, "y": y0, "button": "left", "buttons": 1, "clickCount": 1})
        for j in range(1, 40):
            b.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x0 + sx * min(10, w / 120) * j,
                                                 "y": y0 + (5 if k % 4 < 2 else -5) * j, "button": "left", "buttons": 1})
            time.sleep(0.012)
        b.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x0, "y": y0, "button": "left", "buttons": 0, "clickCount": 1})
        time.sleep(0.25)


def phase(b: Browser, run: Any, secs: float, long_ms: float) -> dict[str, Any]:
    b.ev("__f.length=0;if(TF.frame)for(const k in TF.frame.stats)delete TF.frame.stats[k];0")
    t0 = time.time()
    run(secs)
    if (left := secs - (time.time() - t0)) > 0:
        b.pump(left)
    st = json.loads(b.ev("JSON.stringify({f:__f.slice(),jobs:TF.frame?TF.frame.stats:{}})"))
    f = st["f"]
    dts = [y - x for x, y in zip(f, f[1:])]
    # top-level jobs only ("map:<layer>", "life:<part>" are parts of the "map" job)
    jobs = {k: v for k, v in st["jobs"].items() if ":" not in k}
    js = sum(v["ms"] for v in jobs.values())
    slow = max(jobs.items(), key=lambda x: x[1]["max"], default=("-", {"max": 0}))
    return {"frames": len(dts), "p50_ms": round(pct(dts, 50), 1), "p95_ms": round(pct(dts, 95), 1),
            "long_frames": sum(d > long_ms for d in dts), "js_ms_per_frame": round(js / max(1, len(dts)), 2),
            "slowest_job": f"{slow[0]} {slow[1]['max']:.0f} ms", "job_max_ms": round(slow[1]["max"], 1),
            "jobs": {k: [v["n"], round(v["ms"]), round(v["max"], 1)] for k, v in sorted(st["jobs"].items(), key=lambda x: -x[1]["ms"])}}


# trackpad pinch flood (macOS: ctrl+wheel, small deltas, ~120 events/s): 1.3 s in, 0.3 s hold, 1.3 s out
PINCH = """(async()=>{const el=tinyMap.el,r=el.getBoundingClientRect(),x=r.width*0.5,y=r.height*0.45,w=t=>new Promise(q=>setTimeout(q,t));
for(const d of [-3,3]){const t0=performance.now();while(performance.now()-t0<1300){el.dispatchEvent(new WheelEvent('wheel',{deltaY:d,deltaMode:0,
ctrlKey:true,clientX:x,clientY:y,bubbles:true,cancelable:true}));await w(8)}await w(300)}})()"""


def other_engines(Q: dict[str, Any], url: str, long_ms: float) -> tuple[dict[str, Any], list[str]]:
    """Firefox + WebKit (Playwright, if installed): no page errors, all buttons there, pinch frame times vs
    qa_perf.engines.<name>.budget. Playwright's WebKit on Windows renders in software: smoke check only there."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("other engines: skipped (pip install playwright; python -m playwright install firefox webkit)")
        return {}, []
    out, fails = {}, []
    with sync_playwright() as pw:
        for name, e in Q.get("engines", {}).items():
            try:
                br = getattr(pw, name).launch(headless=not e.get("headed", False))
            except Exception as ex:
                print(f"{name}: not installed ({str(ex)[:80]})")
                continue
            try:
                ctx = br.new_context(viewport={"width": e["w"], "height": e["h"]}, device_scale_factor=e["dpr"])
                pg, errs = ctx.new_page(), []
                pg.on("pageerror", lambda x: errs.append(str(x)[:160]))
                pg.on("console", lambda m: errs.append(m.text[:160]) if m.type == "error" else None)
                pg.add_init_script(FRAMES + TEXMEM)
                pg.goto(url + e.get("q", ""))
                pg.wait_for_function(READY, timeout=60000)
                pg.wait_for_timeout(int(Q["warm_s"] * 1000))
                missing = pg.evaluate("['life','linesBtn','labelsBtn'].filter(i=>{const b=document.getElementById(i);return !b||b.hidden||!b.offsetWidth})")
                rules = pg.evaluate(RULES.replace("__SHARE__", str(Q["rules"]["big_share"])))
                r: dict[str, Any] = {"drawer": "webgl2", "missing_buttons": missing, "errors": errs, "rules": rules}
                if e.get("budget"):
                    pg.evaluate("__f.length=0;for(const k in TF.frame.stats)delete TF.frame.stats[k];0")
                    pg.evaluate(PINCH); pg.wait_for_timeout(3300)
                    st = json.loads(pg.evaluate("JSON.stringify({f:__f.slice(),jobs:TF.frame.stats})"))
                    dts = [y - x for x, y in zip(st["f"], st["f"][1:])]
                    r.update({"p50_ms": round(pct(dts, 50), 1), "p95_ms": round(pct(dts, 95), 1), "long_frames": sum(d > long_ms for d in dts),
                              "fps": round(len(dts) / 3.3, 1)})
                    over = [k for k, v in e["budget"].items() if r[k] > v]
                else:
                    over = []
                if not e.get("smoke_only_map"):
                    # total budget only: Firefox stacks name who asked for the frame (life), so per-layer tags are Chromium-only
                    r["map"] = map_check(pg.evaluate, pg.wait_for_timeout, pg.screenshot, Q["rules"], {**gpu_budget(Q["_cfg"], e["dpr"]), "layers": {}})
                    if r["map"]["bad"]: over.append("map")
                if missing: over.append("buttons")
                if rules["canvases"] != Q["rules"]["canvases"] or rules["bad"]: over.append("rules")
                if errs: over.append("errors")
                fails += [f"{name}/{o}" for o in over]
                out[name] = r
                print(f"{name:8s} pinch   canvases {rules['canvases']} css {len(rules['bad'])} " + (f"p50 {r['p50_ms']:5.1f}  p95 {r['p95_ms']:5.1f}  long {r['long_frames']:3d}  fps {r['fps']:5.1f}  "
                      if "p50_ms" in r else "smoke only  ") + ("FAIL " + ",".join(over) if over else "ok"), flush=True)
                if "map" in r:
                    print(f"   map zoomed in: dark share {r['map']['dark']}, GPU textures {r['map']['gpu_mb']} MB, life sprite scale {r['map']['life_scale']}")
                    print(f"   GPU MB per layer at the peak (tags not reliable outside Chromium): {r['map']['gpu_layers_mb']}; each layer's max: {r['map']['gpu_layers_max_mb']}; "
                          f"tour {r['map'].get('tour_mb')}, home {r['map'].get('home_mb')}")
                if errs or missing:
                    print("  ", {"errors": errs, "missing_buttons": missing})
            finally:
                br.close()
    return out, fails


def listening(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--cases", help="comma list of case names (default: all in qa_perf.cases)")
    ap.add_argument("--url", help="measure this viewer URL instead of starting 07_serve (e.g. another port)")
    ap.add_argument("--engines", action="store_true", help="also run the Firefox / WebKit checks when --cases is given")
    ap.add_argument("--port", type=int, help="override qa_perf.port (several checks at once, e.g. git worktrees)")
    ap.add_argument("--cdp-port", type=int, help="override qa_perf.cdp_port")
    args = ap.parse_args()
    cfg = load_config()
    Q = cfg["qa_perf"]
    Q["_cfg"] = cfg
    Q["port"] = args.port or Q["port"]
    Q["cdp_port"] = args.cdp_port or Q["cdp_port"]
    if not args.district:
        print("qa_perf needs --district (the served map)")
        return 1
    server = None
    url = args.url
    if not url:
        url = f"http://127.0.0.1:{Q['port']}/"
        if not listening(Q["port"]):
            style = cfg["deploy"]["styles"][0]
            server = subprocess.Popen([sys.executable, str(ROOT / "pipeline" / "07_serve.py"), "--district", args.district,
                                       "--styles", style, "--port", str(Q["port"])], cwd=ROOT,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(50):
                if listening(Q["port"]):
                    break
                time.sleep(0.2)
    names = [n for n in args.cases.split(",") if n] if args.cases is not None else list(Q["cases"])
    bud, out, fails = Q["budget"], {}, []
    try:
        for name in names:
            c = Q["cases"][name]
            b = Browser(Q["browser"], c["w"], c["h"], c["dpr"], Q["cdp_port"])
            try:
                b.call("Page.enable"); b.call("Runtime.enable")
                if c.get("touch"):   # #phone-first: a real phone page (coarse pointer -> TF.phone: life off, phone tile cache, ...)
                    b.call("Emulation.setDeviceMetricsOverride", {"width": c["w"], "height": c["h"], "deviceScaleFactor": c["dpr"], "mobile": True})
                    b.call("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5})
                b.call("Page.addScriptToEvaluateOnNewDocument", {"source": FRAMES + TEXMEM})
                q = c.get("q", "")
                b.call("Page.navigate", {"url": url + ("&" + q[1:] if "?" in url and q.startswith("?") else q)})   # --url may carry ?at=...
                t0 = time.time()
                while time.time() - t0 < 60:
                    b.pump(0.3)
                    if b.ev(READY):
                        break
                b.pump(Q["warm_s"])
                looks = b.ev("window.tinyLooks ? Object.fromEntries(Object.entries(tinyLooks).map(([k, x]) => [k, x.state])) : {}") or {}
                if "sunset_qa=1" in c.get("q", "") and looks.get("sunset") != "on":   # #19 sunset cases: the look must be on
                    print(f"  sunset look not on after warm-up: {looks}"); fails.append(f"{name}/sunset")
                if c.get("cpu", 1) != 1:
                    b.call("Emulation.setCPUThrottlingRate", {"rate": c["cpu"]})
                b.pump(1)
                res = {"zoompan": phase(b, lambda s: (b.ev(ZOOMPAN), b.pump(s - 0.2), b.ev("window.__qa=false")), Q["phase_s"], Q["long_ms"]),
                       "pan": phase(b, lambda s: drag_pan(b, c["w"], c["h"], s), Q["phase_s"], Q["long_ms"]),
                       "deep": phase(b, lambda s: (b.ev(DEEP), b.pump(s)), 5, Q["long_ms"])}
                errs = [e["params"]["exceptionDetails"].get("exception", {}).get("description", "")[:200]
                        for e in b.events if e["method"] == "Runtime.exceptionThrown"]
                rules = b.ev(RULES.replace("__SHARE__", str(Q["rules"]["big_share"])))
                if c.get("cpu", 1) != 1:
                    b.call("Emulation.setCPUThrottlingRate", {"rate": 1})
                mc = map_check(b.ev, lambda ms: b.pump(ms / 1000),
                               lambda: base64.b64decode(b.call("Page.captureScreenshot", {"format": "png"})["result"]["data"]), Q["rules"],
                               gpu_budget(cfg, c["dpr"], "sunset_qa=1" in c.get("q", "")))
                out[name] = {"case": c, **res, "errors": errs, "rules": rules, "map": mc}
                if rules["canvases"] != Q["rules"]["canvases"] or rules["bad"]:
                    fails.append(f"{name}/rules")
                    print(f"  rules: {rules['canvases']} canvases (want {Q['rules']['canvases']}), CSS effects on map layers: {rules['bad']}")
                print(f"  map zoomed in: dark share {mc['dark']} (max {Q['rules']['max_dark_share']}), GPU textures {mc['gpu_mb']} MB (x4 count {mc.get('gpu_mb_x4')}) "
                      f"(max {mc['gpu_max_mb']}), life sprite scale {mc['life_scale']} (max {Q['rules']['life_max_scale']}) {'FAIL ' + ','.join(mc['bad']) if mc['bad'] else 'ok'}")
                print(f"  GPU MB per layer at the total's peak: {mc['gpu_layers_mb']}; each layer's own max: {mc['gpu_layers_max_mb']}; "
                      f"tour {mc.get('tour_mb')}, home {mc.get('home_mb')}")
                if mc["bad"]:
                    fails.append(f"{name}/map")
                cb = {**bud, **c.get("budget", {})}
                for ph, r in res.items():
                    over = [k for k in ("p95_ms", "long_frames", "js_ms_per_frame", "job_max_ms") if k in cb and r[k] > cb[k]]
                    flag = "FAIL " + ",".join(over) if over else "ok"
                    if over:
                        fails.append(f"{name}/{ph}")
                    print(f"{name:12s} {ph:8s} p50 {r['p50_ms']:5.1f}  p95 {r['p95_ms']:5.1f}  long {r['long_frames']:3d}  "
                          f"js/frame {r['js_ms_per_frame']:5.2f} ms  slowest {r['slowest_job']:18s} {flag}", flush=True)
                if errs:
                    fails.append(f"{name}/errors")
                    print("  page errors:", errs)
            finally:
                b.close()
        if not args.cases or args.engines:
            out["engines"], f2 = other_engines(Q, url, Q["long_ms"])
            fails += f2
    finally:
        if server:
            server.terminate(); server.wait()
    dst = path(cfg, "qa") / "perf"
    dst.mkdir(parents=True, exist_ok=True)
    (dst / "qa_perf.json").write_text(json.dumps({"url": url, "budget": bud, "results": out, "fails": fails}, indent=1))
    print(f"budget: p95 <= {bud['p95_ms']} ms, long frames <= {bud['long_frames']}, js/frame <= {bud['js_ms_per_frame']} ms, "
          f"slowest job <= {bud.get('job_max_ms', '-')} ms ->",
          "FAIL: " + ", ".join(fails) if fails else "all ok")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
