"""Publish the map as a static site on Cloudflare (#4): build out/site/, then upload with wrangler.

site/ = web/ (viewer) + static config.json (what 07_serve makes live) + public style pyramids
(config deploy.styles, dir <d>_<s>-<hash>/ so tiles can be cached forever) + index.html / about.html filled from
config (pipeline/pages.py: meta, Open Graph, about text; run 13_share.py first for og image + icons) + data dirs
out/tiles/<d>_<x>/ where x is not a style (life, labels, progress, ...) + _headers (cache rules).
#7b cache rules: pages + config.json no-cache (always revalidated); scripts, CSS, vendor/ (fonts) and data dirs are
always loaded with ?v=<content hash> (pages.py, config.json "v") -> cached forever; pyramids live in hashed dirs.
deploy.tiles_host: pages = everything on Cloudflare Pages; r2 = pyramids go to the R2 bucket
(Pages free limit: 20,000 files), site/ keeps the rest. --dry-run builds + prints, uploads nothing.
Login is the owner's job (docs/DEPLOY.md): this script never logs in, it only checks.
#24 city mode (deploy.city or --city, DECISIONS T34): one sparse pyramid for every district merged so far (20_city.py,
tiles/<city>_<style>/, 512 px, URLs ?v=<gen> -> cached forever), per-district data dirs (deploy.city_data kinds), the
anchor's ui (background, og) + tiles/<city>_ui (merged labels, lines, progress). --district = the anchor.
"""
from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from common import ROOT, base_args, bg_info, dir_hash, district_squares, load_config, path, resolve_squares, viewer_page_config
from pages import PAGES, render_page

MIME = {".dzi": "application/xml", ".webp": "image/webp", ".js": "text/javascript", ".json": "application/json",
        ".png": "image/png", ".html": "text/html"}


def files_of(d: Path, skip: set[str]) -> list[Path]:
    return sorted(p for p in d.rglob("*") if p.is_file() and p.name not in skip and "__pycache__" not in p.parts)


def content_hash(d: Path, files: list[Path], n: int) -> str:
    h = hashlib.sha1()
    for p in files:
        h.update(p.relative_to(d).as_posix().encode())
        h.update(p.read_bytes())
    return h.hexdigest()[:n]


