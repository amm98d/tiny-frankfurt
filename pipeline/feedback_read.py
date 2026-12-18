"""Read / delete messages from the feedback box (Workers KV namespace of wrangler.toml, binding FEEDBACK).

  python feedback_read.py                 newest first (all)
  python feedback_read.py --limit 20      newest 20
  python feedback_read.py --json          raw records (key + fields)
  python feedback_read.py --delete m:...  delete these keys
  python feedback_read.py --delete-name TEST   delete every message whose name is exactly TEST (test runs)

Token: env CLOUDFLARE_FEEDBACK_TOKEN (Workers KV read/edit), else .secrets/cloudflare_feedback.env of this checkout or
of TF_DATA_ROOT. Account: env CLOUDFLARE_ACCOUNT_ID, else config deploy.cf_account_id / .secrets/cloudflare.env.
Rate-limit counters (keys rl:...) are skipped; they expire on their own within the hour.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tomllib
from pathlib import Path
from typing import Any

import requests

from common import ROOT, data_root

API = "https://api.cloudflare.com/client/v4"


def secret(name: str, files: list[str]) -> str:
    if os.environ.get(name):
        return os.environ[name]
    for base in dict.fromkeys((ROOT, data_root())):
        for fn in files:
            f = base / ".secrets" / fn
            if not f.exists():
                continue
            for line in f.read_text(encoding="utf-8-sig").splitlines():
                k, _, v = line.strip().partition("=")
                if k.strip() == name:
                    return v.strip().strip('"').strip("'")
    raise SystemExit(f"{name} missing: set it or put it in .secrets/{files[0]}")


def kv_base() -> str:
    acc = secret("CLOUDFLARE_ACCOUNT_ID", ["cloudflare_feedback.env", "cloudflare.env"])
    w = tomllib.loads((ROOT / "wrangler.toml").read_text(encoding="utf-8"))
    ns = next(n["id"] for n in w["kv_namespaces"] if n["binding"] == "FEEDBACK")
    return f"{API}/accounts/{acc}/storage/kv/namespaces/{ns}"


def keys(s: requests.Session, base: str, limit: int | None) -> list[str]:
    out: list[str] = []
    cursor = ""
    while True:
        r = s.get(f"{base}/keys", params={"prefix": "m:", "limit": 1000, **({"cursor": cursor} if cursor else {})}, timeout=30)
        r.raise_for_status()
        j = r.json()
        out += [k["name"] for k in j["result"]]
        cursor = (j.get("result_info") or {}).get("cursor") or ""
        if not cursor or (limit and len(out) >= limit):
            return sorted(out)[:limit] if limit else sorted(out)   # key counts down from a far-future time = newest first


def get(s: requests.Session, base: str, k: str) -> dict[str, Any]:
    r = s.get(f"{base}/values/{requests.utils.quote(k, safe='')}", timeout=30)
    r.raise_for_status()
    return {"key": k, **json.loads(r.content.decode("utf-8"))}


def delete(s: requests.Session, base: str, ks: list[str]) -> None:
    for i in range(0, len(ks), 1000):
        r = s.post(f"{base}/bulk/delete", json=ks[i:i + 1000], timeout=30)
        r.raise_for_status()
    print(f"deleted {len(ks)}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--delete", nargs="+", metavar="KEY")
    ap.add_argument("--delete-name", metavar="NAME")
    a = ap.parse_args()
    s = requests.Session()
    s.headers["Authorization"] = "Bearer " + secret("CLOUDFLARE_FEEDBACK_TOKEN", ["cloudflare_feedback.env"])
    base = kv_base()
    if a.delete:
        delete(s, base, a.delete)
        return 0
    recs = [get(s, base, k) for k in keys(s, base, None if a.delete_name else a.limit)]
    if a.delete_name is not None:
        ks = [r["key"] for r in recs if r.get("name") == a.delete_name]
        if ks:
            delete(s, base, ks)
        else:
            print("nothing to delete")
        return 0
    if a.json:
        print(json.dumps(recs, ensure_ascii=False, indent=1))
        return 0
    if not recs:
        print("no messages")
    for r in recs:
        print(f"--- {r['time']}  {r.get('name') or '(no name)'}  [{r.get('lang')}, {r.get('ua')}, {r.get('host')}]"
              f"{'  ?at=' + r['at'] if r.get('at') else ''}\n    key {r['key']}")
        print("    " + r["message"].replace("\n", "\n    "))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
