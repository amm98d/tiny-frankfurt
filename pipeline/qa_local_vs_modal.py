"""#24 test: can the local GPU (GGUF Qwen on the RTX 5060) draw batches that match the Modal-drawn areas?

Redraws centre windows Modal already drew (config local_test.windows) with Modal's own saved inputs from 05b
(<ai_map.workdir>/centre/in/<id>_ref|canvas|mask.png, chosen seed, prompt key), no Modal, no money.

  draw  --quant Q3   one ComfyUI session: encode all windows (GGUF text encoder) -> /free -> sample each window
                     (05b checks, seed retries, fix_water) + one extra seed (seed-noise baseline). Times, peak VRAM/RAM
                     -> <local_test.workdir>/<q>/meta.json
  chain --quant Q3   hybrid centre AI mosaic (all Modal tiles replayed like 05b, these windows local) ->
                     05c --lora + 17_roads --lora --v2/--v5 with style names local_test.styles (live styles untouched)
  compare --quant Q3 crops, metrics, sheet + compare page -> local_test.out/
  clean --quant Q3   delete the temp hybrid mosaics from out/mosaic
Needs no ComfyUI running on comfy.port.
"""
from __future__ import annotations

import argparse
import ctypes
import importlib.util
import json
import runpy
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

import numpy as np
import pyvips
from PIL import Image, ImageDraw

import common
from common import ROOT, path

Image.MAX_IMAGE_PIXELS = None
HERE = Path(__file__).resolve().parent


def load05b() -> Any:
    spec = importlib.util.spec_from_file_location("ai_redraw05b", HERE / "05b_ai_redraw.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def styles(cfg: dict[str, Any], q: str) -> dict[str, str]:
    """Live AI-chain style -> temp local style (all keys 17_roads --lora renames)."""
    s = {k: v.format(q=q) for k, v in cfg["local_test"]["styles"].items()}
    for k in ("AIC3roads", "AIC3roads3", "AIC3roads4"):
        s.setdefault(k, f"AIL{q}{k[4:]}")
    return s


def tif_read(p: Path) -> np.ndarray:
    return np.asarray(Image.open(p).convert("RGB"))


# --- memory monitor (Windows) ----------------------------------------------------------------------


class MEMSTAT(ctypes.Structure):
    _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD), ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


class PMC(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
        (n, ctypes.c_size_t) for n in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                                       "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage",
                                       "PagefileUsage", "PeakPagefileUsage")]


def sys_ram_used_gb() -> float:
    m = MEMSTAT()
    m.dwLength = ctypes.sizeof(m)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return (m.ullTotalPhys - m.ullAvailPhys) / 2**30


def proc_peak_gb(pid: int) -> tuple[float, float]:
    """(peak working set, peak commit) of a process in GB."""
    h = ctypes.windll.kernel32.OpenProcess(0x0410, False, pid)
    if not h:
        return 0.0, 0.0
    c = PMC()
    c.cb = ctypes.sizeof(c)
    ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(c), c.cb)
    ctypes.windll.kernel32.CloseHandle(h)
    return c.PeakWorkingSetSize / 2**30, c.PeakPagefileUsage / 2**30


def vram_used_gb() -> float:
    r = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip().splitlines()[0]) / 1024
    except (ValueError, IndexError):  # driver busy / reset: skip this sample
        return 0.0


class Monitor(threading.Thread):
    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.base_vram, self.base_ram = vram_used_gb(), sys_ram_used_gb()
        self.peak_vram, self.peak_ram, self.stop = self.base_vram, self.base_ram, False
        self.pids: set[int] = set()
        self.proc_peak = [0.0, 0.0]

    def run(self) -> None:
        while not self.stop:
            self.peak_vram = max(self.peak_vram, vram_used_gb())
            self.peak_ram = max(self.peak_ram, sys_ram_used_gb())
            for pid in self.pids:
                ws, pf = proc_peak_gb(pid)
                self.proc_peak = [max(self.proc_peak[0], ws), max(self.proc_peak[1], pf)]
            time.sleep(0.5)

    def result(self) -> dict[str, float]:
        r = {"vram_before_gb": self.base_vram, "vram_peak_gb": self.peak_vram, "ram_before_gb": self.base_ram,
             "ram_peak_gb": self.peak_ram, "comfy_peak_working_set_gb": self.proc_peak[0],
             "comfy_peak_commit_gb": self.proc_peak[1]}
        return {k: round(v, 2) for k, v in r.items()}


