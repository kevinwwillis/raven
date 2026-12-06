// Property tests for the page's grid engine (placeAll, movePanel in static/app.js), run by test_grid_engine.py with node.
// The engine's block of app.js is loaded on its own, with a stand-in for the stored layout. Random layouts and random
// moves: no two panels overlap, every panel stays inside the grid, a move never loses or adds a panel, a refused move
// changes nothing, and in Auto no row or column is left empty. Plus the reference example (2026-11-15): Processes dragged into
// the middle column sends the two middle panels to the third.
const fs = require("fs"), path = require("path");
const src = fs.readFileSync(path.join(__dirname, "..", "static", "app.js"), "utf8");
const a = src.indexOf("// ---- the grid: "), b = src.indexOf("// The grid of a view:");
if (a < 0 || b < 0) throw new Error("engine block not found in app.js");
let store = {};
const LAYOUT = { pos: (v) => store[v]?.pos || {}, grid: (v) => store[v]?.grid ?? "auto" };
const innerWidth = 1600, document = { querySelector: () => null }, innerHeight = 920;
const E = new Function("LAYOUT", "innerWidth", src.slice(a, b) + "; return { placeAll, movePanel, NO_LIMIT, hits, autoCols, AREA };")(LAYOUT, innerWidth);

let seed = 12345; const rnd = (n) => { seed = (seed * 1103515245 + 12345) & 0x7fffffff; return seed % n; };
const fail = (msg, ctx) => { console.error("FAIL: " + msg + "\n" + JSON.stringify(ctx)); process.exit(1); };
function check(pos, ids, cols, rmax, auto, ctx) {
  const ks = Object.keys(pos);
  for (const id of ids) if (!pos[id]) fail("panel lost: " + id, ctx);
  if (ks.length !== ids.length) fail("panel count changed", ctx);
  for (const k of ks) {
    const r = pos[k];
    if (r[0] < 0 || r[1] < 0 || r[0] + r[2] > cols || r[1] + r[3] > rmax) fail("outside the grid: " + k, ctx);
    for (const q of ks) if (q < k && E.hits(pos[q], r)) fail(`overlap ${q} ${k}`, ctx);
  }
  if (auto) for (const ax of [0, 1]) {
    const used = new Set(); for (const r of Object.values(pos)) for (let i = r[ax]; i < r[ax] + r[ax + 2]; i++) used.add(i);
    const n = ax === 0 && Object.keys(pos).length ? cols : Math.max(0, ...Object.values(pos).map((r) => r[ax] + r[ax + 2]));
    for (let i = 0; i < n; i++) if (!used.has(i)) fail(`empty ${ax ? "row" : "column"} ${i} in Auto`, ctx);
  }
}
let moves = 0, refused = 0;
for (let t = 0; t < 400; t++) {
  const auto = t % 2 === 0, n = 1 + rnd(9), all = Array.from({ length: n + 2 }, (_, i) => "p" + i);
  const ids = all.filter(() => rnd(5)).slice(0, n); if (!ids.length) ids.push("p0");   // some stored panels turned off
  const g = auto ? "auto" : [1 + rnd(8), 1 + rnd(8)], pos = {};
  for (const id of all) if (rnd(3)) { const w = 1 + rnd(auto ? 2 : g[0]), h = 1 + rnd(auto ? 2 : g[1]); pos[id] = [rnd(auto ? 3 : g[0]), rnd(auto ? 4 : g[1]), w, h]; }
  store = { v: { pos, grid: g } };
  const P = E.placeAll("v", ids);
  const shown = ids.filter((id) => !P.out.includes(id));
  const ctx = { t, g, pos, P };
  if (auto && P.out.length) fail("Auto left a panel out", ctx);
  check(P.pos, shown, P.cols, auto ? E.NO_LIMIT : P.rows, auto, ctx);
  for (let k = 0; k < 6 && shown.length; k++) {
    const id = shown[rnd(shown.length)], r = P.pos[id], rmax = auto ? E.NO_LIMIT : P.rows;
    const tx = rnd(P.cols - r[2] + 1), ty = rnd((auto ? P.rows : P.rows - r[3]) + 1);
    const res = E.movePanel(P.pos, id, tx, ty, P.cols, rmax); moves++;
    const c2 = { ...ctx, id, tx, ty, res };
    if (!res.ok) { refused++; if (JSON.stringify(res.moved) !== "[]") fail("a refused move moves panels", c2); continue; }
    check(res.pos, shown, P.cols, rmax, auto, c2);
    if (!auto && (res.pos[id][0] !== tx || res.pos[id][1] !== ty)) fail("the moved panel is not where it was dropped", c2);
    P.pos = res.pos;
  }
}
// the reference example: three columns; Temperatures and GPU 0 in the middle column; Processes (1 by 2) in the third.
store = { v: { grid: "auto", pos: { cpu: [0, 0, 1, 1], mem: [0, 1, 1, 1], temps: [1, 0, 1, 1], gpu0: [1, 1, 1, 1], procs: [2, 0, 1, 2] } } };
const K = E.placeAll("v", ["procs", "temps", "gpu0", "cpu", "mem"]);
const kr = E.movePanel(K.pos, "procs", 1, 0, K.cols, E.NO_LIMIT);
const want = { cpu: [0, 0, 1, 1], mem: [0, 1, 1, 1], temps: [2, 0, 1, 1], gpu0: [2, 1, 1, 1], procs: [1, 0, 1, 2] };
if (!kr.ok || Object.entries(want).some(([k, r]) => String(kr.pos[k]) !== String(r))) fail("the reference example", kr);
// the review's case: 2 by 2 stored, the two left panels turned off: the other two fill both columns
store = { v: { grid: "auto", pos: { cpu: [0, 0, 1, 1], mem: [1, 0, 1, 1], gpu0: [0, 1, 1, 1], gpu1: [1, 1, 1, 1] } } };
const R = E.placeAll("v", ["mem", "gpu1"]);
if (R.cols !== 2 || new Set(Object.values(R.pos).map((r) => r[0])).size !== 2) fail("blank column after turning panels off", R);
// Auto, "more columns first": on a wide panel area (1400 by 780) 7 panels are 4 + 3, 6 are 3 + 3,
// 2 side by side, 1 fills it; on a tall area 4 panels are 2 by 2
const one = (n) => Array(n).fill([1, 1]);
if (E.autoCols(one(7)) !== 4 || E.autoCols(one(6)) !== 3 || E.autoCols(one(2)) !== 2 || E.autoCols(one(1)) !== 1) fail("Auto columns on a wide area", [7, 6, 2, 1].map((n) => E.autoCols(one(n))));
// a hand-made Auto arrangement keeps its columns (CPU made 2 by 2 in a 4 + 3 layout stays 4 wide, nothing moves)
const hand = { cpu: [0, 0, 2, 2], a: [2, 0, 1, 1], b: [3, 0, 1, 1], c: [2, 1, 1, 1], d: [3, 1, 1, 1], e: [0, 2, 1, 1], f: [1, 2, 1, 1] };
store = { v: { grid: "auto", pos: hand } };
const HP = E.placeAll("v", Object.keys(hand));
if (HP.cols !== 4 || Object.keys(hand).some((k) => String(HP.pos[k]) !== String(hand[k]))) fail("hand-made Auto arrangement moved", HP);
Object.assign(E.AREA, { w: 800, h: 900 }); if (E.autoCols(one(4)) !== 2) fail("Auto columns on a tall area", E.autoCols(one(4)));
console.log(`ok: 400 layouts, ${moves} moves (${refused} refused), the reference example`);
