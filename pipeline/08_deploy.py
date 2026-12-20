"""Publish the map (#4; CI/CD plan docs/plans/CICD.md, DECISIONS T40): images on R2, site on Cloudflare Pages.

--images --district <d>  (PC, needs out/): every published folder out/tiles/<name>/ (public style pyramids
    config deploy.styles + data dirs <d>_<kind> for deploy.data_kinds) goes to the R2 bucket as <name>-<content hash>/
    (folders already complete on the tile host are skipped; inside a folder only missing files are sent; the marker
    deploy.marker is put last). Then writes the manifest deploy.manifest (config/published.json): folder -> hashed folder,
    plus what the pages need from out/ (DZI header, background placement, progress). Commit it with the code.
--site [--branch b]  (CI or PC): builds out/site/ from web/ + config + manifest only (no out/tiles needed).
--publish dev|main  (GitHub Actions): --site + `wrangler pages deploy --branch <b>`; main = production (needs env
    TF_ALLOW_PRODUCTION=1, set only by the publish-live workflow). Deployment ID -> stdout + GitHub job summary.
--dry-run: --images hashes + shows what would be uploaded; --publish builds but sends nothing.
#7b cache rules: pages + config.json no-cache (always revalidated); scripts, CSS, vendor/ (fonts) are loaded with
?v=<content hash> (pages.py) -> cached forever; everything on R2 sits in hashed folders -> cached forever (immutable).
New kinds of folders (e.g. city mode, #24): add them to publish_set(); the manifest + viewer (config.json "dirs") are generic.
#24 city mode (deploy.city or --city, DECISIONS T34 + T42): --images publishes the city pyramid (20_city.py,
tiles/<city>_<style>/) as the style folder, the city ui (merged labels, lines, progress, city-wide background T39), the
anchor's ui and every merged district's deploy.city_data dirs (light: only the deploy.city_light look); the manifest
carries the viewer's "city" block. --district = the anchor.
--images --only <name>[,<name>]  (PC): only these out/tiles folders (kind = the name's last part, e.g. city_sunset ->
    sunset); every other entry of the manifest stays as it is (a new folder without rebuilding the whole publish set).
Local test without R2: --images --mirror <dir> --base-url http://127.0.0.1:<port> puts the hashed folders into <dir>
(hard links) + <dir>/published.json; --site --manifest <dir>/published.json builds the site from it; serve <dir> with
07_serve.py --site <dir> --port <port> (CORS on). One origin (preview through one tunnel): --base-url /r2, then
07_serve.py --site out/site --r2 <dir> --port <port>.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import pages
from common import ROOT, bg_info, dzi_info, load_config, path, viewer_page_config
from pages import PAGES, cards_json, render_page
from r2 import R2, cf_env, head_ok, load_manifest

MIME = {".dzi": "application/xml", ".webp": "image/webp", ".js": "text/javascript", ".json": "application/json",
        ".png": "image/png", ".jpg": "image/jpeg", ".html": "text/html", ".bin": "application/octet-stream"}


def files_of(d: Path, skip: set[str]) -> list[Path]:
    return sorted(p for p in d.rglob("*") if p.is_file() and p.name not in skip and "__pycache__" not in p.parts)


def content_hash(d: Path, files: list[Path], n: int) -> str:
    h = hashlib.sha1()
    for p in files:
        h.update(p.relative_to(d).as_posix().encode())
        h.update(p.read_bytes())
    return h.hexdigest()[:n]


def mib(n: int) -> str:
    return f"{n / 2**20:.1f} MiB"


# ---------- publish set (PC) ----------

def life_pieces(cfg: dict[str, Any], tiles: Path, d: dict[str, Any]) -> list[dict[str, Any]]:
    """T69: config.json city districts for the street-life pieces of a patch district (09_life life.patches:
    tiles/<d>_<n>_life, life only): offset / size = the piece's frame (map px), cover = its region (where its streets are)."""
    if d["name"] not in cfg["life"]["patches"]["districts"]:
        return []
    out = []
    num = lambda f: int(n) if (n := f.parent.name.rsplit("_", 2)[1]).isdigit() else -1
    for f in sorted((f for f in tiles.glob(f"{d['name']}_*_life/life.json") if num(f) >= 0), key=num):
        L = json.loads(f.read_text("utf-8"))
        if L.get("piece_of") != d["name"] or not L.get("region"):
            continue
        cov = L["region"]
        out.append({"name": L["district"], "gen": d["gen"], "offset": L["map_origin"], "size": L["size"], "cover": cov, "piece": True,
                    "data": {k: k == "life" for k in cfg["deploy"]["city_data"]},
                    "box": [min(c[0] for c in cov), min(c[1] for c in cov), max(c[2] for c in cov), max(c[3] for c in cov)]})
    return out