# --- draw ------------------------------------------------------------------------------------------


def draw(cfg: dict[str, Any], q: str) -> int:
    b5 = load05b()
    lt, m = cfg["local_test"], cfg["ai_map"]
    d, n = lt["district"], m["window_px"]
    cfg["ai_redraw"]["unet"] = lt["quants"][q]
    cfg["ai_map"]["comfy_args"] = lt["comfy_args"]
    mwork = Path(m["workdir"]) / d
    mm = json.loads((mwork / "meta.json").read_text("utf-8"))
    wins = {w["id"]: w for w in mm["windows"]}
    work = Path(lt["workdir"]) / q
    for sub in ("cond", "raw", "tiles", "logs"):
        (work / sub).mkdir(parents=True, exist_ok=True)
    if b5.comfy_alive(cfg):
        print(f"a ComfyUI already answers on {b5.comfy_url(cfg)}: stop it first")
        return 1
    mos = path(cfg, "mosaic")
    vsrc, vcls = (pyvips.Image.new_from_file(str(mos / f"{d}_{m[k]}.tif")) for k in ("source_style", "class_style"))
    b5.install_node(cfg)
    mon = Monitor()
    mon.start()
    s = b5.Session(cfg, work / "logs" / "comfy.log")
    old = json.loads((work / "meta.json").read_text("utf-8")) if (work / "meta.json").exists() else {}
    meta: dict[str, Any] = {"quant": lt["quants"][q], "comfy_args": lt["comfy_args"], "windows": {},
                            "earlier_runs": old.get("earlier_runs", []) + ([{k: v for k, v in old.items() if k != "earlier_runs"}] if old else [])}
    done = {nm for nm, wid in lt["windows"].items() if (work / "tiles" / f"{wid}.png").exists()
            and (work / "raw" / f"{wid}_noise.png").exists() and nm in old.get("windows", {})}
    meta["windows"] |= {nm: {**old["windows"][nm], "from_earlier_run": True} for nm in done}
    t_all = time.time()
    try:
        t = time.time()
        s.ensure()
        mon.pids.add(s.proc.pid)
        meta["comfy_start_s"] = round(time.time() - t, 1)
        for name, wid in lt["windows"].items():  # session A: text encoder
            wi = wins[wid]
            if name in done:
                continue
            if (work / "cond" / f"{wid}.pt").exists() and (work / "cond" / f"{wid}_dry.pt").exists() and name in old.get("windows", {}):
                meta["windows"][name] = {k: old["windows"][name][k] for k in ("id", "round", "prompt", "encode_s")}
                continue
            rp = mwork / "in" / f"{wid}_ref.png"
            t = time.time()
            for key, pt in ((wi["prompt"], work / "cond" / f"{wid}.pt"), ("prompt_dry", work / "cond" / f"{wid}_dry.pt")):
                s.run(lambda: b5.encode_graph(cfg, b5.up(cfg, rp), pt, key))
            meta["windows"][name] = {"id": wid, "round": wi["round"], "prompt": wi["prompt"],
                                     "encode_s": round(time.time() - t, 1)}
            print(f"encode {name} {wid}: {meta['windows'][name]['encode_s']} s", flush=True)
        s.free()
        for name, wid in lt["windows"].items():  # session B: diffusion model
            if name in done:
                continue
            wi, rec = wins[wid], meta["windows"][name]
            x0, y0 = wi["x0"], wi["y0"]
            inp, wcls = (np.ascontiguousarray(v.crop(x0, y0, n, n).numpy()[..., :3]) for v in (vsrc, vcls))
            cp, mp = mwork / "in" / f"{wid}_canvas.png", mwork / "in" / f"{wid}_mask.png"
            regen = np.asarray(Image.open(mp).convert("L")) > 127
            mt = mm["tiles"][wid]
            chosen = mt["chosen"] if isinstance(mt["chosen"], int) else 0
            seeds = [mt["tries"][chosen]["seed"]] + [cfg["seed"] + wi["index"] * 100 + so for so in m["attempts"]]
            seeds = list(dict.fromkeys(seeds))[: len(m["attempts"])]
            cond = work / "cond" / f"{wid}.pt"
            tries, best, t_win = [], None, time.time()
            for ai, seed in enumerate(seeds):
                t = time.time()
                out = b5.fetch(cfg, s.run(lambda: b5.sample_graph(cfg, cond, b5.up(cfg, cp), b5.up(cfg, mp), seed, 1.0)))
                sec = round(time.time() - t, 1)
                Image.fromarray(out).save(work / "raw" / f"{wid}_a{ai}.png")
                dx, dy = b5.shift_px(Image.fromarray(inp), Image.fromarray(out))
                if wi["round"] == 0 and 2 <= max(abs(dx), abs(dy)) <= m["align_max_px"]:
                    out = b5.crop(out, int(dx), int(dy), n)
                c = b5.check(inp, out, wcls, regen, cfg)
                tries.append({"seed": seed, "seconds": sec, "shift": [dx, dy],
                              **{k: v for k, v in c.items() if not k.startswith("_")}})
                print(f"{name} {wid} a{ai}: {tries[-1]}", flush=True)
                if best is None or c["score"] < best[1]["score"]:
                    best = (out, c)
                if c["ok"]:
                    break
            out, c = best
            if not c["ok"] and c["_invented"].any():  # same blob fix as 05b
                fm = (b5.box(c["_invented"], m["fix_grow_px"]) > 0) & regen
                fp = b5.save_png(out, work / "raw" / f"{wid}_fixin.png")
                fmp = b5.save_png((fm * 255).astype(np.uint8), work / "raw" / f"{wid}_fixmask.png")
                seed = cfg["seed"] + wi["index"] * 100 + m["fix_seed"]
                out2 = b5.fetch(cfg, s.run(lambda: b5.sample_graph(cfg, work / "cond" / f"{wid}_dry.pt",
                                                                   b5.up(cfg, fp), b5.up(cfg, fmp), seed, 1.0)))
                c2 = b5.check(inp, out2, wcls, regen, cfg)
                tries.append({"attempt": "fix", **{k: v for k, v in c2.items() if not k.startswith("_")}})
                if c2["score"] < c["score"]:
                    out, c = out2, c2
            out, info = b5.fix_water(inp, out, wcls, regen, c["_invented"], cfg, replace_invented=not c["ok"])
            Image.fromarray(out).save(work / "tiles" / f"{wid}.png")
            rec.update(tries=tries, sample_s=round(time.time() - t_win, 1), ok=c["ok"], fix=info,
                       modal_s=sum(x["seconds"] for x in mt["tries"] if isinstance(x.get("seconds"), (int, float))))
            # seed-noise baseline: same window, other seed, raw (round-0 aligned like the real one)
            t = time.time()
            ns = seeds[0] + lt["noise_seed_offset"]
            o2 = b5.fetch(cfg, s.run(lambda: b5.sample_graph(cfg, cond, b5.up(cfg, cp), b5.up(cfg, mp), ns, 1.0)))
            dx, dy = b5.shift_px(Image.fromarray(inp), Image.fromarray(o2))
            if wi["round"] == 0 and 2 <= max(abs(dx), abs(dy)) <= m["align_max_px"]:
                o2 = b5.crop(o2, int(dx), int(dy), n)
            Image.fromarray(o2).save(work / "raw" / f"{wid}_noise.png")
            rec["noise_s"] = round(time.time() - t, 1)
            meta["mem"] = mon.result()
            (work / "meta.json").write_text(json.dumps(meta, indent=1), "utf-8")
    finally:
        mon.stop = True
        time.sleep(0.6)
        meta["mem"] = mon.result()
        meta["crashes"], meta["comfy_starts_s"] = s.crashes, s.starts
        s.close()
    meta["total_s"] = round(time.time() - t_all, 1)
    jobs = [x["seconds"] for w in meta["windows"].values() for x in w.get("tries", []) if "seconds" in x]
    jobs += [w["noise_s"] for w in meta["windows"].values() if "noise_s" in w]
    meta["sample_job_median_s"] = float(np.median(jobs)) if jobs else None
    meta["encode_median_s"] = float(np.median([w["encode_s"] for w in meta["windows"].values()]))
    (work / "meta.json").write_text(json.dumps(meta, indent=1), "utf-8")
    print(json.dumps({k: v for k, v in meta.items() if k != "windows"}, indent=1))
    return 0