def place(src: Path, dst: Path) -> None:
    """Hard link (fast, no extra disk) with copy fallback."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def mib(n: int) -> str:
    return f"{n / 2**20:.1f} MiB"


# ---------- wrangler ----------

def wrangler_cmd(dep: dict[str, Any]) -> tuple[list[str] | None, dict[str, str]]:
    """Command prefix for wrangler (portable install first, then PATH) + env with node on PATH."""
    env = {**os.environ, "WRANGLER_SEND_METRICS": "false"}
    node_dir = Path(os.path.expandvars(dep["node_dir"]))
    if (node_dir / "node.exe").exists() or (node_dir / "node").exists():
        env["PATH"] = str(node_dir) + os.pathsep + env.get("PATH", "")
    node = shutil.which("node", path=env["PATH"])
    js = Path(os.path.expandvars(dep["wrangler_dir"])) / "node_modules" / "wrangler" / "bin" / "wrangler.js"
    if node and js.exists():
        return [node, str(js)], env
    for exe, pre in (("wrangler", []), ("npx", ["--yes", "wrangler@4"])):
        w = shutil.which(exe, path=env["PATH"])
        if w:
            return [w, *pre], env
    return None, env


def run_w(w: list[str], env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([*w, *args], env=env, cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                          errors="replace")


def logged_in(w: list[str], env: dict[str, str]) -> bool:
    r = run_w(w, env, "whoami")
    out = r.stdout + r.stderr
    return r.returncode == 0 and "not authenticated" not in out.lower() and "wrangler login" not in out


def owner_help(dep: dict[str, Any], what: str) -> None:
    node_dir, w_dir = dep["node_dir"], dep["wrangler_dir"]
    print(f"\nNOT READY: {what}. Owner steps (docs/DEPLOY.md):")
    if what == "wrangler not found":
        print(f"  1. Portable Node (no admin): unzip node-vXX-win-x64.zip from nodejs.org to {node_dir}")
        print(f"  2. {node_dir}/npm install --prefix \"{w_dir}\" wrangler@4")
    print("  - Free Cloudflare account: https://dash.cloudflare.com/sign-up")
    print(f"  - In a terminal: \"{node_dir}/node\" \"{w_dir}/node_modules/wrangler/bin/wrangler.js\" login")
    print("    -> browser opens -> click Allow. Then run this script again without --dry-run.")


# ---------- build ----------

def city_config(cfg: dict[str, Any], name: str, style: str) -> tuple[dict[str, Any], Path, list[Path], int]:
    """#24: config.json "city" block (map px) + the pyramid dir + the data dirs of every merged district + squares."""
    tiles, C = path(cfg, "tiles"), cfg["city"]
    key = f"{name}_{style}"
    man_f = tiles / key / f"{key}.json"
    if not man_f.exists():
        raise SystemExit(f"no city pyramid {key}: run 20_city.py --district all")
    man = json.loads(man_f.read_text("utf-8"))
    anchor = json.loads((path(cfg, "mosaic") / f"{man['anchor']}_{style}.json").read_text("utf-8"))["origin_px"]
    fx, fy, fw, fh = man["frame"]
    dirs: list[Path] = [tiles / f"{name}_ui", tiles / f"{man['anchor']}_ui"]
    ds = []
    for d in man["districts"]:
        has = {k: (tiles / f"{d['name']}_{k}").is_dir() for k in cfg["deploy"]["city_data"]}
        dirs += [tiles / f"{d['name']}_{k}" for k, v in has.items() if v]
        cov = d["cover"]
        ds.append({"name": d["name"], "gen": d["gen"], "offset": d["origin"], "size": d["size"], "cover": cov, "data": has,
                   "box": [min(c[0] for c in cov), min(c[1] for c in cov), max(c[2] for c in cov), max(c[3] for c in cov)]})
    city = {"name": name, "style": style, "tile": man["tile"], "fmt": man["fmt"], "levels": man["levels"],
            "base": f"tiles/{key}/{key}_files/", "box": man["box"],
            "pyr": {"w": fw, "h": fh, "ox": fx - anchor[0], "oy": fy - anchor[1]}, "districts": ds, "view": C["view"]}
    squares = len({s for d in man["districts"] for s in d["squares"]})
    return city, tiles / key, sorted(set(dirs)), squares


def build(cfg: dict[str, Any], district: str, host: str, force: bool, city_name: str | None = None) -> dict[str, Any]:
    dep, v = cfg["deploy"], cfg["viewer"]
    tiles, web, site = path(cfg, "tiles"), path(cfg, "web"), ROOT / dep["site"]
    skip = set(dep["skip_files"])
    styles = list(dep["styles"])
    if city_name:
        return build_city(cfg, district, host, force, city_name)
    pyramids: dict[str, tuple[Path, list[Path], str]] = {}   # style -> (src dir, files, hashed dir name)
    for s in styles:
        src = tiles / f"{district}_{s}"
        if not (src / f"{district}_{s}.dzi").exists():
            raise SystemExit(f"no tiles for {district}_{s}: run 05_stitch.py + 06_tile.py --district {district} --style {s}")
        fs = files_of(src, skip)
        pyramids[s] = (src, fs, f"{district}_{s}-{content_hash(src, fs, dep['hash_len'])}")
    data_dirs = sorted(d for d in tiles.glob(f"{district}_*")
                       if d.is_dir() and d.name[len(district) + 1:] not in v["styles"])
    if host == "r2":
        base = dep["r2_public_url"].rstrip("/")
        dzi = {s: f"{base}/{h}/{district}_{s}.dzi" for s, (_, _, h) in pyramids.items()}
    else:
        dzi = {s: f"tiles/{h}/{district}_{s}.dzi" for s, (_, _, h) in pyramids.items()}
    page_cfg = viewer_page_config(cfg, district, styles[0], allowed=styles, dzi=dzi, cross_origin=host == "r2")

    plan: list[tuple[Path, str]] = [(p, p.relative_to(web).as_posix()) for p in files_of(web, skip)
                                    if (p.name not in PAGES or p.parent != web)
                                    and p.relative_to(web).parts[0] not in dep.get("skip_dirs", [])]   # web/dev/: never shipped
    pages = {pg: render_page(cfg, district, pg) for pg in PAGES}   # #6: written, not linked
    bg = cfg["ui"]["background"]
    bg_png = f"bg_{bg['styles'][bg['style']].get('image', '')}.{cfg['sketch']['format']}"   # #6: only the public background picture
    bg_lo = f"bg_{bg['styles'][bg['style']].get('image', '')}_lo.webp"   # + its low-res first-frame copy
    for d in data_dirs:
        plan += [(p, f"tiles/{d.name}/{p.relative_to(d).as_posix()}") for p in files_of(d, skip)
                 if not (p.name.startswith("bg_") and p.suffix in (".png", ".webp") and p.name not in (bg_png, bg_lo))]
    r2: list[tuple[Path, str]] = []
    for s, (src, fs, h) in pyramids.items():
        items = [(p, f"{h}/{p.relative_to(src).as_posix()}") for p in fs]
        if host == "r2":
            r2 += items
        else:
            plan += [(p, f"tiles/{k}") for p, k in items]
    headers = "".join(f"/tiles/{h}/*\n  Cache-Control: {dep['cache_tiles']}\n" for _, _, h in pyramids.values()) \
        if host == "pages" else ""
    # #7b: exact paths only (Pages joins the values of overlapping rules). Pages also serves /about for /about.html.
    no_cache = ["/", "/config.json"] + [f"/{pg}" for pg in PAGES] + [f"/{pg[:-5]}" for pg in PAGES if pg != "index.html"]
    forever = sorted({f"/{k}" for _, k in plan if "/" not in k and k.endswith((".js", ".css"))}) + ["/vendor/*"] + \
        [f"/tiles/{d.name}/*" for d in data_dirs]
    headers += "".join(f"{u}\n  Cache-Control: {dep['cache_html']}\n" for u in no_cache)
    headers += "".join(f"{u}\n  Cache-Control: {dep['cache_versioned']}\n" for u in forever)

    write_site(site, plan, pages, page_cfg, headers, force)
    return {"site": site, "plan": plan, "r2": r2, "pyramids": pyramids, "data_dirs": data_dirs, "cfg": page_cfg}


