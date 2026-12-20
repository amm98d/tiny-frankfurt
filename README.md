# tiny frankfurt

An isometric pixel-art map of Frankfurt, redrawn from Google's 3D map with an AI image model.

**Explore it: [tinyfrankfurt.de](https://tinyfrankfurt.de)**

![tiny frankfurt: the skyline](docs/screenshot.jpg)

## How it's made

1. Download Google's 3D map of Frankfurt, square by square.
2. Render each square from a fixed isometric camera.
3. Redraw each render in pixel-art style with a Qwen image model.
4. Stitch the squares into one big zoomable map and add street life on top.

The steps live in `pipeline/` (one script per step) and the viewer in `web/`.

Inspired by [isometric.nyc](https://isometric.nyc) and [tiny.london](https://tiny.london).
