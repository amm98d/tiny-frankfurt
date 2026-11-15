"""Blender side of 03_render: build one square's scene and render its passes.

Run: blender -b --factory-startup -P render_square.py -- <job.json>
job.json (written by 03_render.py) holds the scene dir, output path, camera frame and render settings.
Output is a multi-part EXR (albedo, sun light, normal, depth, surface class AOV, T33 facade AOVs; T37 rooftop boxes: AOV 'ro'; T39 street objects: AOV 'so'; T56 building id: AOVs 'bh','bl'); the pixel-art look is
made from it in pipeline/shader_style.py, so shading stays deterministic and tunable without Blender.
"""
from __future__ import annotations

import json
import math
import sys
import zlib
from pathlib import Path

import bpy
import numpy as np
import OpenImageIO as oiio

# Surface class per material, written to the AOV pass "mat" and read back by shader_style.py.
# (EEVEE has no material-index pass, so an AOV carries it.)
MAT_INDEX = {"ground": 1, "roof": 2, "wall": 3, "tree": 4}
# T37: rooftop objects write mat = roof (anti-aliased edges vs the roof stay roof, never blend into wall/tree
# values) + AOV "ro" = 1; shader_style makes them class 5 (roofobj).
RO_AOV = "ro"
SO_AOV = "so"  # T39 street objects (cars, shelters, parasols, boats, columns): mat = ground + so = 1 -> class street
MAT_AOV = "mat"
FAC_AOVS = ("fh", "ft", "fk", "fs")  # T33: building height m, tower glass index + 1; T38: style index + 1, seed (walls only)
# T56: building id per wall/roof pixel = bh * 1024 + bl (two AOVs: EEVEE AOVs are half floats, exact only to 2048);
# 0 = no building. id -> building gid list in <output>_bid.json (index = id). Only adds passes, nothing else changes.
BID_AOVS = ("bh", "bl")


def diffuse_material(mat: bpy.types.Material, index: int) -> tuple[bpy.types.NodeTree, bpy.types.Node]:
    """Reset mat to a plain Diffuse BSDF (no specular: keeps the light pass clean)."""
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    bsdf = nt.nodes.new("ShaderNodeBsdfDiffuse")
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    aov = nt.nodes.new("ShaderNodeOutputAOV")
    aov.aov_name = MAT_AOV
    aov.inputs["Value"].default_value = index
    return nt, bsdf


def ground_extent_local(meta: dict) -> list[float]:
    """Ground image extent in local coords (grown to the global JPEG block grid by 02)."""
    if "extent" not in meta["ground"]:
        return meta["extent_local"]  # scenes from before T30
    o, g = meta["origin"], meta["ground"]["extent"]
    return [g[0] - o[0], g[1] - o[1], g[2] - o[0], g[3] - o[1]]


def ground_plane(scene_dir: Path, meta: dict) -> None:
    e = ground_extent_local(meta)
    bpy.ops.mesh.primitive_plane_add(size=1, location=((e[0] + e[2]) / 2, (e[1] + e[3]) / 2, 0))
    g = bpy.context.object
    g.name = "ground"
    g.scale = (e[2] - e[0], e[3] - e[1], 1)  # default plane UVs map the image north-up
    mat = bpy.data.materials.new("ground")
    nt, bsdf = diffuse_material(mat, MAT_INDEX["ground"])
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = bpy.data.images.load(str(scene_dir / meta["ground"]["file"]))
    tex.interpolation = "Cubic"
    nt.links.new(tex.outputs["Color"], bsdf.inputs["Color"])
    g.data.materials.append(mat)


def building_materials(r: dict, fac: dict | None) -> None:
    """Walls: flat colour, or (T33) per-building colour + facade AOVs. Roofs: per-building colour via Object Info."""
    for name in ("roof", "wall"):
        if name not in bpy.data.materials:  # square with no buildings of this kind (edge / field squares)
            continue
        nt, bsdf = diffuse_material(bpy.data.materials[name], MAT_INDEX[name])
        for prop in BID_AOVS:  # T56
            a = nt.nodes.new("ShaderNodeAttribute")
            a.attribute_type, a.attribute_name = "OBJECT", prop
            aov = nt.nodes.new("ShaderNodeOutputAOV")
            aov.aov_name = prop
            nt.links.new(a.outputs["Fac"], aov.inputs["Value"])
        if name == "roof":
            info = nt.nodes.new("ShaderNodeObjectInfo")
            nt.links.new(info.outputs["Color"], bsdf.inputs["Color"])
        elif not fac:
            bsdf.inputs["Color"].default_value = (*r["material_rgb"]["wall"], 1)
        else:
            col = nt.nodes.new("ShaderNodeAttribute")
            col.attribute_type, col.attribute_name = "OBJECT", "wall_rgb"
            nt.links.new(col.outputs["Color"], bsdf.inputs["Color"])
            for prop in FAC_AOVS:  # EEVEE AOVs are half floats: small values only (world pos comes from depth)
                a = nt.nodes.new("ShaderNodeAttribute")
                a.attribute_type, a.attribute_name = "OBJECT", prop
                aov = nt.nodes.new("ShaderNodeOutputAOV")
                aov.aov_name = prop
                nt.links.new(a.outputs["Fac"], aov.inputs["Value"])