def write_site(site: Path, plan: list[tuple[Path, str]], pages: dict[str, str], page_cfg: dict[str, Any], headers: str,
               force: bool) -> None:
    stamp_src = json.dumps([page_cfg, headers, pages, [(k, p.stat().st_size, p.stat().st_mtime_ns) for p, k in plan]])
    stamp = hashlib.sha1(stamp_src.encode()).hexdigest()
    stamp_file = site / ".build_stamp"
    if not force and stamp_file.exists() and stamp_file.read_text() == stamp:
        print(f"site up to date: {site.as_posix()}")
        return
    if site.exists():
        shutil.rmtree(site)
    for p, k in plan:
        place(p, site / k)
    for pg, txt in pages.items():
        (site / pg).write_text(txt, encoding="utf-8")
    (site / "config.json").write_text(json.dumps(page_cfg, ensure_ascii=False, indent=1), encoding="utf-8")
    if headers:
        (site / "_headers").write_text(headers, encoding="utf-8")
    stamp_file.write_text(stamp)
    print(f"built {site.as_posix()}")


def light_keep(cfg: dict[str, Any], d: Path) -> set[str] | None:
    """#24 (T34/T38): files of a <district>_light dir the public page loads (deploy.city_light look): light.json + the
    layers of that look (whole picture or per-view lo picture + block dir). None = not a light dir (keep all)."""
    lj = d / "light.json"
    if not d.name.endswith("_light") or not lj.exists():
        return None
    data, look = json.loads(lj.read_text("utf-8")), cfg["deploy"]["city_light"]
    names = [f"towers_{look['towers']}"] if look.get("towers") else []
    if look.get("golden"):
        g = look["golden"]
        names += [f"sun_cool_{g}", f"sun_warm_{g}", f"golden_{g}", f"water_{g}"]
    keep = {"light.json"}
    for n in names:
        L = data["layers"].get(n)
        if not L:
            continue
        keep.add(L["file"])
        if L.get("view"):
            keep.add(L["view"]["lo"])
            keep |= {p.relative_to(d).as_posix() for p in (d / L["view"]["dir"]).glob("*") if p.is_file()}
    return keep


