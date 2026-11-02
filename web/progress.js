// #3 early-launch progress (in the #6 info card #hud) "X of Y squares · N %" with a north-up mini outline of Frankfurt (done squares
// red). Data: tiles/<district>_ui/progress.json (pipeline/11_progress.py). The background beyond the map edge
// (coming-soon squares, city line, fade) moved to web/background.js (#6).
"use strict";
window.TinyProgress = (() => {
  function init(data, viewer) {
    const U = data.ui, C = U.colours, CU = U.colours_ui, W = data.size[0], H = data.size[1];
    const phoneW = 600;   // = the phone breakpoint of #hud in index.html
    // #6: progress lives in the one info card (#hud, index.html): mini outline, line, bar; phones: short % in the title row
    const hud = document.getElementById("hud");
    const fill = t => t.replace("{done}", data.done).replace("{total}", data.total).replace("{pct}", data.pct);
    const txt = fill(U.line), ln = hud.querySelector(".ln");
    const line = () => { ln.textContent = innerWidth < phoneW ? fill(U.line_phone || U.line) : txt; };   // phone: % is in the title row
    line();
    hud.querySelector(".pc").textContent = fill(U.short || "{pct} %");
    hud.querySelector(".bar i").style.width = Math.max(0, Math.min(100, +data.pct)) + "%";
    const pr = hud.querySelector(".pr");
    pr.title = U.sub;
    pr.querySelector(".pt").setAttribute("aria-label", `${txt}. ${U.sub}`);
    hud.classList.add("has-pr");

    // mini outline: one cell = cell_px CSS px, drawn at device resolution (crisp)
    function mini() {
      const m = data.mini, cp = innerWidth < phoneW ? U.cell_px_phone : U.cell_px, dpr = Math.max(1, Math.round(devicePixelRatio || 1));
      const cv = hud.querySelector("canvas"), q = cp * dpr;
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

    addEventListener("resize", () => { mini(); line(); });
    return { mini };
  }
  return { init };
})();