def building_ids(output: Path) -> int:
    """T56: number the imported building objects (sorted by name -> stable), id 1..n into ob["bh"], ob["bl"];
    write the id -> gid table next to the EXR (<stem>_bid.json, entry 0 = none)."""
    obs = sorted((o for o in bpy.data.objects if o.type == "MESH"), key=lambda o: o.name)
    for i, ob in enumerate(obs, 1):
        ob["bh"], ob["bl"] = float(i // 1024), float(i % 1024)
    gids = [""] + [o.name.split(".")[0] for o in obs]
    output.with_name(output.stem + "_bid.json").write_text(json.dumps(gids), "utf-8")
    return len(obs)


def facade_style(fac: dict, entry: list | None, tower: bool, flat: bool) -> str:
    """T38: override > tower > OSM class (+ "_flat" on mostly flat roofs, if that style exists) > plain."""
    styles = fac["styles"]
    if entry and entry[1]:
        return entry[0]
    if tower:
        return "tower"
    cls = entry[0] if entry else "plain"
    if flat and f"{cls}_flat" in styles:
        return f"{cls}_flat"
    return cls if cls in styles else "plain"


def facade_props(fac: dict, scene_dir: Path) -> None:
    """Per building (T33/T38): ob["wall_rgb"] (linear albedo), ob["fh"] = height m, ob["ft"] = tower glass index + 1
    (0 = no tower), ob["fk"] = facade style index + 1 (config facades.styles), ob["fs"] = seed 0..1023,
    ob["no_roofobj"] = style forbids T37 rooftop boxes.

    Style from 02's facade_styles.json (OSM tags + overrides) + geometry (tower = tall + mostly flat roof).
    Colours = crc32(building id) -> same in every square: style wall_hex list, tower wall_hex, else the
    weighted global wall_hex.
    """
    f = scene_dir / "facade_styles.json"
    table = json.loads(f.read_text("utf-8")) if f.exists() else {}
    names = list(fac["styles"])
    t = fac["tower"]
    walls, towers = [hex_linear(h) for h in fac["wall_hex"]], [hex_linear(h) for h in t["wall_hex"]]
    weights = fac.get("wall_weights") or [1] * len(walls)  # T34: wall colour i is picked weights[i] times as often
    pick = [i for i, w in enumerate(weights) for _ in range(int(w))]
    cos_flat = math.cos(math.radians(t["flat_deg"]))
    used: dict[str, int] = {}
    for ob in bpy.data.objects:
        if ob.type != "MESH":
            continue
        me = ob.data
        n = len(me.polygons)
        co = np.zeros(len(me.vertices) * 3, np.float32)
        me.vertices.foreach_get("co", co)
        h = float(co[2::3].max()) if len(co) else 0.0
        mi, area, nrm = np.zeros(n, np.int32), np.zeros(n, np.float32), np.zeros(n * 3, np.float32)
        me.polygons.foreach_get("material_index", mi)
        me.polygons.foreach_get("area", area)
        me.polygons.foreach_get("normal", nrm)
        roof = np.isin(mi, [i for i, m in enumerate(me.materials) if m and m.name == "roof"])
        flat = float(area[roof & (np.abs(nrm[2::3]) >= cos_flat)].sum() / max(area[roof].sum(), 1e-6))
        gid = ob.name.split(".")[0]
        k = zlib.crc32(gid.encode("utf-8"))
        tall = h >= t["min_height_m"] and flat >= t["flat_roof_min"]
        name = facade_style(fac, table.get(gid), tall, flat >= t["flat_roof_min"])
        st = {**fac["style_defaults"], **fac["styles"][name]}
        tower = st["tower"] is not None
        if st["wall_hex"]:
            rgb = hex_linear(st["wall_hex"][k % len(st["wall_hex"])])
        elif tower:
            rgb = hex_linear(st["tower"]["wall_hex"]) if "wall_hex" in st["tower"] else towers[k % len(towers)]
        else:
            rgb = walls[pick[k % len(pick)]]
        ob["wall_rgb"] = [float(c) for c in rgb]
        ob["fh"] = h
        ob["ft"] = float(1 + (k // 7) % len(t["glass_hex"])) if tower else 0.0
        ob["fk"] = float(names.index(name) + 1)
        ob["fs"] = float(k % 1024)
        ob["no_roofobj"] = not st["roof_objects"]
        used[name] = used.get(name, 0) + 1
    print(f"facade styles: {used}")


def srgb_to_linear(c: np.ndarray) -> np.ndarray:
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def roof_colours(scene_dir: Path, meta: dict, r: dict) -> None:
    """Colour each building's roof with the median aerial-photo colour under it.

    Samples = roof polygon centres + points halfway from each centre to its corners (inside the roof).
    Depends only on photo + geometry, so a building gets the same colour in every square.
    """
    photo = oiio.ImageBuf(str(scene_dir / meta["ground"]["file"])).get_pixels(oiio.UINT8)
    h, w = photo.shape[:2]
    e = ground_extent_local(meta)
    for ob in bpy.data.objects:
        if ob.type != "MESH":
            continue
        ob.color = (*r["material_rgb"]["roof"], 1)
        me = ob.data
        roof_slots = [i for i, m in enumerate(me.materials) if m and m.name == "roof"]
        if not roof_slots:
            continue
        n = len(me.polygons)
        mi, ls, lt = (np.zeros(n, np.int32) for _ in range(3))
        ctr = np.zeros(n * 3, np.float32)
        me.polygons.foreach_get("material_index", mi)
        me.polygons.foreach_get("loop_total", lt)
        me.polygons.foreach_get("center", ctr)
        ctr = ctr.reshape(-1, 3)
        co = np.zeros(len(me.vertices) * 3, np.float32)
        me.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3)
        lv = np.zeros(len(me.loops), np.int32)
        me.loops.foreach_get("vertex_index", lv)
        roof = np.isin(mi, roof_slots)
        poly_of_loop = np.repeat(np.arange(n), lt)  # loops are stored polygon by polygon
        lm = roof[poly_of_loop]
        pts = np.concatenate([ctr[roof, :2], 0.5 * (co[lv[lm], :2] + ctr[poly_of_loop[lm], :2])])
        pts = pts + np.array(ob.matrix_world.translation[:2], np.float32)
        col = ((pts[:, 0] - e[0]) / (e[2] - e[0]) * w).astype(int)
        row = ((e[3] - pts[:, 1]) / (e[3] - e[1]) * h).astype(int)  # image row 0 = north
        ok = (col >= 0) & (col < w) & (row >= 0) & (row < h)
        if ok.any():
            ob.color = (*srgb_to_linear(np.median(photo[row[ok], col[ok], :3], axis=0) / 255.0), 1)


def hex_linear(h: str) -> np.ndarray:
    return srgb_to_linear(np.array([int(h[i : i + 2], 16) for i in (1, 3, 5)], np.float64) / 255)


def icosphere(subdiv: int) -> tuple[np.ndarray, np.ndarray]:
    """Unit icosphere: vertices (n, 3), triangles (m, 3)."""
    import bmesh

    bm = bmesh.new()
    bmesh.ops.create_icosphere(bm, subdivisions=subdiv, radius=1.0)
    v = np.array([vt.co[:] for vt in bm.verts])
    f = np.array([[vt.index for vt in fc.verts] for fc in bm.faces])
    bm.free()
    return v, f


def cylinder(sides: int) -> tuple[np.ndarray, np.ndarray]:
    """Open unit cylinder (radius 1, z 0..1), no caps (hidden in crown / ground)."""
    a = np.arange(sides) * 2 * math.pi / sides
    ring = np.stack([np.cos(a), np.sin(a)], -1)
    v = np.concatenate([np.c_[ring, np.zeros(sides)], np.c_[ring, np.ones(sides)]])
    i, j = np.arange(sides), (np.arange(sides) + 1) % sides
    f = np.concatenate([np.stack([i, j, j + sides], -1), np.stack([i, j + sides, i + sides], -1)])
    return v, f


def tree_parts(d: float, h: float, seed: int, m: dict) -> list[tuple[str, np.ndarray, np.ndarray]]:
    """Ellipsoids + trunk of one tree as (kind, centre, radii). All variation from the tree's own seed."""
    rng = np.random.default_rng(seed)
    r = d / 2
    rz = min(max((h - m["trunk_min_m"]) / 2, r * m["crown_squash"]), r * m["crown_stretch"])
    cz = max(min(h - rz, m["trunk_max_m"] + rz), m["trunk_min_m"] + rz)  # short trunk: blob, not lollipop
    parts = [("trunk", np.array([0, 0, 0.0]), np.array([m["trunk_radius_m"], m["trunk_radius_m"], cz]))]
    if d < m["cluster_min_crown_m"]:
        return parts + [("crown", np.array([0, 0, cz]), np.array([r, r, rz]))]
    k = m["lobe_scale"]
    parts.append(("crown", np.array([0, 0, cz + 0.1 * rz]), np.array([r, r, rz]) * k * 1.2))  # core
    n = int(rng.integers(2, 4))
    a0 = rng.uniform(0, 2 * math.pi)
    for i in range(n):
        a = a0 + i * 2 * math.pi / n + rng.uniform(-0.3, 0.3)
        off = np.array([math.cos(a), math.sin(a), 0]) * r * m["lobe_offset"]
        off[2] = rng.uniform(-0.25, 0.15) * rz
        parts.append(("crown", np.array([0, 0, cz]) + off, np.array([r, r, rz]) * k * rng.uniform(0.9, 1.05)))
    return parts


def trees(scene_dir: Path, m: dict) -> int:
    """One mesh with every stylized tree: crown lobes (smooth icospheres) on a short trunk.

    Colour per vertex (attribute 'col', linear): crown green picked by seed, trunk brown. Surface
    class 'tree' in the AOV, so shader_style.py gives trees their own palette + outlines.
    """
    f = scene_dir / "trees.json"
    if not f.exists():
        return 0
    rows = json.loads(f.read_text("utf-8"))["trees"]
    if not rows:
        return 0
    sph, cyl = icosphere(m["ico_subdiv"]), cylinder(m["trunk_sides"])
    greens = [hex_linear(c) for c in m["crown_hex"]]
    trunk = hex_linear(m["trunk_hex"])
    vs, fs, cs = [], [], []
    n = 0
    for x, y, d, h, seed in rows:
        green = greens[seed % len(greens)]
        for kind, c, rad in tree_parts(d, h, seed, m):
            tv, tf = cyl if kind == "trunk" else sph
            vs.append(tv * rad + c + (x, y, 0))
            fs.append(tf + n)
            cs.append(np.broadcast_to(trunk if kind == "trunk" else green, (len(tv), 3)))
            n += len(tv)
    v, fc, col = np.concatenate(vs), np.concatenate(fs), np.concatenate(cs)

    me = bpy.data.meshes.new("trees")
    me.vertices.add(len(v))
    me.vertices.foreach_set("co", v.astype(np.float32).ravel())
    me.loops.add(fc.size)
    me.loops.foreach_set("vertex_index", fc.astype(np.int32).ravel())
    me.polygons.add(len(fc))
    me.polygons.foreach_set("loop_start", np.arange(0, fc.size, 3, dtype=np.int32))
    me.update()
    me.validate()
    attr = me.color_attributes.new("col", "FLOAT_COLOR", "POINT")
    attr.data.foreach_set("color", np.c_[col, np.ones(len(col))].astype(np.float32).ravel())
    me.shade_smooth()
    ob = bpy.data.objects.new("trees", me)
    bpy.context.scene.collection.objects.link(ob)
    mat = bpy.data.materials.new("tree")
    nt, bsdf = diffuse_material(mat, MAT_INDEX["tree"])
    a = nt.nodes.new("ShaderNodeAttribute")
    a.attribute_name = "col"
    nt.links.new(a.outputs["Color"], bsdf.inputs["Color"])
    me.materials.append(mat)
    return len(rows)


# --- T37: rooftop objects on flat roof faces ---------------------------------------------------


def in_poly(pts: np.ndarray, ring: np.ndarray) -> np.ndarray:
    """Even-odd point-in-polygon, pts (N,2), ring (M,2)."""
    x, y = pts[:, 0:1], pts[:, 1:2]
    x1, y1, x2, y2 = ring[:, 0], ring[:, 1], np.roll(ring[:, 0], -1), np.roll(ring[:, 1], -1)
    cross = (y1 > y) != (y2 > y)
    xc = x1 + (y - y1) * (x2 - x1) / np.where(y2 != y1, y2 - y1, 1e-12)
    return ((cross & (x < xc)).sum(1) % 2) == 1


def rect_fits(ring_ef: np.ndarray, c: tuple[float, float], w: float, d: float, step: float = 0.5) -> bool:
    """Rectangle (centre c, size w x d in the face's e/f frame) fully inside the face ring (sampled border)."""
    nx, ny = max(2, math.ceil(w / step) + 1), max(2, math.ceil(d / step) + 1)
    xs, ys = np.linspace(c[0] - w / 2, c[0] + w / 2, nx), np.linspace(c[1] - d / 2, c[1] + d / 2, ny)
    pts = np.concatenate([np.c_[xs, np.full(nx, ys[0])], np.c_[xs, np.full(nx, ys[-1])],
                          np.c_[np.full(ny, xs[0]), ys], np.c_[np.full(ny, xs[-1]), ys], [c]])
    return bool(in_poly(pts, ring_ef).all())


def box_mesh(o: np.ndarray, e: np.ndarray, f: np.ndarray, c: tuple[float, float], w: float, d: float,
             z0: float, h_lo: float, h_hi: float) -> tuple[np.ndarray, np.ndarray]:
    """Box (or wedge: top at h_lo on the -f side, h_hi on +f) on a face frame (origin o, axes e, f)."""
    v = []
    for sf, h in ((-1, h_lo), (1, h_hi)):
        for se in (-1, 1):
            xy = o + e * (c[0] + se * w / 2) + f * (c[1] + sf * d / 2)
            v += [(*xy, z0), (*xy, z0 + h)]
    # vertex index = 4 * (f side) + 2 * (e side) + top
    q = [(0, 4, 6, 2), (1, 3, 7, 5), (0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3)]
    return np.array(v), np.array(q)


def face_objects(ring: np.ndarray, z: float, area: float, rng: np.random.Generator, ro: dict,
                 cols: dict[str, list[np.ndarray]]) -> list[tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """Solar array + boxes for one flat face (ring (M,2) world xy). Returns (verts, quads, linear rgb) per object."""
    edges = np.roll(ring, -1, 0) - ring
    k = int(np.argmax(np.linalg.norm(edges, axis=1)))
    e = edges[k] / np.linalg.norm(edges[k])
    f = np.array([-e[1], e[0]])
    o = ring[k]
    ef = np.c_[(ring - o) @ e, (ring - o) @ f]
    lo, hi = ef.min(0), ef.max(0)
    mg, clear, sink = ro["margin_m"], ro["clear_m"], ro["sink_m"]
    taken: list[tuple[float, float, float, float]] = []  # e0, f0, e1, f1 (incl. clearance)
    out = []

    def free(c: tuple[float, float], w: float, d: float) -> bool:
        return all(c[0] + w / 2 <= a0 or c[0] - w / 2 >= a1 or c[1] + d / 2 <= b0 or c[1] - d / 2 >= b1
                   for a0, b0, a1, b1 in taken)

    sol = ro["solar"]
    if area >= sol["min_face_m2"] and rng.random() < sol["chance"]:
        room = np.maximum(hi - lo - 2 * mg, 0)
        span = room * rng.uniform(*sol["cover"], 2)
        start = lo + mg + (room - span) * rng.random(2)
        mw, md = sol["module_m"]
        t = math.radians(sol["tilt_deg"])
        dd = md * math.cos(t)
        pitch_e, pitch_f = mw + sol["module_gap_m"], dd + sol["row_gap_m"]
        mods = []
        for i in range(int(span[0] // pitch_e)):
            for j in range(int(span[1] // pitch_f)):
                c = (start[0] + (i + 0.5) * pitch_e, start[1] + (j + 0.5) * pitch_f)
                if rect_fits(ef, c, mw + 2 * mg, dd + 2 * mg):
                    mods.append(c)
        if len(mods) >= sol["min_modules"]:
            rise = md * math.sin(t)
            lo_h, hi_h = sol["base_m"] + sink, sol["base_m"] + rise + sink
            h_lo, h_hi = (lo_h, hi_h) if f[1] >= 0 else (hi_h, lo_h)  # raise the north side: faces south-ish
            for c in mods:
                out.append((*box_mesh(o, e, f, c, mw, dd, z - sink, h_lo, h_hi), cols["solar"][0]))
            cs = np.array(mods)
            taken.append((cs[:, 0].min() - mw / 2 - clear, cs[:, 1].min() - dd / 2 - clear,
                          cs[:, 0].max() + mw / 2 + clear, cs[:, 1].max() + dd / 2 + clear))

    for name, kd in ro["kinds"].items():
        if area < kd["min_face_m2"]:
            continue
        n = min(kd["max"], int(area / 100 * kd["per_100m2"] + rng.random()))
        for _ in range(n):
            for _ in range(ro["tries"]):
                w, d = rng.uniform(*kd["size_m"][0]), rng.uniform(*kd["size_m"][1])
                c = (rng.uniform(lo[0], hi[0]), rng.uniform(lo[1], hi[1]))
                if free(c, w + 2 * clear, d + 2 * clear) and rect_fits(ef, c, w + 2 * mg, d + 2 * mg):
                    h = rng.uniform(*kd["height_m"]) + sink
                    col = cols[name][int(rng.integers(len(cols[name])))]
                    out.append((*box_mesh(o, e, f, c, w, d, z - sink, h, h), col))
                    taken.append((c[0] - w / 2, c[1] - d / 2, c[0] + w / 2, c[1] + d / 2))
                    break
    return out


def roof_objects(rc: dict, seed: int) -> int:
    """T37: 3D boxes on big flat roof faces, one mesh, class 'roofobj' (own colours in shader_style).

    Per face: rng seeded by crc32(building id / roof face index) ^ seed, frame = the face's longest edge,
    so a building gets the same objects in every square. Objects never leave the face (sampled border test).
    """
    ro = rc["objects"]
    cols = {k: [hex_linear(h) for h in kd["hex"]] for k, kd in ro["kinds"].items()}
    cols["solar"] = [hex_linear(ro["solar"]["hex"])]
    cos_flat = math.cos(math.radians(rc["flat_deg"]))
    vs, qs, cs = [], [], []
    n = 0
    for ob in [o for o in bpy.data.objects if o.type == "MESH" and not o.get("no_roofobj")]:
        me = ob.data
        slots = [i for i, m in enumerate(me.materials) if m and m.name == "roof"]
        if not slots:
            continue
        gid = ob.name.split(".")[0]
        mw = np.array(ob.matrix_world)
        co = np.zeros(len(me.vertices) * 3, np.float64)
        me.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3) @ mw[:3, :3].T + mw[:3, 3]
        ri = 0
        for poly in me.polygons:
            if poly.material_index not in slots:
                continue
            ri += 1
            if abs(poly.normal.z) < cos_flat or poly.area < ro["min_face_m2"]:
                continue
            p = co[list(poly.vertices)]
            rng = np.random.default_rng(zlib.crc32(f"{gid}/{ri}".encode("utf-8")) ^ seed)
            for v, q, c in face_objects(p[:, :2], float(p[:, 2].mean()), poly.area, rng, ro, cols):
                vs.append(v)
                qs.append(q + n)
                cs.append(np.broadcast_to(c, (len(v), 3)))
                n += len(v)
    if not vs:
        return 0
    v, q, col = np.concatenate(vs), np.concatenate(qs), np.concatenate(cs)
    me = bpy.data.meshes.new("roofobj")
    me.vertices.add(len(v))
    me.vertices.foreach_set("co", v.astype(np.float32).ravel())
    me.loops.add(q.size)
    me.loops.foreach_set("vertex_index", q.astype(np.int32).ravel())
    me.polygons.add(len(q))
    me.polygons.foreach_set("loop_start", np.arange(0, q.size, 4, dtype=np.int32))
    me.update()
    me.validate()
    attr = me.color_attributes.new("col", "FLOAT_COLOR", "POINT")
    attr.data.foreach_set("color", np.c_[col, np.ones(len(col))].astype(np.float32).ravel())
    me.shade_flat()  # new meshes are smooth by default (Blender 4.1+): boxes would look like blobs
    ob = bpy.data.objects.new("roofobj", me)
    bpy.context.scene.collection.objects.link(ob)
    mat = bpy.data.materials.new("roofobj")
    nt, bsdf = diffuse_material(mat, MAT_INDEX["roof"])
    aov = nt.nodes.new("ShaderNodeOutputAOV")
    aov.aov_name = RO_AOV
    aov.inputs["Value"].default_value = 1.0
    a = nt.nodes.new("ShaderNodeAttribute")
    a.attribute_name = "col"
    nt.links.new(a.outputs["Color"], bsdf.inputs["Color"])
    me.materials.append(mat)
    return len(q) // 6


# --- T39: street objects (3D kinds of data/scene/<id>/street.json, osm_street.py) ------------------------


class Mesher:
    """Flat-coloured polygons (own vertices per face) -> one mesh with a POINT colour attribute 'col'."""

    def __init__(self) -> None:
        self.v: list[np.ndarray] = []
        self.k: list[int] = []
        self.c: list[np.ndarray] = []

    def face(self, pts: np.ndarray, col: np.ndarray) -> None:
        self.v.append(np.asarray(pts, np.float64))
        self.k.append(len(pts))
        self.c.append(np.broadcast_to(col, (len(pts), 3)))

    @staticmethod
    def ccw(ring: np.ndarray) -> np.ndarray:
        a = ring[:, 0] * np.roll(ring[:, 1], -1) - np.roll(ring[:, 0], -1) * ring[:, 1]
        return ring[::-1] if a.sum() < 0 else ring  # counter-clockwise from above: normals point out / up

    def prism(self, ring: np.ndarray, z0: float, z1: float, top: np.ndarray, side: np.ndarray) -> None:
        """Vertical prism over a 2D ring (any winding): top face + sides, no bottom."""
        ring = self.ccw(ring)
        n = len(ring)
        self.face(np.c_[ring, np.full(n, z1)], top)
        for i in range(n):
            p, q = ring[i], ring[(i + 1) % n]
            self.face(np.array([(*p, z0), (*q, z0), (*q, z1), (*p, z1)]), side)

    def pyramid(self, ring: np.ndarray, z0: float, apex: np.ndarray, col: np.ndarray) -> None:
        ring = self.ccw(ring)
        for i in range(len(ring)):
            p, q = ring[i], ring[(i + 1) % len(ring)]
            self.face(np.array([(*p, z0), (*q, z0), tuple(apex)]), col)

    def build(self, name: str) -> bpy.types.Object | None:
        if not self.v:
            return None
        v = np.concatenate(self.v)
        k = np.array(self.k, np.int32)
        me = bpy.data.meshes.new(name)
        me.vertices.add(len(v))
        me.vertices.foreach_set("co", v.astype(np.float32).ravel())
        me.loops.add(len(v))
        me.loops.foreach_set("vertex_index", np.arange(len(v), dtype=np.int32))
        me.polygons.add(len(k))
        me.polygons.foreach_set("loop_start", (np.cumsum(k) - k).astype(np.int32))
        me.update()
        me.validate()
        attr = me.color_attributes.new("col", "FLOAT_COLOR", "POINT")
        attr.data.foreach_set("color", np.c_[np.concatenate(self.c), np.ones(len(v))].astype(np.float32).ravel())
        me.shade_flat()
        ob = bpy.data.objects.new(name, me)
        bpy.context.scene.collection.objects.link(ob)
        return ob


def box_ring(c: np.ndarray, e: np.ndarray, length: float, width: float, along: float = 0.0) -> np.ndarray:
    """Rectangle corners around c + e * along (e = unit long axis)."""
    f = np.array([-e[1], e[0]])
    m = c + e * along
    return np.array([m - e * length / 2 - f * width / 2, m + e * length / 2 - f * width / 2,
                     m + e * length / 2 + f * width / 2, m - e * length / 2 + f * width / 2])


def street_objects(scene_dir: Path, meta: dict, sc: dict) -> dict[str, int]:
    """T39: cars, shelters, ad columns, parasols, boats as one flat-shaded mesh, AOV so = 1 (class street in
    shader_style). Sizes from config street; every choice was already made globally by osm_street.py."""
    f = scene_dir / "street.json"
    if not f.exists():
        return {}
    objs = json.loads(f.read_text("utf-8"))["objects"]
    ox, oy = meta["origin"]
    M = Mesher()
    lin: dict[str, np.ndarray] = {}

    def col(h: str) -> np.ndarray:
        if h not in lin:
            lin[h] = hex_linear(h)
        return lin[h]

    cs, sh, co, pa, bo = sc["cars"], sc["shelters"], sc["columns"], sc["parasols"], sc["boats"]
    used: dict[str, int] = {}
    for o in objs:
        k = o["k"]
        if k not in ("car", "shelter", "column", "parasol", "boat"):
            continue
        used[k] = used.get(k, 0) + 1
        c = np.array([o["x"] - ox, o["y"] - oy])
        a = math.radians(o.get("h", 0.0))
        e = np.array([math.cos(a), math.sin(a)])
        if k == "car":
            s = cs["size_m"]
            body, wh = col(o["col"]), s["wheel_h"]
            M.prism(box_ring(c, e, o["L"] * 0.84, o["W"] * 0.9), 0.0, wh, col(cs["wheel_hex"]), col(cs["wheel_hex"]))
            top = wh + o["H"]
            M.prism(box_ring(c, e, o["L"], o["W"]), wh, top, body, body)
            if o["cabin"] > 0:
                M.prism(box_ring(c, e, o["L"] * o["cabin"], o["W"] * 0.84, s["cabin_off"] * o["L"]), top, top + s["cabin_h"], body, col(cs["glass_hex"]))
        elif k == "shelter":
            ln, dp, ht = sh["size_m"]
            nrm = np.array([-e[1], e[0]]) * o["side"]
            glass = col(sh["glass_hex"])
            M.prism(box_ring(c + nrm * (dp / 2 - 0.06), e, ln, 0.12), 0.15, ht - sh["roof_m"], glass, glass)
            M.prism(box_ring(c + e * (ln / 2 - 0.06), e, 0.12, dp), 0.15, ht - sh["roof_m"], glass, glass)
            M.prism(box_ring(c, e, ln, dp), ht - sh["roof_m"], ht, col(o["col"]), col(o["col"]))
        elif k == "column":
            n = co["sides"]
            t = np.arange(n) * 2 * math.pi / n
            ring = np.c_[np.cos(t), np.sin(t)]
            M.prism(c + ring * co["radius_m"], 0.0, co["height_m"], col(o["col"]), col(o["col"]))
            M.prism(c + ring * co["radius_m"] * 1.15, co["height_m"], co["height_m"] + co["cap_m"], col(co["cap_hex"]), col(co["cap_hex"]))
        elif k == "parasol":
            ring = box_ring(c, e, pa["size_m"], pa["size_m"])
            rim, apex = pa["height_m"]
            M.prism(ring, rim - pa["skirt_m"], rim, col(o["col"]), col(o["col"]))
            M.pyramid(ring, rim, np.array([*c, apex]), col(o["col"]))
        elif k == "boat":
            b = bo[o["kind"]]
            L, W, hh = o["L"], o["W"], bo["hull_h_m"]
            f2 = np.array([-e[1], e[0]])
            bow = min(W * 0.9, L * 0.25)
            pts = [(-L / 2, -W / 2), (L / 2 - bow, -W / 2), (L / 2, 0.0), (L / 2 - bow, W / 2), (-L / 2, W / 2)]
            M.prism(np.array([c + e * u + f2 * v for u, v in pts]), -0.3, hh, col(b["deck_hex"]), col(o["hull"]))
            x0, x1 = -L / 2 + b["cabin"][0] * L, -L / 2 + b["cabin"][1] * L
            mid, ln = (x0 + x1) / 2, x1 - x0
            z = hh
            if b["glass_m"] > 0:
                M.prism(box_ring(c, e, ln, W * 0.82, mid), z, z + b["glass_m"], col(bo["glass_hex"]), col(bo["glass_hex"]))
                z += b["glass_m"]
            M.prism(box_ring(c, e, ln + 0.3, W * 0.84, mid), z, z + b["roof_m"], col(b["cabin_hex"]), col(b["cabin_hex"]))
    ob = M.build("street")
    if ob is None:
        return used
    mat = bpy.data.materials.new("street")
    nt, bsdf = diffuse_material(mat, MAT_INDEX["ground"])  # AA edges blend with the ground value only
    aov = nt.nodes.new("ShaderNodeOutputAOV")
    aov.aov_name = SO_AOV
    aov.inputs["Value"].default_value = 1.0
    at = nt.nodes.new("ShaderNodeAttribute")
    at.attribute_name = "col"
    nt.links.new(at.outputs["Color"], bsdf.inputs["Color"])
    ob.data.materials.append(mat)
    return used


def lights(r: dict) -> None:
    world = bpy.data.worlds.new("world")
    world.use_nodes = True
    bg = world.node_tree.nodes["Background"]
    bg.inputs["Color"].default_value = (*r["world_rgb"], 1)
    bg.inputs["Strength"].default_value = r["world_strength"]
    bpy.context.scene.world = world

    sun = bpy.data.objects.new("sun", bpy.data.lights.new("sun", "SUN"))
    sun.data.energy = r["sun_strength"]
    sun.data.angle = math.radians(r["sun_angle_deg"])
    # Sun points down -Z; tilt by (90 - elevation), then turn so light comes FROM azimuth (compass).
    sun.rotation_euler = (math.radians(90 - r["sun_elevation_deg"]), 0, math.radians(180 - r["sun_azimuth_deg"]))
    bpy.context.scene.collection.objects.link(sun)


def camera(frame: dict, origin: list[float]) -> None:
    cam = bpy.data.objects.new("camera", bpy.data.cameras.new("camera"))
    cam.data.type = "ORTHO"
    cam.data.sensor_fit = "HORIZONTAL"
    cam.data.ortho_scale = frame["ortho_scale_m"]
    loc = frame["camera_location"]
    cam.location = (loc[0] - origin[0], loc[1] - origin[1], loc[2])
    cam.rotation_euler = tuple(math.radians(a) for a in frame["camera_rotation_deg"])
    cam.data.clip_start = 1.0
    cam.data.clip_end = 2 * math.dist(loc[:2], frame["target"]) + 2 * loc[2]
    bpy.context.scene.collection.objects.link(cam)
    bpy.context.scene.camera = cam


def main() -> None:
    job = json.loads(Path(sys.argv[sys.argv.index("--") + 1]).read_text("utf-8"))
    scene_dir, frame, r = Path(job["scene_dir"]), job["frame"], job["render"]
    meta = json.loads((scene_dir / "meta.json").read_text("utf-8"))

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.wm.obj_import(filepath=str(scene_dir / "buildings.obj"), forward_axis="Y", up_axis="Z")
    fac = job.get("facades")
    building_materials(r, fac)
    print(f"building ids: {building_ids(Path(job['output']))}")
    if fac:
        facade_props(fac, scene_dir)
    roof_colours(scene_dir, meta, r)
    if job.get("trees"):
        print(f"trees: {trees(scene_dir, job['trees'])}")
    if job.get("roofs"):
        print(f"roof objects: {roof_objects(job['roofs'], job['seed'])}")
    if job.get("street"):
        print(f"street objects: {street_objects(scene_dir, meta, job['street'])}")
    ground_plane(scene_dir, meta)
    lights(r)
    camera(frame, meta["origin"])

    sc = bpy.context.scene
    sc.render.engine = r["engine"]
    sc.eevee.taa_render_samples = r["samples"]
    sc.view_settings.view_transform = r["view_transform"]
    sc.render.resolution_x, sc.render.resolution_y = frame["px_window"][2], frame["px_window"][3]
    sc.render.resolution_percentage = 100
    vl = sc.view_layers[0]
    for p in ("diffuse_color", "diffuse_direct", "normal", "z"):
        setattr(vl, f"use_pass_{p}", True)
    for name in (MAT_AOV, *BID_AOVS, *(FAC_AOVS if fac else ()), *((RO_AOV,) if job.get("roofs") else ()), *((SO_AOV,) if job.get("street") else ())):
        aov = vl.aovs.add()
        aov.name, aov.type = name, "VALUE"
    st = sc.render.image_settings
    if hasattr(st, "media_type"):  # Blender 5: pick the media type first, else the enum is missing
        st.media_type = "MULTI_LAYER_IMAGE"
    st.file_format = "OPEN_EXR_MULTILAYER"
    st.color_depth = "32"  # depth needs full float for outline detection
    st.exr_codec = "ZIP"
    sc.render.filepath = job["output"]
    bpy.ops.render.render(write_still=True)


main()
