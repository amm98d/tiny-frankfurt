"""CI gate (check workflow, every push / PR; DECISIONS T40): "every dev commit works".

1. every pipeline/*.py compiles; config/project.yaml loads; the manifest (deploy.manifest) loads and has every
   public style (deploy.styles);
2. node --check on web JS (files + inline <script> blocks of web/*.html; vendor/ skipped);
3. every manifest folder is complete on the tile host: HEAD <base>/<dir>/<deploy.marker> (+ the style .dzi);
4. the site builds (08_deploy --site) from web/ + config + manifest only.
No arguments needed (the whole repo is the input); --skip-remote leaves out step 3 (offline).
"""
from __future__ import annotations

import argparse
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from common import ROOT, load_config, path
from r2 import head_ok, load_manifest

SCRIPT = re.compile(r"<script(?P<attrs>[^>]*)>(?P<body>.*?)</script>", re.S | re.I)


def py_ok() -> list[str]:
    bad = []
    for f in sorted((ROOT / "pipeline").rglob("*.py")):
        try:
            py_compile.compile(str(f), cfile=str(Path(tempfile.gettempdir()) / "tf_ci_check.pyc"), doraise=True)
        except py_compile.PyCompileError as e:
            bad.append(f"python: {e.msg.strip()}")
    return bad


def js_ok(web: Path, skip_dirs: set[str]) -> list[str]:
    node = shutil.which("node")
    if not node:
        return ["node not found"]
    files = [f for f in sorted(web.rglob("*.js")) if not set(f.relative_to(web).parts[:-1]) & skip_dirs]
    bad = []
    with tempfile.TemporaryDirectory() as tmp:
        for h in sorted(web.rglob("*.html")):
            if set(h.relative_to(web).parts[:-1]) & skip_dirs:
                continue
            for i, m in enumerate(SCRIPT.finditer(h.read_text(encoding="utf-8"))):
                a = m["attrs"].lower()
                if "src=" in a or not m["body"].strip() or ("type=" in a and not re.search(r"type=\"(text/javascript|module)\"", a)):
                    continue
                ext = ".mjs" if "module" in a else ".js"
                f = Path(tmp) / f"{h.relative_to(web).as_posix().replace('/', '__')}__script{i}{ext}"
                f.write_text(m["body"], encoding="utf-8")
                files.append(f)
        for f in files:
            r = subprocess.run([node, "--check", str(f)], capture_output=True, text=True, encoding="utf-8", errors="replace")
            if r.returncode != 0:
                bad.append(f"js {f.name}: {(r.stderr or r.stdout).strip()[-400:]}")
    return bad


def german_ok(cfg: dict) -> list[str]:
    """T43: every text from config the German mode shows has a German entry (i18n.de / de_cards / de_pages). Wikidata
    descriptions of the OSM extras come from data files (not checked here); a missing one simply shows in English."""
    I = cfg.get("i18n") or {}
    de = {**(I.get("de") or {}), **(I.get("de_cards") or {}), **(I.get("de_pages") or {})}
    a = cfg["ui"]["about"]
    need = [c["desc"] for c in cfg["poi"]["curated"] if c.get("desc")] + [t["desc"] for t in (cfg["poi"].get("texts") or {}).values() if t.get("desc")]
    need += [a[k] for k in ("tagline", "made_by", "back", "hero_alt", "progress") if a.get(k)]   # progress: null = no line
    for s in a["sections"]:
        need += [s["h"], *s.get("p", []), *s.get("steps", []), *s.get("list", [])]
    U = cfg["ui"]
    chip = ("line", "line2", "line3", "line_phone", "sub") if U["progress"].get("chip", True) else ()   # owner 2026-12-19: chip off
    need += [U["progress"][k] for k in (*chip, "soon")]
    need += [*U["inview"]["text"].values(), U["labels"]["card"]["zoom"], U["labels"]["card"]["close"], U["loader"]["text"],
             *U["toggles"]["names"].values(), U["recenter"]["title"], U["dice"]["title"], U["locate"]["title"], *U["locate"]["text"].values(), cfg["viewer"]["credits"]]
    need += list((U.get("feedback") or {}).get("text", {}).values())
    return [f"no German (config i18n) for: {x[:70]}" for x in dict.fromkeys(need) if x not in de]