def build_city(cfg: dict[str, Any], anchor: str, host: str, force: bool, name: str) -> dict[str, Any]:
    """#24 city mode: one sparse city pyramid (Pages only: ~7.4k tile files for all 584 squares, DECISIONS T34)."""
    dep = cfg["deploy"]
    web, site = path(cfg, "web"), ROOT / dep["site"]
    skip = set(dep["skip_files"])
    style = dep["styles"][0]
    if host != "pages":
        raise SystemExit("city mode serves its tiles from Pages (DECISIONS T34): tiles_host must be pages")
    city, pyr_dir, data_dirs, n_sq = city_config(cfg, name, style)
    if anchor != cfg["city"]["anchor"]:
        raise SystemExit(f"city mode: --district must be the anchor ({cfg['city']['anchor']})")
    pfiles = files_of(pyr_dir, skip | {f"{pyr_dir.name}.json"})
    vers = {f"tiles/{d.name}": dir_hash(d, dep["hash_len"]) for d in data_dirs}
    city_ui = path(cfg, "tiles") / f"{name}_ui"
    cbg = bg_info(city_ui / "bg.json")   # #24 + T39: city-wide background (12_sketch --city) wins over the anchor's
    bgx = {"bg_info": cbg, "bg_ui": city_ui.name} if cbg else {}
    page_cfg = viewer_page_config(cfg, anchor, style, allowed=[style], city=city, v=vers,
                                  dzi={style: f"tiles/{pyr_dir.name}/{pyr_dir.name}.dzi"}, dzi_info={}, **bgx)
    plan: list[tuple[Path, str]] = [(p, p.relative_to(web).as_posix()) for p in files_of(web, skip)
                                    if (p.name not in PAGES or p.parent != web)
                                    and p.relative_to(web).parts[0] not in dep.get("skip_dirs", [])]
    pages = {pg: render_page(cfg, anchor, pg, progress_ui=name, bg_ui=bgx.get("bg_ui")) for pg in PAGES}
    bg = cfg["ui"]["background"]
    img = bg["styles"][bg["style"]].get("image", "")
    keep = {f"bg_{img}.{cfg['sketch']['format']}", f"bg_{img}_lo.webp", f"bg_{img}_idx.bin"}   # only the public background (T38: + its index)
    blocks = {f"bg_{img}_b", f"bg_{img}_b4"}   # T39: the public style's block dirs (other styles' blocks stay local)

    def ships(d: Path, p: Path) -> bool:
        rel = p.relative_to(d)
        if cbg and d.name == f"{anchor}_ui" and p.name.startswith("bg"):   # city-wide picture replaces the anchor's
            return False
        if len(rel.parts) > 1 and rel.parts[0].startswith("bg_") and rel.parts[0] not in blocks:
            return False
        return not (p.name.startswith("bg_") and p.suffix in (".png", ".webp", ".bin") and p.name not in keep)

    for d in data_dirs:
        lk = light_keep(cfg, d)   # #24: only the public tower look's overlay files (centre: 669 -> ~70)
        plan += [(p, f"tiles/{d.name}/{p.relative_to(d).as_posix()}") for p in files_of(d, skip)
                 if ships(d, p) and (lk is None or p.relative_to(d).as_posix() in lk)]
    plan += [(p, f"tiles/{pyr_dir.name}/{p.relative_to(pyr_dir).as_posix()}") for p in pfiles]
    no_cache = ["/", "/config.json"] + [f"/{pg}" for pg in PAGES] + [f"/{pg[:-5]}" for pg in PAGES if pg != "index.html"]
    forever = sorted({f"/{k}" for _, k in plan if "/" not in k and k.endswith((".js", ".css"))}) + ["/vendor/*"] + \
        [f"/tiles/{d.name}/*" for d in data_dirs] + [f"/tiles/{pyr_dir.name}/*"]   # tiles: ?v=<gen> in every URL
    headers = "".join(f"{u}\n  Cache-Control: {dep['cache_html']}\n" for u in no_cache)
    headers += "".join(f"{u}\n  Cache-Control: {dep['cache_versioned']}\n" for u in forever)
    write_site(site, plan, pages, page_cfg, headers, force)
    return {"site": site, "plan": plan, "r2": [], "pyramids": {style: (pyr_dir, pfiles, pyr_dir.name)}, "data_dirs": data_dirs,
            "cfg": page_cfg, "squares": n_sq}


