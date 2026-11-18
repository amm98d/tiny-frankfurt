"""Local viewer server (T52): serves web/ + out/tiles/ on one port per style (config viewer.ports).

http://<viewer.host>:<port>/ shows that port's style (#6: AIC3 only, no switch). /config.json is made here
(style, district, credits, gestures, background); /tiles/... maps to out/tiles/.
Pages (index, about, impressum, datenschutz) + config.json are made from config on every request (pipeline/pages.py, #6/#7).
#7b caching: pages + config.json no-store; URLs with ?v=<content hash> (scripts, fonts, data) cached forever; the rest
(tiles, ...) no-cache = revalidated every time. So a changed JS file shows up on a normal reload. Runs until Ctrl+C.
Default host 127.0.0.1 (this PC only). Never touches the firewall.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import urllib.parse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from common import base_args, load_config, path, resolve_squares, viewer_page_config
from pages import PAGES, cards_json, render_page


class Handler(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".dzi": "application/xml", ".webp": "image/webp",
                      ".js": "text/javascript"}

    def __init__(self, *a: Any, web: Path, tiles: Path, style: str, district: str, cache: tuple[str, str],
                 allowed: list[str] | None = None, **kw: Any) -> None:
        self.web, self.tiles, self.style, self.district, self.cache = web, tiles, style, district, cache
        self.allowed = allowed
        self.cc_sent = False
        super().__init__(*a, directory=str(web), **kw)

    def translate_path(self, p: str) -> str:
        rel = urllib.parse.unquote(urllib.parse.urlsplit(p).path)
        base = self.tiles if rel.startswith("/tiles/") else self.web
        rel = rel[len("/tiles/"):] if base is self.tiles else rel.lstrip("/")
        # normpath, not resolve: no ".." escape, but linked folders inside out/tiles (git worktrees) still serve
        full, root = Path(os.path.normpath(base.absolute() / rel)), Path(os.path.normpath(base.absolute()))
        return str(full) if full.is_relative_to(root) else str(base / "__denied__")

    def list_directory(self, p: str) -> None:  # no directory listings
        self.send_error(404)

    def send_bytes(self, body: bytes, ctype: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.cc_sent = True
        self.end_headers()
        self.wfile.write(body)

    def end_headers(self) -> None:   # #7b: files from disk
        if not self.cc_sent:
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            self.send_header("Cache-Control", self.cache[0] if "v" in q else self.cache[1])
            self.cc_sent = True
        super().end_headers()

    def do_GET(self) -> None:
        self.cc_sent = False
        p = urllib.parse.urlsplit(self.path).path
        if p == "/config.json":   # live too: data versions (?v=) follow the files on disk
            body = json.dumps(viewer_page_config(load_config(), self.district, self.style, self.allowed)).encode("utf-8")
            self.send_bytes(body, "application/json")
            return
        if p == "/" + load_config()["i18n"]["cards_file"]:   # T43: German card texts (made from config)
            self.send_bytes(cards_json(load_config()), "application/json")
            return
        page = "index.html" if p == "/" else p.lstrip("/")
        if page in PAGES:   # #6: filled from config live (edit config + reload, no restart for text)
            self.send_bytes(render_page(load_config(), self.district, page).encode("utf-8"), "text/html; charset=utf-8")
            return
        super().do_GET()

    def log_message(self, fmt: str, *a: Any) -> None:  # quiet: errors only
        if a and str(a[1])[:1] in "45":
            super().log_message(fmt, *a)


class SiteHandler(SimpleHTTPRequestHandler):
    """A built site (out/site) as Pages serves it: files only, Cache-Control from its _headers file (exact paths and
    /prefix/* rules, like Pages), else ?v= URLs cached and the rest no-cache. #24: same caching as live, so local speed
    tests compare like with like (no-cache tiles are revalidated on every load)."""
    extensions_map = Handler.extensions_map
    rules: list[tuple[str, str]] = []
    r2: Path | None = None   # T42 preview: /r2/<hashed folder>/... served from this local mirror (one origin, one tunnel)

    def translate_path(self, p: str) -> str:
        u = urllib.parse.urlsplit(p).path
        if self.r2 and u.startswith("/r2/"):
            rel = Path(*[q for q in urllib.parse.unquote(u[4:]).split("/") if q not in ("", ".", "..")])
            return str(self.r2 / rel)
        return super().translate_path(p)

    def end_headers(self) -> None:
        u = urllib.parse.urlsplit(self.path)
        cc = next((v for k, v in self.rules if (u.path.startswith(k[:-1]) if k.endswith("*") else u.path == k)), None)
        if cc is None and self.r2 and u.path.startswith("/r2/"):
            cc = "public, max-age=31536000, immutable"   # hashed folders, as on R2
        if cc is None:
            cc = "public, max-age=31536000, immutable" if "v" in urllib.parse.parse_qs(u.query) else "no-cache"
        self.send_header("Cache-Control", cc)
        self.send_header("Access-Control-Allow-Origin", "*")   # T42: a local --mirror tile host (CORS images, WebGL)
        super().end_headers()

    def log_message(self, fmt: str, *a: Any) -> None:
        if a and str(a[1])[:1] in "45":
            super().log_message(fmt, *a)


def serve_site(site: Path, port: int, cfg: dict[str, Any], r2: Path | None = None) -> int:
    if not ((site / "index.html").exists() or (site / "published.json").exists()):   # a site or an --images --mirror
        print(f"no site in {site}: run 08_deploy.py --site first")
        return 1
    rules, key = [], None
    hf = site / "_headers"
    for line in (hf.read_text("utf-8").splitlines() if hf.exists() else []):
        if line and not line[0].isspace():
            key = line.strip()
        elif key and line.strip().lower().startswith("cache-control:"):
            rules.append((key, line.split(":", 1)[1].strip()))
    SiteHandler.rules = rules
    SiteHandler.r2 = r2.resolve() if r2 else None
    ThreadingHTTPServer.request_queue_size = cfg["viewer"].get("listen_backlog", 128)
    srv = ThreadingHTTPServer((cfg["viewer"]["host"], port), partial(SiteHandler, directory=str(site.resolve())))
    print(f"site {site}: http://{cfg['viewer']['host']}:{port}/", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--styles", help="comma list of styles to serve (default: all in viewer.ports)")
    ap.add_argument("--port", type=int, help="serve the first style on this port instead (tests next to a running server)")
    ap.add_argument("--site", help="#24: serve this built static site folder as it is (08_deploy --site output) on --port")
    ap.add_argument("--r2", help="T42 preview: also serve this 08_deploy --images --mirror folder under /r2/ (build with --base-url /r2)")
    args = ap.parse_args()
    if args.site:
        return serve_site(Path(args.site), args.port or 8131, load_config(), Path(args.r2) if args.r2 else None)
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
        # compare styles (config viewer.compare, tiles present) may be picked with ?style=X on this port
        extra = [c for c in v.get("compare", {}).get(s, []) if (tiles / f"{args.district}_{c}" / f"{args.district}_{c}.dzi").exists()]
        viewer_page_config(cfg, args.district, s, [s, *extra])   # fail early if broken
        h = partial(Handler, web=path(cfg, "web"), tiles=tiles, style=s, district=args.district, allowed=[s, *extra],
                    cache=(cfg["deploy"]["cache_versioned"], cfg["deploy"]["cache_dev_other"]))
        port = args.port if args.port and s == styles[0] else v["ports"][s]
        ThreadingHTTPServer.request_queue_size = v.get("listen_backlog", 128)   # default 5: a first view's burst of tile requests got refused (QA flake)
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
