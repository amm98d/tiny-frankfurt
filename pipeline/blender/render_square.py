"""Blender side of 03_render: build one square's scene and render it.

Run: blender -b --factory-startup -P render_square.py -- <job.json>
job.json (written by 03_render.py) holds the scene dir, output path, camera frame and render settings.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import bpy


def ground_plane(scene_dir: Path, meta: dict) -> None:
    e = meta["extent_local"]
    bpy.ops.mesh.primitive_plane_add(size=1, location=((e[0] + e[2]) / 2, (e[1] + e[3]) / 2, 0))
    g = bpy.context.object
    g.name = "ground"
    g.scale = (e[2] - e[0], e[3] - e[1], 1)  # default plane UVs map the image north-up
    mat = bpy.data.materials.new("ground")
    mat.use_nodes = True
    nt = mat.node_tree
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = bpy.data.images.load(str(scene_dir / meta["ground"]["file"]))
    tex.interpolation = "Cubic"
    bsdf = nt.nodes["Principled BSDF"]
    nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    bsdf.inputs["Roughness"].default_value = 1.0
    g.data.materials.append(mat)


def lights(r: dict) -> None:
    world = bpy.data.worlds.new("world")
    world.use_nodes = True
    bg = world.node_tree.nodes["Background"]
    bg.inputs["Color"].default_value = (*r["world_rgb"], 1)
    bg.inputs["Strength"].default_value = r["world_strength"]
    bpy.context.scene.world = world

    sun = bpy.data.objects.new("sun", bpy.data.lights.new("sun", "SUN"))
    sun.data.energy = r["sun_strength"]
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
    ground_plane(scene_dir, meta)
    lights(r)
    camera(frame, meta["origin"])

    sc = bpy.context.scene
    sc.render.engine = r["engine"]
    sc.eevee.taa_render_samples = r["samples"]
    sc.view_settings.view_transform = r["view_transform"]
    sc.render.resolution_x, sc.render.resolution_y = frame["px_window"][2], frame["px_window"][3]
    sc.render.resolution_percentage = 100
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_mode = "RGB"
    sc.render.filepath = job["output"]
    bpy.ops.render.render(write_still=True)


main()
