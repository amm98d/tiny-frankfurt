// #26 MOCKUP: tower highlights (?towers=a|b|c|mix) + golden-hour light (?golden=gentle|strong|sun|sun2), combinable.
// ?towers=mix = c minus the Commerzbank (its hand-made sprite from web/towers.js sits on top); with a golden variant
// that has sprite layers (sun2), those are drawn after the sprite (post draw order: light 0, sprites 1, sprite light 2).
// Data: tiles/<district>_light/ (pipeline/15_light.py): RGBA overlays in map px (repainted tower px, gold on tower glass,
// gold on the river) + points (aviation lights on tower tops, river / glass twinkles) + settings (grade, blink, sizes).
// Static parts are drawn INTO the map canvas after each OpenSeadragon draw (TF.postDraw hook in index.html, before the
// soft-edge cut): overlays (nearest, small mips when zoomed out), then the warm grade (one blended gradient fill over the
// map rect). No extra full-screen layer, no work on idle frames. Animated parts (blinking red lights, twinkles) are dots
// on one small fixed canvas, redrawn only when the view moves or a dot changes state (a few times per second).
// drawMap / mips / load are shared with web/sunset.js (?sunset=1). Red lights: only when TF.towerLights() (if set) says so.
"use strict";
window.TinyLight = (() => {
  const hex = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16));
  const rgba = (h, a) => `rgba(${hex(h).join(",")},${a})`;
  const load = src => new Promise((ok, no) => { const im = new Image(); im.onload = () => ok(im); im.onerror = no; im.src = src; });

  // mip chain (1, 1/2, 1/4, 1/8): zoomed out, the big overlays are drawn from a small copy (cheap on phones)
  function mips(im) {
    const out = [im]; let src = im, w = im.width, h = im.height;
    for (let i = 0; i < 3 && w > 64; i++) {
      w = Math.ceil(w / 2); h = Math.ceil(h / 2);
      const c = document.createElement("canvas"); c.width = w; c.height = h;
      const g = c.getContext("2d"); g.imageSmoothingEnabled = true; g.drawImage(src, 0, 0, w, h);
      out.push(c); src = c;
    }
    return out;
  }

  // perf (DECISIONS T28): mips wider than CH px are also cut into CH x CH ImageBitmaps (async; until then the whole mip
  // is drawn). A zoomed-in frame then uploads / draws only the few visible pieces, not a full-map image (the first frame
  // at mip 0 of towers_c was ~15 ms desktop, ~50 ms at CPU 4x). Same pixels, same placement.
  const CH = 512;
  function chunk(L) {
    if (!window.createImageBitmap) return;
    Promise.all(L.lv.map(im => im.width <= CH && im.height <= CH ? null : (async () => {
      const cols = Math.ceil(im.width / CH), rows = Math.ceil(im.height / CH), t = [];
      for (let j = 0; j < rows; j++) for (let i = 0; i < cols; i++)
        t.push(createImageBitmap(im, i * CH, j * CH, Math.min(CH, im.width - i * CH), Math.min(CH, im.height - j * CH)));
      return { cols, rows, t: await Promise.all(t) };
    })())).then(ch => { L.ch = ch; }, () => {});
  }

  // draw RGBA map-px layers into the map canvas (TF.postDraw): visible part only, nearest, coarsest mip still >= 1 device px
  // per px; L.blend = canvas blend, L.alpha = global alpha (sunset.js fades; 0 = skipped). W = map width (map px).
  function drawMap(g, ti, pd, list, W) {
    const P = OpenSeadragon.Point;
    const a = ti.imageToViewerElementCoordinates(new P(0, 0)), b = ti.imageToViewerElementCoordinates(ti.source.dimensions);
    const k = (b.x - a.x) * pd / W, ox = a.x * pd, oy = a.y * pd, cw = g.canvas.width, ch = g.canvas.height;
    g.save(); g.setTransform(1, 0, 0, 1, 0, 0); g.imageSmoothingEnabled = false;
    for (const L of list) {
      if (L.alpha !== undefined && L.alpha < 0.004) continue;
      const [x0, y0, x1, y1] = L.box, s = L.scale;
      // visible part of the layer box (map px)
      const vx0 = Math.max(x0, -ox / k), vy0 = Math.max(y0, -oy / k), vx1 = Math.min(x1, (cw - ox) / k), vy1 = Math.min(y1, (ch - oy) / k);
      if (vx1 <= vx0 || vy1 <= vy0) continue;
      let m = 0; while (m < L.lv.length - 1 && k * s * 2 ** (m + 1) <= 1.01) m++;   // coarsest mip still >= 1 device px per px
      const im = L.lv[m], f = s * 2 ** m;   // map px per mip px
      const sx = Math.floor((vx0 - x0) / f), sy = Math.floor((vy0 - y0) / f);
      const sw = Math.min(im.width - sx, Math.ceil((vx1 - x0) / f) - sx + 1), sh = Math.min(im.height - sy, Math.ceil((vy1 - y0) / f) - sy + 1);
      g.globalCompositeOperation = L.blend || "source-over";
      g.globalAlpha = L.alpha ?? 1;
      if (!(sw > 0 && sh > 0)) continue;
      const T = L.ch && L.ch[m];
      if (!T) { g.drawImage(im, sx, sy, sw, sh, ox + (x0 + sx * f) * k, oy + (y0 + sy * f) * k, sw * f * k, sh * f * k); continue; }
      for (let j = Math.floor(sy / CH); j * CH < sy + sh; j++) for (let i = Math.floor(sx / CH); i * CH < sx + sw; i++) {
        const cx0 = Math.max(sx, i * CH), cy0 = Math.max(sy, j * CH), cx1 = Math.min(sx + sw, (i + 1) * CH), cy1 = Math.min(sy + sh, (j + 1) * CH);
        g.drawImage(T.t[j * T.cols + i], cx0 - i * CH, cy0 - j * CH, cx1 - cx0, cy1 - cy0,
          ox + (x0 + cx0 * f) * k, oy + (y0 + cy0 * f) * k, (cx1 - cx0) * f * k, (cy1 - cy0) * f * k);
      }
    }
    g.restore();
    return { a, b, cw, ch };
  }

  async function init(data, viewer, o) {
    const T = o.towers && data.towers_cfg[o.towers] ? o.towers : null;
    const Gd = o.golden && data.golden_cfg[o.golden] ? o.golden : null;
    // ?golden=sun: sun_cool_ (multiply) + sun_warm_ (soft-light) full-map layers instead of golden_ + grade
    const names = [...(T ? [`towers_${T}`] : []), ...(Gd ? [`sun_cool_${Gd}`, `sun_warm_${Gd}`, `golden_${Gd}`, `water_${Gd}`] : [])]
      .filter(n => data.layers[n]);
    // light on the hand-made sprites (only when this tower variant shows them): cool first, then warm
    const spr = T && Gd ? (data.towers_cfg[T].sprites || []).flatMap(k => [`spr_cool_${Gd}_${k}`, `spr_warm_${Gd}_${k}`]) : [];
    names.push(...spr.filter(n => data.layers[n]));
    const layers = await Promise.all(names.map(async n => {
      const L = data.layers[n], im = await load(`${o.base}/${L.file}${o.q}`);
      const r = { ...L, lv: mips(im) };
      chunk(r);
      return r;
    }));
    const P = OpenSeadragon.Point, W = data.size[0];
    const GC = Gd ? data.golden_cfg[Gd] : null;

    // --- static: into the map canvas after each OSD draw ---------------------------------------------------------
    const drawLayers = (g, ti, pd, list) => drawMap(g, ti, pd, list, W);
    const base = layers.filter(L => !L.sprite), onSpr = layers.filter(L => L.sprite);
    const post = (g, ti, pd) => {
      const { a, b, cw, ch } = drawLayers(g, ti, pd, base);
      if (!(GC && GC.grade)) return;
      g.save(); g.setTransform(1, 0, 0, 1, 0, 0);
      if (GC && GC.grade) {   // warm grade over the map rect (screen space: warmer towards the low sun, top left)
        const rx = Math.max(0, a.x * pd), ry = Math.max(0, a.y * pd), rw = Math.min(cw, b.x * pd) - rx, rh = Math.min(ch, b.y * pd) - ry;
        if (rw > 0 && rh > 0) {
          const gr = GC.grade, gg = g.createLinearGradient(0, 0, cw, ch);
          gg.addColorStop(0, rgba(gr.hex[0], gr.a)); gg.addColorStop(1, rgba(gr.hex[1], gr.a * 0.75));
          g.globalCompositeOperation = gr.blend; g.fillStyle = gg; g.fillRect(rx, ry, rw, rh);
          if (GC.haze) {
            const hz = GC.haze, hg = g.createRadialGradient(0, 0, 0, 0, 0, Math.hypot(cw, ch));
            hg.addColorStop(0, rgba(hz.hex, hz.a)); hg.addColorStop(1, rgba(hz.hex, 0));
            g.globalCompositeOperation = hz.blend; g.fillStyle = hg; g.fillRect(rx, ry, rw, rh);
          }
        }
      }
      g.restore();
    };
    post.z = 0;
    const pd2 = (g, ti, pd) => { drawLayers(g, ti, pd, onSpr); };
    pd2.z = 2;
    (TF.postDraw = TF.postDraw || []).push(post, ...(onSpr.length ? [pd2] : []));
    TF.postDraw.sort((p, q) => (p.z || 0) - (q.z || 0));
    viewer.forceRedraw();

    // --- animated dots: aviation lights + twinkles ---------------------------------------------------------------
    const LT = data.light, TK = data.twinkle;
    const lights = T && data.towers_cfg[T].lights ? data.towers_cfg[T].pts || data.lights : [];
    const glow = T && data.towers_cfg[T].glow;
    const tw = Gd ? data.twinkles[Gd] || [] : [];
    if (!lights.length && !tw.length) return { layers };
    // perf (DECISIONS T28): the dot canvas exists / shows only while there is something to draw (twinkles, or mast
    // lights that may blink now). Default page (daylight, no sunset): no canvas, no per-frame work, no layout reads.
    let cv = null, g = null, shown = false;
    const red = LT.hex, gold = ["#fff2c4", "#ffd36b"];
    let last = "";
    const lightsOn = () => lights.length > 0 && (!TF.towerLights || TF.towerLights());
    const want = () => tw.length > 0 || lightsOn();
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
      const blinkOn = (now % LT.period_ms) < LT.on_ms && (!TF.towerLights || TF.towerLights());   // ?sunset=1: dusk / night only
      const tick = Math.floor(now / (1000 / TK.fps));
      const key = `${a.x.toFixed(1)}|${a.y.toFixed(1)}|${k.toFixed(5)}|${w}|${h}|${blinkOn}|${tw.length ? tick : 0}`;
      if (key === last) return; last = key;
      if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) {
        cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr); cv.style.width = w + "px"; cv.style.height = h + "px";
      }
      g.setTransform(1, 0, 0, 1, 0, 0); g.clearRect(0, 0, cv.width, cv.height);
      const S = (css, mp) => Math.max(1, Math.round(Math.max(css, mp * k) * dpr));   // dot size in device px
      if (tw.length) {
        const s = S(TK.css_px, TK.map_px);
        for (let i = 0; i < tw.length; i += 3) {
          const x = (a.x + (tw[i] + 0.5) * k) * dpr, y = (a.y + (tw[i + 1] + 0.5) * k) * dpr;
          if (x < -4 || y < -4 || x > cv.width + 4 || y > cv.height + 4) continue;
          const ph = ((i * 2654435761) >>> 0) / 4294967296, t = ((tick / 9 + ph) % 1);
          if (t > TK.on_share) continue;
          const big = t < TK.on_share * 0.4;
          g.fillStyle = gold[big ? 0 : 1];
          const sz = tw[i + 2] ? s : s * (big ? 2 : 1);   // water: short horizontal flash
          g.fillRect(Math.round(x - sz / 2), Math.round(y - s / 2), sz, s);
        }
      }
      if (blinkOn) {
        const s = S(LT.css_px, LT.map_px);
        for (const [mx, my] of lights) {
          const x = Math.round((a.x + (mx + 0.5) * k) * dpr - s / 2), y = Math.round((a.y + my * k) * dpr - s);
          if (glow) { g.fillStyle = rgba(red, 0.35); g.fillRect(x - s, y - s, 3 * s, 3 * s); }
          g.fillStyle = red; g.fillRect(x, y, s, s);
        }
      }
    };
    // view moves / blink + twinkle timer: one job in the shared frame loop (draws only when the key changes)
    const req = () => { if (shown || want()) TF.frame.request(draw, "light-dots"); };
    viewer.addHandler("update-viewport", req);
    setInterval(req, tw.length ? 1000 / TK.fps : 50);
    req();
    return { layers, get canvas() { return cv; } };
  }
  return { init, drawMap, mips, load, chunk };
})();
