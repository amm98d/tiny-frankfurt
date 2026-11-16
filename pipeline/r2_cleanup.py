"""R2 cleanup (manual, now and then; DECISIONS T40): delete top folders of the R2 bucket that no live manifest uses.

Kept: every folder in config/published.json on origin/main and origin/dev (git fetch first), in this checkout's
manifest (not pushed yet), and every folder uploaded in the last deploy.cleanup_keep_days days (marker date; helpers'
branches). A folder without a marker (half upload) older than that goes too. Dry run by default; --delete deletes.
Stops if main or dev has no manifest (nothing safe to compare against).
"""
from __future__ import annotations

import argparse
import calendar
import json
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from common import ROOT, load_config
from r2 import R2, UA

REFS = ("origin/main", "origin/dev")


def manifest_dirs(text: str) -> set[str]:
    return {f["dir"] for f in json.loads(text)["folders"].values()}


def uploaded_at(base: str, d: str, marker: str) -> float | None:
    """Upload time (epoch s) from the folder's marker, None = no marker."""
    try:
        with urllib.request.urlopen(urllib.request.Request(f"{base}/{d}/{marker}", headers={"User-Agent": UA}), timeout=20) as r:
            return float(calendar.timegm(time.strptime(json.loads(r.read())["uploaded"], "%Y-%m-%dT%H:%M:%SZ")))
    except Exception:
        return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--delete", action="store_true", help="really delete (default: only list)")
    ap.add_argument("--no-fetch", action="store_true", help="skip git fetch")
    args = ap.parse_args()
    cfg = load_config()
    dep: dict[str, Any] = cfg["deploy"]
    if not args.no_fetch:
        subprocess.run(["git", "fetch", "-q", "origin", "main", "dev"], cwd=ROOT, check=True)
    keep: set[str] = set()
    for ref in REFS:
        r = subprocess.run(["git", "show", f"{ref}:{dep['manifest']}"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
        if r.returncode != 0:
            print(f"STOP: {ref} has no {dep['manifest']} (cannot tell what it uses)")
            return 2
        keep |= manifest_dirs(r.stdout)
    local = ROOT / dep["manifest"]
    if local.exists():
        keep |= manifest_dirs(local.read_text(encoding="utf-8"))
    r2 = R2(cfg)
    base, cut = dep["r2_public_url"].rstrip("/"), time.time() - dep["cleanup_keep_days"] * 86400
    drop: list[str] = []
    for d in r2.top_folders():
        if d in keep:
            print(f"keep  {d} (manifest)")
            continue
        t = uploaded_at(base, d, dep["marker"])
        if t is not None and t > cut:
            print(f"keep  {d} (uploaded {time.strftime('%Y-%m-%d', time.gmtime(t))}, < {dep['cleanup_keep_days']} days)")
            continue
        drop.append(d)
    total_n = total_b = 0
    for d in drop:
        objs = r2.objects(f"{d}/")
        total_n, total_b = total_n + len(objs), total_b + sum(objs.values())
        print(f"{'DELETE' if args.delete else 'would delete'} {d}: {len(objs)} files, {sum(objs.values()) / 2**20:.1f} MiB")
        if args.delete:
            mark = f"{d}/{dep['marker']}"
            if mark in objs:   # marker first: a half-deleted folder never looks complete
                r2.delete(mark)
                objs.pop(mark)
            with ThreadPoolExecutor(dep["r2_workers"]) as ex:
                list(ex.map(r2.delete, objs))
    print(f"{'deleted' if args.delete else 'dry run (--delete to delete)'}: {len(drop)} folders, {total_n} files, "
          f"{total_b / 2**20:.1f} MiB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
