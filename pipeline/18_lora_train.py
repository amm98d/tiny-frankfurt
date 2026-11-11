"""#16: train the style LoRA (Z4b 05b input -> AIC3) with ostris ai-toolkit on a Modal GPU (config lora_train).

Steps (each skipped when done, --force redoes):
  1. dataset: out/lora/pairs_<lora.set>/ pairs with decision in lora_train.decisions -> data/lora/<out_dir>/
     target/pNNN.png + pNNN.txt (caption) and control/pNNN.png (input). Same file names = one pair.
  2. cost estimate from lora_train.rates_usd_h + est; refuses when the worst case (hard timeout) > max_usd.
  3. Modal (ephemeral app, pipeline/lora_modal.py): base model -> volume (CPU), dataset upload, train on the GPU.
  4. final LoRA (or the last checkpoint after a soft stop) -> out/lora/<out_dir>/<name>.safetensors + train.json,
     and into the ComfyUI weights volume (ai_redraw.modal.volume, loras/) for 05b_ai_redraw.py --lora --modal.
Run: 18_lora_train.py --district test (district unused). --estimate: only steps 1 + 2.  --cleanup: delete the base model + data from the training volume (storage costs).
Needs MODAL_TOKEN_* env vars. Never commits weights (out/, data/ are gitignored).
"""
from __future__ import annotations

import json
import shutil
import sys
import time
from typing import Any

import yaml

from common import ROOT, base_args, load_config


def prepare(cfg: dict[str, Any], force: bool) -> tuple[Any, int]:
    t, lc = cfg["lora_train"], cfg["lora"]
    src = ROOT / "out" / "lora" / f"pairs_{lc['set']}"
    dst = ROOT / "data" / "lora" / t["out_dir"]
    pairs = [p for p in json.loads((src / "pairs.json").read_text("utf-8"))["pairs"] if p["decision"] in t["decisions"]]
    if force and dst.exists():
        shutil.rmtree(dst)
    for sub in ("target", "control"):
        (dst / sub).mkdir(parents=True, exist_ok=True)
    for p in pairs:
        stem = f"p{p['n']:03d}"
        for a, b in ((src / p["target"], dst / "target" / f"{stem}.png"), (src / p["input"], dst / "control" / f"{stem}.png")):
            if not b.exists():
                shutil.copyfile(a, b)
        cap = dst / "target" / f"{stem}.txt"
        if not cap.exists():
            cap.write_text((src / p["caption_file"]).read_text("utf-8").strip(), "utf-8")
    print(f"dataset: {len(pairs)} pairs in {dst} (dropped: {[p['n'] for p in json.loads((src / 'pairs.json').read_text('utf-8'))['pairs'] if p['decision'] not in t['decisions']]})")
    return dst, len(pairs)


def estimate(t: dict[str, Any]) -> dict[str, float]:
    r = t["rates_usd_h"]
    per_s = (r[t["gpu"]] + t["cpu"] * r["cpu_core"] + t["memory_mb"] / 1024 * r["mem_gib"]) / 3600
    plan_s = t["est"]["overhead_s"] + t["steps"] * t["est"]["s_per_step"]
    return {"usd_per_h": round(per_s * 3600, 2), "plan_s": plan_s, "plan_usd": round(plan_s * per_s, 2),
            "soft_stop_usd": round(min(plan_s, t["train_budget_s"]) * per_s, 2),
            "worst_usd": round(t["train_timeout_s"] * per_s, 2)}


def job_yaml(t: dict[str, Any], base_dir: str) -> str:
    job = {"job": "extension", "config": {"name": t["name"], "process": [{
        "type": "diffusion_trainer", "training_folder": "/vol/output", "device": "cuda:0",
        "network": {"type": "lora", "linear": t["rank"], "linear_alpha": t["alpha"]},
        "save": {"dtype": "float16", "save_every": t["save_every"], "max_step_saves_to_keep": t["keep_saves"]},
        "datasets": [{"folder_path": f"/vol/data/{t['out_dir']}/target", "control_path": f"/vol/data/{t['out_dir']}/control",
                      "caption_ext": "txt", "caption_dropout_rate": t["caption_dropout"], "resolution": t["resolution"],
                      "cache_latents_to_disk": True}],
        "train": {"batch_size": t["batch_size"], "cache_text_embeddings": True, "steps": t["steps"],
                  "gradient_accumulation": 1, "timestep_type": t["timestep_type"], "train_unet": True,
                  "train_text_encoder": False, "gradient_checkpointing": True, "noise_scheduler": "flowmatch",
                  "optimizer": t["optimizer"], "lr": t["lr"], "dtype": "bf16", "disable_sampling": True},
        "model": {"name_or_path": base_dir, "arch": "qwen_image_edit_plus", "quantize": False,
                  "quantize_te": True, "qtype_te": t["quantize_te"], "low_vram": False},
    }]}, "meta": {"name": "[name]", "version": "1.0"}}
    return yaml.safe_dump(job, sort_keys=False)


