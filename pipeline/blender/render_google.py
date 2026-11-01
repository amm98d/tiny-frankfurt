"""Blender side of google_tiles.py (T55): render the converted Google tiles with our frozen camera, unlit.

Run: blender -b --factory-startup -P render_google.py -- <job.json>
job: mesh_dir + parts (npz: v local float32 (scene coords, origin = meta origin), f faces, uv, tex texture file),
frame (out/render/<id>.json), origin, samples, png, exr.
Writes png (RGBA, base colour as-is, alpha 0 = no geometry) and exr (multilayer: Combined + Depth.Z, same
depth convention as render_square.py).
"""
from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path

import bpy
import numpy as np


def camera(frame: dict, origin: list[float]) -> None:
    """Same as render_square.camera (kept in sync by hand: that file must not import side effects)."""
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


def unlit_material(name: str, img_path: Path | None) -> bpy.types.Material:
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    em = nt.nodes.new("ShaderNodeEmission")
    em.inputs["Strength"].default_value = 1.0
    nt.links.new(em.outputs["Emission"], out.inputs["Surface"])
    if img_path:
        tex = nt.nodes.new("ShaderNodeTexImage")
        tex.image = bpy.data.images.load(str(img_path))
        tex.interpolation = "Linear"
        tex.extension = "EXTEND"
        nt.links.new(tex.outputs["Color"], em.inputs["Color"])
    else:
        em.inputs["Color"].default_value = (0.5, 0.5, 0.5, 1)
    return mat


def add_part(npz: Path, mesh_dir: Path) -> int:
    d = np.load(npz)
    v, f, uv = d["v"], d["f"].reshape(-1, 3), d["uv"]
    tex = str(d["tex"])
    me = bpy.data.meshes.new(npz.stem)
    me.vertices.add(len(v))
    me.vertices.foreach_set("co", v.ravel())
    nl = f.size
    me.loops.add(nl)
    me.loops.foreach_set("vertex_index", f.ravel().astype(np.int32))
    me.polygons.add(len(f))
    me.polygons.foreach_set("loop_start", np.arange(0, nl, 3, dtype=np.int32))
    lay = me.uv_layers.new(name="uv")
    luv = uv[f.ravel()].copy()
    luv[:, 1] = 1.0 - luv[:, 1]  # glTF v runs down
    lay.data.foreach_set("uv", luv.ravel())
    me.update(calc_edges=True)
    me.validate()
    me.materials.append(unlit_material(npz.stem, mesh_dir / tex if tex else None))
    ob = bpy.data.objects.new(npz.stem, me)
    bpy.context.scene.collection.objects.link(ob)
    return len(f)


def main() -> None:
    job = json.loads(Path(sys.argv[sys.argv.index("--") + 1]).read_text("utf-8"))
    mesh_dir, frame = Path(job["mesh_dir"]), job["frame"]
    bpy.ops.wm.read_factory_settings(use_empty=True)
    t0 = time.time()
    tris = sum(add_part(mesh_dir / n, mesh_dir) for n in job["parts"])
    print(f"google: {len(job['parts'])} parts, {tris} triangles, build {time.time() - t0:.0f} s")
    camera(frame, job["origin"])

    sc = bpy.context.scene
    sc.render.engine = "BLENDER_EEVEE"
    sc.eevee.taa_render_samples = job["samples"]
    sc.view_settings.view_transform = "Standard"
    sc.view_settings.look = "None"
    sc.render.film_transparent = True
    sc.render.resolution_x, sc.render.resolution_y = frame["px_window"][2], frame["px_window"][3]
    sc.render.resolution_percentage = 100
    vl = sc.view_layers[0]
    vl.use_pass_z = True
    st = sc.render.image_settings
    if hasattr(st, "media_type"):
        st.media_type = "MULTI_LAYER_IMAGE"
    st.file_format = "OPEN_EXR_MULTILAYER"
    st.color_depth = "32"
    st.exr_codec = "ZIP"
    sc.render.filepath = job["exr"]
    t0 = time.time()
    bpy.ops.render.render(write_still=True)
    print(f"google: render {time.time() - t0:.0f} s")
    # PNG of the combined pass (Standard view = texture colours as stored, sRGB)
    st = sc.render.image_settings
    if hasattr(st, "media_type"):
        st.media_type = "IMAGE"
    st.file_format = "PNG"
    st.color_mode = "RGBA"
    st.color_depth = "8"
    bpy.data.images["Render Result"].save_render(job["png"], scene=sc)


main()
