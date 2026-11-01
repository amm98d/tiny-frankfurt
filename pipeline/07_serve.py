"""Local viewer server (T52): serves web/ + out/tiles/ on one port per style (config viewer.ports).

http://<viewer.host>:<port>/ shows that port's style; ?style=X overrides. /config.json is made here
(style of the port, labels, district, credits); /tiles/... maps to out/tiles/. Runs until Ctrl+C.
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

from common import base_args, load_config, path, resolve_squares


class Handler(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".dzi": "application/xml", ".webp": "image/webp",
                      ".js": "text/javascript"}

    def __init__(self, *a: Any, web: Path, tiles: Path, page_cfg: bytes, **kw: Any) -> None:
        self.web, self.tiles, self.page_cfg = web, tiles, page_cfg
        super().__init__(*a, directory=str(web), **kw)

    def translate_path(self, p: str) -> str:
        rel = urllib.parse.unquote(urllib.parse.urlsplit(p).path)
        base = self.tiles if rel.startswith("/tiles/") else self.web
        rel = rel[len("/tiles/"):] if base is self.tiles else rel.lstrip("/")
        full = (base / rel).resolve()
        return str(full) if full.is_relative_to(base.resolve()) else str(base / "__denied__")

    def list_directory(self, p: str) -> None:  # no directory listings
        self.send_error(404)

    def do_GET(self) -> None:
        if urllib.parse.urlsplit(self.path).path == "/config.json":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(self.page_cfg)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(self.page_cfg)
            return
        super().do_GET()

    def log_message(self, fmt: str, *a: Any) -> None:  # quiet: errors only
        if a and str(a[1])[:1] in "45":
            super().log_message(fmt, *a)


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--styles", help="comma list of styles to serve (default: all in viewer.ports)")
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
        page_cfg = json.dumps({"style": s, "district": args.district, "styles": v["styles"], "cycle": styles, "credits": v["credits"],
                               "max_zoom_pixel_ratio": v["max_zoom_pixel_ratio"], "background": v["background"]})
        h = partial(Handler, web=path(cfg, "web"), tiles=tiles, page_cfg=page_cfg.encode("utf-8"))
        srv = ThreadingHTTPServer((v["host"], v["ports"][s]), h)
        servers.append(srv)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        print(f"style {s}: http://{v['host']}:{v['ports'][s]}/", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    for srv in servers:
        srv.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