def city_life_refresh(cfg: dict[str, Any], tiles: Path, city: dict[str, Any]) -> None:
    """T69 --only with *_life folders: the manifest's city districts get the life flags + pieces of tiles/ (pieces
    rebuilt from their life.json; other entries unchanged)."""
    keep = [d for d in city["districts"] if not d.get("piece")]
    out = []
    for d in keep:
        d["data"]["life"] = (tiles / f"{d['name']}_life").is_dir() or d["data"].get("life", False)
        out.append(d)
        out += life_pieces(cfg, tiles, {"name": d["name"], "gen": d["gen"]})
    city["districts"] = out


def city_config(cfg: dict[str, Any], name: str, style: str) -> tuple[dict[str, Any], list[str]]:
    """#24: config.json "city" block (map px; the pyramid folder is tiles/<name>_<style>, mapped by "dirs") + the data
    folders of every merged district (deploy.city_data kinds that exist)."""
    tiles = path(cfg, "tiles")
    key = f"{name}_{style}"
    man_f = tiles / key / f"{key}.json"
    if not man_f.exists():
        raise SystemExit(f"no city pyramid {key}: run 20_city.py --district all")
    man = json.loads(man_f.read_text("utf-8"))
    anchor = json.loads((path(cfg, "mosaic") / f"{man['anchor']}_{style}.json").read_text("utf-8"))["origin_px"]
    fx, fy, fw, fh = man["frame"]
    data, ds = [], []
    for d in man["districts"]:
        has = {k: (tiles / f"{d['name']}_{k}").is_dir() for k in cfg["deploy"]["city_data"]}
        data += [f"{d['name']}_{k}" for k, v in has.items() if v]
        cov = d["cover"]
        ds.append({"name": d["name"], "gen": d["gen"], "offset": d["origin"], "size": d["size"], "cover": cov, "data": has,
                   "box": [min(c[0] for c in cov), min(c[1] for c in cov), max(c[2] for c in cov), max(c[3] for c in cov)]})
        for e in life_pieces(cfg, tiles, d):
            ds.append(e)
            data.append(f"{e['name']}_life")
    city = {"name": name, "style": style, "anchor": man["anchor"], "tile": man["tile"], "fmt": man["fmt"],
            "levels": man["levels"], "box": man["box"], "pyr": {"w": fw, "h": fh, "ox": fx - anchor[0], "oy": fy - anchor[1]},
            "districts": ds, "view": cfg["city"]["view"],
            "squares": len({s for d in man["districts"] for s in d["squares"]})}
    return city, data


