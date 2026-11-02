// #3 early-launch progress: a small chip "X of Y squares · N %" with a north-up mini outline of Frankfurt (done squares
// red). Data: tiles/<district>_ui/progress.json (pipeline/11_progress.py). The background beyond the map edge
// (coming-soon squares, city line, fade) moved to web/background.js (#6).
"use strict";
window.TinyProgress = (() => {
  function init(data, viewer) {
    const U = data.ui, C = U.colours, CU = U.colours_ui, W = data.size[0], H = data.size[1];
    const phoneW = 600;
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

    addEventListener("resize", mini);
    return { mini };
  }
  return { init };
})();
