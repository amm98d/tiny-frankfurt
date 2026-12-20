// #19 sunset button (owner 2026-11-16, DECISIONS T41): the #26 ?sunset=1 look the owner liked (sun2 warm walls,
// cool long shadows, river sheen, a touch of dusk) at one moment (config sunset_button.at_min), baked into its own tile
// pyramid by pipeline/20_sunset.py (tiles/<d>_sunset, same grid as the map tiles; city: tiles/<city>_sunset, merged by
// 20_city.py --look sunset with the colour city's covers). Drawn as a map look (web/map.js):
//   col = mix(map tile, sunset tile, k)   (k = strength; owner 2026-11-16: no tint / glow in between, a short fade only)
// The GPU holds the sunset tiles of the view only while it is on (freed after the fade out; nothing when off). The tower
// overlay is baked in, so light.js fades its live copy out (R.overlayHide); the tower sprites stay live with their sun2
// light (spr_ layers of light.json, small own atlases). index.html drives g / k (set) and the prefetch (lookUrls).
"use strict";
window.TinySunset = (() => {
  const FS = `#version 300 es
precision highp float;
in vec2 v_uv; in vec2 v_m;
uniform sampler2D u_t; uniform sampler2D u_aux; uniform vec4 u_auv; uniform vec4 u_fade; uniform vec2 u_fo; uniform float u_a; uniform float u_k;
out vec4 o;
void main() {
  // u_auv: the map tile's uv rect in its texture (city: a part of a 512 px file); the sunset tile is that part alone
  vec4 c = texture(u_t, v_uv), s = texture(u_aux, (v_uv - u_auv.xy) / (u_auv.zw - u_auv.xy));
  float a = u_a;
  if (u_fade.z > 0.0) { vec2 m = v_m - u_fo; vec2 e = clamp(min(m, u_fade.xy - m) * u_fade.z, 0.0, 1.0); a *= e.x * e.y; }   // u_fo: content box top left (city: < 0)
  o = vec4(mix(c.rgb, s.rgb, u_k * s.a) * c.a, c.a) * a;   // s.a: no sunset px there (district not baked yet) = plain map
}`;

  // o: { base (tiles/<d>_sunset or its published URL), name (<d>_sunset), q (content version), cfg (config sunset_button), light: () => {data, base, q} | null
  //      (15_light, for the sprite light), gpu (viewer.render.gpu) }
  function init(map, o) {
    const C = o.cfg || {};
    let k = 0, spr = null, sprP = null;
    // strength(): the map hides plain (day) tiles while k > 0 (a coarser sunset tile shows until a tile's sunset tile is in)
    const LOOK = { fs: FS, names: ["u_k"], aux: { base: `${o.base}/${o.name}_files/`, fmt: "webp", q: o.q },
      bind(gl, U) { gl.uniform1f(U.u_k, k); }, strength: () => k };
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
    map.add({ z: 13, name: "sunset-sprites", clip: true, draw(R) {   // after the sprites (12): only their light (cool / warm by k)
      if (k < 0.004) return;   // off: nothing per frame
      if (!spr) { if (!sprP && L()) loadSpr(); return; }   // city: the anchor's light data may come after the tap
      spr.at.forEach(A => A.tick());
      for (const x of spr.ls) x.alpha = k * (x.cool ? spr.st.shade : spr.st.warm);
      TinyLight.drawMap(R, spr.ls);
    } });
    if (!map.look) { map.setLook(LOOK); map.setLook(null); }   // compile the look's program now (a tap never waits for it)
    return {
      aux: LOOK.aux,
      on() { map.setLook(LOOK); map.useLook(true); loadSpr(); },
      get ready() { return map.lookOn && map.look === LOOK && map.auxReady; },
      get coarse() { return map.lookOn && map.look === LOOK && map.auxCoarseReady; },   // #32 the softer look is in (sharp tiles loading)
      set(kv) {   // look strength 0..1
        k = kv;
        map.R.overlayHide = k;                                 // the live tower overlay fades out (baked into the tiles)
        map.redraw();
      },
      off() {
        k = 0; if (map.look === LOOK) { map.useLook(false); map.setLook(null); }
        freeSpr(); map.R.overlayHide = 0; map.redraw();
      },
      get k() { return k; },
    };
  }
  return { init };
})();