def functions_ok() -> list[str]:
    """node --check the Pages Functions (functions/**/*.js are ES modules: checked as .mjs copies)."""
    node, fn = shutil.which("node"), ROOT / "functions"
    if not fn.exists():
        return []
    if not node:
        return ["node not found"]
    bad = []
    with tempfile.TemporaryDirectory() as tmp:
        for f in sorted(fn.rglob("*.js")):
            t = Path(tmp) / (f.relative_to(fn).as_posix().replace("/", "__") + ".mjs")
            t.write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
            r = subprocess.run([node, "--check", str(t)], capture_output=True, text=True, encoding="utf-8", errors="replace")
            if r.returncode != 0:
                bad.append(f"js functions/{f.relative_to(fn).as_posix()}: {(r.stderr or r.stdout).strip()[-400:]}")
    return bad


def feedback_ok(cfg: dict) -> list[str]:
    """Feedback Function numbers: wrangler.toml [vars] FB_<KEY> == config ui.feedback.server (one source of truth)."""
    srv = ((cfg["ui"].get("feedback") or {}).get("server")) or {}
    f = ROOT / "wrangler.toml"
    if not srv or not f.exists():
        return []
    v = tomllib.loads(f.read_text(encoding="utf-8")).get("vars", {})
    return [f"wrangler.toml FB_{k.upper()} = {v.get('FB_' + k.upper())} != config ui.feedback.server.{k} = {x}"
            for k, x in srv.items() if str(v.get("FB_" + k.upper())) != str(x)]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--skip-remote", action="store_true", help="do not HEAD the tile host")
    args = ap.parse_args()
    problems = py_ok()
    print(f"python compile: {'ok' if not problems else len(problems)} ")
    cfg = load_config()
    dep = cfg["deploy"]
    man = load_manifest(ROOT / dep["manifest"])
    miss = [s for s in dep["styles"] if s not in man["styles"]]
    if miss:
        problems.append(f"manifest lacks public style(s) {miss}: run 08_deploy.py --images --district {man['district']}")
    if man["base"].rstrip("/") != dep["r2_public_url"].rstrip("/"):
        problems.append(f"manifest base {man['base']} != deploy.r2_public_url")
    print(f"config + manifest: {'ok' if not problems else 'see below'} ({len(man['folders'])} folders, district {man['district']})")
    ger = german_ok(cfg)
    problems += ger
    print(f"German texts: {'ok' if not ger else f'{len(ger)} missing'}")
    fb = feedback_ok(cfg)
    problems += fb
    print(f"feedback vars: {'ok' if not fb else f'{len(fb)} differ'}")
    js = js_ok(path(cfg, "web"), set(dep.get("skip_dirs", [])) | {"vendor"}) + functions_ok()
    problems += js
    print(f"node --check: {'ok' if not js else f'{len(js)} failed'}")
    if not args.skip_remote:
        base = man["base"].rstrip("/")
        urls = [f"{base}/{f['dir']}/{dep['marker']}" for f in man["folders"].values()]
        urls += [f"{base}/{man['folders'][n]['dir']}/{n}.dzi" for n in man["styles"].values()]
        with ThreadPoolExecutor(dep["check_workers"]) as ex:
            gone = [u for u, ok in zip(urls, ex.map(head_ok, urls)) if not ok]
        problems += [f"missing on tile host: {u}" for u in gone]
        print(f"tile host: {len(urls) - len(gone)}/{len(urls)} ok")
    r = subprocess.run([sys.executable, str(ROOT / "pipeline" / "08_deploy.py"), "--site", "--branch", "check"], cwd=ROOT)
    if r.returncode != 0:
        problems.append("site build failed (08_deploy.py --site)")
    for p in problems:
        print("FAIL", p)
    print("all ok" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