# --- chain -----------------------------------------------------------------------------------------


def replay(cfg: dict[str, Any], q: str | None) -> np.ndarray:
    """centre AI mosaic as 05b built it; windows of local_test from the local run of quant q (None = all Modal)."""
    b5 = load05b()
    lt, m = cfg["local_test"], cfg["ai_map"]
    d, n, blend = lt["district"], m["window_px"], m["blend_px"]
    mos = path(cfg, "mosaic")
    src = tif_read(mos / f"{d}_{m['source_style']}.tif")
    cls = tif_read(mos / f"{d}_{m['class_style']}.tif")
    mwork = Path(m["workdir"]) / d
    wins = json.loads((mwork / "meta.json").read_text("utf-8"))["windows"]
    h, w = src.shape[:2]
    canvas, known = src.copy(), np.zeros((h, w), bool)
    origin = json.loads((mos / f"{d}_{m['source_style']}.json").read_text("utf-8"))["origin_px"]
    b5.place_bases(cfg, canvas, known, origin, b5.base_list(cfg, d), cfg["districts"][d].get("ai_base_seam_px", 0))
    local = set(lt["windows"].values()) if q else set()
    for wi in wins:
        if wi.get("base"):
            continue
        x0, y0 = wi["x0"], wi["y0"]
        k = known[y0:y0 + n, x0:x0 + n]
        regen = ~(b5.box(k, blend) >= 0.999) if k.any() else np.ones((n, n), bool)
        tdir = Path(lt["workdir"]) / q / "tiles" if wi["id"] in local else mwork / "tiles"
        b5.paste(canvas, known, wi, tif_read(tdir / f"{wi['id']}.png"), regen, blend)
    return b5.osm_water(canvas, cls, src, cfg)


