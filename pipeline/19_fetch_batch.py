"""#24: daily download-only runner for the rest of Frankfurt (config fetch_batch, districts = batches).

Walks fetch_batch.order (or --district / --tiles) and, per square, only DOWNLOADS what the render days need:
  1. Hessen open data (LoD2, DOP20, OSM, trees) via 01_fetch_data.py, once per batch, if its LoD2 GMLs are missing
  2. terrain from LoD2 base heights      -> data/google/<id>/terrain.npz   (google_tiles.terrain)
  3. Google 3D Tiles selection           -> data/google/<id>/selection.json (json sub-tilesets count as requests)
  4. missing .glb files                  -> data/google/cache/ (shared, keyed by URL path)
  5. marker                              -> data/google/<id>/fetched.json
No mesh conversion, no Blender: google_tiles.py later finds selection + cache and makes no new requests.
Stops cleanly (exit code + last line `RESULT {...}`) at: Google quota, low disk, too many batches waiting for
rendering, too many download errors, HTTP 403 (key / billing problem: tell the owner). Re-runs resume.
Exit codes: 0 all wanted squares fetched, 10 quota, 11 disk, 12 ahead limit, 13 errors, 14 key/billing, 1 other.
--dry-run: no network, no API key, no subprocess: reports state from disk + estimates.
"""
from __future__ import annotations

import argparse
import importlib
import json
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from common import ROOT, district_squares, intersects, load_config, path, render_frame

EXIT = {"done": 0, "quota": 10, "disk": 11, "ahead": 12, "errors": 13, "key": 14, "error": 1}


def args_() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group()
    g.add_argument("--district", help="one batch (district name) instead of fetch_batch.order")
    g.add_argument("--tiles", help="comma-separated square IDs instead of fetch_batch.order")
    p.add_argument("--optional", action="store_true", help="also fetch fetch_batch.optional batches (after order)")
    p.add_argument("--force", action="store_true", help="re-check squares that already have fetched.json")
    p.add_argument("--dry-run", action="store_true", help="no network: report state + estimates only")
    return p.parse_args()


def google_day() -> str:
    """Google quotas reset at midnight Pacific (as google_tiles.Fetcher)."""
    return (datetime.now(timezone.utc) - timedelta(hours=8)).strftime("%Y-%m-%d")


def batches(cfg: dict[str, Any], a: argparse.Namespace) -> list[tuple[str, list[str]]]:
    if a.tiles:
        return [("tiles", [t.strip() for t in a.tiles.split(",") if t.strip()])]
    if a.district:
        return [(a.district, district_squares(cfg, a.district))]
    fb = cfg["fetch_batch"]
    names = fb["order"] + (fb["optional"] if a.optional else [])
    return [(n, district_squares(cfg, n)) for n in names]


def lod2_missing(cfg: dict[str, Any], squares: list[str]) -> list[str]:
    """LoD2 GML names touching the squares' ground extents (= what 01 fetches) that are not on disk. GMLs that
    only touch terrain's pad are optional (google_tiles.terrain skips them, holes get filled)."""
    lod2 = path(cfg, "raw") / "lod2"
    idx_file = lod2 / "index.json"
    if not idx_file.exists():
        return ["<index.json>"]
    idx = json.loads(idx_file.read_text("utf-8"))
    need: set[str] = set()
    for s in squares:
        area = tuple(render_frame(cfg, s)["ground_extent"])
        need |= {n for n, v in idx.items() if intersects(tuple(v["bbox"]), area)}
    return sorted(n for n in need if not (lod2 / f"{n}.gml").exists())


def rendered(cfg: dict[str, Any], s: str) -> bool:
    return (ROOT / cfg["google"]["out_dir"] / f"{s}.png").exists()


def free_gb(p: Path) -> float:
    p.mkdir(parents=True, exist_ok=True)
    return shutil.disk_usage(p.resolve()).free / 1e9


def state(cfg: dict[str, Any], plan: list[tuple[str, list[str]]], cache_root: Path) -> dict[str, dict[str, int]]:
    out = {}
    for n, sq in plan:
        out[n] = {"squares": len(sq), "fetched": sum((cache_root / s / "fetched.json").exists() for s in sq),
                  "rendered": sum(rendered(cfg, s) for s in sq)}
    return out