def publish_set(cfg: dict[str, Any], district: str, city: dict[str, Any] | None = None,
                city_data: list[str] | None = None) -> tuple[dict[str, str], dict[str, str]]:
    """(folders, styles): out/tiles folder name -> kind ("style" or data kind); public style -> its folder name.
    #24 city mode: the city pyramid is the style folder; ui of the city + the anchor, data of every merged district."""
    tiles, dep = path(cfg, "tiles"), cfg["deploy"]
    folders, styles = {}, {}
    if city:
        key = f"{city['name']}_{city['style']}"
        folders[key], styles[city["style"]] = "style", key
        wide = [f"{city['name']}_{k}" for k in dep.get("city_wide_data", [])]   # #31 districts: city-wide data, own folder
        for n in [f"{city['name']}_ui", f"{district}_ui", *wide, *(city_data or [])]:
            if (tiles / n).is_dir():
                folders[n] = n.rsplit("_", 1)[1]
        return folders, styles
    for s in dep["styles"]:
        n = f"{district}_{s}"
        if not (tiles / n / f"{n}.dzi").exists():
            raise SystemExit(f"no tiles for {n}: run 05_stitch.py + 06_tile.py --district {district} --style {s}")
        folders[n], styles[s] = "style", n
    for k in dep["data_kinds"]:
        if (tiles / f"{district}_{k}").is_dir():
            folders[f"{district}_{k}"] = k
    return folders, styles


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
    if "sunset" in cfg["deploy"].get("city_wide_data", []) and data.get("sunset"):   # #19 city sunset: the sprites' sun2 light
        names += data["sunset"].get("spr_cool", []) + data["sunset"].get("spr_warm", [])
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


def publish_files(cfg: dict[str, Any], d: Path, city: bool = False, own_bg: bool = True) -> list[Path]:
    """Files of one folder that go public: no dzsave metadata; of the background pictures only the public one (+ its
    low-res copy; index .bin files stay, as before T40), of the city-wide blocks (T39) only the public style's.
    #24 city: light dirs only the deploy.city_light look; own_bg False = the anchor ui's own picture stays home (the
    city-wide one replaces it)."""
    bg = cfg["ui"]["background"]
    img = bg["styles"][bg["style"]].get("image", "")
    keep = {f"bg_{img}.{cfg['sketch']['format']}", f"bg_{img}_lo.webp"}
    blocks = {f"bg_{img}_b", f"bg_{img}_b4"}
    lk = light_keep(cfg, d) if city else None

    def ok(p: Path) -> bool:
        rel = p.relative_to(d)
        if not own_bg and p.name.startswith("bg"):
            return False
        if len(rel.parts) > 1 and rel.parts[0].startswith("bg_") and rel.parts[0] not in blocks:
            return False
        if lk is not None and rel.as_posix() not in lk:
            return False
        return not (p.name.startswith("bg_") and p.suffix in (".png", ".webp") and p.name not in keep)
    return [p for p in files_of(d, set(cfg["deploy"]["skip_files"])) if ok(p)]