def ls(vol: Any, d: str) -> list[str]:
    try:
        return [f.path.split("/")[-1] for f in vol.listdir(d)]
    except Exception:  # noqa: BLE001  (folder not there yet)
        return []


def pick(files: list[str], name: str) -> str | None:
    if f"{name}.safetensors" in files:
        return f"{name}.safetensors"
    steps = sorted(f for f in files if f.startswith(f"{name}_") and f.endswith(".safetensors"))
    return steps[-1] if steps else None


def main() -> int:
    ap = base_args(__doc__.splitlines()[0])
    ap.add_argument("--estimate", action="store_true", help="dataset + cost estimate only, no Modal")
    ap.add_argument("--cleanup", action="store_true", help="delete base model + data from the training volume")
    args = ap.parse_args()
    cfg = load_config()
    t = cfg["lora_train"]
    out = ROOT / "out" / "lora" / t["out_dir"]
    final = out / f"{t['name']}.safetensors"
    import modal

    if args.cleanup:
        v = modal.Volume.from_name(t["volume"])
        for p in ("base", "data", "hf"):
            try:
                v.remove_file(p, recursive=True)
                print("removed", p)
            except Exception as e:  # noqa: BLE001  (not there)
                print("skip", p, type(e).__name__)
        return 0
    data, n = prepare(cfg, args.force)
    e = estimate(t)
    print(f"estimate: {t['gpu']} ${e['usd_per_h']}/h, plan {e['plan_s']:.0f} s = ${e['plan_usd']}, "
          f"soft stop <= ${e['soft_stop_usd']}, hard timeout <= ${e['worst_usd']} (max_usd {t['max_usd']})")
    if args.estimate:
        return 0
    if e["worst_usd"] > t["max_usd"]:
        print("worst case over max_usd: not started")
        return 1
    if final.exists() and not args.force:
        print(f"skip training ({final} exists)")
    else:
        from lora_modal import BASE_DIR, app, download, train, vol
        with modal.enable_output(), app.run():
            print("download:", download.remote(), flush=True)
            if args.force or not pick(ls(vol, f"output/{t['name']}"), t["name"]):
                with vol.batch_upload(force=True) as b:
                    b.put_directory(str(data), f"/data/{t['out_dir']}")
                t0 = time.time()
                res = train.remote(job_yaml(t, BASE_DIR), t["train_budget_s"])
                res["wall_s"] = round(time.time() - t0, 1)
                print(res["log_tail"][-3000:])
            else:
                res = {"note": "found on volume, not retrained"}
            names = ls(vol, f"output/{t['name']}")
            got = pick(names, t["name"])
            if not got:
                print("no LoRA file on the volume:", names)
                (out / "train_fail.json").parent.mkdir(parents=True, exist_ok=True)
                (out / "train_fail.json").write_text(json.dumps(res, indent=1), "utf-8")
                return 1
            out.mkdir(parents=True, exist_ok=True)
            with open(final, "wb") as f:
                for chunk in vol.read_file(f"output/{t['name']}/{got}"):
                    f.write(chunk)
            res.update(file=got, pairs=n, estimate=e, settings={k: t[k] for k in (
                "gpu", "rank", "alpha", "lr", "steps", "resolution", "batch_size", "optimizer", "timestep_type")})
            (out / "train.json").write_text(json.dumps(res, indent=1), "utf-8")
            print(f"{final}: from {got}")
    wv = modal.Volume.from_name(cfg["ai_redraw"]["modal"]["volume"])
    with wv.batch_upload(force=True) as b:
        b.put_file(str(final), f"/loras/{final.name}")
    print(f"installed {final.name} in volume {cfg['ai_redraw']['modal']['volume']}/loras")
    return 0


if __name__ == "__main__":
    sys.exit(main())
