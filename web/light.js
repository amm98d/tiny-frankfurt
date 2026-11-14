// #26 MOCKUP: tower highlights (?towers=a|b|c|mix|mix2|mix3, default mix3) + golden-hour light (?golden=gentle|strong|sun|sun2).
// ?towers=mix = c minus the Commerzbank (its hand-made sprite from web/towers.js sits on top); with a golden variant
// that has sprite layers (sun2), those are drawn after the sprite (layer order: light 11, sprites 12, sprite light 13).
// Data: tiles/<district>_light/ (pipeline/15_light.py): RGBA overlays in map px (repainted tower px, gold on tower glass,
// gold on the river) + points (aviation lights on tower tops, river / glass twinkles) + settings (grade, blink, sizes).
// #27 (DECISIONS T29): everything is drawn in the map's one GL canvas (web/map.js): overlays as textures (nearest, small
// mips when zoomed out, soft map edge), the warm grade as one gradient fill, blinking lights / twinkles as solid rects
// (the map is woken only when a dot changes). Blends: normal, multiply, screen; soft-light is approximated (half-strength
// normal) - only the parked golden / sunset mockups use it.
// drawMap / mips / load / pictures are shared with web/sunset.js (?sunset=1). Red lights: only when TF.towerLights() says so.
"use strict";
window.TinyLight = (() => {
  const hex = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16));
  const rgba = (h, a) => [...hex(h).map(v => v / 255), a];
  const load = src => new Promise((ok, no) => { const im = new Image(); im.onload = () => ok(im); im.onerror = no; im.src = src; });

  // mip chain (1, 1/2, 1/4, 1/8), made once (smooth downscale): zoomed out, the big overlays are drawn from a small copy
  function mips(im) {
    const out = [im]; let src = im, w = im.width, h = im.height;
    for (let i = 0; i < 3 && w > 64; i++) {
      w = Math.ceil(w / 2); h = Math.ceil(h / 2);
      const c = TF.bake(w, h, g => { g.imageSmoothingEnabled = true; g.drawImage(src, 0, 0, w, h); });   // ImageBitmap (T28)
      out.push(c); src = c;
    }
    return out;
  }
  // a layer's mips as GL pictures (big ones cut into pieces by the map)
  // blocks (light.json, 15_light): only image blocks with visible px become textures, in every mip
  async function pictures(map, im, blocks) {
    const lv = mips(im), out = [];
    for (let i = 0; i < lv.length; i++) {
      const m = lv[i];
      out.push(await map.R.picture(m, undefined, blocks ? { ...blocks, m: i } : null)); if (m !== im && m.close) m.close();
    }
    return out;
  }

  // draw map-px layers {lv: pictures, box, scale, blend, alpha}: coarsest mip still >= 1 device px per px, soft edge
  function drawMap(R, list) {
    const k = R.view.sDev;
    for (const L of list) {
      if (L.alpha !== undefined && L.alpha < 0.004) continue;
      if (!L.lv) continue;
      const [x0, y0] = L.box, s = L.scale;
      let m = 0; while (m < L.lv.length - 1 && k * s * 2 ** (m + 1) <= 1.01) m++;
      const im = L.lv[m], f = s * 2 ** m;   // map px per mip px
      const soft = L.blend === "soft-light";
      // #19 night (web/time.js sets R.towerNight): tower px keep more light + lit windows (quad shader mode 5)
      const nt = L.tower && R.towerNight;
      R.image(im, [x0, y0, x0 + im.w * f, y0 + im.h * f], { fade: true, alpha: (L.alpha ?? 1) * (soft ? 0.5 : 1), blend: soft ? null : L.blend,
        mode: nt ? 5 : 0, uni: nt ? R.towerNight : undefined });
    }
  }

  async function init(data, map, o) {
    const T = o.towers && data.towers_cfg[o.towers] ? o.towers : null;
    const Gd = o.golden && data.golden_cfg[o.golden] ? o.golden : null;
    // ?golden=sun: sun_cool_ (multiply) + sun_warm_ (soft-light) full-map layers instead of golden_ + grade
    const names = [...(T ? [`towers_${T}`] : []), ...(Gd ? [`sun_cool_${Gd}`, `sun_warm_${Gd}`, `golden_${Gd}`, `water_${Gd}`] : [])]
      .filter(n => data.layers[n]);
    // light on the hand-made sprites (only when this tower variant shows them): cool first, then warm
    const spr = T && Gd ? (data.towers_cfg[T].sprites || []).flatMap(k => [`spr_cool_${Gd}_${k}`, `spr_warm_${Gd}_${k}`]) : [];
    names.push(...spr.filter(n => data.layers[n]));
    const loadAll = () => Promise.all(names.map(async n => {
      const L = data.layers[n], im = await load(`${o.base}/${L.file}${o.q}`);
      return { ...L, tower: n.startsWith("towers_"), lv: await pictures(map, im, L.blocks) };
    }));
    let layers = await loadAll();
    map.onRestore(() => { layers.forEach(L => { L.lv = null; }); loadAll().then(ls => { layers.splice(0, layers.length, ...ls); map.redraw(); }); });
    const GC = Gd ? data.golden_cfg[Gd] : null, W = map.W, H = map.H;

    // --- static: GL layers right after the map tiles ---------------------------------------------------------------
    const base = () => layers.filter(L => !L.sprite), onSpr = () => layers.filter(L => L.sprite);
    map.add({ z: 11, name: "light", draw(R) {
      drawMap(R, base());
      if (!(GC && GC.grade)) return;
      const v = R.view, cw = v.cw, ch = v.ch, gr = GC.grade;   // warm grade over the map (screen space: warmer towards the low sun, top left)
      R.fill([0, 0, W, H], rgba(gr.hex[0], gr.a), { mode: 2, c2: rgba(gr.hex[1], gr.a * 0.75), g: [cw, ch, 1 / (cw * cw + ch * ch), 0], blend: gr.blend, fade: true });
      if (GC.haze) { const hz = GC.haze; R.fill([0, 0, W, H], rgba(hz.hex, hz.a), { mode: 3, c2: rgba(hz.hex, 0), g: [0, 0, 1 / Math.hypot(cw, ch), 0], blend: hz.blend, fade: true }); }
    } });
    if (spr.length) map.add({ z: 13, name: "light-sprites", draw(R) { drawMap(R, onSpr()); } });
    map.redraw();

    // --- animated dots: aviation lights + twinkles ---------------------------------------------------------------
    const LT = data.light, TK = data.twinkle;
    const lights = T && data.towers_cfg[T].lights ? data.towers_cfg[T].pts || data.lights : [];
    const glow = T && data.towers_cfg[T].glow;
    const tw = Gd ? data.twinkles[Gd] || [] : [];
    if (!lights.length && !tw.length) return { layers };
    const red = hex(LT.hex), gold = [hex("#fff2c4"), hex("#ffd36b")], dots = map.R.makeBatch();
    const lightsOn = () => lights.length > 0 && (!TF.towerLights || TF.towerLights());
    const blinkOn = now => (now % LT.period_ms) < LT.on_ms && lightsOn();
    map.add({ z: 25, name: "light-dots",
      // the map wakes this layer only when a dot changes: next blink edge / next twinkle tick
      update(now) {
        if (!tw.length && !lightsOn()) { if (dots.n) { dots.clear(); map.redraw(); } return false; }
        const key = `${blinkOn(now)}|${tw.length ? Math.floor(now / (1000 / TK.fps)) : 0}`;
        if (key !== this.key) { this.key = key; map.redraw(); }
        let next = Infinity;
        if (tw.length) next = (Math.floor(now / (1000 / TK.fps)) + 1) * (1000 / TK.fps);
        if (lightsOn()) { const ph = now % LT.period_ms; next = Math.min(next, now - ph + (ph < LT.on_ms ? LT.on_ms : LT.period_ms)); }
        return next;
      },
      draw(R, now) {
        dots.clear();
        const v = R.view, k = v.sDev, dpr = v.bs, cw = v.cw, ch = v.ch;
        const S = (css, mp) => Math.max(1, Math.round(Math.max(css * dpr, mp * k)));   // dot size in device px
        const X = mx => (mx - v.mx0) * k, Y = my => (my - v.my0) * k;
        if (tw.length) {
          const s = S(TK.css_px, TK.map_px), tick = Math.floor(now / (1000 / TK.fps));
          for (let i = 0; i < tw.length; i += 3) {
            const x = X(tw[i] + 0.5), y = Y(tw[i + 1] + 0.5);
            if (x < -4 || y < -4 || x > cw + 4 || y > ch + 4) continue;
            const ph = ((i * 2654435761) >>> 0) / 4294967296, t = ((tick / 9 + ph) % 1);
            if (t > TK.on_share) continue;
            const big = t < TK.on_share * 0.4, sz = tw[i + 2] ? s : s * (big ? 2 : 1);   // water: short horizontal flash
            dots.push(0, 0, Math.round(x - sz / 2), Math.round(y - s / 2), sz, s, 0, 0, 0, 1, [...gold[big ? 0 : 1], 255]);
          }
        }
        if (blinkOn(now)) {
          const s = S(LT.css_px, LT.map_px);
          for (const [mx, my] of lights) {
            const x = Math.round(X(mx + 0.5) - s / 2), y = Math.round(Y(my) - s);
            if (glow) dots.push(0, 0, x - s, y - s, 3 * s, 3 * s, 0, 0, 0, 1, [...red, 89]);
            dots.push(0, 0, x, y, s, s, 0, 0, 0, 1, [...red, 255]);
          }
        }
        R.sprites(dots, null, [0, 0, 1, 1]);
      } });
    return { layers };
  }
  return { init, drawMap, mips, load, pictures };
})();