def save_tif(cfg: dict[str, Any], a: np.ndarray, p: Path) -> None:
    h, w = a.shape[:2]
    t = cfg["stitch"]["tiff"]
    img = pyvips.Image.new_from_memory(np.ascontiguousarray(a).tobytes(), w, h, 3, "uchar").copy(interpretation="srgb")
    tmp = p.with_suffix(".tmp.tif")
    img.tiffsave(str(tmp), compression=t["compression"], tile=True, tile_width=t["tile_px"], tile_height=t["tile_px"],
                 bigtiff=True)
    tmp.replace(p)


def chain(cfg: dict[str, Any], q: str, force: bool) -> int:
    lt = cfg["local_test"]
    d, st = lt["district"], styles(cfg, q)
    mos = path(cfg, "mosaic")
    ai = mos / f"{d}_{st['AI']}.tif"
    if force or not ai.exists():
        t = time.time()
        canvas = replay(cfg, q)
        live = tif_read(mos / f"{d}_AI.tif")
        same = replay(cfg, None)  # sanity: all-Modal replay must equal the live AI mosaic
        print(f"replay check: all-Modal vs live AI mean |diff| {np.abs(same.astype(np.int16) - live).mean():.4f}, "
              f"hybrid px changed {(np.abs(canvas.astype(np.int16) - live).max(2) > 0).mean():.4f}")
        del same, live
        save_tif(cfg, canvas, ai)
        meta = json.loads((mos / f"{d}_AI.json").read_text("utf-8"))
        (mos / f"{d}_{st['AI']}.json").write_text(json.dumps({**meta, "style": st["AI"]}, indent=1), "utf-8")
        print(f"{ai.name} {time.time() - t:.0f} s", flush=True)
    py = sys.executable
    for args in (["05c_ai_recolour.py"], ["17_roads.py", "--v2"], ["17_roads.py", "--v5"]):
        t = time.time()
        r = subprocess.run([py, str(HERE / "qa_local_vs_modal.py"), "_run", "--quant", q, *args, "--district", d, "--lora"]
                           + (["--force"] if force else []), cwd=HERE)
        print(f"{args}: exit {r.returncode}, {time.time() - t:.0f} s", flush=True)
        if r.returncode:
            return r.returncode
    return 0