def report(cfg: dict[str, Any], district: str, host: str, b: dict[str, Any]) -> bool:
    """Print counts/sizes + limit check. False = over a hard Pages limit."""
    dep = cfg["deploy"]
    site: Path = b["site"]
    site_files = [p for p in site.rglob("*") if p.is_file() and p.name != ".build_stamp"]
    sizes = [p.stat().st_size for p in site_files]
    big = max(site_files, key=lambda p: p.stat().st_size)
    print(f"\nsite/ (Cloudflare Pages): {len(site_files)} files, {mib(sum(sizes))}, "
          f"largest {big.relative_to(site).as_posix()} {mib(big.stat().st_size)}")
    for s, (_, fs, h) in b["pyramids"].items():
        print(f"  style {s}: {len(fs)} files, {mib(sum(p.stat().st_size for p in fs))} -> "
              f"{'R2 ' + dep['r2_bucket'] if host == 'r2' else 'site/tiles'}/{h}/")
    print(f"  data dirs: {', '.join(d.name for d in b['data_dirs']) or '-'}")
    if b["r2"]:
        print(f"R2 bucket {dep['r2_bucket']}: {len(b['r2'])} files, {mib(sum(p.stat().st_size for p, _ in b['r2']))}")
    tile_files = sum(len(fs) for _, fs, _ in b["pyramids"].values())
    per_sq = tile_files / (b.get("squares") or len(district_squares(cfg, district)))
    room = dep["pages_max_files"] - (len(site_files) - (0 if host == "r2" else tile_files))   # minus app + data files
    if b.get("squares"):   # #24 city: measured here; the whole-city projection is in DECISIONS T34
        print(f"limit check (city): {tile_files} tile files for {b['squares']} squares ({per_sq:.1f}/square), "
              f"{len(site_files) - tile_files} other files; limit {dep['pages_max_files']} "
              f"(all 584 squares: ~{dep['city_projection_files']} files, DECISIONS T34)")
    else:
        print(f"limit check: {per_sq:.0f} tile files per square (all public styles) -> Pages holds ~{room / per_sq:.0f} "
              f"squares (limit {dep['pages_max_files']} files); Frankfurt ~500 squares -> use tiles_host: r2 for the city")
    ok = True
    if big.stat().st_size > dep["pages_max_file_mib"] * 2**20:
        print(f"ERROR: {big.name} is over {dep['pages_max_file_mib']} MiB (Pages limit)")
        ok = False
    if len(site_files) > dep["pages_max_files"]:
        print(f"ERROR: {len(site_files)} files > Pages limit {dep['pages_max_files']}: set deploy.tiles_host: r2")
        ok = False
    elif len(site_files) > dep["pages_warn_frac"] * dep["pages_max_files"]:
        print("WARNING: near the Pages file limit; switch deploy.tiles_host to r2 soon")
    return ok


# ---------- upload ----------

def upload_r2(cfg: dict[str, Any], w: list[str], env: dict[str, str], items: list[tuple[Path, str]], force: bool) -> bool:
    dep = cfg["deploy"]
    bucket = dep["r2_bucket"]
    r = run_w(w, env, "r2", "bucket", "create", bucket)
    if r.returncode != 0 and "already" not in (r.stdout + r.stderr).lower():
        print(r.stdout + r.stderr)
        return False
    cors = (ROOT / dep["site"]).parent / "r2_cors.json"
    cors.write_text(json.dumps({"rules": [{"allowed": {"origins": dep["cors_origins"], "methods": ["GET", "HEAD"]},
                                           "maxAgeSeconds": 86400}]}), encoding="utf-8")
    r = run_w(w, env, "r2", "bucket", "cors", "set", bucket, "--file", str(cors), "--force")
    if r.returncode != 0:
        print("CORS set failed:\n" + r.stdout + r.stderr)
        return False
    done_file = (ROOT / dep["site"]).parent / "r2_uploaded.json"   # key -> size (keys contain the content hash)
    done: dict[str, int] = {} if force or not done_file.exists() else json.loads(done_file.read_text())
    todo = [(p, k) for p, k in items if done.get(k) != p.stat().st_size]
    print(f"R2: {len(items) - len(todo)} already uploaded, {len(todo)} to go")

    def put(item: tuple[Path, str]) -> tuple[str, int, str]:
        p, k = item
        ct = MIME.get(p.suffix) or mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        res = run_w(w, env, "r2", "object", "put", f"{bucket}/{k}", "--file", str(p), "--remote",
                    "--content-type", ct, "--cache-control", dep["cache_tiles"])
        return k, p.stat().st_size if res.returncode == 0 else -1, res.stderr[-300:]

    failed = 0
    with ThreadPoolExecutor(dep["r2_workers"]) as ex:
        for i, (k, size, err) in enumerate(ex.map(put, todo), 1):
            if size < 0:
                failed += 1
                print(f"  FAILED {k}: {err}")
            else:
                done[k] = size
            if i % 50 == 0 or i == len(todo):
                done_file.write_text(json.dumps(done))
                print(f"  {i}/{len(todo)}", flush=True)
    return failed == 0