def upload_folder(cfg: dict[str, Any], r2: R2, d: Path, fs: list[Path], meta: dict[str, Any]) -> bool:
    """Missing files of one folder -> R2 <hashed>/..., marker last (= complete)."""
    dep, h = cfg["deploy"], meta["dir"]
    have = r2.objects(f"{h}/")
    todo = [p for p in fs if have.get(f"{h}/{p.relative_to(d).as_posix()}") != p.stat().st_size]
    print(f"  {h}: {len(fs) - len(todo)} already there, {len(todo)} to send", flush=True)

    def put(p: Path) -> None:
        ct = MIME.get(p.suffix) or mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        r2.put(f"{h}/{p.relative_to(d).as_posix()}", p.read_bytes(), ct, dep["cache_tiles"])

    failed = 0
    with ThreadPoolExecutor(dep["r2_workers"]) as ex:
        futs = {ex.submit(put, p): p for p in todo}
        for i, f in enumerate(as_completed(futs), 1):
            try:
                f.result()
            except SystemExit as e:
                failed += 1
                print(f"  FAILED {futs[f].name}: {e}")
            if i % 100 == 0 or i == len(todo):
                print(f"    {i}/{len(todo)}", flush=True)
    if failed:
        return False
    mark = {k: meta[k] for k in ("dir", "files", "bytes")} | {"uploaded": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    r2.put(f"{h}/{dep['marker']}", json.dumps(mark).encode(), "application/json", dep["cache_tiles"])
    return True


def mirror_folder(cfg: dict[str, Any], root: Path, d: Path, fs: list[Path], meta: dict[str, Any]) -> None:
    """--mirror: the hashed folder as a local copy (hard links where possible), marker last; for tests without R2."""
    h = root / meta["dir"]
    for p in fs:
        dst = h / p.relative_to(d)
        if dst.exists():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(p, dst)
        except OSError:
            shutil.copy2(p, dst)
    (h / cfg["deploy"]["marker"]).write_text(json.dumps({k: meta[k] for k in ("dir", "files", "bytes")}), "utf-8")


def images(cfg: dict[str, Any], district: str, dry: bool, force: bool, city_name: str | None = None,
           mirror: Path | None = None, base_url: str | None = None) -> int:
    dep, tiles = cfg["deploy"], path(cfg, "tiles")
    base = (base_url or dep["r2_public_url"]).rstrip("/")
    city, cdata = city_config(cfg, city_name, dep["styles"][0]) if city_name else (None, None)
    if city and district != city["anchor"]:
        raise SystemExit(f"city mode: --district must be the anchor ({city['anchor']})")
    city_bg = bool(city) and (tiles / f"{city_name}_ui" / "bg.json").exists()   # T39 city-wide background
    folders, styles = publish_set(cfg, district, city, cdata)
    man: dict[str, Any] = {"format": 1, "district": district, "base": base, "styles": styles, "folders": {}}
    todo: list[tuple[Path, list[Path], dict[str, Any]]] = []
    for name, kind in folders.items():
        d = tiles / name
        fs = publish_files(cfg, d, bool(city), not (city_bg and name == f"{district}_ui"))
        meta: dict[str, Any] = {"dir": f"{name}-{content_hash(d, fs, dep['hash_len'])}", "kind": kind, "files": len(fs),
                                "bytes": sum(p.stat().st_size for p in fs)}
        if len(fs) <= dep["manifest_list_max"]:
            meta["list"] = [p.relative_to(d).as_posix() for p in fs]
        man["folders"][name] = meta
        there = not force and ((mirror / meta["dir"] / dep["marker"]).exists() if mirror
                               else head_ok(f"{base}/{meta['dir']}/{dep['marker']}"))
        print(f"{meta['dir']}: {meta['files']} files, {mib(meta['bytes'])} -> {'on R2' if there else 'UPLOAD'}")
        if not there:
            todo.append((d, fs, meta))
    man["config"] = {"dzi_info": {s: dzi_info(tiles / n / f"{n}.dzi") for s, n in styles.items()},
                     "bg_info": bg_info(tiles / f"{district}_ui" / "bg.json")}   # config.json keys made from out/
    man["progress"] = pages.progress_data(cfg, district)   # about page
    if city:   # #24: viewer city block, city progress, city-wide background (T39) when there is one
        sq = city.pop("squares")
        man["config"] = {"dzi_info": {}, "city": city,
                         **({"bg_info": bg_info(tiles / f"{city_name}_ui" / "bg.json"), "bg_ui": f"{city_name}_ui"}
                            if city_bg else {"bg_info": man["config"]["bg_info"]})}
        man["progress"] = pages.progress_data(cfg, city_name)
        files = sum(m["files"] for m in man["folders"].values())
        print(f"city {city_name}: {sq} squares, {len(man['folders'])} folders, {files} files on the tile host")
    if mirror:
        for d, fs, meta in todo:
            mirror_folder(cfg, mirror, d, fs, meta)
        f = mirror / "published.json"
        f.write_text(json.dumps(man, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"mirror {mirror}: {len(todo)} folders written, manifest {f}")
        return 0
    if dry:
        print(f"dry run: {len(todo)} folders, {sum(m['files'] for _, _, m in todo)} files, "
              f"{mib(sum(m['bytes'] for _, _, m in todo))} would be sent; manifest not written")
        return 0
    if todo:
        r2 = R2(cfg)
        r2.set_cors(dep["cors_origins"])
        for d, fs, meta in todo:
            if not upload_folder(cfg, r2, d, fs, meta):
                print("upload incomplete: run again (only missing files are sent); manifest not written")
                return 1
        bad = [m["dir"] for _, _, m in todo if not head_ok(f"{base}/{m['dir']}/{dep['marker']}")]
        if bad:
            print(f"not visible on {base}: {', '.join(bad)}")
            return 1
    f = ROOT / dep["manifest"]
    txt = json.dumps(man, ensure_ascii=False, indent=1) + "\n"
    if f.exists() and f.read_text(encoding="utf-8") == txt:
        print(f"{dep['manifest']} unchanged")
    else:
        f.write_text(txt, encoding="utf-8")
        print(f"wrote {dep['manifest']}: commit it with the code (the next dev push publishes it)")
    return 0


def images_only(cfg: dict[str, Any], names: list[str], dry: bool, force: bool, mirror: Path | None = None,
                base_url: str | None = None) -> int:
    """--only: upload these folders, set their manifest entries, keep all others (#19 city_sunset, like centre_trains).
    #32 --mirror (+ --base-url): the folders go into the local mirror instead, manifest -> <mirror>/published.json with
    that base (a preview of one new folder; serve the other folders from the tile host, e.g. via a proxy)."""
    dep, tiles = cfg["deploy"], path(cfg, "tiles")
    f = ROOT / dep["manifest"]
    man = json.loads(f.read_text(encoding="utf-8"))
    if mirror:
        man["base"], f = base_url or man["base"], mirror / "published.json"
    base = man["base"].rstrip("/")
    todo = []
    for name in names:
        d = tiles / name
        if not d.is_dir():
            raise SystemExit(f"no folder {d}")
        fs = publish_files(cfg, d, bool(man.get("config", {}).get("city")))   # same filters as a full --images run
        meta: dict[str, Any] = {"dir": f"{name}-{content_hash(d, fs, dep['hash_len'])}", "kind": man["folders"].get(name, {}).get("kind") or name.rsplit("_", 1)[1],   # keep a known kind (city_<style> = style)
                                "files": len(fs), "bytes": sum(p.stat().st_size for p in fs)}
        if len(fs) <= dep["manifest_list_max"]:
            meta["list"] = [p.relative_to(d).as_posix() for p in fs]
        man["folders"][name] = meta
        if mirror:
            print(f"{meta['dir']}: {meta['files']} files, {mib(meta['bytes'])} -> mirror {mirror}")
            if not dry:
                mirror_folder(cfg, mirror, d, fs, meta)
            continue
        there = not force and head_ok(f"{base}/{meta['dir']}/{dep['marker']}")
        print(f"{meta['dir']}: {meta['files']} files, {mib(meta['bytes'])} -> {'on R2' if there else 'UPLOAD'}")
        if not there:
            todo.append((d, fs, meta))
    if man.get("config", {}).get("city") and any(n.endswith("_life") for n in names):
        city_life_refresh(cfg, tiles, man["config"]["city"])   # T69: life flags + life pieces of the patch districts
    if dry:
        print(f"dry run: {len(todo)} folders would be sent; manifest not written")
        return 0
    if todo:
        r2 = R2(cfg)
        for d, fs, meta in todo:
            if not upload_folder(cfg, r2, d, fs, meta):
                print("upload incomplete: run again (only missing files are sent); manifest not written")
                return 1
        bad = [m["dir"] for _, _, m in todo if not head_ok(f"{base}/{m['dir']}/{dep['marker']}")]
        if bad:
            print(f"not visible on {base}: {', '.join(bad)}")
            return 1
    f.write_text(json.dumps(man, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {f} ({', '.join(names)}; other entries kept)")
    return 0


# ---------- site (CI) ----------

def build_site(cfg: dict[str, Any], man: dict[str, Any], branch: str) -> Path:
    """out/site/ = web/ + rendered pages + config.json + _headers, from config + manifest only."""
    dep, web = cfg["deploy"], path(cfg, "web")
    site = ROOT / dep["site"]
    district, base, F = man["district"], man["base"].rstrip("/"), man["folders"]
    url = {n: f"{base}/{f['dir']}" for n, f in F.items()}
    styles = list(man["styles"])
    page_cfg = viewer_page_config(
        cfg, district, styles[0], allowed=styles, cross_origin=True,
        dzi={s: f"{url[n]}/{n}.dzi" for s, n in man["styles"].items()},
        dirs={f"tiles/{n}": u for n, u in url.items()},
        v={f"tiles/{n}": f["dir"].rsplit("-", 1)[1] for n, f in F.items() if f["kind"] != "style"},
        **man.get("config", {}))
    pages.PUB = man
    rendered = {pg: render_page(cfg, district, pg, bg_ui=man.get("config", {}).get("bg_ui")) for pg in PAGES}
    plan = [(p, p.relative_to(web).as_posix()) for p in files_of(web, set(dep["skip_files"]))
            if (p.name not in PAGES or p.parent != web) and p.relative_to(web).parts[0] not in dep.get("skip_dirs", [])]
    # #7b: exact paths only (Pages joins the values of overlapping rules). Pages also serves /about for /about.html.
    no_cache = ["/", "/config.json"] + [f"/{pg}" for pg in PAGES] + [f"/{pg[:-5]}" for pg in PAGES if pg != "index.html"]
    forever = sorted({f"/{k}" for _, k in plan if "/" not in k and k.endswith((".js", ".css"))}) + ["/vendor/*"]
    forever.append("/" + cfg["i18n"]["cards_file"])   # T43: loaded with ?v=<content hash>
    headers = "".join(f"{u}\n  Cache-Control: {dep['cache_html']}\n" for u in no_cache)
    headers += "".join(f"{u}\n  Cache-Control: {dep['cache_versioned']}\n" for u in forever)
    if branch in dep["noindex_branches"]:
        headers += "/*\n  X-Robots-Tag: noindex\n"
    if site.exists():
        shutil.rmtree(site)
    for p, k in plan:
        (site / k).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, site / k)
    for pg, txt in rendered.items():
        (site / pg).write_text(txt, encoding="utf-8")
    (site / cfg["i18n"]["cards_file"]).write_bytes(cards_json(cfg))
    (site / "config.json").write_text(json.dumps(page_cfg, ensure_ascii=False, indent=1), encoding="utf-8")
    (site / "_headers").write_text(headers, encoding="utf-8")
    fs = [p for p in site.rglob("*") if p.is_file()]
    big = max(fs, key=lambda p: p.stat().st_size)
    print(f"built {site.relative_to(ROOT).as_posix()} for branch {branch}: {len(fs)} files, "
          f"{mib(sum(p.stat().st_size for p in fs))}, largest {big.relative_to(site).as_posix()}")
    if len(fs) > dep["pages_max_files"] or big.stat().st_size > dep["pages_max_file_mib"] * 2**20:
        raise SystemExit("site/ over a Cloudflare Pages limit (files / file size)")
    return site


def wrangler_cmd(dep: dict[str, Any]) -> tuple[list[str], dict[str, str]]:
    """wrangler: portable install (PC), wrangler on PATH, else npx wrangler@<deploy.wrangler_version> (CI)."""
    env = {**os.environ, "WRANGLER_SEND_METRICS": "false"}
    node_dir = Path(os.path.expandvars(dep["node_dir"]))
    if (node_dir / "node.exe").exists() or (node_dir / "node").exists():
        env["PATH"] = str(node_dir) + os.pathsep + env.get("PATH", "")
    node = shutil.which("node", path=env["PATH"])
    js = Path(os.path.expandvars(dep["wrangler_dir"])) / "node_modules" / "wrangler" / "bin" / "wrangler.js"
    if node and js.exists():
        return [node, str(js)], env
    if w := shutil.which("wrangler", path=env["PATH"]):
        return [w], env
    if w := shutil.which("npx", path=env["PATH"]):
        return [w, "--yes", f"wrangler@{dep['wrangler_version']}"], env
    raise SystemExit("wrangler not found (no node/npx): install Node")


def git_out(*a: str) -> str:
    r = subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return r.stdout.strip()


def publish(cfg: dict[str, Any], site: Path, branch: str) -> int:
    dep = cfg["deploy"]
    w, env = wrangler_cmd(dep)
    env.update(cf_env())
    out = site.parent / "wrangler_output.ndjson"
    out.unlink(missing_ok=True)
    env["WRANGLER_OUTPUT_FILE_PATH"] = str(out)
    sha = os.environ.get("GITHUB_SHA") or git_out("rev-parse", "HEAD")
    msg = (git_out("log", "-1", "--format=%s") or "deploy")[:200]
    r = subprocess.run([*w, "pages", "deploy", str(site), "--project-name", dep["pages_project"], "--branch", branch,
                        "--commit-hash", sha, "--commit-message", msg, "--commit-dirty=true"], env=env, cwd=ROOT)
    if r.returncode != 0:
        return 1
    info: dict[str, Any] = {}
    if out.exists():
        for line in out.read_text(encoding="utf-8").splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("type") == "pages-deploy-detailed":
                info = e
    prod = branch == dep["pages_branch"]
    lines = [f"### Pages deploy: {'production (tinyfrankfurt.de)' if prod else 'branch ' + branch}",
             f"- deployment ID: `{info.get('deployment_id', '?')}`",
             f"- URL: {info.get('url', '?')}" + (f" (alias {info['alias']})" if info.get("alias") else ""),
             f"- commit: `{sha[:12]}` {msg}"]
    print("\n".join(lines))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--images", action="store_true", help="PC: upload new hashed folders to R2 + write the manifest")
    g.add_argument("--site", action="store_true", help="build out/site/ from web/ + config + manifest")
    g.add_argument("--publish", metavar="BRANCH", help="build + wrangler pages deploy --branch BRANCH (main = production)")
    ap.add_argument("--district", help="--images: district whose folders are published")
    ap.add_argument("--branch", default="dev", help="--site: branch the build is for (noindex on deploy.noindex_branches)")
    ap.add_argument("--dry-run", action="store_true", help="no upload / no deploy")
    ap.add_argument("--force", action="store_true", help="--images: check every folder's files even if complete")
    ap.add_argument("--city", nargs="?", const="", default=None,
                    help="--images: #24 city mode (default: deploy.city); value = city name (default city.name)")
    ap.add_argument("--no-city", action="store_true", help="--images: one district only (the old layout)")
    ap.add_argument("--mirror", help="--images: local folder instead of R2 (tests; with --base-url)")
    ap.add_argument("--base-url", help="--images --mirror: URL the mirror is served at")
    ap.add_argument("--manifest", help="--site: this manifest instead of deploy.manifest (a --mirror test)")
    ap.add_argument("--only", help="--images: only these out/tiles folders (comma list); other manifest entries kept")
    args = ap.parse_args()
    cfg = load_config()
    dep = cfg["deploy"]
    if args.images and args.only:
        return images_only(cfg, [n for n in args.only.split(",") if n], args.dry_run, args.force,
                           Path(args.mirror) if args.mirror else None, args.base_url)
    if args.images:
        if not args.district:
            ap.error("--images needs --district")
        if args.mirror and not args.base_url:
            ap.error("--mirror needs --base-url")
        use_city = not args.no_city and (args.city is not None or dep.get("city"))
        return images(cfg, args.district, args.dry_run, args.force,
                      (args.city or cfg["city"]["name"]) if use_city else None,
                      Path(args.mirror) if args.mirror else None, args.base_url)
    branch = args.publish or args.branch
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*", branch):
        ap.error(f"bad Pages branch name {branch!r}")
    man = load_manifest(Path(args.manifest) if args.manifest else ROOT / dep["manifest"])
    site = build_site(cfg, man, branch)
    if not args.publish or args.dry_run:
        return 0
    if branch == dep["pages_branch"] and os.environ.get("TF_ALLOW_PRODUCTION") != "1":
        print("production deploy only from the publish-live workflow (env TF_ALLOW_PRODUCTION=1)")
        return 2
    return publish(cfg, site, branch)


if __name__ == "__main__":
    sys.exit(main())
