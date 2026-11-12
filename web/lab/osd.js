// Lab A / B: plain OpenSeadragon 6.1.1 on the served map tiles (same DZI as the viewer), opened at home (whole map).
// window.LAB_DRAWER = "canvas" (B) or unset (A: OSD default = WebGL drawer). No overlays, no own gestures.
// OSD 6's WebGL drawer tests `instanceof OffscreenCanvasRenderingContext2D`: stand-in for browsers without it (as index.html).
if (typeof OffscreenCanvasRenderingContext2D === "undefined") window.OffscreenCanvasRenderingContext2D = function () {};
(async () => {
  const cfg = await (await fetch("../config.json")).json();
  const sq = new URLSearchParams(location.search).get("style"), style = cfg.styles.includes(sq) ? sq : cfg.style;   // ?style= as in index.html
  const rel = (cfg.dzi || {})[style] || `tiles/${cfg.district}_${style}/${cfg.district}_${style}.dzi`;
  window.tinyViewer = OpenSeadragon({
    element: document.getElementById("map"),
    tileSources: new URL(rel, new URL("../", location.href)).href,
    prefixUrl: "", showNavigationControl: false,
    ...(window.LAB_DRAWER ? { drawer: window.LAB_DRAWER } : {}),
  });
})();