def run_patched(q: str, rest: list[str]) -> int:
    """Run a pipeline script with lora_train.redraw.styles = local_test.styles (its --lora rename hook)."""
    orig = common.load_config

    def patched() -> dict[str, Any]:
        c = orig()
        c["lora_train"]["redraw"]["styles"] = styles(c, q)
        return c

    common.load_config = patched
    script, sys.argv = rest[0], [rest[0], *rest[1:]]
    try:
        runpy.run_path(str(HERE / script), run_name="__main__")
    except SystemExit as e:
        return int(e.code or 0)
    return 0


# --- compare ---------------------------------------------------------------------------------------


def oklab(rgb: np.ndarray) -> np.ndarray:
    c = rgb.astype(np.float32) / 255
    c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    lms = c @ np.array([[0.4122214708, 0.2119034982, 0.0883024619], [0.5363325363, 0.6806995451, 0.2817188376],
                        [0.0514459929, 0.1073969566, 0.6299787005]], np.float32)
    lms = np.cbrt(lms)
    return lms @ np.array([[0.2104542553, 1.9779984951, 0.0259040371], [0.7936177850, -2.4285922050, 0.7827717662],
                           [-0.0040720468, 0.4505937099, -0.8086757660]], np.float32)


def sobel(a: np.ndarray) -> np.ndarray:
    g = a.astype(np.float32).mean(2)
    p = np.pad(g, 1, mode="edge")
    gx = (p[1:-1, 2:] - p[1:-1, :-2]) * 2 + p[:-2, 2:] - p[:-2, :-2] + p[2:, 2:] - p[2:, :-2]
    gy = (p[2:, 1:-1] - p[:-2, 1:-1]) * 2 + p[2:, :-2] - p[:-2, :-2] + p[2:, 2:] - p[:-2, 2:]
    return np.hypot(gx, gy)


def palette(a: np.ndarray, k: int, rng: np.random.Generator) -> np.ndarray:
    x = oklab(a.reshape(-1, 3)[rng.choice(a.shape[0] * a.shape[1], 20000, replace=False)])
    c = x[rng.choice(len(x), k, replace=False)]
    for _ in range(25):
        lab = ((x[:, None] - c[None]) ** 2).sum(2).argmin(1)
        c = np.array([x[lab == i].mean(0) if (lab == i).any() else c[i] for i in range(k)])
    w = np.bincount(lab, minlength=k) / len(lab)
    return c[np.argsort(-w)], np.sort(w)[::-1]


