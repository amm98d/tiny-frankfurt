// #19 sunset button (owner 2026-11-16, DECISIONS T40 / T41): the #26 ?sunset=1 look the owner liked (sun2 warm walls,
// cool long shadows, river sheen, a touch of dusk) at one moment (config sunset_button.at_min), baked into its own tile
// pyramid by pipeline/20_sunset.py (tiles/<d>_sunset, same grid as the map tiles). Drawn as a map look (web/map.js):
//   col = mix(map tile x warm grade (g), sunset tile, k)
// g = instant feedback on a tap (a warm grade over the map while the sunset tiles of the view load), k = the real look
// fading in once they are in. A tile whose sunset tile is not in yet draws with the grade alone (map.js fallback tint).
// The GPU holds the sunset tiles of the view only while it is on (freed after the fade out; nothing when off). The tower
// overlay is baked in, so light.js fades its live copy out (R.overlayHide); the tower sprites stay live with their sun2
// light (spr_ layers of light.json, small own atlases). index.html drives g / k (set) and the prefetch (lookUrls).
"use strict";
window.TinySunset = (() => {
  const hex = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16) / 255);
  const mix3 = (a, b, t) => a.map((v, i) => v + (b[i] - v) * t);
  const FS = `#version 300 es
precision highp float;
in vec2 v_uv; in vec2 v_m;
uniform sampler2D u_t; uniform sampler2D u_aux; uniform vec4 u_fade; uniform float u_a; uniform float u_k; uniform vec3 u_gr;
out vec4 o;
void main() {
  vec4 c = texture(u_t, v_uv), s = texture(u_aux, v_uv);
  float a = u_a;
  if (u_fade.z > 0.0) { vec2 e = clamp(min(v_m, u_fade.xy - v_m) * u_fade.z, 0.0, 1.0); a *= e.x * e.y; }
  o = vec4(mix(c.rgb * u_gr, s.rgb, u_k) * c.a, c.a) * a;
}`;

  // o: { base (tiles/<d>_sunset), q (content version), cfg (config sunset_button), light: () => {data, base, q} | null
  //      (15_light, for the sprite light), gpu (viewer.render.gpu) }
  function init(map, o) {
    const C = o.cfg || {}, dist = o.base.split("/").pop().replace(/_sunset$/, "");
    const tint = hex(C.ui_tint || "#ffffff"), grade = hex(C.grade || "#ffffff");
    let k = 0, g = 0, spr = null, sprP = null;
    const gr = () => mix3([1, 1, 1], grade, g * (1 - k));   // the grade gives way to the real look
    const LOOK = { fs: FS, names: ["u_k", "u_gr"], aux: { base: `${o.base}/${dist}_sunset_files/`, fmt: "webp", q: o.q },
      fallback: () => gr(),
      bind(gl, U) { gl.uniform1f(U.u_k, k); gl.uniform3fv(U.u_gr, gr()); } };
    // sun2 light on the hand-made tower sprites (small per-view layers, own atlases: freed with the look)
    const L = () => o.light && o.light();
    const st = D => {   // the timeline at at_min (= 20_sunset.timeline_at): cool = shade, warm = warm
      const TL = D.timeline, m = C.at_min ?? 0;
      if (m <= TL[0].t) return TL[0];
      for (let i = 1; i < TL.length; i++) if (m <= TL[i].t) {
        const a = TL[i - 1], b = TL[i], f = (m - a.t) / (b.t - a.t);
        return { warm: a.warm + (b.warm - a.warm) * f, shade: a.shade + (b.shade - a.shade) * f };
      }
      return TL[TL.length - 1];
    };
    const loadSpr = () => sprP || (sprP = (async () => {
      const Ld = L(), S = Ld && Ld.data.sunset;
      if (!S) { sprP = null; return; }
      const names = [...S.spr_cool, ...S.spr_warm].filter(n => Ld.data.layers[n] && Ld.data.layers[n].view);
      const GB = o.gpu || {}, at = [TinyLight.Atlas(map, GB.light_page_px || 1024, 128, 4 * 1048576, GB.idle_ms ?? 3000),
        TinyLight.Atlas(map, GB.light_page_px || 1024, 64, 1048576, GB.idle_ms ?? 3000)];
      const ls = names.map(n => { const D = Ld.data.layers[n];
        return { ...D, vl: TinyLight.viewLayer(map, D, Ld, at), cool: S.spr_cool.includes(n) }; });
      spr = { at, ls, st: st(S) };
      map.redraw();
    })());
    const freeSpr = () => { if (!spr) return; spr.ls.forEach(x => x.vl.free()); spr.at.forEach(A => A.free()); spr = null; sprP = null; };
    map.add({ z: 13, name: "sunset-sprites", draw(R) {   // after the sprites (12): only their light (cool / warm by k)
      if (!spr || k < 0.004) return;
      spr.at.forEach(A => A.tick());
      for (const x of spr.ls) x.alpha = k * (x.cool ? spr.st.shade : spr.st.warm);
      TinyLight.drawMap(R, spr.ls);
    } });
    if (!map.look) { map.setLook(LOOK); map.setLook(null); }   // compile the look's program now (a tap never waits for it)
    return {
      aux: LOOK.aux,
      on() { map.setLook(LOOK); map.useLook(true); loadSpr(); },
      get ready() { return map.lookOn && map.look === LOOK && map.auxReady; },
      set(gv, kv) {   // grade (instant feedback) + real look strength
        g = gv; k = kv;
        map.R.tint = mix3([1, 1, 1], tint, Math.max(g, k));   // overlays (life, lines, background) a little warmer
        map.R.overlayHide = k;                                 // the live tower overlay fades out (baked into the tiles)
        map.redraw();
      },
      off() {
        k = g = 0; if (map.look === LOOK) { map.useLook(false); map.setLook(null); }
        freeSpr(); map.R.tint = [1, 1, 1]; map.R.overlayHide = 0; map.redraw();
      },
      get k() { return k; }, get g() { return g; },
    };
  }
  return { init };
})();
