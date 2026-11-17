// #3 early-launch progress: chip top right (#prog in index.html, #6 round 3: own box again) "X of Y squares · N %" with a
// north-up mini outline of Frankfurt (done squares red) + bar. Data: tiles/<district>_ui/progress.json (pipeline/11_progress.py).
// The background beyond the map edge (coming-soon squares, city line, fade) is web/background.js (#6).
"use strict";
window.TinyProgress = (() => {
  function init(data) {
    const U = data.ui, C = U.colours, CU = U.colours_ui;
    const phoneW = 600;   // = the phone breakpoint of .box in index.html
    const box = document.getElementById("prog");
    const tr = s => window.TFL ? TFL.t(s) : s;   // T43 German mode
    const fill = t => tr(t).replace("{done}", data.done).replace("{total}", data.total).replace("{pct}", data.pct);
    const ln = box.querySelector(".ln"), ln2 = box.querySelector(".ln2"), ln3 = box.querySelector(".ln3");
    // desktop: 3 short lines (narrow chip): line, line2 (squares), line3 (muted, smaller); phone: line_phone only
    let txt = "", txt2 = "", txt3 = "";
    const line = () => { const ph = innerWidth <= phoneW; ln.textContent = ph ? fill(U.line_phone || U.line) : txt;
      if (ln2) ln2.textContent = ph ? "" : txt2; if (ln3) ln3.textContent = ph ? "" : txt3; };
    const texts = () => {
      txt = fill(U.line); txt2 = U.line2 ? fill(U.line2) : ""; txt3 = U.line3 ? fill(U.line3) : "";
      line(); box.title = tr(U.sub);
      box.setAttribute("aria-label", [txt, txt2, txt3, tr(U.sub)].filter(Boolean).join(". "));
    };
    box.setAttribute("role", "img");
    texts(); if (window.TFL) TFL.on(texts);
    box.querySelector(".bar i").style.width = Math.max(0, Math.min(100, +data.pct)) + "%";
    box.hidden = false;

    // mini outline: one cell = cell_px CSS px, an SVG of crisp rects (#27: no canvas besides the map, DECISIONS T29)
    function mini() {
      const m = data.mini, cp = innerWidth <= phoneW ? U.cell_px_phone : U.cell_px;
      const svg = box.querySelector("svg"), cells = { todo: [], done: [], ink: [] };
      const r = (i, j) => `M${i} ${j}h1v1h-1z`;
      m.bitmap.forEach((row, j) => { for (let i = 0; i < row.length; i++) if (row[i] !== "0") (row[i] === "2" ? cells.done : cells.todo).push(r(i, j)); });
      // done cells get a 1-cell ink ring so a few squares are findable on the outline
      m.bitmap.forEach((row, j) => { for (let i = 0; i < row.length; i++) if (row[i] === "2") {
        for (const [dx, dy] of [[-1, 0], [1, 0], [0, -1], [0, 1]]) { const v = (m.bitmap[j + dy] || "")[i + dx]; if (v && v !== "2") cells.ink.push(r(i + dx, j + dy)); } } });
      svg.setAttribute("viewBox", `0 0 ${m.cols} ${m.rows}`);
      svg.setAttribute("width", m.cols * cp); svg.setAttribute("height", m.rows * cp);
      svg.innerHTML = `<path fill="${C.todo}" d="${cells.todo.join("")}"/><path fill="${C.done}" d="${cells.done.join("")}"/><path fill="${CU.ink}" d="${cells.ink.join("")}"/>`;
    }
    mini();

    addEventListener("resize", () => { mini(); line(); });
    return { mini };
  }
  return { init };
})();
