// #26 MOCKUP: hand-made landmark tower sprites (?towers=sprite). Data: tiles/<district>_towers/ (pipeline/16_towers.py):
// one RGBA overlay per tower in map px (ground patch where the old tower showed + the new sprite), drawn into the map
// canvas after each OpenSeadragon draw (TF.postDraw hook in index.html, like light.js; nearest, small mips when zoomed
// out). Blinking red lights on the mast tops: dots on one small fixed canvas, redrawn only when the view moves or the
// blink changes.
"use strict";
window.TinyTowers = (() => {
  const load = src => new Promise((ok, no) => { const im = new Image(); im.onload = () => ok(im); im.onerror = no; im.src = src; });

  // mip chain (1, 1/2, 1/4, 1/8): zoomed out, the overlays are drawn from a small copy
  function mips(im) {
    const out = [im]; let src = im, w = im.width, h = im.height;
    for (let i = 0; i < 3 && w > 32; i++) {
      w = Math.ceil(w / 2); h = Math.ceil(h / 2);
      const c = document.createElement("canvas"); c.width = w; c.height = h;
      const g = c.getContext("2d"); g.imageSmoothingEnabled = true; g.drawImage(src, 0, 0, w, h);
      out.push(c); src = c;
    }
    return out;
  }

  async function init(data, viewer, o) {
    // o.only = sprite keys to show (?towers=mix: just the Commerzbank); their mast lights = the lights inside their boxes
    // (?towers=sprite: all base sprites, no variant looks like commerzbank_mix2)
    const keep = data.layers.filter(L => o.only ? o.only.includes(L.file.replace(/\.png$/, "")) : !L.variant);
    const layers = await Promise.all(keep.map(async L => ({ ...L, lv: mips(await load(`${o.base}/${L.file}${o.q}`)) })));
    const P = OpenSeadragon.Point, W = data.size[0];
    const post = (g, ti, pd) => {
      const a = ti.imageToViewerElementCoordinates(new P(0, 0)), b = ti.imageToViewerElementCoordinates(ti.source.dimensions);
      const k = (b.x - a.x) * pd / W, ox = a.x * pd, oy = a.y * pd, cw = g.canvas.width, ch = g.canvas.height;
      g.save(); g.setTransform(1, 0, 0, 1, 0, 0); g.imageSmoothingEnabled = false;
      for (const L of layers) {
        const [x0, y0, x1, y1] = L.box;
        if ((x1 * k + ox) < 0 || (y1 * k + oy) < 0 || (x0 * k + ox) > cw || (y0 * k + oy) > ch) continue;
        let m = 0; while (m < L.lv.length - 1 && k * 2 ** (m + 1) <= 1.01) m++;   // coarsest mip still >= 1 device px per px
        const im = L.lv[m], f = 2 ** m;
        g.drawImage(im, 0, 0, im.width, im.height, ox + x0 * k, oy + y0 * k, im.width * f * k, im.height * f * k);
      }
      g.restore();
    };
    post.z = 1;   // after light.js layers (0), before light drawn on the sprites (2)
    (TF.postDraw = TF.postDraw || []).push(post);
    TF.postDraw.sort((p, q) => (p.z || 0) - (q.z || 0));
    viewer.forceRedraw();

    const LT = data.light, lights = (data.lights || []).filter(([x, y]) => layers.some(({ box: [x0, y0, x1, y1] }) => x >= x0 && x < x1 && y >= y0 && y < y1));
    if (!lights.length) return { layers };
    // perf (DECISIONS T28): the dot canvas exists / shows only while the mast lights may blink (TF.towerLights);
    // default page (daylight): no canvas, no per-frame work, no layout reads
    let cv = null, g = null, shown = false, last = "";
    const want = () => !TF.towerLights || TF.towerLights();
    const draw = now => {
      if (!want()) { if (shown) { cv.style.display = "none"; cv.width = cv.height = 0; shown = false; last = ""; } return; }
      if (!cv) {
        cv = document.createElement("canvas");
        cv.style.cssText = "position:fixed;left:0;top:0;pointer-events:none;z-index:2;image-rendering:pixelated";
        document.body.appendChild(cv); g = cv.getContext("2d");
      }
      if (!shown) { cv.style.display = ""; shown = true; }
      const ti = viewer.world.getItemAt(0); if (!ti) return;
      const dpr = window.devicePixelRatio || 1, el = viewer.element, w = el.clientWidth, h = el.clientHeight;
      const a = ti.imageToViewerElementCoordinates(new P(0, 0)), b = ti.imageToViewerElementCoordinates(ti.source.dimensions);
      const k = (b.x - a.x) / W;   // CSS px per map px
      const on = (now % LT.period_ms) < LT.on_ms && (!TF.towerLights || TF.towerLights());   // ?sunset=1: dusk / night only
      const key = `${a.x.toFixed(1)}|${a.y.toFixed(1)}|${k.toFixed(5)}|${w}|${h}|${on}`;
      if (key === last) return; last = key;
      if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) {
        cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr); cv.style.width = w + "px"; cv.style.height = h + "px";
      }
      g.setTransform(1, 0, 0, 1, 0, 0); g.clearRect(0, 0, cv.width, cv.height);
      if (!on) return;
      const s = Math.max(1, Math.round(Math.max(LT.css_px, LT.map_px * k) * dpr));
      g.fillStyle = LT.hex;
      for (const [mx, my] of lights) g.fillRect(Math.round((a.x + mx * k) * dpr - s / 2), Math.round((a.y + my * k) * dpr - s / 2), s, s);
    };
    const req = () => { if (shown || want()) TF.frame.request(draw, "tower-dots"); };   // one shared frame loop
    viewer.addHandler("update-viewport", req);
    setInterval(req, 50);
    req();
    return { layers, get canvas() { return cv; } };
  }
  return { init };
})();