def upload_pages(cfg: dict[str, Any], w: list[str], env: dict[str, str], site: Path) -> bool:
    dep = cfg["deploy"]
    proj = dep["pages_project"]
    r = run_w(w, env, "pages", "project", "list")
    if proj not in r.stdout:
        r = run_w(w, env, "pages", "project", "create", proj, "--production-branch", dep["pages_branch"], "--force")   # --force: classic Pages (wrangler 4.15x otherwise delegates to Workers and fails)
        if r.returncode != 0 and "already" not in (r.stdout + r.stderr).lower():
            print(r.stdout + r.stderr)
            return False
    r = subprocess.run([*w, "pages", "deploy", str(site), "--project-name", proj, "--branch", dep["pages_branch"],
                        "--commit-dirty=true"], env=env, cwd=ROOT)
    return r.returncode == 0


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="build site/ + print what would be uploaded, no upload")
    ap.add_argument("--tiles-host", choices=["pages", "r2"], help="override deploy.tiles_host")
    ap.add_argument("--city", nargs="?", const="", default=None,
                    help="#24 city mode (default: deploy.city); value = city name (default city.name; citytest = test build)")
    ap.add_argument("--no-city", action="store_true", help="one district only (the old layout)")
    args = ap.parse_args()
    if not args.district:
        print("08_deploy needs --district (the site shows one district)")
        return 1
    cfg = load_config()
    resolve_squares(cfg, args)
    dep = cfg["deploy"]
    host = args.tiles_host or dep["tiles_host"]
    _, og = __import__("pages").og_rel(cfg, args.district)
    if not og.exists():
        print(f"WARNING: no link-preview image {og.name}: run 13_share.py --district {args.district}")
    if "TODO" in (cfg["ui"]["about"]["author"], cfg["ui"]["about"].get("link")):
        print("WARNING: ui.about author/link still TODO")
    use_city = not args.no_city and (args.city is not None or dep.get("city"))
    b = build(cfg, args.district, host, args.force, (args.city or cfg["city"]["name"]) if use_city else None)
    ok = report(cfg, args.district, host, b)
    w, env = wrangler_cmd(dep)
    print(f"\nwrangler: {' '.join(w) if w else 'NOT FOUND'}")
    if args.dry_run:
        print("dry run, would run:")
        if host == "r2":
            print(f"  wrangler r2 bucket create {dep['r2_bucket']} + cors set ({', '.join(dep['cors_origins'])})")
            print(f"  wrangler r2 object put {dep['r2_bucket']}/<key> x {len(b['r2'])} (only new/changed)")
        print(f"  wrangler pages deploy {dep['site']} --project-name {dep['pages_project']} --branch {dep['pages_branch']}")
        if w:
            print(f"login: {'yes' if logged_in(w, env) else 'NO (owner: wrangler login, docs/DEPLOY.md)'}")
        return 0 if ok else 1
    if not ok:
        return 1
    if not w:
        owner_help(dep, "wrangler not found")
        return 2
    if not logged_in(w, env):
        owner_help(dep, "wrangler is not logged in to Cloudflare")
        return 2
    if host == "r2" and not upload_r2(cfg, w, env, b["r2"], args.force):
        print("R2 upload incomplete: run again (only missing files are sent)")
        return 1
    if not upload_pages(cfg, w, env, b["site"]):
        return 1
    print(f"\ndone: https://{dep['pages_project']}.pages.dev (custom domain: docs/DEPLOY.md)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
