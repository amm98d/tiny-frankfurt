"""Local viewer server (T52): serves web/ + out/tiles/ on one port per style (config viewer.ports).

http://<viewer.host>:<port>/ shows that port's style (#6: AIC3 only, no switch). /config.json is made here
(style, district, credits, gestures, background); /tiles/... maps to out/tiles/.
index.html + about.html are filled from config on every request (pipeline/pages.py, #6). Runs until Ctrl+C.
Default host 127.0.0.1 (this PC only). Never touches the firewall.
"""
from __future__ import annotations

import json
import sys
import threading
import urllib.parse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from common import base_args, load_config, path, resolve_squares, viewer_page_config
from pages import PAGES, render_page


class Handler(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".dzi": "application/xml", ".webp": "image/webp",
                      ".js": "text/javascript"}

    def __init__(self, *a: Any, web: Path, tiles: Path, page_cfg: bytes, district: str, **kw: Any) -> None:
        self.web, self.tiles, self.page_cfg, self.district = web, tiles, page_cfg, district
        super().__init__(*a, directory=str(web), **kw)

    def translate_path(self, p: str) -> str:
        rel = urllib.parse.unquote(urllib.parse.urlsplit(p).path)
        base = self.tiles if rel.startswith("/tiles/") else self.web
        rel = rel[len("/tiles/"):] if base is self.tiles else rel.lstrip("/")
        full = (base / rel).resolve()
        return str(full) if full.is_relative_to(base.resolve()) else str(base / "__denied__")

    def list_directory(self, p: str) -> None:  # no directory listings
        self.send_error(404)

    def send_bytes(self, body: bytes, ctype: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        p = urllib.parse.urlsplit(self.path).path
        if p == "/config.json":
            self.send_bytes(self.page_cfg, "application/json")
            return
        page = "index.html" if p == "/" else p.lstrip("/")
        if page in PAGES:   # #6: filled from config live (edit config + reload, no restart for text)
            self.send_bytes(render_page(load_config(), self.district, page).encode("utf-8"), "text/html; charset=utf-8")
            return
        super().do_GET()

    def log_message(self, fmt: str, *a: Any) -> None:  # quiet: errors only
        if a and str(a[1])[:1] in "45":
            super().log_message(fmt, *a)


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--styles", help="comma list of styles to serve (default: all in viewer.ports)")
    ap.add_argument("--port", type=int, help="serve the first style on this port instead (tests next to a running server)")
    args = ap.parse_args()
    if not args.district:
        print("07_serve needs --district (tiles are per district)")
        return 1
    cfg = load_config()
    resolve_squares(cfg, args)  # validates the district name
    v = cfg["viewer"]
    styles = args.styles.split(",") if args.styles else list(v["ports"])
    tiles = path(cfg, "tiles")
    missing = [s for s in styles if not (tiles / f"{args.district}_{s}" / f"{args.district}_{s}.dzi").exists()]
    if missing:
        print(f"no tiles for {missing}: run 05_stitch.py + 06_tile.py --district {args.district} --style <s>")
        return 1
    servers = []
    for s in styles:
        page_cfg = json.dumps(viewer_page_config(cfg, args.district, s))
        h = partial(Handler, web=path(cfg, "web"), tiles=tiles, page_cfg=page_cfg.encode("utf-8"), district=args.district)
        port = args.port if args.port and s == styles[0] else v["ports"][s]
        srv = ThreadingHTTPServer((v["host"], port), h)
        servers.append(srv)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        print(f"style {s}: http://{v['host']}:{port}/", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    for srv in servers:
        srv.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