def waiting(st: dict[str, dict[str, int]]) -> list[str]:
    """Batches fully fetched but not fully rendered (the render days' backlog)."""
    return [n for n, v in st.items() if v["fetched"] == v["squares"] and v["rendered"] < v["squares"]]


def dry_run(cfg: dict[str, Any], plan: list[tuple[str, list[str]]], cache_root: Path) -> int:
    gt = importlib.import_module("google_tiles")
    fb, lim = cfg["fetch_batch"], cfg["google"]["limits"]
    cache = cache_root / "cache"

    class Paths:  # Fetcher.cache_path without key / session
        pass
    cp = Paths()
    cp.cache = cache  # type: ignore[attr-defined]
    counts = json.loads((cache_root / "requests.json").read_text("utf-8")) if (cache_root / "requests.json").exists() else {}
    today = counts.get(google_day(), {"root": 0, "tile": 0})
    st = state(cfg, plan, cache_root)
    tot_req = tot_sq = 0
    print(f"google day {google_day()}: used {today}; per day {lim['tile_per_day']} - reserve {lim['day_reserve']['tile']}")
    for n, sq in plan:
        todo = [s for s in sq if not (cache_root / s / "fetched.json").exists()]
        sel = [s for s in todo if (cache_root / s / "selection.json").exists()]
        miss = sum(not gt.Fetcher.cache_path(cp, t["url"]).exists()  # type: ignore[arg-type]
                   for s in sel for t in json.loads((cache_root / s / "selection.json").read_text("utf-8")))
        est = miss + (len(todo) - len(sel)) * fb["est_tiles_per_square"]
        lm = lod2_missing(cfg, todo) if todo else []
        tot_req += est
        tot_sq += len(todo)
        v = st[n]
        print(f"{n}: {v['squares']} squares, fetched {v['fetched']}, rendered {v['rendered']}, to fetch {len(todo)}"
              f" (~{est} requests, ~{len(todo) * fb['est_gb_per_square']:.1f} GB); LoD2 missing: {lm or 'none'}")
    left = max(lim["tile_per_day"] - lim["day_reserve"]["tile"] - today["tile"], 0)
    gb = free_gb(cache)
    w = waiting(st)
    stop = "disk" if gb < fb["min_free_gb"] else "ahead" if len(w) >= fb["max_ahead"] else None
    days = tot_req / max(min(fb["tile_per_run"], lim["tile_per_day"] - lim["day_reserve"]["tile"]), 1)
    res = {"dry_run": True, "day": google_day(), "squares_to_fetch": tot_sq, "est_requests": tot_req,
           "quota_left_today": left, "est_quota_days": round(days, 2), "free_gb": round(gb, 1),
           "est_gb": round(tot_sq * fb["est_gb_per_square"], 1), "waiting_for_render": w, "would_stop": stop}
    print("RESULT " + json.dumps(res))
    return 0


def fetch_hessen(batch: str, squares: list[str]) -> bool:
    """01_fetch_data.py for the batch (free open data; Overpass may be busy: 01 is re-runnable)."""
    sel = ["--district", batch] if batch != "tiles" else ["--tiles", ",".join(squares)]
    r = subprocess.run([sys.executable, str(ROOT / "pipeline" / "01_fetch_data.py"), *sel], cwd=ROOT)
    return r.returncode == 0


