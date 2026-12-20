// #26 MOCKUP: hand-made landmark tower sprites (?towers=sprite; mix / mix2 / mix3 = only the sprites light.json lists).
// Data: tiles/<district>_towers/ (pipeline/16_towers.py): one RGBA overlay per tower in map px (ground patch where the old
// tower showed + the new sprite). #27 (DECISIONS T29): drawn in the map's one GL canvas (web/map.js) after the light
// overlays (nearest, small mips when zoomed out, soft map edge). Blinking red lights on the mast tops: solid rects,
// only while TF.towerLights() (dusk / night with ?sunset=1); the map is woken only at blink edges.
"use strict";
window.TinyTowers = (() => {
  const load = src => new Promise((ok, no) => { const im = new Image(); im.crossOrigin = "anonymous"; im.onload = () => ok(im); im.onerror = no; im.src = src; });   // data may sit on the R2 tile host (CORS)

  async function init(data, map, o) {
    // o.only = sprite keys to show (?towers=mix: just the Commerzbank); their mast lights = the lights inside their boxes
    // (?towers=sprite: all base sprites, no variant looks like commerzbank_mix2)
    // L.always (#30 Europaturm: no AI tower to relight, so not in light.json's lists): in every sprite look
    const keep = data.layers.filter(L => L.always || (o.only ? o.only.includes(L.file.replace(/\.png$/, "")) : !L.variant));
    // #33: each sprite's alpha also goes into map.occluders (1 byte per px, map px): street life hides behind it like
    // behind the buildings of its own mask (the sprites are not in the 3D data the life mask comes from)
    const [ox, oy] = map.offset || [0, 0], occ = [];
    const occlude = (L, im) => { const e = { t: map.R.texture(im, map.gl.NEAREST, 0, 0, null, map.gl.ALPHA), box: [L.box[0] + ox, L.box[1] + oy, L.box[2] - L.box[0], L.box[3] - L.box[1]] }; occ.push(e); map.occluders.add(e); };
    const loadAll = () => Promise.all(keep.map(async L => { const im = await load(`${o.base}/${L.file}${o.q}`); occlude(L, im); return { ...L, scale: 1, lv: await TinyLight.pictures(map, im) }; }));
    const free = () => { for (const e of occ) { map.occluders.delete(e); if (e.t) map.gl.deleteTexture(e.t); } occ.length = 0; };
    const layers = await loadAll();
    map.onRestore(() => { layers.forEach(L => { L.lv = null; }); for (const e of occ) e.t = null; free(); loadAll().then(ls => { layers.splice(0, layers.length, ...ls); map.redraw(); }); });
    map.add({ z: 12, name: "towers", clip: true, draw(R) { TinyLight.drawMap(R, layers); } });   // after light.js (11), before sprite light (13)
    map.redraw();

    const LT = data.light, red = [1, 3, 5].map(i => parseInt(LT.hex.slice(i, i + 2), 16));
    const lights = (data.lights || []).filter(([x, y]) => layers.some(({ box: [x0, y0, x1, y1] }) => x >= x0 && x < x1 && y >= y0 && y < y1));
    if (!lights.length) return { layers, free };
    const want = () => !TF.towerLights || TF.towerLights(), dots = map.R.makeBatch();
    const blink = now => want() && (now % LT.period_ms) < LT.on_ms;
    let last = null;
    map.add({ z: 25, name: "tower-dots", clip: true,
      update(now) {
        if (!want()) { if (last) { last = null; map.redraw(); } return false; }
        const b = blink(now); if (b !== last) { last = b; map.redraw(); }
        const ph = now % LT.period_ms; return now - ph + (ph < LT.on_ms ? LT.on_ms : LT.period_ms);
      },
      draw(R, now) {
        if (!blink(now)) return;
        dots.clear();
        const v = R.view, s = Math.max(1, Math.round(Math.max(LT.css_px * v.bs, LT.map_px * v.sDev)));
        for (const [mx, my] of lights) dots.push(0, 0, Math.round((mx - v.mx0) * v.sDev - s / 2), Math.round((my - v.my0) * v.sDev - s / 2), s, s, 0, 0, 0, 1, [...red, 255]);
        R.sprites(dots, null, [0, 0, 1, 1]);
      } });
    return { layers, free };
  }
  return { init };
})();
