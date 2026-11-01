"""Fetch Hessen LoD2 (CityGML) + DOP20 (JPEG) for the given squares, + Frankfurt tree cadastre.

See docs/DATA_SOURCES.md. Output:
Area = union of the squares' scene extents (common.render_frame).
  data/raw/lod2/<name>.gml        city-part GMLs that touch the area
  data/raw/lod2/index.json        cached GML envelopes (so each ZIP is inspected once)
  data/raw/dop20/<tile>.jpg/.jgw  1 km orthophoto tiles that touch the area
  data/raw/trees/<file>.csv       Baumkataster, whole city (one 17 MB CSV, T32; cut to squares in 02)
"""
from __future__ import annotations

import io
import json
import math
import re
import sys
import urllib.parse
import zipfile
from pathlib import Path
from typing import Any

import requests

from common import Bbox, base_args, intersects, load_config, path, render_frame, resolve_squares, union_bbox

ENVELOPE_RE = re.compile(
    rb"<gml:lowerCorner[^>]*>\s*([\d.]+)\s+([\d.]+).*?<gml:upperCorner[^>]*>\s*([\d.]+)\s+([\d.]+)", re.S
)


class RemoteFile(io.RawIOBase):
    """Seekable read-only file over HTTP range requests, with a block cache."""

    def __init__(self, session: requests.Session, url: str, block: int, timeout: float) -> None:
        self.s, self.url, self.block, self.timeout = session, url, block, timeout
        self.pos = 0
        self.cache: dict[int, bytes] = {}
        r = session.get(url, headers={"Range": "bytes=0-0"}, timeout=timeout)
        r.raise_for_status()
        if r.status_code != 206:
            raise RuntimeError(f"server ignores Range for {url}")
        self.size = int(r.headers["Content-Range"].split("/")[1])

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = 0) -> int:
        self.pos = {0: offset, 1: self.pos + offset, 2: self.size + offset}[whence]
        return self.pos

    def _block(self, i: int) -> bytes:
        if i not in self.cache:
            start = i * self.block
            end = min(start + self.block, self.size) - 1
            r = self.s.get(self.url, headers={"Range": f"bytes={start}-{end}"}, timeout=self.timeout)
            r.raise_for_status()
            self.cache[i] = r.content
        return self.cache[i]

    def read(self, n: int = -1) -> bytes:
        end = self.size if n is None or n < 0 else min(self.pos + n, self.size)
        out = bytearray()
        while self.pos < end:
            blk = self._block(self.pos // self.block)
            off = self.pos % self.block
            chunk = blk[off : off + end - self.pos]
            out += chunk
            self.pos += len(chunk)
        return bytes(out)


def list_folder(session: requests.Session, fc: dict[str, Any], folder: str) -> list[dict[str, Any]]:
    """All single-file downloads in a downloadcenter folder (fresh, dated URLs)."""
    items: list[dict[str, Any]] = []
    page = 1  # pages are 1-based; page 0 repeats page 1
    while True:
        r = session.get(fc["api_url"], params={"path": folder, "page": page}, timeout=fc["timeout_s"])
        r.raise_for_status()
        sr = json.loads(r.content.decode("utf-8"))["searchresult"]  # UTF-8, but no charset header
        items += sr["downloads"]
        page += 1
        if not sr["downloads"] or len(items) >= sr["paging"]["total"]:
            return items


def file_url(fc: dict[str, Any], item: dict[str, Any]) -> str:
    return fc["file_host"] + urllib.parse.quote(item["downloadLink"]["uri"], encoding="utf-8")


def remote_zip(session: requests.Session, fc: dict[str, Any], item: dict[str, Any]) -> zipfile.ZipFile:
    return zipfile.ZipFile(RemoteFile(session, file_url(fc, item), fc["range_block_bytes"], fc["timeout_s"]))


def gml_envelope(zf: zipfile.ZipFile, member: str, nbytes: int) -> Bbox:
    with zf.open(member) as f:
        head = f.read(nbytes)
    m = ENVELOPE_RE.search(head)
    if not m:
        raise RuntimeError(f"no boundedBy envelope in first {nbytes} bytes of {member}")
    x0, y0, x1, y1 = (float(v) for v in m.groups())
    return (x0, y0, x1, y1)


def fetch_lod2(session: requests.Session, cfg: dict[str, Any], area: Bbox, force: bool) -> None:
    fc = cfg["fetch"]
    out = path(cfg, "raw") / "lod2"
    out.mkdir(parents=True, exist_ok=True)
    index_path = out / "index.json"
    index: dict[str, Any] = json.loads(index_path.read_text("utf-8")) if index_path.exists() else {}

    for item in list_folder(session, fc, fc["lod2_folder"]):
        name, date = item["name"], item["creationDate"]
        entry = index.get(name)
        if force or not entry or entry["date"] != date:
            print(f"  inspect {name}")
            with remote_zip(session, fc, item) as zf:
                member = next(n for n in zf.namelist() if n.lower().endswith(".gml"))
                entry = {"date": date, "member": member, "bbox": gml_envelope(zf, member, fc["gml_header_bytes"])}
            index[name] = entry
            index_path.write_text(json.dumps(index, indent=1, ensure_ascii=False), "utf-8")

        if not intersects(tuple(entry["bbox"]), area):
            continue
        dest = out / f"{name}.gml"
        if dest.exists() and not force:
            print(f"  skip {dest.name} (exists)")
            continue
        print(f"  download {name} ({item['fileSize']})")
        r = session.get(file_url(fc, item), timeout=fc["timeout_s"])
        r.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            tmp = dest.with_suffix(".part")
            tmp.write_bytes(zf.read(entry["member"]))
            tmp.replace(dest)


def fetch_dop20(session: requests.Session, cfg: dict[str, Any], area: Bbox, force: bool) -> None:
    fc = cfg["fetch"]
    out = path(cfg, "raw") / "dop20"
    out.mkdir(parents=True, exist_ok=True)
    t = fc["dop20_tile_m"]
    names = [
        fc["dop20_name"].format(xkm=x * t // 1000, ykm=y * t // 1000)
        for x in range(math.floor(area[0] / t), math.ceil(area[2] / t))
        for y in range(math.floor(area[1] / t), math.ceil(area[3] / t))
    ]
    todo = [n for n in names if force or not (out / f"{n}.jpg").exists()]
    for n in sorted(set(names) - set(todo)):
        print(f"  skip {n} (exists)")
    if not todo:
        return

    item = next(i for i in list_folder(session, fc, fc["dop20_folder"]) if i["fileExtension"].upper() == "ZIP")
    with remote_zip(session, fc, item) as zf:
        members = {Path(m).name: m for m in zf.namelist()}
        for n in todo:
            for ext in (".jgw", ".jpg"):  # jpg last: its presence marks the tile done
                key = n + ext
                if key not in members:
                    print(f"  WARN {key} not in DOP20 ZIP (outside Frankfurt?)")
                    break
                print(f"  extract {key}")
                tmp = out / f"{key}.part"
                tmp.write_bytes(zf.read(members[key]))
                tmp.replace(out / key)


def fetch_trees(session: requests.Session, cfg: dict[str, Any], force: bool) -> None:
    """Frankfurt Baumkataster CSV (whole city, small). Checks the header so a changed format fails loudly."""
    tc = cfg["trees"]["cadastre"]
    out = path(cfg, "raw") / "trees"
    out.mkdir(parents=True, exist_ok=True)
    dest = out / tc["file"]
    if dest.exists() and not force:
        print(f"  skip {dest.name} (exists)")
        return
    print(f"  download {tc['url']}")
    r = session.get(tc["url"], timeout=cfg["fetch"]["timeout_s"])
    r.raise_for_status()
    header = r.content.split(b"\n", 1)[0].decode("utf-8-sig").strip().split(tc["delimiter"])
    need = [tc["columns"][k] for k in ("x", "y", "crown_m", "height_m")]
    if any(c not in header for c in need):
        raise RuntimeError(f"tree CSV header changed: {header}")
    tmp = dest.with_suffix(".part")
    tmp.write_bytes(r.content)
    tmp.replace(dest)


def main() -> int:
    args = base_args(__doc__.splitlines()[0]).parse_args()
    cfg = load_config()
    squares = resolve_squares(cfg, args)
    area = union_bbox([render_frame(cfg, s)["ground_extent"] for s in squares])
    print(f"squares: {', '.join(squares)}")
    print(f"area: {[round(v) for v in area]}")
    with requests.Session() as session:
        print("LoD2:")
        fetch_lod2(session, cfg, area, args.force)
        print("DOP20:")
        fetch_dop20(session, cfg, area, args.force)
        if cfg["trees"]["cadastre"]["enabled"]:
            print("Trees:")
            fetch_trees(session, cfg, args.force)
    print("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
