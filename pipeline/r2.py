"""Cloudflare R2 + public tile host helpers (CI/CD, DECISIONS T40), used by 08_deploy, ci_check, r2_cleanup.

R2 is reached through the Cloudflare REST API with an API token (no wrangler, no S3 keys): env CLOUDFLARE_API_TOKEN +
CLOUDFLARE_ACCOUNT_ID, or the file .secrets/cloudflare.env (never printed). Uploads are paced (config deploy.r2_api_rps:
the API allows 1200 requests / 5 min per user) and retried on 429 / 5xx.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterator

from common import ROOT, data_root

UA = "tf-deploy"
API = "https://api.cloudflare.com/client/v4"


def cf_env() -> dict[str, str]:
    """CLOUDFLARE_API_TOKEN + CLOUDFLARE_ACCOUNT_ID from env, else from .secrets/cloudflare.env (this checkout or the
    data checkout). Missing -> SystemExit with the owner step."""
    out = {k: os.environ[k] for k in ("CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID") if os.environ.get(k)}
    for f in (ROOT / ".secrets" / "cloudflare.env", data_root() / ".secrets" / "cloudflare.env"):
        if len(out) == 2 or not f.exists():
            continue
        for line in f.read_text(encoding="utf-8").splitlines():
            k, _, v = line.strip().partition("=")
            if k in ("CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID") and k not in out:
                out[k] = v.strip().strip('"').strip("'")
    if len(out) < 2:
        raise SystemExit("no Cloudflare credentials: set CLOUDFLARE_API_TOKEN + CLOUDFLARE_ACCOUNT_ID or .secrets/cloudflare.env")
    return out


def head_ok(url: str, timeout: float = 20) -> bool:
    """Public URL answers 200 to HEAD (retried once on network errors)."""
    for i in range(2):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, method="HEAD", headers={"User-Agent": UA}), timeout=timeout) as r:
                return r.status == 200
        except urllib.error.HTTPError as e:
            if e.code < 500:
                return False
        except (urllib.error.URLError, TimeoutError, OSError):
            pass
        time.sleep(2 * (i + 1))
    return False


class R2:
    def __init__(self, cfg: dict[str, Any]) -> None:
        dep = cfg["deploy"]
        env = cf_env()
        self.tok = env["CLOUDFLARE_API_TOKEN"]
        self.url = f"{API}/accounts/{env['CLOUDFLARE_ACCOUNT_ID']}/r2/buckets/{dep['r2_bucket']}"
        self.gap, self.retries = 1.0 / dep["r2_api_rps"], dep["r2_retries"]
        self.lock, self.next_t = threading.Lock(), 0.0

    def _pace(self) -> None:
        with self.lock:
            now = time.monotonic()
            wait, self.next_t = self.next_t - now, max(now, self.next_t) + self.gap
        if wait > 0:
            time.sleep(wait)

    def req(self, method: str, url: str, data: bytes | None = None, headers: dict[str, str] | None = None) -> Any:
        h = {"Authorization": f"Bearer {self.tok}", "User-Agent": UA, **(headers or {})}
        delay = 2.0
        for i in range(self.retries):
            self._pace()
            try:
                with urllib.request.urlopen(urllib.request.Request(url, data=data, method=method, headers=h), timeout=120) as r:
                    body = r.read()
                return json.loads(body) if body[:1] == b"{" else body
            except urllib.error.HTTPError as e:
                if e.code != 429 and e.code < 500 or i == self.retries - 1:
                    raise SystemExit(f"R2 {method} {url.split('/r2/')[-1]}: HTTP {e.code} {e.read()[:300]!r}")
                ra = e.headers.get("Retry-After")
                time.sleep(float(ra) if ra and ra.isdigit() else delay)
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                if i == self.retries - 1:
                    raise SystemExit(f"R2 {method}: {e}")
                time.sleep(delay)
            delay *= 2
        raise SystemExit("unreachable")

    def obj(self, key: str) -> str:
        return f"{self.url}/objects/{urllib.parse.quote(key, safe='/')}"

    def put(self, key: str, data: bytes, ctype: str, cache: str) -> None:
        self.req("PUT", self.obj(key), data, {"Content-Type": ctype, "Cache-Control": cache})

    def delete(self, key: str) -> None:
        self.req("DELETE", self.obj(key))

    def _list(self, **q: str) -> Iterator[dict[str, Any]]:
        cursor = ""
        while True:
            qs = urllib.parse.urlencode({**q, "per_page": "1000", **({"cursor": cursor} if cursor else {})})
            d = self.req("GET", f"{self.url}/objects?{qs}")
            yield d
            info = d.get("result_info") or {}
            cursor = info.get("cursor") or ""
            if not info.get("is_truncated") or not cursor:
                return

    def top_folders(self) -> list[str]:
        """Top-level 'folders' (key prefixes up to the first /), without the slash."""
        return sorted({p.rstrip("/") for d in self._list(delimiter="/") for p in (d.get("result_info") or {}).get("delimited", [])})

    def objects(self, prefix: str) -> dict[str, int]:
        """key -> size of every object under prefix."""
        return {o["key"]: int(o.get("size", 0)) for d in self._list(prefix=prefix) for o in d.get("result") or []}

    def set_cors(self, origins: list[str]) -> None:
        body = {"rules": [{"allowed": {"origins": origins, "methods": ["GET", "HEAD"]}, "maxAgeSeconds": 86400}]}
        self.req("PUT", f"{self.url}/cors", json.dumps(body).encode(), {"Content-Type": "application/json"})


def load_manifest(f: Path) -> dict[str, Any]:
    m = json.loads(f.read_text(encoding="utf-8"))
    if m.get("format") != 1:
        raise SystemExit(f"{f.name}: unknown manifest format {m.get('format')}")
    return m
