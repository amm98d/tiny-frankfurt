"""Blender side of 03_render: build one square's scene and render its passes.

Run: blender -b --factory-startup -P render_square.py -- <job.json>
job.json (written by 03_render.py) holds the scene dir, output path, camera frame and render settings.
Output is a multi-part EXR (albedo, sun light, normal, depth, surface class AOV, T33 facade AOVs); the pixel-art look is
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
MAT_AOV = "mat"
FAC_AOVS = ("fh", "ft")  # T33: building height m, tower glass index + 1 (wall pixels only)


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
        nt, bsdf = diffuse_material(bpy.data.materials[name], MAT_INDEX[name])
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


def landmark_objects(fac: dict, origin: list[float]) -> dict[str, str]:
    """Object name -> landmark name: smallest building xy bbox around each config point (local coords)."""
    found: dict[str, str] = {}
    for name, (x, y) in fac["landmarks"]["at"].items():
        x, y = x - origin[0], y - origin[1]
        best, area = None, math.inf
        for ob in bpy.data.objects:
            if ob.type != "MESH" or not len(ob.data.vertices):
                continue
            co = np.zeros(len(ob.data.vertices) * 3, np.float32)
            ob.data.vertices.foreach_get("co", co)
            lo, hi = co.reshape(-1, 3)[:, :2].min(0), co.reshape(-1, 3)[:, :2].max(0)
            a = float(np.prod(hi - lo))
            if lo[0] <= x <= hi[0] and lo[1] <= y <= hi[1] and a < area:
                best, area = ob.name, a
        if best:
            found[best] = name
    return found


def facade_props(fac: dict, origin: list[float]) -> None:
    """Per building (T33): ob["wall_rgb"] (linear albedo), ob["fh"] = height m (0 = no windows),
    ob["ft"] = tower glass index + 1 (0 = no tower).

    Colours = crc32(building id) (weighted by wall_weights) -> same in every square. Tower = tall + mostly flat roof (glass curtain wall).
    Landmarks (churches): sandstone, no windows.
    """
    marks = landmark_objects(fac, origin)
    print(f"landmarks: {marks}")
    stone = hex_linear(fac["landmarks"]["wall_hex"])
    t = fac["tower"]
    walls, towers = [hex_linear(h) for h in fac["wall_hex"]], [hex_linear(h) for h in t["wall_hex"]]
    weights = fac.get("wall_weights") or [1] * len(walls)  # T34: wall colour i is picked weights[i] times as often
    pick = [i for i, w in enumerate(weights) for _ in range(int(w))]
    cos_flat = math.cos(math.radians(t["flat_deg"]))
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
        tower = h >= t["min_height_m"] and flat >= t["flat_roof_min"]
        k = zlib.crc32(ob.name.split(".")[0].encode("utf-8"))
        ob["wall_rgb"] = [float(c) for c in (towers[k % len(towers)] if tower else walls[pick[k % len(pick)]])]
        ob["fh"] = h
        ob["ft"] = float(1 + (k // 7) % len(t["glass_hex"])) if tower else 0.0
        if ob.name in marks:
            ob["wall_rgb"], ob["fh"], ob["ft"] = [float(c) for c in stone], 0.0, 0.0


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
    if fac:
        facade_props(fac, meta["origin"])
    roof_colours(scene_dir, meta, r)
    if job.get("trees"):
        print(f"trees: {trees(scene_dir, job['trees'])}")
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
    for name in (MAT_AOV, *(FAC_AOVS if fac else ())):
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