def run(cfg: dict[str, Any], plan: list[tuple[str, list[str]]], cache_root: Path, force: bool) -> tuple[str, dict]:
    gt = importlib.import_module("google_tiles")
    fb = cfg["fetch_batch"]
    g = json.loads(json.dumps(cfg["google"]))
    g["limits"]["tile_per_run"] = fb["tile_per_run"]
    cache = cache_root / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    fx = gt.Fetcher(g, cache, False)
    fwd, inv = gt.transformers(g, cache_root / "grids")
    info: dict[str, Any] = {"squares_done": [], "errors": 0, "notes": []}

    def get(u: str) -> None:
        try:
            fx.get(u)
        except gt.QuotaStop:
            raise
        except Exception as e:  # noqa: BLE001 - counted, run goes on until max_errors
            msg = str(e)
            if "HTTP 403" in msg or "HTTP 401" in msg:
                raise PermissionError(msg) from e
            info["errors"] += 1
            info["notes"].append(msg[:200])

    try:
        for n, sq in plan:
            todo = [s for s in sq if force or not (cache_root / s / "fetched.json").exists()]
            if not todo:
                continue
            w = waiting(state(cfg, plan, cache_root))
            if len(w) >= fb["max_ahead"]:
                info["notes"].append(f"waiting for render: {w}")
                return "ahead", info
            if lod2_missing(cfg, todo):
                print(f"{n}: Hessen data (01_fetch_data)")
                ok = fetch_hessen(n, sq)
                still = lod2_missing(cfg, todo)
                if still:
                    info["notes"].append(f"{n}: LoD2 still missing {still} (01 ok={ok}); terrain fills holes")
            for s in todo:
                if free_gb(cache) < fb["min_free_gb"]:
                    return "disk", info
                if info["errors"] >= fb["max_errors"]:
                    return "errors", info
                if lod2_missing(cfg, [s]):  # terrain.npz is cached for good: never build it from partial LoD2
                    info["notes"].append(f"{s}: skipped, LoD2 missing {lod2_missing(cfg, [s])}")
                    continue
                t0 = time.time()
                frame = render_frame(cfg, s)
                sqd = cache_root / s
                sqd.mkdir(exist_ok=True)
                ter = gt.terrain(cfg, frame["ground_extent"], sqd / "terrain.npz")
                sel_file = sqd / "selection.json"
                if sel_file.exists() and not force:
                    sel = json.loads(sel_file.read_text("utf-8"))
                else:
                    P = gt.view_volume(cfg, frame, float(gt.np.median(ter["z"])), inv)
                    sel, _ = gt.traverse(fx, P, g)
                    sel_file.write_text(json.dumps(sel), "utf-8")
                missing = [t["url"] for t in sel if not fx.cache_path(t["url"]).exists()]
                e0 = info["errors"]
                with ThreadPoolExecutor(g["workers"]) as ex:
                    list(ex.map(get, missing))
                if info["errors"] == e0:
                    (sqd / "fetched.json").write_text(json.dumps(
                        {"tiles": len(sel), "downloaded": len(missing), "t": datetime.now().isoformat(timespec="seconds")}), "utf-8")
                    info["squares_done"].append(s)
                print(f"{n} {s}: {len(sel)} tiles, {len(missing)} downloaded ({time.time() - t0:.0f} s)")
    except gt.QuotaStop as e:
        info["notes"].append(str(e))
        return "quota", info
    except PermissionError as e:
        info["notes"].append(fx.redact(str(e))[:300])
        return "key", info
    except Exception as e:  # noqa: BLE001 - reported in RESULT, exit 1
        info["notes"].append(fx.redact(f"{type(e).__name__}: {e}")[:300])
        return "error", info
    finally:
        info["requests_run"] = dict(fx.run)
        info["requests_today"] = fx.counts.get(fx.day)
    return "done", info


def main() -> int:
    a = args_()
    cfg = load_config()
    cache_root = ROOT / cfg["google"]["cache_dir"]
    plan = batches(cfg, a)
    if a.dry_run:
        return dry_run(cfg, plan, cache_root)
    stop, info = run(cfg, plan, cache_root, a.force)
    st = state(cfg, plan, cache_root)
    res = {"day": google_day(), "stop": stop, "exit": EXIT[stop], "squares_done_now": len(info["squares_done"]),
           "requests_run": info.get("requests_run"), "requests_today": info.get("requests_today"),
           "errors": info["errors"], "free_gb": round(free_gb(cache_root / "cache"), 1),
           "batches": {n: f"{v['fetched']}/{v['squares']} fetched, {v['rendered']} rendered" for n, v in st.items()},
           "waiting_for_render": waiting(st), "notes": info["notes"][-5:]}
    log = ROOT / cfg["fetch_batch"]["log"]
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"t": datetime.now().isoformat(timespec="seconds"), **res}) + "\n")
    print("RESULT " + json.dumps(res))
    return EXIT[stop]


if __name__ == "__main__":
    sys.exit(main())
