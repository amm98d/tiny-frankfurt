// #3 early-launch progress: a small chip "X of Y squares · N %" with a north-up mini outline of Frankfurt (done squares
// red), and the paper beyond the map edge: soft fade from the map into the paper + dashed "coming soon" squares and
// the city boundary in the map's own projection. Data: tiles/<district>_ui/progress.json (pipeline/11_progress.py).
// The background is redrawn only when the view changes (not per frame).
"use strict";
window.TinyProgress = (() => {
  function init(data, viewer) {
    const U = data.ui, C = U.colours, CU = U.colours_ui, W = data.size[0], H = data.size[1];
    const phoneW = 600;
    // paper background (dotted pixel grid) behind the map
    document.body.style.background = `${C.bg} radial-gradient(${C.grid} 1px, transparent 1.2px) 0 0 / 8px 8px`;
    const bg = document.createElement("canvas");
    bg.style.cssText = "position:fixed;inset:0;width:100%;height:100%;pointer-events:none;z-index:0";
    document.body.prepend(bg);
    const g = bg.getContext("2d");
    const fade = document.createElement("div");   // soft fade map -> paper, above map + life
    fade.style.cssText = `position:fixed;left:0;top:0;pointer-events:none;z-index:3;box-shadow:inset 0 0 ${U.halo_px}px ${U.halo_px / 2}px ${C.bg};will-change:transform`;
    document.body.appendChild(fade);
    document.getElementById("map").style.zIndex = 1;

    // chip
    const chip = document.createElement("button");
    chip.id = "progress";
    chip.title = U.sub;
    const css = document.createElement("style");
    css.textContent = `
      #progress { position: fixed; z-index: 5; top: max(8px, env(safe-area-inset-top)); right: 8px; display: flex; gap: 8px; align-items: center;
        padding: 5px 8px 5px 6px; background: ${CU.paper}; color: ${CU.ink}; border: 2px solid ${CU.ink}; box-shadow: 2px 2px 0 rgba(20,22,28,.55);
        font: 13px/1.15 "${U.fonts.label}", ui-monospace, monospace; text-align: left; cursor: pointer; --pf: 8px; }
      #progress canvas { image-rendering: pixelated; display: block; }
      #progress .tx, #progress .ln { display: block; }
      #progress .ln { font: 400 var(--pf)/1.2 "${U.fonts.district}", ui-monospace, monospace; text-transform: uppercase; letter-spacing: .04em; }
      #progress .bar { display: block; margin-top: 5px; height: 6px; border: 2px solid ${CU.ink}; background: ${C.todo}; box-sizing: border-box; width: 100%; }
      #progress .bar i { display: block; height: 100%; background: ${C.done}; min-width: 2px; }
      #progress .sub { display: none; margin-top: 4px; max-width: 170px; color: ${CU.muted}; font-size: 12px; }
      #progress.open .sub { display: block; }
      @media (max-width: ${phoneW}px) { #progress { font-size: 11px; padding: 4px 6px 4px 4px; gap: 6px; } }
      @media (min-width: ${phoneW + 1}px) { #progress { --pf: 16px; } }
    `;
    document.head.appendChild(css);
    const txt = U.line.replace("{done}", data.done).replace("{total}", data.total).replace("{pct}", data.pct);
    chip.innerHTML = `<canvas></canvas><span class="tx"><span class="ln"></span><span class="bar"><i style="width:${Math.max(0, Math.min(100, +data.pct))}%"></i></span><span class="sub"></span></span>`;
    chip.querySelector(".ln").textContent = txt;
    chip.querySelector(".sub").textContent = U.sub;
    chip.setAttribute("aria-label", `${txt}. ${U.sub}`);
    chip.onclick = () => chip.classList.toggle("open");
    document.body.appendChild(chip);

    // mini outline: one cell = cell_px CSS px, drawn at device resolution (crisp)
    function mini() {
      const m = data.mini, cp = innerWidth < phoneW ? U.cell_px_phone : U.cell_px, dpr = Math.max(1, Math.round(devicePixelRatio || 1));
      const cv = chip.querySelector("canvas"), q = cp * dpr;
      cv.width = m.cols * q; cv.height = m.rows * q;
      cv.style.width = m.cols * cp + "px"; cv.style.height = m.rows * cp + "px";
      const c = cv.getContext("2d");
      m.bitmap.forEach((row, r) => { for (let i = 0; i < row.length; i++) if (row[i] !== "0") {
        c.fillStyle = row[i] === "2" ? C.done : C.todo; c.fillRect(i * q, r * q, q, q); } });
      // done cells get a 1-cell ink ring so 4 squares are findable on a 34-cell outline
      c.fillStyle = CU.ink;
      m.bitmap.forEach((row, r) => { for (let i = 0; i < row.length; i++) if (row[i] === "2") {
        for (const [dx, dy] of [[-1, 0], [1, 0], [0, -1], [0, 1]]) { const v = (m.bitmap[r + dy] || "")[i + dx]; if (v && v !== "2") c.fillRect((i + dx) * q, (r + dy) * q, q, q); } } });
    }
    mini();

    // background: "coming soon" squares + city line beyond the map edge (map px -> screen with the tiled image)
    let raf = 0;
    function draw() {
      raf = 0;
      const ti = viewer.world.getItemAt(0);
      const dpr = devicePixelRatio || 1, cw = innerWidth, ch = innerHeight;
      if (bg.width !== Math.round(cw * dpr) || bg.height !== Math.round(ch * dpr)) { bg.width = Math.round(cw * dpr); bg.height = Math.round(ch * dpr); }
      g.setTransform(1, 0, 0, 1, 0, 0);
      g.clearRect(0, 0, bg.width, bg.height);
      if (!ti) return;
      const o = ti.imageToViewerElementCoordinates(new OpenSeadragon.Point(0, 0), true);
      const e = ti.imageToViewerElementCoordinates(new OpenSeadragon.Point(W, H), true);
      const s = (e.x - o.x) / W;
      fade.style.width = Math.round(e.x - o.x) + 4 + "px"; fade.style.height = Math.round(e.y - o.y) + 4 + "px";   // 2 px past each edge: no map sliver
      fade.style.transform = `translate(${Math.round(o.x) - 2}px,${Math.round(o.y) - 2}px)`;
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      if (s < U.soon_min_scale) return;
      const X = x => o.x + x * s, Y = y => o.y + y * s;
      g.lineWidth = 1;
      g.setLineDash([4, 4]);
      g.strokeStyle = C.soon;
      g.beginPath();
      const labels = [];
      for (const q of data.soon) {
        const xs = [X(q[0]), X(q[2]), X(q[4]), X(q[6])], ys = [Y(q[1]), Y(q[3]), Y(q[5]), Y(q[7])];
        if (Math.max(...xs) < 0 || Math.min(...xs) > cw || Math.max(...ys) < 0 || Math.min(...ys) > ch) continue;
        g.moveTo(Math.round(xs[0]) + .5, Math.round(ys[0]) + .5);
        for (let i = 1; i < 4; i++) g.lineTo(Math.round(xs[i]) + .5, Math.round(ys[i]) + .5);
        g.closePath();
        const cx = (xs[0] + xs[2]) / 2, cy = (ys[0] + ys[2]) / 2;
        if (cx > 0 && cx < cw && cy > 0 && cy < ch && (cx < o.x || cx > e.x || cy < o.y || cy > e.y)) labels.push([cx, cy, Math.abs(xs[1] - xs[0])]);
      }
      g.stroke();
      g.setLineDash([2, 3]);
      g.strokeStyle = C.city;
      g.lineWidth = 2;
      g.beginPath();
      for (const r of data.city) { g.moveTo(X(r[0]), Y(r[1])); for (let i = 2; i < r.length; i += 2) g.lineTo(X(r[i]), Y(r[i + 1])); }
      g.stroke();
      g.setLineDash([]);
      // "coming soon" in the squares around the map, when they are big enough to hold the words
      const fs = innerWidth < phoneW ? 8 : 16;
      g.font = `${fs}px "${U.fonts.district}", monospace`;
      g.textAlign = "center"; g.textBaseline = "middle";
      g.fillStyle = C.soon;
      for (const [cx, cy, w] of labels) if (w > g.measureText(U.soon).width * 1.4) g.fillText(U.soon.toUpperCase(), Math.round(cx), Math.round(cy));
    }
    const req = () => { if (!raf) raf = requestAnimationFrame(draw); };
    viewer.addHandler("update-viewport", req);
    viewer.addHandler("open", req);
    addEventListener("resize", () => { mini(); req(); });
    if (document.fonts) document.fonts.load(`16px "${U.fonts.district}"`).catch(() => 0).then(req);
    req();
    return { draw };
  }
  return { init };
})();