def metrics(a: np.ndarray, b: np.ndarray, lt: dict[str, Any]) -> dict[str, float]:
    bins = lt["hist_bins"]

    def hist(x: np.ndarray) -> np.ndarray:
        i = (x.reshape(-1, 3).astype(np.int32) * bins // 256)
        h = np.bincount((i[:, 0] * bins + i[:, 1]) * bins + i[:, 2], minlength=bins ** 3).astype(np.float64)
        return h / h.sum()

    ha, hb = hist(a), hist(b)
    la, lb = oklab(a).reshape(-1, 3).mean(0), oklab(b).reshape(-1, 3).mean(0)
    ea, eb = sobel(a), sobel(b)
    ta = np.quantile(ea, 1 - lt["edge_top_frac"])
    rng = np.random.default_rng(0)
    pa, _ = palette(a, lt["palette_k"], rng)
    pb, _ = palette(b, lt["palette_k"], rng)
    pd = np.sqrt(((pa[:, None] - pb[None]) ** 2).sum(2))
    thr = 60.0  # fixed Sobel magnitude: share of "line" px
    return {"hist_bhatt": round(float(-np.log(np.sqrt(ha * hb).sum() + 1e-12)), 3),
            "dL": round(float(lb[0] - la[0]), 3), "da": round(float(lb[1] - la[1]), 4), "db": round(float(lb[2] - la[2]), 4),
            "edge_a": round(float((ea > thr).mean()), 3), "edge_b": round(float((eb > thr).mean()), 3),
            "edge_match": round(float(((eb > np.quantile(eb, 1 - lt["edge_top_frac"]))[ea > ta]).mean()), 3),
            "palette_dE": round(float((pd.min(1).mean() + pd.min(0).mean()) / 2), 3),
            "mean_abs": round(float(np.abs(a.astype(np.int16) - b).mean()), 1)}


def compare(cfg: dict[str, Any], q: str) -> int:
    lt, m = cfg["local_test"], cfg["ai_map"]
    d, n, pad = lt["district"], m["window_px"], lt["pad_px"]
    st = styles(cfg, q)
    mos = path(cfg, "mosaic")
    out = ROOT / lt["out"]
    img_dir = out / q
    img_dir.mkdir(parents=True, exist_ok=True)
    mwork, lwork = Path(m["workdir"]) / d, Path(lt["workdir"]) / q
    wins = {w["id"]: w for w in json.loads((mwork / "meta.json").read_text("utf-8"))["windows"]}
    lmeta = json.loads((lwork / "meta.json").read_text("utf-8"))
    fin = lt["final"]
    vm, vl = (pyvips.Image.new_from_file(str(mos / f"{d}_{s}.tif")) for s in (fin, st[fin]))
    vz = pyvips.Image.new_from_file(str(mos / f"{d}_{m['source_style']}.tif"))
    W, H = vm.width, vm.height

    def cut(v: pyvips.Image, x: int, y: int, w: int, h: int) -> np.ndarray:
        return v.crop(x, y, w, h).numpy()[..., :3]

    rows, sheet_rows = [], []
    for name, wid in lt["windows"].items():
        wi = wins[wid]
        x0, y0 = max(0, wi["x0"] - pad), max(0, wi["y0"] - pad)
        x1, y1 = min(W, wi["x0"] + n + pad), min(H, wi["y0"] + n + pad)
        cm, cl = cut(vm, x0, y0, x1 - x0, y1 - y0), cut(vl, x0, y0, x1 - x0, y1 - y0)
        cz = cut(vz, x0, y0, x1 - x0, y1 - y0)
        for tag, a in (("modal", cm), ("local", cl), ("z4b", cz)):
            Image.fromarray(a).save(img_dir / f"{name}_{tag}.png")
        rm = tif_read(mwork / "tiles" / f"{wid}.png")
        rl = tif_read(lwork / "tiles" / f"{wid}.png")
        rn = tif_read(lwork / "raw" / f"{wid}_noise.png")
        for tag, a in (("raw_modal", rm), ("raw_local", rl), ("raw_noise", rn)):
            Image.fromarray(a).save(img_dir / f"{name}_{tag}.png")
        wx, wy = wi["x0"] - x0, wi["y0"] - y0
        core_m, core_l = cm[wy:wy + n, wx:wx + n], cl[wy:wy + n, wx:wx + n]
        lw = lmeta["windows"][name]
        rows.append({"name": name, "id": wid, "round": wi["round"], "box": [wx, wy, n], "size": [x1 - x0, y1 - y0],
                     "final": metrics(core_m, core_l, lt), "raw": metrics(rm, rl, lt), "noise": metrics(rl, rn, lt),
                     "local_s": round(lw["encode_s"] + lw["sample_s"], 1), "tries": len(lw["tries"]), "ok": lw["ok"]})
        print(name, rows[-1]["final"], "| noise", rows[-1]["noise"], flush=True)
        sheet_rows.append((name, wid, wi["round"], cz, cm, cl, (wx, wy)))

    # batch border strip: wide strip through each border window, hybrid final = Modal | PC | Modal
    strips = []
    for name in lt["border"]:
        wi = wins[lt["windows"][name]]
        sw, sh = n + 2 * lt["strip_side_px"], lt["strip_h_px"]
        x0 = min(max(0, wi["x0"] - lt["strip_side_px"]), W - sw)
        y0 = min(max(0, wi["y0"] + n // 2 - sh // 2), H - sh)
        for tag, v in (("modal", vm), ("local", vl)):
            Image.fromarray(cut(v, x0, y0, sw, sh)).save(img_dir / f"{name}_strip_{tag}.png")
        strips.append({"name": name, "id": lt["windows"][name], "box": [wi["x0"] - x0, wi["y0"] - y0, n, n]})

    # default zoom: whole centre fitted to home_px (the viewer's home view), live vs hybrid
    k = lt["home_px"] / W
    for tag, v in (("modal", vm), ("local", vl)):
        Image.fromarray(v.resize(k, kernel="lanczos3").numpy()[..., :3]).save(img_dir / f"home_{tag}.png")
    boxes = {name: [round(wins[wid]["x0"] * k), round(wins[wid]["y0"] * k), round(n * k)] for name, wid in lt["windows"].items()}

    # sheet: per window Z4b | Modal | local (window outlined), 1:2 scale
    cw = 560
    sheet = Image.new("RGB", (cw * 3 + 40, len(sheet_rows) * (cw + 30) + 30), (24, 24, 24))
    dr = ImageDraw.Draw(sheet)
    dr.text((10, 8), f"#24 local {q} ({lmeta['quant']}) vs Modal fp8 - final {fin}. columns: Z4b | Modal | local", fill=(255, 255, 255))
    for i, (name, wid, rnd, cz, cm, cl, (wx, wy)) in enumerate(sheet_rows):
        y = 30 + i * (cw + 30)
        dr.text((10, y), f"{name} {wid} round {rnd}", fill=(255, 220, 120))
        for j, a in enumerate((cz, cm, cl)):
            s = cw / max(a.shape[:2])
            im = Image.fromarray(a).resize((round(a.shape[1] * s), round(a.shape[0] * s)), Image.LANCZOS)
            ImageDraw.Draw(im).rectangle([wx * s, wy * s, (wx + n) * s, (wy + n) * s], outline=(255, 0, 255))
            sheet.paste(im, (10 + j * (cw + 10), y + 18))
    sheet.save(out / f"sheet_{q}.png")
    data = {"quant": q, "file": lmeta["quant"], "final": fin, "home_k": k, "home_boxes": boxes, "windows": rows,
            "border": lt["border"], "strips": strips, "timing": {k2: lmeta.get(k2) for k2 in ("comfy_start_s", "encode_median_s",
                                                                           "sample_job_median_s", "total_s", "crashes", "mem")}}
    (out / f"data_{q}.json").write_text(json.dumps(data, indent=1), "utf-8")
    page = (HERE / "qa_local_vs_modal.html").read_text("utf-8")
    vp = out / "verdict.html"  # written by hand after looking (owner page top box)
    if vp.exists():
        page = page.replace("<!--VERDICT-->", vp.read_text("utf-8"))
    (out / "index.html").write_text(page, "utf-8")
    print(out / f"sheet_{q}.png")
    return 0


def clean(cfg: dict[str, Any], q: str) -> int:
    mos = path(cfg, "mosaic")
    for s in styles(cfg, q).values():
        for ext in (".tif", ".json"):
            p = mos / f"{cfg['local_test']['district']}_{s}{ext}"
            if p.exists():
                p.unlink()
                print("deleted", p)
    return 0


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "_run":
        return run_patched(sys.argv[3], sys.argv[4:])
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("step", choices=["draw", "chain", "compare", "clean"])
    ap.add_argument("--quant", default="Q3")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    cfg = common.load_config()
    return {"draw": lambda: draw(cfg, a.quant), "chain": lambda: chain(cfg, a.quant, a.force),
            "compare": lambda: compare(cfg, a.quant), "clean": lambda: clean(cfg, a.quant)}[a.step]()


if __name__ == "__main__":
    sys.exit(main())
