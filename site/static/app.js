// The page: the tab bar; each machine's tab (toggled items share a grid); the
// Overview (each category across all machines, a small plot per machine or GPU), from live data (common.js).
// Every machine string in MM.machines is already HTML-escaped by common.js; labels and ids come from its fixed list.
// Item ids built from that text (a mount, an interface) are therefore escaped text: they are written into data-*
// attributes through attr(), so that reading them back (dataset) gives exactly the id again.
// each machine's color, by its place in raven.toml (five colors, reused in turn)
const mc = Object.fromEntries(MM.ids.map((id) => [id, `var(--m${MM.info(id).color})`]));
const lvColor = (p, warn, bad, base) => (p == null ? base : p >= bad ? "var(--bad)" : p >= warn ? "var(--warn)" : base);
const meter = (p, color, cls = "") => `<div class="meter ${cls}"><i style="width:${p == null ? 0 : Math.max(0, Math.min(100, p)).toFixed(1)}%;background:${color}"></i></div>`;
// a disk meter, or "–" when the percent is not known (never an empty bar that reads as 0)
const dmeter = (p) => (p == null ? `<span class="unavail">–</span>` : meter(p, lvColor(p, 90, 95, "#64748b")));
const ATTR = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "`": "&#96;" };
const attr = (s) => String(s).replace(/[&<>"'`]/g, (c) => ATTR[c]);   // no length cut: the id must come back whole
let current = MM.route();
const { pct, fix } = MM;
const swapText = (m) => MM.swapPcts(m).map((p) => fix(p)).join("/") + "%";
const swapTitle = (m) => m.swapAreas.map((a) => `${a.kind} ${fix(pct(a.used, a.size))}% of ${MM.mem(a.size, 0)}`).join(" · ");
const swapMax = (m) => { const p = MM.swapPcts(m).filter((v) => v != null); return p.length ? Math.max(...p) : null; };
const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);
// What a machine without a current report says in place of its values
function absent(m) {
  if (m.state === "never") return "Never reported";
  if (m.state === "bad") return "Bad data";
  if (m.state === "loading") return "Loading…";
  return `Stale · last report ${MM.ago(m.age)}`;
}
// Why a machine has no values to show (a phrase, already escaped)
function why(m) {
  if (m.state === "never") return "never reported";
  if (m.state === "bad") return `bad data: ${m.error || "the report could not be read"}`;
  return "waiting for the page server";
}
const isStale = (m) => m.state === "stale";
const serverDown = () => { const r = MM.reply(); return !r.ok && r.failedSince != null; };
const hhmm = (ts) => MM.clock(ts).replace(/:\d\d ET$/, " ET");

// ---- tab bar -----------------------------------------------------------------------------
function cardPlots(m) {
  // the Processes panel is a table, not a plot: it is left out of the card
  const its = items(m), all = selection(m, its).shown.map((id) => its.find((i) => i.id === id)).filter(Boolean);
  const sel = all.filter((it) => it.id !== "procs");
  if (!sel.length && all.length) return `<span class="cnone">Processes ${all[0].big || ""}</span>`;
  if (!sel.length) return `<span class="cnone">Nothing selected on its tab</span>`;
  const short = (it) => (it.id === "mem" ? "Mem" : it.id === "temp" ? "Temp" : it.id === "space" ? "Space" : it.id.startsWith("net:") ? "Net" : /^gpu\d+$/.test(it.id) ? "GPU " + it.id.slice(3) : it.name);   // a GPU's model is in its tooltip
  const val = (it) => it.big || (it.id === "space" ? fix(it.spaceMeter, 0, "%") : it.id.startsWith("net:") ? it.sub.replace(/ ↑.*/, "") : "");
  const plot = (it) => (it.spark ? MM.chart(it.spark.map((s) => ({ ...s, x: m.x, width: 1.2 })), { h: 28, grid: false, max: it.sparkMax }) : `<span class="cmeter">${dmeter(it.spaceMeter)}</span>`);
  const MAXC = 8, more = sel.length - MAXC;   // at most 8 in a card, so the bar stays short; the rest are counted
  return `<span class="cA">${sel.slice(0, MAXC).map((it) => `<span class="ci" title="${it.name}${it.id.startsWith("disk:") ? " (active time)" : ""}"><span class="cl"><span>${short(it)}</span><b class="num">${val(it)}</b></span><span class="cs">${plot(it)}</span></span>`).join("")}${more > 0 ? `<span class="cmore">+${more} more</span>` : ""}</span>`;
}
function tabs() {
  const rep = MM.reply();
  const upd = rep.ok ? `Updated ${MM.clock(rep.serverNow)}`
    : rep.failedSince ? `<span class="lv-bad">Page server not answering since ${MM.clock(rep.failedSince / 1000)}</span>` : "Loading…";
  let h = `<button class="tab ov" role="tab" data-id="overview" aria-selected="${current === "overview"}"><span class="n">Overview</span><span class="u num">${upd}</span></button>`;
  for (const m of MM.machines) {
    const st = MM.status(m);
    const live = m.state === "live";
    h += `<button class="tab ${m.hasData && !live ? "stale" : ""}" role="tab" data-id="${m.id}" aria-selected="${current === m.id}"><span class="n"><span class="dot ${st.level}"></span>${m.label}<span class="up">${live ? "up " + MM.duration(m.uptime_s) : ""}</span></span>`;
    // small plots of the items selected on that machine's tab,
    // the machine being viewed included; a machine with no current report says so above its last plots
    if (!m.hasData) h += `<span class="dn ${m.state === "bad" ? "lv-bad" : ""}">${absent(m)}</span>`;
    else h += (live ? "" : `<span class="dn">${absent(m)}</span>`) + cardPlots(m);
    h += `</button>`;
  }
  return h;
}
function go(id) { current = id; openMenu = null; sizeOpen = null; history.replaceState(null, "", "#" + id); render(); window.scrollTo(0, 0); MM.refreshNow(); }

// ---- selection: the toggled-on items in the order they were turned on, stored on the hub (layout.js) ------------------
// The stored list keeps ids that are absent right now (a disk not mounted, a GPU not reported): they are not drawn,
// and they come back when the item does. Duplicates and non-strings are dropped. If nothing stored is present (and
// the list was not cleared), the default is shown.
function readSel(key, ids, def) {   // key: the view, "overview" or a machine
  const raw = LAYOUT.panels(key);
  if (!Array.isArray(raw)) return { shown: def, stored: def };
  const stored = [...new Set(raw.filter((x) => typeof x === "string"))];
  if (raw.length && !stored.length) return { shown: def, stored: def };
  const shown = stored.filter((x) => ids.has(x) || isHole(x));   // a space left by a copied panel stays
  if (stored.length && !shown.length) return { shown: def, stored: [...def, ...stored] };
  return { shown, stored };
}
const isHole = (id) => id.startsWith("hole:");
const unent = (s) => String(s).replace(/&(amp|lt|gt|quot|#39|#96);/g, (m, k) => ({ amp: "&", lt: "<", gt: ">", quot: '"', "#39": "'", "#96": "`" })[k]);   // ids come escaped once
function writeSel(key, sel, id) {
  const s = sel.shown.includes(id) ? sel.stored.filter((x) => x !== id) : [...sel.stored.filter((x) => x !== id), id];
  LAYOUT.setPanels(key, s);
}
// ---- the grid: each panel has a place [column, row, width, height] on its view's
// grid, stored on the hub. The grid is "auto" or [columns, rows], 1-8 each. In Auto the column count fits the panel area's shape
// (autoCols), rows are added as needed, and a row or column left empty closes up. On the PC the grid always fills the
// panel area, rows sharing its height. A panel can be sized up to the grid (in Auto up to 2 by 2). A panel with no place, or whose
// place is taken or outside the grid, goes to the first free spot, in panel order; with a fixed grid full it is named as
// not fitting. On the phone (900 px or less) panels are one per row, in reading order, and the ones that do not fit the
// grid come last instead of being left out.
const MAXG = 8, AUTO_MAX = 2, NO_LIMIT = 200;
const phone = () => innerWidth <= 900;
const sizeName = (w, h) => `${w} × ${h}`;
const hits = (a, b) => a[0] < b[0] + b[2] && b[0] < a[0] + a[2] && a[1] < b[1] + b[3] && b[1] < a[1] + a[3];
const inside = (r, cols, rmax) => r[0] >= 0 && r[1] >= 0 && r[0] + r[2] <= cols && r[1] + r[3] <= rmax;
// Auto's column count: the grid fills the panel area, so the
// count that makes the panels nearest square wins, with each empty cell costing extra (7 panels on a wide screen: 4 + 3,
// not 3 short rows). AREA is the panel area's size in px, measured at each draw.
const AREA = { w: 1400, h: 780 };
function colsCost(c, whs) {   // how far c columns are from square panels, plus 2 for every empty cell share
  const n = whs.reduce((t, [w, h]) => t + w * h, 0), hmax = Math.max(1, ...whs.map(([, h]) => h));
  const r = Math.max(hmax, Math.ceil(n / c)), cw = (AREA.w - 10 * (c - 1)) / c, ch = (AREA.h - 10 * (r - 1)) / r;
  return cw <= 0 || ch <= 0 ? Infinity : Math.abs(Math.log(cw / ch)) + (2 * (c * r - n)) / (c * r);
}
function autoCols(whs) {
  const wmax = Math.max(1, ...whs.map(([w]) => w));
  let best = wmax, bc = Infinity;
  for (let c = wmax; c <= MAXG; c++) { const cost = colsCost(c, whs); if (cost < bc - 1e-9) { bc = cost; best = c; } }
  return best;
}
const DEFAULT_SIZE = { gpus: [2, 1] };   // the combined GPU panel starts 2 wide,
const placed = {};   // view -> the last placement drawn: {cols, rows, fixed, pos, out}, for dragging and sizing
// Auto: rows and columns no panel uses are closed up, so a move, or a panel that is absent now (a disk not mounted),
// never leaves a blank band
function closeAxis(pos, a) {   // a: 0 columns, 1 rows
  const used = new Set(); for (const r of Object.values(pos)) for (let i = r[a]; i < r[a] + r[a + 2]; i++) used.add(i);
  const map = new Map([...used].sort((p, q) => p - q).map((v, i) => [v, i]));
  if (Object.values(pos).every((r) => map.get(r[a]) === r[a])) return pos;
  return Object.fromEntries(Object.entries(pos).map(([k, r]) => { const q = r.slice(); q[a] = map.get(r[a]); return [k, q]; }));
}
// Auto: and when the panels leave a whole column of the Auto grid empty (a panel turned off, a move), they are packed
// again in reading order, keeping their sizes, so Auto never shows a blank column
function closeUp(pos, cols) {
  pos = closeAxis(closeAxis(pos, 1), 0);
  const ks = Object.keys(pos);
  if (!cols || !ks.length || Math.max(...ks.map((k) => pos[k][0] + pos[k][2])) >= cols) return pos;
  const order = ks.sort((a, b) => pos[a][1] - pos[b][1] || pos[a][0] - pos[b][0]), out = {};
  for (const k of order) {
    const [, , w, h] = pos[k];
    for (let y = 0; !out[k]; y++) for (let x = 0; x + w <= cols && !out[k]; x++) { const r = [x, y, w, h]; if (!Object.values(out).some((q) => hits(q, r))) out[k] = r; }
  }
  return closeAxis(out, 1);
}
function placeAll(view, ids, alias = {}) {   // alias: a panel with no place of its own starts at that one's (the combined GPUs: the first GPU's)
  const stored = { ...LAYOUT.pos(view) }, g = LAYOUT.grid(view), fixed = g !== "auto";
  for (const [id, from] of Object.entries(alias)) if (!stored[id] && stored[from]) stored[id] = [stored[from][0], stored[from][1], ...(DEFAULT_SIZE[id] || [1, 1])];
  const want = ids.map((id) => { const r = stored[id]; return r ? [r[2], r[3]] : DEFAULT_SIZE[id] || [1, 1]; });
  // Auto: when every panel shown has a place that fits with the others, those places set the columns (a hand-made
  // arrangement is kept), unless they suit the panel area clearly worse than Auto's own count; else Auto's count
  const own = ids.map((id) => stored[id]), whole = own.length && own.every((r, i) => r && r[0] + Math.min(r[2], AUTO_MAX) <= MAXG && own.every((q, j) => j >= i || !hits(q, r)));
  const packed = whole ? Object.values(closeAxis(Object.fromEntries(own.map((r, i) => [i, [r[0], r[1], Math.min(r[2], AUTO_MAX), r[3]]])), 0)) : [];   // empty columns closed
  const whs = want.map(([w, h]) => [Math.min(w, AUTO_MAX), Math.min(h, AUTO_MAX)]), ac = Math.min(MAXG, autoCols(whs));
  const hc = whole ? Math.max(...packed.map((r) => r[0] + r[2])) : 0;   // kept unless clearly worse for the window (panels turned off)
  const cols = fixed ? g[0] : hc && colsCost(hc, whs) <= colsCost(ac, whs) + 0.5 ? hc : ac;
  const rmax = fixed ? g[1] : NO_LIMIT;
  let pos = {}; const out = [];
  const free = (r) => inside(r, cols, rmax) && !Object.values(pos).some((q) => hits(q, r));
  const cap = (w, h) => (fixed ? [Math.min(w, cols), Math.min(h, rmax)] : [Math.min(w, AUTO_MAX, cols), Math.min(h, AUTO_MAX)]);
  ids.forEach((id) => { const r = stored[id]; if (!r) return; const [w, h] = cap(r[2], r[3]), q = [r[0], r[1], w, h]; if (free(q)) pos[id] = q; });
  ids.forEach((id, i) => {
    if (pos[id]) return;
    for (const [w, h] of [cap(...want[i]), [1, 1]]) {
      for (let y = 0; y + h <= rmax && !pos[id]; y++) for (let x = 0; x + w <= cols && !pos[id]; x++) if (free([x, y, w, h])) pos[id] = [x, y, w, h];
      if (pos[id]) break;
    }
    if (!pos[id]) out.push(id);
  });
  if (!fixed) pos = closeUp(pos, cols);
  const used = Math.max(0, ...Object.values(pos).map((r) => r[1] + r[3]));
  return (placed[view] = { cols, rows: fixed ? rmax : Math.max(1, used), fixed, pos, out });
}
// The nearest free spot for each of the panels in `them` (biggest first), with the others fixed; null when one has none
function settle(out, them, fixedIds, cols, rmax) {
  const done = fixedIds.slice();
  for (const k of them.slice().sort((a, b) => out[b][2] * out[b][3] - out[a][2] * out[a][3])) {
    const [ox, oy, w, h] = out[k]; let best = null, bd = Infinity;
    const ymax = rmax === NO_LIMIT ? Math.max(0, ...done.map((q) => out[q][1] + out[q][3])) + h : rmax;
    for (let y = 0; y + h <= ymax; y++) for (let x = 0; x + w <= cols; x++) {
      const r = [x, y, w, h]; if (done.some((q) => hits(out[q], r))) continue;
      const d = Math.hypot(x - ox, (y - oy) * 1.2); if (d < bd) { bd = d; best = r; }
    }
    if (!best) return null;
    out[k] = best; done.push(k);
  }
  return out;
}
// Put panel id at (tx, ty) with its size. The panels it lands on first try the space it left, all moved by the reverse of
// the drag so they keep their arrangement; else each goes to the free spot nearest its old one; else every other panel may move (a full fixed grid
// needs that). ok is false only when no arrangement was found.
function movePanel(pos, id, tx, ty, cols, rmax) {
  const P = pos[id], base = Object.fromEntries(Object.entries(pos).map(([k, r]) => [k, r.slice()]));
  base[id] = [tx, ty, P[2], P[3]];
  const finish = (out) => { if (rmax === NO_LIMIT) out = closeUp(out, cols); return { pos: out, ok: true, moved: Object.keys(out).filter((k) => k !== id && (out[k][0] !== pos[k][0] || out[k][1] !== pos[k][1])) }; };
  const over = Object.keys(base).filter((k) => k !== id && hits(base[k], base[id]));
  if (!over.length) return finish(base);
  const dx = P[0] - tx, dy = P[1] - ty, rest = Object.keys(base).filter((k) => k !== id && !over.includes(k));
  const shifted = Object.fromEntries(over.map((k) => [k, [base[k][0] + dx, base[k][1] + dy, base[k][2], base[k][3]]]));
  if (Object.values(shifted).every((r) => inside(r, cols, rmax) && !hits(r, base[id]) && !rest.some((k) => hits(r, base[k])))) return finish({ ...base, ...shifted });
  let out = settle(Object.fromEntries(Object.entries(base).map(([k, r]) => [k, r.slice()])), over, [id, ...rest], cols, rmax);
  if (out) return finish(out);
  out = settle(Object.fromEntries(Object.entries(base).map(([k, r]) => [k, r.slice()])), [...over, ...rest], [id], cols, rmax);
  return out ? finish(out) : { pos: base, ok: false, moved: [] };
}
// The grid of a view: panels [{id, name, html}] placed, in reading order (the phone shows them one per row in that order)
let sizeOpen = null, sizeMsg = null;   // the panel (item id) whose size grid is open; why the last size did not fit
function gridHTML(view, panels, alias) {
  const a = document.querySelector(".mview .right");   // the panel area as last drawn (its size does not depend on the grid)
  if (a && a.clientWidth > 0) { AREA.w = a.clientWidth; AREA.h = a.clientHeight; } else { AREA.w = Math.max(300, innerWidth - 400); AREA.h = Math.max(200, innerHeight - 140); }
  const P = placeAll(view, panels.map((p) => p.id), alias);
  // the grid fits the panel area on the PC: the rows share its height; a panel too small scrolls inside itself
  const rowsCss = `repeat(${P.rows}, minmax(0, 1fr))`;
  const maxW = P.fixed ? P.cols : Math.min(AUTO_MAX, P.cols), maxH = P.fixed ? P.rows : AUTO_MAX;
  const order = panels.filter((p) => P.pos[p.id]).sort((a, b) => P.pos[a.id][1] - P.pos[b.id][1] || P.pos[a.id][0] - P.pos[b.id][0]);
  const cells = order.map(({ id, html }) => {
    const [x, y, w, h] = P.pos[id];
    let pop = "";
    if (sizeOpen === id) {
      let c = "";
      for (let yy = 1; yy <= maxH; yy++) for (let xx = 1; xx <= maxW; xx++) c += `<button class="sgc${xx <= w && yy <= h ? " on" : ""}" data-sgc="${xx}x${yy}" data-sgw="${xx}" data-sgh="${yy}" tabindex="${xx === w && yy === h ? 0 : -1}" aria-label="${sizeName(xx, yy)}"></button>`;
      pop = `<div class="szpop" data-szid="${attr(id)}" data-cur="${w}x${h}"${sizeMsg ? ` data-fail="${sizeMsg.fail}"` : ""} role="dialog" aria-label="Panel size"><div class="sgt">Size</div><div class="sgg" style="grid-template-columns:repeat(${maxW},${maxW > 4 ? 18 : 34}px);grid-auto-rows:${maxW > 4 || maxH > 4 ? 18 : 34}px">${c}</div><div class="sgl${sizeMsg ? " bad" : ""}">${sizeMsg ? sizeMsg.text : sizeName(w, h)}</div></div>`;
    }
    const grip = `<button class="cgrip" data-cgrip="${attr(id)}" title="Size: ${sizeName(w, h)}. Drag to resize (up to ${maxW} × ${maxH}); click for sizes" aria-label="Size of this panel: ${sizeName(w, h)}" aria-expanded="${sizeOpen === id}">◢</button>`;
    return html.replace(/^<div class="dp"/, `<div class="dp" data-h="${h}" style="grid-column:${x + 1} / span ${w};grid-row:${y + 1} / span ${h}"`).replace(/<\/div>\s*$/, `${grip}${pop}</div>`);
  });
  const names = P.out.map((id) => panels.find((p) => p.id === id)?.name || attr(id));   // names come escaped
  if (phone()) for (const id of P.out) cells.push(panels.find((p) => p.id === id).html.replace(/^<div class="dp"/, '<div class="dp" data-h="1"'));
  const out = names.length && !phone() ? `<div class="sub gridout">No room in the ${P.cols} × ${P.rows} grid for: ${names.join(", ")}. Make the grid bigger or a panel smaller.</div>` : "";
  return `<div class="gridA" data-view="${attr(view)}" style="grid-template-columns:repeat(${P.cols},minmax(0,1fr));grid-template-rows:${rowsCss}">${cells.join("")}</div>${out}`;
}
// ---- the settings of a view: ⚙ in the left panel's header,
// where Clear was, shows or hides them under the header. Grid size: a button (Auto ▾ or 3 × 2 ▾) that opens Auto and
// 8 by 8 squares; Combine GPUs: an on/off switch (machines with more than one GPU). Stored on the hub with the layout.
const SET_KEY = "mm-settings-open";   // which views have their settings open, in this browser only
const setOpenOf = () => { try { return JSON.parse(localStorage.getItem(SET_KEY)) || {}; } catch { return {}; } };
let setOpenMap = setOpenOf(), setAnim = false, gridPop = false;
const isSetOpen = (v) => setOpenMap[v] === true;
const gname = (g) => (g === "auto" ? "Auto" : `${g[0]} × ${g[1]}`);
const setBtn = (v) => { const o = isSetOpen(v); return `<button class="mkgear${o ? " on" : ""}" data-set="toggle" aria-pressed="${o}" aria-expanded="${o}" title="${o ? "Hide the settings" : "Settings: grid size, Combine GPUs"}" aria-label="Settings">⚙</button>`; };
function squares(cur) {
  let h = "";
  const [fx, fy] = cur === "auto" ? [1, 1] : cur;   // one tab stop, on the current size; arrow keys move between the squares
  for (let y = 1; y <= MAXG; y++) for (let x = 1; x <= MAXG; x++) h += `<button class="gsq${cur !== "auto" && x <= cur[0] && y <= cur[1] ? " on" : ""}" data-gsq="${x}x${y}" data-x="${x}" data-y="${y}" tabindex="${x === fx && y === fy ? 0 : -1}" aria-label="${x} × ${y}"></button>`;
  return `<div class="gsqs">${h}</div>`;
}
function setSlide(view, gpus) {
  if (!isSetOpen(view)) return "";
  const g = LAYOUT.grid(view), anim = setAnim ? " anim" : ""; setAnim = false;
  const comb = LAYOUT.combine(view);
  const one = gpus < 2;   // the Overview has no GPU panels to combine; a machine with one GPU or none shows the switch off and disabled
  const sw = view === OKEY ? "" : `<div class="mkrow"><span class="mkl">Combine GPUs</span><button class="mksw${comb && !one ? " on" : ""}" data-set="comb" role="switch" aria-checked="${comb && !one}" aria-label="Combine GPUs"${one ? ` disabled title="This machine has ${gpus ? "one GPU" : "no GPU"}"` : ""}><i></i></button></div>`;
  const cp = view === OKEY ? "" : copyRow(view);
  return `<div class="mkslide lookA${anim}"><div class="mkrow"><span class="mkl">Grid size</span><span class="mkpw"><button class="mkbtn" data-set="gridbtn" aria-expanded="${gridPop}"><span class="mkmini">▦</span>${gname(g)} ▾</button>
    ${gridPop ? `<div class="mkpop" role="dialog" aria-label="Grid size"><button class="mkchip${g === "auto" ? " on" : ""}" data-set="auto">Auto</button>${squares(g)}<div class="mkpl num" data-gl>${gname(g)}</div></div>` : ""}</span></div>${sw}${cp}</div>`;
}
// ---- copy a machine's layout to other machines: Copy to… in
// the settings; its menu lists each other machine with what it lacks, and All other machines. One click copies: the
// panels, their places and sizes, the grid size and Combine GPUs replace that machine's. A panel it lacks becomes a
// space to fill ("hole:<id>"); networks and disks are not matched by name; the space is left for a panel of the same kind first.
// A bar at the top says what happened, with Undo (and Open, for one machine).
let copyOpen = false, copyUndo = null, toastT = null;
const idName = (id) => (id === "gpus" ? "GPUs" : /^gpu\d+$/.test(id) ? `GPU ${id.slice(3)}` : id.startsWith("net:") ? `Network ${id.slice(4)}` : id.startsWith("disk:") ? `Disk ${id.slice(5)}`
  : { cpu: "CPU", mem: "Memory", temp: "Temperatures", procs: "Processes", space: "Disk space" }[id] || id);
function copyPlan(src, tgt) {
  const sm = MM.byId[src], tm = MM.byId[tgt];
  // where each panel is drawn now (its own place, or the one the page gave it), so the other machine looks the same
  // A space on the source copies as itself (or as the panel, where the target has it). Combined GPUs: the target's
  // GPUs share the panel's place; the ones it lacks are left out, and with no GPU at all the place is one space.
  let shown = selection(sm, items(sm)).shown.map((id) => (isHole(id) ? id.slice(5) : id)); const pos = { ...LAYOUT.pos(selKey(src)), ...(phone() ? {} : placed[selKey(src)]?.pos || {}) };   // the phone's one-per-row is not a layout
  for (const id of Object.keys(pos)) if (isHole(id) && !pos[id.slice(5)]) pos[id.slice(5)] = pos[id];
  const have = new Set(items(tm).map((i) => i.id)), to = (id) => (have.has(id) ? id : "hole:" + id);
  const comb = LAYOUT.combine(selKey(src)) && sm.gpus.length > 1, isG = (id) => /^gpu\d+$/.test(id);
  const tG = items(tm).map((i) => i.id).filter(isG), gi = shown.indexOf("gpus");
  if (gi >= 0 && tG.length) {   // a "GPUs" space copied to a machine with GPUs becomes its GPUs, at that place
    shown = [...shown.slice(0, gi), ...tG.filter((x) => !shown.includes(x)), ...shown.slice(gi + 1)];
    if (pos.gpus && !pos[tG[0]]) pos[tG[0]] = pos.gpus.slice();
  }
  let ids = shown, holes = shown.filter((id) => !have.has(id));
  const np = {};
  if (comb && pos.gpus) {
    const g = shown.filter(isG), tg = g.filter((id) => have.has(id));
    ids = shown.filter((id) => !isG(id) || have.has(id)); holes = holes.filter((id) => !isG(id));
    if (!tg.length && g.length) { ids.splice(shown.indexOf(g[0]), 0, "gpus"); holes.push("gpus"); }
    if (tg.length > 1) np.gpus = pos.gpus.slice(); else if (tg.length === 1) np[tg[0]] = pos.gpus.slice(); else if (g.length) np["hole:gpus"] = pos.gpus.slice();
  }
  for (const id of ids) if (pos[id] && !(comb && pos.gpus && isG(id))) np[to(id)] = pos[id].slice();
  return { view: { panels: [...new Set(ids.map(to))], pos: np, grid: LAYOUT.grid(selKey(src)), combine: LAYOUT.combine(selKey(src)) }, holes };
}
const copyTargets = (src) => MM.machines.filter((m) => m.id !== src && m.hasData);
const lacks = (p) => (p.holes.length ? `${p.holes.length} to fill: ${p.holes.map(idName).join(", ")}` : "every panel is there");
function copyRow(view) {
  const m = MM.byId[view]; if (!m) return "";
  const o = copyTargets(m.id);
  const menu = copyOpen ? `<div class="cpmenu" role="menu">${o.map((t) => `<button role="menuitem" data-cp="to" data-m="${attr(t.id)}"><b>${t.label}</b><span>${attr(unent(lacks(copyPlan(m.id, t.id))))}</span></button>`).join("")}<button role="menuitem" data-cp="all"><b>All other machines</b><span>${o.length} ${o.length === 1 ? "machine" : "machines"}</span></button></div>` : "";
  return `<div class="mkrow"><span class="mkl">Copy layout</span><span class="mkpw cpw"><button class="mkbtn" data-cp="menu" aria-expanded="${copyOpen}"${o.length ? "" : ` disabled title="No other machine has data now"`}>Copy to… ▾</button>${menu}</span></div>`;
}
function copyTo(src, tgts) {
  const views = {}, holes = {};
  for (const t of tgts) { const p = copyPlan(src, t); views[selKey(t)] = p.view; holes[t] = p.holes.length; }
  copyUndo = Object.fromEntries(tgts.map((t) => [selKey(t), LAYOUT.view(selKey(t))]));
  const before = copyUndo;
  LAYOUT.setViews(views).then((ok) => {
    if (ok === false) { LAYOUT.showViews(before); copyUndo = null; toast(`${MM.hubText} refused the copy. Nothing changed.`, null, true); lastHTML.view = null; render(); }
    else if (ok === "queued") toast(`${MM.hubText} did not answer. The copy shows here and is saved when ${MM.hubText} answers; Undo still works.`);
  });
  copyOpen = false;
  const n = Object.values(holes).reduce((a, b) => a + b, 0), name = (id) => MM.byId[id]?.label || id;
  toast(`Copied ${name(src)}'s layout to ${tgts.length === 1 ? name(tgts[0]) : `${tgts.length} machines`}. ${n ? `${n} ${n === 1 ? "space" : "spaces"} to fill.` : "Every panel was there."}`, tgts.length === 1 ? tgts[0] : null);
  lastHTML.view = null; render();
}
function hideToast() { document.querySelector(".cptoast")?.classList.remove("on"); copyUndo = null; }   // Undo only while it shows
function toast(text, open, plain) {
  let t = document.querySelector(".cptoast");
  if (!t) { t = document.createElement("div"); t.className = "cptoast"; t.setAttribute("role", "status"); document.body.append(t); }
  t.innerHTML = `<span></span>${plain ? "" : `<button data-cp="undo">Undo</button>`}${open ? `<button data-cp="open" data-m="${attr(open)}">Open ${MM.byId[open]?.label || ""}</button>` : ""}<button data-cp="x" aria-label="Close">✕</button>`;
  t.firstChild.textContent = text;
  t.classList.add("on"); clearTimeout(toastT); toastT = setTimeout(hideToast, plain ? 3000 : 12000);
}
document.addEventListener("click", (e) => {
  const c = e.target.closest("[data-cp]");
  if (!c) { if (copyOpen && !e.target.closest(".cpmenu")) { copyOpen = false; lastHTML.view = null; render(); } return; }
  const d = c.dataset, hide = hideToast;
  if (d.cp === "menu") { copyOpen = !copyOpen; lastHTML.view = null; render(); if (copyOpen && e.detail === 0) document.querySelector(".cpmenu button")?.focus(); return; }
  const kb = e.detail === 0, undoFocus = () => kb && document.querySelector(".cptoast [data-cp=undo]")?.focus();
  if (d.cp === "to") { copyTo(current, [d.m]); return undoFocus(); }
  if (d.cp === "all") { copyTo(current, copyTargets(current).map((m) => m.id)); return undoFocus(); }
  if (d.cp === "undo") { const u = copyUndo; hide(); if (u) { LAYOUT.setViews(u); toast("Copy undone.", null, true); lastHTML.view = null; render(); } return; }
  if (d.cp === "open") { hide(); return go(d.m); }
  if (d.cp === "x") return hide();
}, true);
addEventListener("keydown", (e) => {
  if (e.key === "Escape" && copyOpen) { copyOpen = false; lastHTML.view = null; render(); document.querySelector("[data-cp=menu]")?.focus({ preventScroll: true }); }
  const b = e.target.closest?.(".cpmenu button"); if (!b || (e.key !== "ArrowDown" && e.key !== "ArrowUp")) return;
  e.preventDefault(); (e.key === "ArrowDown" ? b.nextElementSibling : b.previousElementSibling)?.focus();
});
function setClick(e) {
  const b = e.target.closest("[data-set], [data-gsq]"); if (!b) return false;
  const v = viewKey();
  let focusAfter = null;
  if (b.dataset.set === "toggle") {
    setOpenMap = { ...setOpenOf(), [v]: !isSetOpen(v) }; setAnim = setOpenMap[v]; gridPop = false; focusAfter = "[data-set=toggle]";
    try { localStorage.setItem(SET_KEY, JSON.stringify(setOpenMap)); } catch {}
  }
  else if (b.dataset.set === "gridbtn") { gridPop = !gridPop; focusAfter = gridPop ? ".mkpop .gsq[tabindex='0']" : "[data-set=gridbtn]"; }
  else if (b.dataset.set === "auto") {   // Auto arranges the panels again, in their order ; sizes stay
    const st = LAYOUT.pos(v);
    if (Object.keys(st).length) LAYOUT.setPos(v, Object.fromEntries(Object.entries(st).map(([k, r]) => [k, [0, 0, r[2], r[3]]])));
    LAYOUT.setGrid(v, "auto"); gridPop = false; focusAfter = "[data-set=gridbtn]";
  }
  else if (b.dataset.set === "comb") LAYOUT.setCombine(v, !LAYOUT.combine(v));
  else if (b.dataset.gsq) {   // panels keep their places in the new grid: the ones placed for them are saved first
    const P = placed[v]; if (P && Object.keys(P.pos).some((id) => !LAYOUT.pos(v)[id])) LAYOUT.setPos(v, { ...LAYOUT.pos(v), ...P.pos });
    LAYOUT.setGrid(v, [+b.dataset.x, +b.dataset.y]); gridPop = false; focusAfter = "[data-set=gridbtn]";
  }
  lastHTML.view = null; render(); requestAnimationFrame(fitParts);
  if (focusAfter && e.detail === 0) document.querySelector(focusAfter)?.focus({ preventScroll: true });   // from the keyboard: keep the place
  return true;
}
document.addEventListener("click", (e) => { if (gridPop && !e.target.closest(".mkpw")) { gridPop = false; lastHTML.view = null; render(); } });
addEventListener("keydown", (e) => { if (e.key === "Escape" && gridPop) { gridPop = false; lastHTML.view = null; render(); document.querySelector("[data-set=gridbtn]")?.focus({ preventScroll: true }); } });
addEventListener("keydown", (e) => {   // arrow keys move between the squares (grid size, and a panel's size)
  const q = e.target.closest?.("[data-gsq], [data-sgc]"); if (!q) return;
  const d = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key]; if (!d) return;
  e.preventDefault();
  const k = q.dataset.gsq ? "gsq" : "sgc", [qx, qy] = q.dataset[k].split("x").map(Number);
  const n = q.parentElement.querySelector(`[data-${k}="${qx + d[0]}x${qy + d[1]}"]`); if (!n) return;
  q.tabIndex = -1; n.tabIndex = 0; n.focus(); n.dispatchEvent(new PointerEvent("pointerover", { bubbles: true }));
});
document.addEventListener("pointerover", (e) => {   // the squares say which size they would set
  const q = e.target.closest?.("[data-gsq]"); if (!q) return;
  const box = q.parentElement, x = +q.dataset.x, y = +q.dataset.y;
  box.querySelectorAll(".gsq").forEach((c) => c.classList.toggle("hov", +c.dataset.x <= x && +c.dataset.y <= y));
  const l = box.parentElement.querySelector("[data-gl]"); if (l) l.textContent = `${x} × ${y}`;
});
const compactBtn = () => `<button class="cmpb" data-compact aria-pressed="${LAYOUT.compact}" title="${LAYOUT.compact ? "Widen the left panel" : "Make the left panel compact"}" aria-label="${LAYOUT.compact ? "Widen the left panel" : "Make the left panel compact"}">${LAYOUT.compact ? "⇥" : "⇤"}</button>`;

// ---- Overview: a small plot each -------------------------
// The machine tab's frame: a left column with one row per category (CPU, GPUs, ...) compared across all machines;
// clicking a row toggles it, and the toggled-on categories share the right panel as a grid (same tiling as the machine
// tab). Each category shows one small plot per machine or GPU, all on the same scale, each labeled with its current
// value; clicking a small plot opens that machine's tab. Temperatures: CPU and GPU on separate plots (at most 3).
// A stale machine's small plots are grayed, labeled stale, and left out of "highest", "fullest" and the shared scale.
const pctSeries = (arr, tot) => arr.map((v) => (v == null || !tot ? null : (v / tot) * 100));
const allOn = () => MM.machines.filter((m) => m.hasData);
function ovItems() {
  const have = allOn(), out = [];
  const mEntry = (m, data, now, extra = {}) => ({ name: m.label, color: mc[m.id], data, x: m.x, now, stale: isStale(m), mid: m.id, label: m.label, ...extra });
  const gEntry = (m, g, data, now, extra = {}) => mEntry(m, data, now, { name: `${m.label} GPU ${g.index}`, sub: g.name, ...extra });
  const gEntries = (f, nowf) => have.flatMap((m) => m.gpus.map((g) => gEntry(m, g, f(g), nowf(g))));
  const pctF = (v) => fix(v, 0, "%");
  // tag: says which group a "highest" value comes from; miss: what a machine left out of the group lacks
  out.push({ id: "cpu", name: "CPU", groups: [{ label: "CPU use", max: 100, fmt: pctF, entries: have.map((m) => mEntry(m, m.cpuHist, m.cpu)) }] });
  out.push({ id: "mem", name: "Memory", groups: [{ label: "Memory used, % of each machine's total", max: 100, fmt: pctF, entries: have.map((m) => mEntry(m, pctSeries(m.memHist, m.mem_total), pct(m.memUsed, m.mem_total))) }] });
  const sw = have.filter((m) => m.swapAreas.length);
  if (sw.length) out.push({ id: "swap", name: "Swap", groups: [{ label: "Swap in use (zram and swap file together)", max: "auto", fmt: (v) => MM.mem(v), miss: "no swap", entries: sw.map((m) => mEntry(m, m.swapHist, m.swapUsed)) }] });
  if (have.some((m) => m.gpus.length)) {
    out.push({ id: "gpu", name: "GPUs", groups: [{ label: "GPU use", max: 100, fmt: pctF, miss: "no GPU", entries: gEntries((g) => g.utilHist, (g) => g.util) }] });
    const known = have.every((m) => m.gpus.every((g) => g.memHistKnown));
    out.push({ id: "vram", name: "VRAM", note: known ? "" : "Some collectors do not record VRAM history yet; their plots say so.",
      groups: [{ label: "VRAM used, % of each card", max: 100, fmt: pctF, miss: "no GPU", entries: have.flatMap((m) => m.gpus.map((g) => gEntry(m, g, pctSeries(g.memHist, g.mem_total), pct(g.mem_used, g.mem_total), { sub: `${MM.mem(g.mem_used)} of ${MM.mem(g.mem_total, 0)}`, unknown: !g.memHistKnown }))) }] });
    out.push({ id: "power", name: "GPU power", groups: [{ label: "GPU power, % of each card's limit", max: 100, fmt: pctF, miss: "no GPU", entries: have.flatMap((m) => m.gpus.map((g) => gEntry(m, g, pctSeries(g.powerHist, g.power_limit), pct(g.power, g.power_limit), { sub: `${fix(g.power, 0)} of ${fix(g.power_limit, 0)} W` }))) }] });
  }
  const tF = (v) => fix(v, 0, " °C");
  const ct = have.filter((m) => m.cpuTemp != null || m.cpuTempHist.some((v) => v != null));
  out.push({ id: "temp", name: "Temperatures", groups: [
    { label: "CPU temperature", tag: "CPU", max: 100, fmt: tF, miss: "no CPU temperature sensor", entries: ct.map((m) => mEntry(m, m.cpuTempHist, m.cpuTemp)) },
    ...(have.some((m) => m.gpus.length) ? [{ label: "GPU temperature", max: 100, fmt: tF, miss: "no GPU", entries: gEntries((g) => g.tempHist, (g) => g.temp) }] : []),
  ].filter((g) => g.entries.length) });
  out.push({ id: "net", name: "Network", groups: [
    { label: "Receiving", tag: "receiving", max: "auto", fmt: MM.rate, entries: have.map((m) => mEntry(m, m.rxHist, m.rx)) },
    { label: "Sending", tag: "sending", max: "auto", fmt: MM.rate, entries: have.map((m) => mEntry(m, m.txHist, m.tx)) }] });
  out.push({ id: "dio", name: "Disk read/write", groups: [
    { label: "Read, all disks of each machine", tag: "read", max: "auto", fmt: MM.rate, entries: have.map((m) => mEntry(m, m.diskRHist, m.diskR)) },
    { label: "Write, all disks of each machine", tag: "write", max: "auto", fmt: MM.rate, entries: have.map((m) => mEntry(m, m.diskWHist, m.diskW)) }] });
  out.push({ id: "space", name: "Disk space", groups: [], space: true });
  return out;
}
// the shared scale's top: from the machines with a current report (from every machine only when none has one)
function topOf(g) {
  if (g.max !== "auto") return g.max;
  const live = g.entries.filter((e) => !e.stale), use = live.length ? live : g.entries;
  let t = 0; for (const e of use) { const [, mx] = minmax(e.data, e.x); if (mx != null && mx > t) t = mx; }
  return t > 0 ? t * 1.1 : null;   // null: no reading above zero, so no scale to state
}
// the highest current value of a category, across all its groups, from machines with a current report
function busiest(it) {
  let best = null;
  for (const g of it.groups) for (const e of g.entries) if (e.now != null && !e.stale && (best == null || e.now > best.e.now)) best = { e, g };
  return best;
}
function fullestDisk() {
  let f = { p: null };
  for (const m of allOn()) if (!isStale(m)) for (const d of m.disks) if (d.pct != null && (f.p == null || d.pct > f.p)) f = { p: d.pct, m, d };
  return f;
}
function ovSidebar(its, sel) {
  let h = "";
  for (const it of its) {
    const on = sel.includes(it.id), b = it.space ? null : busiest(it), f = it.space ? fullestDisk() : null;
    const g = b ? b.g : it.groups[0];   // the sparkline: the group that holds the highest value
    const sub = it.space ? (f.m ? `fullest: ${f.m.label} ${f.d.mount} ${fix(f.p, 0, "%")}` : "–")
      : b ? `highest: ${b.e.name}${b.g.tag ? " " + b.g.tag : ""} ${b.g.fmt(b.e.now)}` : "–";
    const spark = it.space ? `<span class="spx">${dmeter(f.p)}</span>`
      : g ? MM.chart(g.entries.map((e) => ({ data: e.data, x: e.x, color: e.color, width: 1, opacity: e.stale ? 0.35 : null })), { h: 40, grid: false, max: topOf(g) }) : "";
    h += `<button class="row ${on ? "on" : ""}" data-toggle="${attr(it.id)}" aria-pressed="${on}"><span class="cb">${on ? "✓" : ""}</span><span class="sp">${spark}</span>
      <span class="tx"><span class="nm">${it.name}</span><span class="sb num" title="${sub}">${sub}</span></span><span class="bg num">${b ? b.g.fmt(b.e.now) : ""}</span></button>`;
  }
  return h;
}
// Disk space: every disk on every machine, fullest first
function allSpace() {
  const rows = allOn().flatMap((m) => m.disks.map((d) => ({ m, d }))).sort((a, b) => (b.d.pct ?? -1) - (a.d.pct ?? -1));
  if (!rows.length) return `<div class="sub">No machine reports a disk.</div>`;
  return `<div class="space">${rows.map(({ m, d }) => `<div class="sr4 ${isStale(m) ? "stale" : ""}" data-id="${m.id}" tabindex="0" role="link" title="Open ${m.label}"><span class="mn"><span class="dot" style="background:${mc[m.id]}"></span> ${m.label}${isStale(m) ? ` <span class="stl">stale</span>` : ""}</span><span class="mt" title="${d.mount}">${d.mount}</span><span class="pc num ${MM.lv.disk(d.pct)}">${fix(d.pct, 0, "%")}</span>${dmeter(d.pct)}<span class="fr num">${MM.bytes(d.avail)} free</span></div>`).join("")}</div>`;
}
// One group (one plot's worth): a small plot per machine or GPU, same scale in each. Each small plot joins the hover
// time cursor (plotStore), so moving over any plot shows every plot's value at that moment; the time itself is shown
// once, in the panel's header.
function groupHTML(g) {
  const top = topOf(g);
  return `<div class="pb ovg"><div class="pl"><span class="pn">${g.label}</span><span class="mm">${top == null ? "no readings above zero in the last hour" : `same scale in every small plot, top ${g.fmt(top)}`}</span></div>
    <div class="multi">${g.entries.map((e) => {
      let plot;
      if (e.unknown) plot = `<div class="mpv mpx">not recorded yet</div>`;
      else {
        const id = "p" + plotStore.size;
        plotStore.set(id, { m: { x: e.x }, p: { series: [{ name: "", data: e.data, fmt: g.fmt }] }, small: true });
        plot = `<div class="mpv" data-plot="${id}">${MM.chart([{ data: e.data, x: e.x, color: e.color, fill: .18, width: 1.3 }], { h: 60, max: top ?? 1 })}${e.data.some((v, i) => v != null && e.x[i] != null && e.x[i] >= 0) ? "" : `<span class="since">no readings in the last hour</span>`}<div class="xh"></div></div>`;
        e.ro = id;
      }
      const full = `${e.name}${e.sub ? " · " + e.sub : ""}${e.stale ? " · stale" : ""}`;
      return `<div class="mp ${e.stale ? "stale" : ""}" data-id="${e.mid}" tabindex="0" role="link" aria-label="${full}: ${g.fmt(e.now)}. Open ${e.label}" title="${full}. Open ${e.label}"><div class="mpl"><span class="dot" style="background:${e.color}"></span><b>${e.name}</b>${e.stale ? `<span class="stl">stale</span>` : ""}${e.ro ? `<span class="ro num" data-ro="${e.ro}"></span>` : ""}<b class="num mv">${g.fmt(e.now)}</b></div>${e.sub ? `<div class="mps muted">${e.sub}</div>` : ""}${plot}</div>`;
    }).join("")}</div></div>`;
}
// The machines a panel leaves out, and why: no report at all, or no such sensor
function ovMissing(it) {
  const parts = [];
  const gone = MM.machines.filter((m) => !m.hasData);
  if (gone.length) parts.push(`Not shown: ${gone.map((m) => `${m.label} (${why(m)})`).join(", ")}`);
  const have = allOn();
  if (it.space) {
    const nd = have.filter((m) => !m.disks.length);
    if (nd.length) parts.push(`no disks reported: ${nd.map((m) => m.label).join(", ")}`);
  }
  const misses = new Map();   // one line per reason, even when two groups give it
  for (const g of it.groups) if (g.miss) {
    const miss = have.filter((m) => !g.entries.some((e) => e.mid === m.id)).map((m) => m.label);
    if (miss.length) misses.set(g.miss, [...new Set([...(misses.get(g.miss) || []), ...miss])]);
  }
  if (it.id === "temp" && have.length && !it.groups.some((g) => g.tag === "CPU")) misses.set("no CPU temperature sensor", have.map((m) => m.label));
  for (const [k, v] of misses) parts.push(`${k}: ${v.join(", ")}`);
  return parts.length ? `<div class="sub ns">${parts.join(" · ")}</div>` : "";
}
function ovPanel(it) {
  const body = !allOn().length ? `<div class="sub">No machine has data to compare.</div>`
    : it.space ? allSpace()
    : it.groups.length ? it.groups.map(groupHTML).join("") : `<div class="sub">No machine reports this.</div>`;
  return `<div class="dp" data-item="${attr(it.id)}"><div class="dh ovh"><b class="dn2">${it.name}</b>${it.space ? "" : `<span class="ht num" data-ht></span>`}<span class="muted">all machines, ${it.space ? "now" : "last hour"}</span></div>
    ${it.note ? `<div class="sub">${it.note}</div>` : ""}${ovMissing(it)}<div class="db">${body}</div></div>`;
}
const OKEY = "overview";
const ovSel = (its) => readSel(OKEY, new Set(its.map((i) => i.id)), its.some((i) => i.id === "gpu") ? ["cpu", "gpu"] : ["cpu", "mem"]);
function overview() {
  const its = ovItems(), sel = ovSel(its).shown;
  const on = sel.map((id) => its.find((i) => i.id === id)).filter(Boolean);
  const rep = MM.reply();
  const down = serverDown() ? `<div class="banner downbox"><b>Page server not answering</b> since ${MM.clock(rep.failedSince / 1000)}. The values below are each machine's last report that reached this page; whether the machines are still reporting is not known until the page server answers again.</div>` : "";
  return `${down}<div class="mview"><aside class="side"><div class="sh">${compactBtn()}<b>All machines</b><span class="muted num">${rep.ok ? MM.clock(rep.serverNow) : ""}</span>${setBtn(OKEY)}</div>${setSlide(OKEY, 0)}${ovSidebar(its, sel)}</aside>
    <section class="right">${on.length ? gridHTML(OKEY, on.map((it) => ({ id: it.id, name: it.name, html: ovPanel(it) })))
      : `<div class="empty">Nothing selected. Click items on the left to compare them across all machines; several can be on at once.</div>`}</section></div>`;
}

// ---- a machine's tab -----------------------------------------------
// The left column lists the machine's hardware with small plots; clicking a row toggles it, and every toggled-on item
// shares the right panel as a grid: 1 fills it, 2 side by side, 3 in a row, 4 as 2 by 2, more wrap into rows.
const flat = (v, len) => Array.from({ length: len }, () => v);
function minmax(data, x) {
  let mn = null, mx = null;
  data.forEach((v, i) => { if (v == null || x[i] == null || x[i] < 0) return; if (mn == null || v < mn) mn = v; if (mx == null || v > mx) mx = v; });
  return [mn, mx];
}
const REF = new Set(["total", "limit", "85 °C"]);   // reference lines: no stats, no hover value
const scaleOf = (total, k) => (total ? total * k : "auto");   // a plot's top from a known total, else from the data
// a plot with a total or limit line is labeled with that value (the plot's top sits a little above it)
function refLabel(p) {
  const r = p.series.find((s) => s.name === "total" || s.name === "limit"); if (!r) return null;
  const v = [...r.data].reverse().find((x) => x != null); return v == null ? null : `${r.name} ${r.fmt(v)}`;
}
function items(m) {
  if (!m.hasData) return [];
  const L = m.x.length, out = [];
  const mp = pct(m.memUsed, m.mem_total);
  out.push({
    id: "cpu", group: "Compute", name: "CPU", color: "var(--cpu)", spark: [{ data: m.cpuHist, color: "var(--cpu)", fill: .15 }], sparkMax: 100,
    big: fix(m.cpu, 0, "%"), sub: `${fix(m.threads)} threads${m.cpuTemp != null ? " · " + fix(m.cpuTemp, 0, " °C") : ""}`,
    facts: [["Use", fix(m.cpu, 1, "%")], ["Threads", fix(m.threads)], ["Load 1/5/15", loadText(m, 2)], ["Temperature", m.cpuTemp == null ? "no sensor" : fix(m.cpuTemp, 0, " °C")], ["Up", MM.duration(m.uptime_s)]],
    plots: [{ label: "Use", max: 100, series: [{ name: "use", data: m.cpuHist, color: "var(--cpu)", fill: .15, fmt: (v) => fix(v, 0, "%") }] }],
    threads: true,
  });
  const memPlots = [{ label: "Memory used", max: scaleOf(m.mem_total, 1.04), series: [{ name: "used", data: m.memHist, color: "var(--mem)", fill: .18, fmt: (v) => MM.mem(v) }, { name: "total", data: flat(m.mem_total, L), color: "var(--muted)", dash: true, fmt: (v) => MM.mem(v, 0) }] }];
  if (m.swapAreas.length) memPlots.push({ label: `Swap used (${m.swapAreas.map((s) => s.kind).join(" + ")})`, max: scaleOf(m.swap_total, 1.04), series: [{ name: "swap", data: m.swapHist, color: "var(--swap)", fill: .15, fmt: (v) => MM.mem(v) }, { name: "total", data: flat(m.swap_total, L), color: "var(--muted)", dash: true, fmt: (v) => MM.mem(v, 0) }] });
  const avail = m.mem_total != null && m.memUsed != null ? m.mem_total - m.memUsed : null;
  out.push({
    id: "mem", group: "Compute", name: "Memory", color: "var(--mem)", spark: [{ data: m.memHist, color: "var(--mem)", fill: .18 }], sparkMax: m.mem_total || "auto",
    big: fix(mp, 0, "%"), sub: `${MM.mem(m.memUsed)} of ${MM.mem(m.mem_total, 0)}${m.swapAreas.length ? " · swap " + swapText(m) : ""}`,
    facts: [["Used", `${MM.mem(m.memUsed)} of ${MM.mem(m.mem_total, 0)}`], ["Available", MM.mem(avail)],
      ...m.swapAreas.map((a) => [a.kind, `${MM.mem(a.used)} of ${MM.mem(a.size, 0)}`])],
    plots: memPlots,
    extra: (size) => (size === "full" && avail != null ? `<div class="sub">What the RAM holds</div><div class="comp"><i style="width:${fix(mp, 1)}%;background:var(--mem)"></i><i style="flex:1;background:#ffffff14"></i></div>
      <div class="legend"><span><i style="background:var(--mem)"></i>in use ${MM.mem(m.memUsed)}</span><span><i style="background:#ffffff30"></i>available ${MM.mem(avail)}</span></div>` : ""),
  });
  for (const g of m.gpus) {
    const vp = pct(g.mem_used, g.mem_total);
    out.push({
      id: "gpu" + g.index, group: "Compute", name: gLabel(g), color: "var(--gpu)", spark: [{ data: g.utilHist, color: "var(--gpu)", fill: .15 }], sparkMax: 100,
      big: fix(g.util, 0, "%"), sub: fix(g.temp, 0, " °C"),
      facts: [["Model", g.name], ["Use", fix(g.util, 0, "%")], ["VRAM", `${MM.mem(g.mem_used)} of ${MM.mem(g.mem_total, 0)} (${fix(vp, 0, "%")})`], ["Temperature", fix(g.temp, 0, " °C")], ["Power", `${fix(g.power, 0)} of ${fix(g.power_limit, 0)} W`]],
      plots: [
        { label: "Use", max: 100, series: [{ name: "use", data: g.utilHist, color: "var(--gpu)", fill: .15, fmt: (v) => fix(v, 0, "%") }] },
        { label: "VRAM used", note: g.memHistKnown ? "" : "This machine's collector does not record VRAM history yet.", max: scaleOf(g.mem_total, 1.04),
          series: [{ name: "VRAM", data: g.memHist, color: "#c084fc", fill: .18, fmt: (v) => MM.mem(v) }, { name: "total", data: flat(g.mem_total, L), color: "var(--muted)", dash: true, fmt: (v) => MM.mem(v, 0) }] },
        { label: "Power", max: scaleOf(g.power_limit, 1.05), series: [{ name: "power", data: g.powerHist, color: "var(--gpu2)", fill: .12, fmt: (v) => fix(v, 0, " W") }, { name: "limit", data: flat(g.power_limit, L), color: "var(--muted)", dash: true, fmt: (v) => fix(v, 0, " W") }] },
      ],
    });
  }
  // temperatures: every sensor of the machine on one plot, split into at most 3 plots past 5 sensors
  const sensors = [];
  if (m.cpuTempHist.some((v) => v != null) || m.cpuTemp != null) sensors.push({ name: "CPU", data: m.cpuTempHist, now: m.cpuTemp, color: "var(--temp)" });
  const gcol = ["#2dd4bf", "#f472b6", "#a3e635", "#38bdf8", "#c084fc", "#facc15", "#fb7185", "#94a3b8"];
  m.gpus.forEach((g, i) => sensors.push({ name: gLabel(g), data: g.tempHist, now: g.temp, color: gcol[i % gcol.length] }));
  if (sensors.length) {
    const per = Math.ceil(sensors.length / Math.min(3, Math.ceil(sensors.length / 5)));
    const plots = [];
    for (let i = 0; i < sensors.length; i += per) plots.push({ label: "Temperature", max: 100, series: [...sensors.slice(i, i + per).map((s) => ({ name: s.name, data: s.data, color: s.color, fmt: (v) => fix(v, 0, " °C") })), { name: "85 °C", data: flat(85, L), color: "#f8717166", dash: true, fmt: () => "" }] });
    const hottest = sensors.reduce((a, s) => (s.now != null && (a == null || s.now > a.now) ? s : a), null);
    out.push({
      id: "temp", group: "Sensors", name: "Temperatures", color: "var(--temp)", spark: sensors.map((s) => ({ data: s.data, color: s.color })), sparkMax: 100,
      big: hottest ? fix(hottest.now, 0, "°") : "–", sub: sensors.map((s) => `${shortName(s.name)} ${fix(s.now, 0, "°")}`).join(" · "),
      facts: sensors.map((s) => [s.name, fix(s.now, 0, " °C")]), plots,
    });
  }
  for (const iface of m.physIfaces) {
    const h = m.netHist[iface] || { rx: [], tx: [] }, now = m.netIfaces.find((n) => n.iface === iface) || {};
    out.push({
      id: "net:" + iface, group: "Network", name: iface, color: "var(--rx)", spark: [{ data: h.rx, color: "var(--rx)" }, { data: h.tx, color: "var(--tx)" }], sparkMax: "auto",
      big: "", sub: `↓ ${MM.rate(now.rx)} ↑ ${MM.rate(now.tx)}`,
      facts: [["Receiving", MM.rate(now.rx)], ["Sending", MM.rate(now.tx)], ["Also on this machine", m.netIfaces.filter((n) => !n.phys).map((n) => n.iface).join(", ") || "–"]],
      plots: [{ label: "Receive and send", max: "auto", series: [{ name: "↓ in", data: h.rx, color: "var(--rx)", fill: .12, fmt: MM.rate }, { name: "↑ out", data: h.tx, color: "var(--tx)", fmt: MM.rate }] }],
    });
  }
  if (m.disks.length) {
    const known = m.disks.filter((d) => d.pct != null), fullest = known.length ? Math.max(...known.map((d) => d.pct)) : null;
    const av = m.disks.filter((d) => d.avail != null), unknownFree = m.disks.length - av.length;
    const free = av.length ? MM.bytes(av.reduce((s, d) => s + d.avail, 0)) + (unknownFree ? ` (${unknownFree} disk${unknownFree === 1 ? "" : "s"} not reported)` : "") : "–";
    out.push({
      id: "space", group: "Disks", name: "Disk space", color: "var(--muted)", spark: null, spaceMeter: fullest,
      big: "", sub: `${m.disks.length} disk${m.disks.length === 1 ? "" : "s"} · fullest ${fix(fullest, 0, "%")}`,
      facts: [["Disks", String(m.disks.length)], ["Free in all", free],
        ...(m.unmounted.length ? [["Attached, not mounted", m.unmounted.map((u) => u.label).join(", ")]] : [])],
      plots: [], extra: () => spaceTable(m),
    });
  }
  for (const d of m.disks) {
    out.push({
      id: "disk:" + d.mount, group: "Disks", name: d.mount, color: "var(--rd)", spark: [{ data: d.b_hist, color: "var(--rd)", fill: .15 }], sparkMax: 100,
      big: fix(d.busy, 0, "%"), sub: `${fix(d.pct, 0, "%")} full · ↓${MM.rate(d.r)} ↑${MM.rate(d.w)}`,
      facts: [["Device", `${d.dev ?? "–"} · ${d.fstype ?? "–"}`], ["Used", `${fix(d.pct, 1, "%")} of ${MM.bytes(d.size)}`], ["Free", MM.bytes(d.avail)],
        ...(d.smartKnown ? [["SMART", d.smartPassed === true ? "passed" : d.smartPassed === false ? "FAILED" : "not checked"]] : []), ...(d.also.length ? [["Also at", d.also.join(", ")]] : [])],
      plots: [
        { label: "Active time", max: 100, series: [{ name: "busy", data: d.b_hist, color: "var(--rd)", fill: .15, fmt: (v) => fix(v, 0, "%") }] },
        { label: "Read and write", max: "auto", series: [{ name: "read", data: d.r_hist, color: "var(--rd)", fmt: MM.rate }, { name: "write", data: d.w_hist, color: "var(--wr)", fmt: MM.rate }] },
      ],
    });
  }
  const pr = m.procs, onGpu = pr && pr.ok && pr.gpu ? new Set(pr.gpu.map((p) => p.pid)).size : null;   // a process on two GPUs is one process
  out.splice(out.reduce((a, it, i) => (it.group === "Compute" ? i + 1 : a), 0), 0, {
    id: "procs", group: "Processes", name: "Processes", color: "var(--muted)", spark: null, spaceMeter: m.cpu,
    big: pr && pr.ok ? fix(pr.total) : "", sub: !pr ? "open to see them" : pr.ok ? `${onGpu ?? 0} on a GPU` : "not reported",
    facts: pr && pr.ok ? [["Processes", fix(pr.total)], ["Runnable", fix(pr.runnable)], ["On a GPU", onGpu == null ? "–" : String(onGpu)]] : [],
    plots: [], extra: () => procPanel(m),
  });
  return out;
}
// A GPU's label: its index and short model, so a machine's cards can be told apart.
// "GPU 0" keeps its space (no-break), so a narrow place breaks the label after the "·" or inside the model.
const gLabel = (g) => (g.name && g.name !== "GPU" ? `GPU\u00a0${g.index} · ${g.name}` : `GPU\u00a0${g.index}`);
// The short form, "GPU 0", where one line holds several readings (hover readouts, the Temperatures summary): the
// panel's legend and facts name the model, and the colors match.
const shortName = (n) => n.split(" · ")[0];
// a series' color mark and name in a plot's readings; a GPU's model (after " · ") can wrap or, in a narrow plot, hide
const serName = (s) => { const [h, ...t] = s.name.split(" · "), mark = `<i style="background:${s.color}"></i>`;
  return t.length ? `<span class="gf">${mark}${h}</span><span class="gm"> · ${t.join(" · ")}</span>` : mark + s.name; };
const wrapsName = (n) => n.includes(" · ") || n.startsWith("largest ");   // a GPU's label or "largest total/limit"
// ---- the combined GPU panel: the GPUs turned on in the left panel, in one panel with a line per GPU in
// each plot. When the cards differ, the dashed line is the
// largest card's total or limit, and its label says so.
const GCOL = ["#2dd4bf", "#f472b6", "#a3e635", "#38bdf8", "#c084fc", "#facc15", "#fb7185", "#94a3b8"];
function gpusItem(m, ids) {
  const gs = m.gpus.filter((g) => ids.includes("gpu" + g.index)), L = m.x.length;
  const col = (g) => GCOL[m.gpus.indexOf(g) % GCOL.length];
  const vmax = Math.max(0, ...gs.map((g) => g.mem_total || 0)) || null, pmax = Math.max(0, ...gs.map((g) => g.power_limit || 0)) || null;
  const ref = (k, w) => (new Set(gs.map((g) => g[k])).size > 1 ? `largest ${w}` : w);
  return {
    id: "gpus", group: "Compute", name: `GPUs (${gs.length})`, color: "var(--gpu)", swatches: gs.map((g) => [gLabel(g), col(g)]),
    facts: gs.map((g) => [gLabel(g), `${fix(g.util, 0, "%")} · ${MM.mem(g.mem_used)} · ${fix(g.temp, 0, "°C")} · ${fix(g.power, 0, " W")}`]),
    plots: [
      { label: "Use", max: 100, series: gs.map((g) => ({ name: gLabel(g), data: g.utilHist, color: col(g), fmt: (v) => fix(v, 0, "%") })) },
      { label: "VRAM used", max: scaleOf(vmax, 1.04), series: [...gs.map((g) => ({ name: gLabel(g), data: g.memHist, color: col(g), fmt: (v) => MM.mem(v) })), { name: ref("mem_total", "total"), data: flat(vmax, L), color: "var(--muted)", dash: true, fmt: (v) => MM.mem(v, 0) }] },
      { label: "Power", max: scaleOf(pmax, 1.05), series: [...gs.map((g) => ({ name: gLabel(g), data: g.powerHist, color: col(g), fmt: (v) => fix(v, 0, " W") })), { name: ref("power_limit", "limit"), data: flat(pmax, L), color: "var(--muted)", dash: true, fmt: (v) => fix(v, 0, " W") }] },
    ],
  };
}
// ---- the running processes, like htop and nvtop:
// GPU processes on top (at most 40% of the panel), CPU processes (the busiest 100) below; a click on a heading sorts by it.
// The search button shows a box that filters both by user, command or PID; a second click hides it.
const psort = { cpu: { k: "cpu", d: -1 }, gpu: { k: "vram", d: -1 } };
const psearch = { open: false, q: "", caret: null };
const PCOLS = {
  cpu: [["pid", "PID"], ["user", "User", "l"], ["cpu", "CPU %"], ["mem", "Mem %"], ["rss", "Memory"], ["age", "Running for"], ["state", "S", "l"], ["threads", "Thr"], ["cmd", "Command", "l cmd"]],
  gpu: [["pid", "PID"], ["user", "User", "l"], ["gpu", "GPU"], ["use", "GPU %"], ["vram", "GPU memory"], ["cpu", "CPU %"], ["cmd", "Command", "l cmd"]],
};
const TEXT_COLS = new Set(["user", "cmd", "state"]);
const UNESC = { "&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&#39;": "'", "&#96;": "`" };
const unesc = (t) => t.replace(/&(amp|lt|gt|quot|#39|#96);/g, (x) => UNESC[x]);   // the plain text of an escaped string
function pcell(k, p, m) {
  const v = p[k];
  if (k === "cmd") return v == null ? "–" : `<span>${v}</span>${p.redacted ? ` <span class="muted">(hidden)</span>` : ""}`;
  if (k === "cpu" || k === "use") return v == null ? "–" : `<span class="bar${k === "use" ? " g" : ""}"><i style="width:${Math.min(100, v).toFixed(0)}%"></i></span>${fix(v, 1)}`;
  if (k === "mem") return fix(v, 1);
  if (k === "rss" || k === "vram") return v == null ? "–" : MM.bytes(v);
  if (k === "age") return v == null ? "–" : MM.duration(v);
  if (k === "gpu") { if (v == null) return "–"; const g = m && m.gpus.find((x) => x.index === v); return g ? gLabel(g) : `GPU ${v}`; }
  return v == null ? "–" : String(v);
}
function ptable(sec, rows, m) {
  const st = psort[sec], q = psearch.open ? psearch.q.trim().toLowerCase() : "";
  const r = (q ? rows.filter((p) => unesc(`${p.user ?? ""} ${p.cmd ?? ""} ${p.pid ?? ""}`).toLowerCase().includes(q)) : rows.slice())
    .sort((a, b) => { const x = a[st.k], y = b[st.k]; return (TEXT_COLS.has(st.k) ? String(x ?? "").localeCompare(String(y ?? "")) : (x ?? -1) - (y ?? -1)) * st.d; });
  const th = PCOLS[sec].map(([k, n, c]) => `<th class="ph ${c || ""}${st.k === k ? " on" : ""}" data-psort="${sec}|${k}" tabindex="0" title="Sort by ${n}">${n}${st.k === k ? (st.d < 0 ? " ▾" : " ▴") : ""}</th>`).join("");
  r.forEach((p, i) => procRows.set(procKey(sec, p, m, i), { sec, p, m }));   // the rows shown (after the search)
  const body = r.map((p, i) => `<tr data-pk="${attr(procKey(sec, p, m, i))}">${PCOLS[sec].map(([k, , c]) => `<td class="${c || ""} c-${k}">${pcell(k, p, m)}</td>`).join("")}</tr>`).join("");
  return `<table class="pt"><thead><tr>${th}</tr></thead><tbody>${body || `<tr><td class="l" colspan="${PCOLS[sec].length}">${q ? "Nothing matches the search." : "None."}</td></tr>`}</tbody></table>`;
}
function procPanel(m) {
  const pr = m.procs, gpus = m.gpus.length;
  if (!pr) return `<div class="sub">${isStale(m) ? "This machine is not reporting." : "Waiting for the process list…"}</div>`;
  if (!pr.ok) return `<div class="sub">This machine does not report its processes${pr.error ? `: ${pr.error}` : ""}.</div>`;
  const search = psearch.open ? `<input class="psearch" type="search" placeholder="Search by user, command or PID" value="${attr(psearch.q)}" data-psearch aria-label="Search the processes">` : "";
  const noGpu = m.gpusRead ? "This machine has no GPU." : "This machine's GPUs could not be read.";
  const gpuBody = !gpus ? `<div class="sub">${noGpu}</div>` : pr.gpu == null ? `<div class="sub">GPU processes not read${pr.gpuError ? `: ${pr.gpuError}` : ""}.</div>` : ptable("gpu", pr.gpu, m);
  const cpuHead = `busiest ${pr.cpu.length} of ${fix(pr.total)}${pr.first ? " · CPU % from the next reading" : ""}`;
  return `<div class="pp">${search}
    <div class="psec gs"><div class="psh"><b>GPU processes</b><span>${gpus ? `${pr.gpu ? new Set(pr.gpu.map((p) => p.pid)).size : "–"} on ${gpus} GPU${gpus === 1 ? "" : "s"}` : m.gpusRead ? "no GPU" : "GPUs not read"}</span></div><div class="space ptw pw-g">${gpuBody}</div></div>
    <div class="psec cs"><div class="psh"><b>CPU processes</b><span>${cpuHead}</span></div><div class="space ptw pw-c">${ptable("cpu", pr.cpu, m)}</div></div></div>`;
}
const loadText = (m, d) => (m.load.length ? m.load.map((v) => fix(v, d)).join(" ") : "–");
// Each thread's plot: a part of the CPU panel; fitThreads() picks the grid's columns to fill the space it gets
function perThread(m) {
  const n = m.threadHist.length;
  if (!n) return `<div class="pb"><div class="pl"><span class="pn">Each thread</span></div><div class="sub">This machine's collector does not record per-thread use yet.</div></div>`;
  let h = `<div class="pb thpart"><div class="pl"><span class="pn">Each thread</span><span class="mm">${n} threads, top 100% each</span></div><div class="threads" data-n="${n}">`;
  for (const t of m.threadHist) {
    const now = num(m.threadsNow[String(t.n)]);
    h += `<div class="th" title="thread ${t.n}"><span>${t.n} · ${fix(now, 0, "%")}</span>${MM.chart([{ data: t.data, x: m.x, color: "var(--cpu)", fill: .2, width: 1 }], { h: 30, grid: false })}</div>`;
  }
  return h + `</div></div>`;
}
function spaceTable(m) {
  let h = `<div class="space">`;
  for (const d of [...m.disks].sort((a, b) => (b.pct ?? -1) - (a.pct ?? -1))) {
    h += `<div class="sr"><span class="mt" title="${d.mount}">${d.mount}</span><span class="pc num ${MM.lv.disk(d.pct)}">${fix(d.pct, 0, "%")}</span>${dmeter(d.pct)}<span class="fr num">${MM.bytes(d.avail)} free</span></div>`;
  }
  return h + "</div>";
}
const selKey = (id) => id;
function selection(m, its) {
  const g = its.filter((i) => i.id.startsWith("gpu")).slice(0, 2).map((i) => i.id);
  return readSel(selKey(m.id), new Set(its.map((i) => i.id)), ["cpu", ...(g.length ? g : ["mem"])]);
}

const plotStore = new Map();   // plot id -> {m, p, small}, for the hover readout
function plotHTML(m, p) {
  const id = "p" + plotStore.size;
  plotStore.set(id, { m, p });
  let top = p.max;   // the scale's top, printed at the plot's top left
  if (top === "auto") { top = 0; for (const s of p.series) { const [, mx] = minmax(s.data, m.x); if (mx != null && mx > top) top = mx; } top = top * 1.1 || 1; }
  const stats = p.series.filter((s) => !REF.has(s.name)).map((s) => {
    const [mn, mx] = minmax(s.data, m.x);
    return `<span class="st" title="${s.name} ${s.fmt(MM.last(s.data))}, min ${s.fmt(mn)}, max ${s.fmt(mx)}"><span class="sv${wrapsName(s.name) ? " wr" : ""}">${serName(s)} <b class="num">${s.fmt(MM.last(s.data))}</b></span><span class="mm num">min ${s.fmt(mn)} · max ${s.fmt(mx)}</span></span>`;
  }).join("");
  // what the hour holds: nothing ("no readings"), or readings that start inside it ("recording since")
  let drawn = false, any = false, before = false, first = null;
  for (const s of p.series) s.data.forEach((v, i) => {
    const x = m.x[i]; if (v == null || x == null) return;
    if (x < 0) { if (!REF.has(s.name)) before = true; return; }
    drawn = true; if (REF.has(s.name)) return;
    any = true; if (first == null || x < first) first = x;
  });
  const since = !any ? "no readings in the last hour" : !before && first > 3 ? `recording since ${hhmm(MM.builtNow - (MM.N - 1 - first) * MM.STEP)}` : "";
  // the plot's name at the left, its readings wrapping in their own column beside it, so a second line starts under the
  // first reading
  return `<div class="pb"><div class="pl"><span class="pn">${p.label}</span><span class="sts">${stats}</span></div>
    ${p.note ? `<div class="sub">${p.note}</div>` : ""}
    <div class="pv" data-plot="${id}">${MM.chart(p.series.map((s) => ({ data: s.data, x: m.x, color: s.color, fill: s.fill, dash: s.dash, width: 1.5 })), { h: 100, max: top })}${drawn ? `<span class="ymax">${refLabel(p) ?? p.series[0].fmt(top)}</span>` : ""}${since ? `<span class="since">${since}</span>` : ""}<span class="ro num" data-ro="${id}"></span><div class="xh"></div></div></div>`;
}
// the title repeats every fact, for a panel whose facts are cut to two lines (the values are already escaped)
const swatch = (it, k) => { const c = it.swatches?.find(([n]) => n === k); return c ? `<i class="gsw" style="background:${c[1]}"></i>` : ""; };
const factsHTML = (it) => `<div class="facts" title="${it.facts.map(([k, v]) => `${k}: ${String(v).replace(/<[^>]*>/g, "")}`).join(" · ")}">${it.facts.map(([k, v]) => `<div><span>${swatch(it, k)}${k}</span><b class="num">${v}</b></div>`).join("")}</div>`;
// size: "full" (one or two items: every part) or "tile" (three or more)
// The plots of a panel are its parts: they share the panel's space (fitParts decides stacked or side by side), so a
// panel shows every plot without scrolling.
// Each part can be hidden, and the boundary between two parts dragged: a Plots menu at the panel's top right, right of its close button. Hidden parts and sizes are the same on
// every machine, stored per kind of panel (cpu, mem, gpu, temp, net, disk).
// stored on the hub with the rest of the layout (layout.js): {kind: {w: {part: weight}, hide: [part]}}
const saveLay = (kind) => LAYOUT.savePlots(kind);
const kindOf = (id) => (id.startsWith("gpu") ? "gpu" : id.startsWith("disk:") ? "disk" : id.startsWith("net:") ? "net" : id);
function layOf(kind) {
  const lay = LAYOUT.plots(), v = lay[kind];
  if (!v || typeof v !== "object") return (lay[kind] = { w: {}, hide: [] });
  if (!v.w || typeof v.w !== "object" || Array.isArray(v.w)) v.w = {};
  if (!Array.isArray(v.hide)) v.hide = [];
  return v;
}
let openMenu = null;   // the panel (item id) whose Plots menu is open
function partKey(p, i) {
  const l = p.label.toLowerCase();
  for (const [pre, k] of [["swap", "swap"], ["vram", "vram"], ["memory", "mem"], ["power", "power"], ["active", "active"], ["read", "rw"], ["use", "use"], ["receive", "net"]]) if (l.startsWith(pre)) return k;
  return l.startsWith("temperature") ? "temp" + i : "p" + i;
}
const PART_NAME = { use: "Use", vram: "VRAM used", power: "Power", mem: "Memory used", swap: "Swap used", threads: "Each thread", active: "Active time", rw: "Read and write", net: "Receive and send" };
function panelParts(m, it) {
  const ps = it.plots.map((p, i) => {
    const key = partKey(p, i);
    return { key, name: key.startsWith("temp") ? (it.plots.length > 1 ? `Temperatures ${i + 1}` : "Temperatures") : PART_NAME[key] || p.label, html: () => plotHTML(m, p) };
  });
  if (it.threads && m.threadHist.length) ps.push({ key: "threads", name: "Each thread", html: () => perThread(m), big: true });
  return ps;
}
function plotsMenu(panel, kind, ps, hidden) {
  const open = openMenu === panel, shown = ps.filter((p) => !hidden.includes(p.key)).length;
  return `<span class="pmenu-w"><button class="pmenu-b ${open ? "on" : ""}" data-pmenu="${panel}" aria-expanded="${open}" aria-haspopup="true" title="Show or hide this panel's plots (on every machine)">Plots ${shown}/${ps.length} ▾</button>${open ? `<span class="pmenu" role="menu">${ps.map((p) => {
    const on = !hidden.includes(p.key);
    return `<button class="pmi" role="menuitemcheckbox" data-flip="${kind}|${p.key}" aria-checked="${on}"><span class="cb">${on ? "✓" : ""}</span>${p.name}</button>`;
  }).join("")}<button class="pmi rs" data-reset="${kind}">Reset plot sizes</button></span>` : ""}</span>`;
}
function itemPanel(m, it, size) {
  const extra = it.extra ? it.extra(size) : "";
  const head = (tools) => `<div class="dh"><div class="dt"><span class="sw" style="background:${it.color}"></span><b class="dn2" title="${it.name}">${it.name}</b><span class="dtools">${tools}</span></div>${factsHTML(it)}</div>`;
  const ps = panelParts(m, it);
  if (it.id === "procs") return `<div class="dp" data-item="procs">${head(`<button class="psb${psearch.open ? " on" : ""}" data-psb aria-pressed="${psearch.open}" title="${psearch.open ? "Hide the search" : "Search the processes"}" aria-label="Search the processes">⌕</button>`)}<div class="db">${extra}</div></div>`;
  if (!ps.length) return `<div class="dp" data-item="${attr(it.id)}">${head("")}<div class="db">${extra}</div></div>`;
  const kind = kindOf(it.id), st = layOf(kind), vis = ps.filter((p) => !st.hide.includes(p.key));
  // weights scaled to average 1 over the plots shown, so they always fill the panel whatever was hidden or dragged
  const raw = vis.map((p) => (Number.isFinite(st.w[p.key]) && st.w[p.key] > 0 ? st.w[p.key] : p.big ? 1.6 : 1));
  const mean = raw.reduce((s, w) => s + w, 0) / (raw.length || 1);
  let body = "";
  vis.forEach((p, i) => {
    if (i) body += `<div class="dvd" data-dvd="${kind}" tabindex="0" role="separator" aria-orientation="horizontal" aria-label="Resize ${PART_NAME[vis[i - 1].key] || vis[i - 1].name} and ${p.name}" title="Drag (or arrow keys) to resize; double-click to share the space evenly"></div>`;
    body += `<div class="part" data-part="${p.key}" style="flex-grow:${(raw[i] / mean).toFixed(3)}">${p.html()}</div>`;
  });
  if (!vis.length) body = `<div class="sub">Every plot of this panel is hidden. Turn them back on from Plots ▾ at the top right.</div>`;
  const note = it.threads && !m.threadHist.length ? `<div class="sub">Per-thread use: this machine's collector does not record it yet.</div>` : "";
  return `<div class="dp" data-item="${attr(it.id)}">${head(plotsMenu(attr(it.id), kind, ps, st.hide))}<div class="db parts" data-n="${vis.length}">${body}</div>${note}${extra}</div>`;
}
// After each draw and on resize. Every choice reads only boxes whose size the choice cannot change: a panel's size comes
// from the grid (fixed rows), and a part's from its share of the panel (its min-height is fixed, never its content's).
// - Stacked or side by side: whichever gives each plot the larger usable size, a plot counting as wide enough at 3:1;
//   a tie stacks. It is a function of the panel's size alone, so the same window always gives the same layout.
// - On a phone or an unfolded foldable (900 px or less) plots always stack at a fixed height, and each thread's grid
//   takes its columns from the width alone.
function fitParts() {
  const phone = matchMedia("(max-width: 900px)").matches, GAP = 11, LABEL = 20, ASPECT = 3;   // GAP: the divider between two parts
  for (const db of document.querySelectorAll("#view .db.parts")) {
    const n = +db.dataset.n;
    let sbs = false;
    if (!phone && n > 1) {
      // the height as if the facts above took their full two lines: a live value that rewraps the facts never flips it
      const f = db.closest(".dp").querySelector(".dh .facts"), cap = f ? parseFloat(getComputedStyle(f).maxHeight) || 0 : 0;
      const W = db.clientWidth, H = db.clientHeight + (f && cap ? f.offsetHeight - cap : 0);
      const stack = Math.min(W / ASPECT, (H - (n - 1) * GAP) / n - LABEL);
      const side = Math.min((W - (n - 1) * GAP) / n / ASPECT, H - LABEL);
      sbs = (W - (n - 1) * GAP) / n >= 80 && side > stack * 1.05;   // side by side only when each plot keeps 80 px (a narrow plot's label shrinks)
    }
    db.classList.toggle("sbs", sbs);
  }
  for (const g of document.querySelectorAll("#view .threads[data-n]")) {
    const n = +g.dataset.n, W = g.clientWidth;
    let best = 1, fits = true;
    if (phone) best = Math.max(1, Math.min(n, Math.floor((W + 3) / 80)));
    else {
      const H = g.clientHeight; let score = -1; fits = false;
      for (let c = 1; c <= n; c++) {
        const r = Math.ceil(n / c), cw = (W - (c - 1) * 3) / c, ch = (H - (r - 1) * 3) / r, ok = ch >= 18 && cw >= 40;
        const s = Math.min(cw / 2.2, ch);
        if ((ok && !fits) || (ok === fits && s > score)) { best = c; score = s; fits = fits || ok; }
      }
    }
    const rows = Math.ceil(n / best), cw = (W - (best - 1) * 3) / best;
    g.style.gridTemplateColumns = `repeat(${best}, minmax(0, 1fr))`;
    // when no column count keeps 18 px rows, the grid scrolls inside its share: no thread is ever cut off unseen
    g.style.gridTemplateRows = phone ? "" : fits ? `repeat(${rows}, minmax(0, 1fr))` : `repeat(${rows}, 18px)`;
    g.classList.toggle("scroll", !phone && !fits);
    g.classList.toggle("tiny", cw < 58);   // too narrow for "12 · 34%": the label goes, its tooltip stays
  }
}
let resizeT = null;
addEventListener("resize", () => {   // the grid follows the window: Auto may change its columns, so it is drawn again
  fitParts(); clearTimeout(resizeT);
  resizeT = setTimeout(() => { lastHTML.view = null; render(); requestAnimationFrame(fitParts); }, 150);
});
document.fonts?.ready.then(() => fitParts());   // the first draw can come before the fonts: their size moves the headers
function sidebar(m, its, sel) {
  let h = "", group = null;
  for (const it of its) {
    if (it.group !== group) { group = it.group; h += `<div class="sg">${group}</div>`; }
    const on = sel.includes(it.id);
    h += `<button class="row ${on ? "on" : ""}" data-toggle="${attr(it.id)}" aria-pressed="${on}">
      <span class="cb">${on ? "✓" : ""}</span>
      <span class="sp">${it.spark ? MM.chart(it.spark.map((s) => ({ ...s, x: m.x, width: 1.2 })), { h: 40, grid: false, max: it.sparkMax }) : `<span class="spx">${dmeter(it.spaceMeter)}</span>`}</span>
      <span class="tx"><span class="nm${/^gpu\d+$/.test(it.id) ? " nm2" : ""}" title="${it.name}">${it.name}</span><span class="sb num">${it.sub}</span></span><span class="bg num">${it.big}</span></button>`;
  }
  return h;
}
// ---- a space left by a copied panel this machine does not have: it lists every panel of this machine not on screen, as buttons, same kind first (a GPU for a GPU, a network
// for a network, a disk for a disk), the rest grouped as in the left panel; a click fills the space at its size, ✕ removes it.
const KIND = (id) => (/^gpu(\d|s$)/.test(id) ? "gpu" : id.startsWith("net:") ? "net" : id.startsWith("disk:") || id === "space" ? "disk" : id);
function holeHTML(m, id, its, sel) {
  const orig = id.slice(5), kind = KIND(orig), h = attr(id), name = attr(unent(idName(orig)));
  const comb = LAYOUT.combine(selKey(m.id)) && m.gpus.length > 1;   // with Combine GPUs on, a GPU joins the GPUs panel instead
  const free = its.filter((it) => !sel.includes(it.id) && !(comb && /^gpu\d+$/.test(it.id)));
  const list = [...free.filter((it) => KIND(it.id) === kind), ...free.filter((it) => KIND(it.id) !== kind)];
  let body = "", g = null;
  for (const it of list) {
    const gg = KIND(it.id) === kind ? "Same kind" : it.group;
    if (gg !== g) { g = gg; body += `<div class="hlg">${gg}</div>`; }
    body += `<button class="hlpick${gg === "Same kind" ? " same" : ""}" data-hole-fill="${h}" data-with="${attr(it.id)}"><span class="sw" style="background:${it.color}"></span>${it.name}${it.big ? `<span class="hlv num">${it.big}</span>` : ""}</button>`;
  }
  return `<div class="dp" data-item="${h}" data-hole="1"><div class="dh"><div class="dt"><span class="sw hsw"></span><b class="dn2" title="${name}">${name}</b><span class="dtools"><button class="hlx" data-hole-rm="${h}" title="Remove this space" aria-label="Remove this space">✕</button></span></div><div class="sub">Not on ${attr(m.label)}. ${list.length ? "Fill this space with:" : `Every panel of ${attr(m.label)} is already on screen.`}</div></div><div class="db hlbody"><div class="hllist">${body}</div></div></div>`;
}
function fillHole(holeId, withId) {
  const v = selKey(current), panels = (LAYOUT.panels(v) || []).map((x) => (x === holeId ? withId : x)).filter((x, i, a) => a.indexOf(x) === i);
  const pos = { ...LAYOUT.pos(v), ...(placed[v]?.pos || {}) }; if (pos[holeId]) pos[withId] = pos[holeId]; delete pos[holeId];
  LAYOUT.setPanels(v, panels); LAYOUT.setPos(v, pos); lastHTML.view = null; render(); requestAnimationFrame(fitParts);
  if (withId === "procs") MM.refreshNow();
}
function removeHole(holeId) {
  const v = selKey(current), pos = { ...LAYOUT.pos(v) }; delete pos[holeId];
  LAYOUT.setPanels(v, (LAYOUT.panels(v) || []).filter((x) => x !== holeId)); LAYOUT.setPos(v, pos); lastHTML.view = null; render(); requestAnimationFrame(fitParts);
}
document.addEventListener("click", (e) => {
  const c = e.target.closest("[data-hole-fill], [data-hole-rm]"); if (!c) return;
  if (c.dataset.holeFill) fillHole(c.dataset.holeFill, c.dataset.with); else removeHole(c.dataset.holeRm);
  if (e.detail === 0) document.querySelector("[data-hole-fill], [data-hole-rm]")?.focus({ preventScroll: true });   // from the keyboard: the next space
}, true);
function grid(m, its, sel) {
  let on = sel.map((id) => its.find((i) => i.id === id) || (isHole(id) ? { id, name: idName(id.slice(5)), hole: true } : null)).filter(Boolean); const alias = {};
  if (LAYOUT.combine(selKey(m.id)) && m.gpus.length > 1) {   // the GPUs turned on share one panel
    const g = on.filter((it) => /^gpu\d/.test(it.id));
    if (g.length) { const c = gpusItem(m, g.map((it) => it.id)), i = on.indexOf(g[0]); on = on.filter((it) => !g.includes(it)); on.splice(i, 0, c);
      const st = LAYOUT.pos(selKey(m.id));   // at the place of the first of them that has one, so the panel never hops
      alias.gpus = (g.find((it) => st[it.id]) || g[0]).id; }
  }
  if (!on.length) return `<div class="empty">Nothing selected. Click items on the left to show them here; several can be on at once.</div>`;
  return gridHTML(selKey(m.id), on.map((it) => ({ id: it.id, name: it.name, html: it.hole ? holeHTML(m, it.id, its, sel) : itemPanel(m, it, on.length <= 2 ? "full" : "tile") })), alias);
}
// The banners above a machine's tab: why there is no current data, said by what is actually known
function machineBanners(m) {
  const rep = MM.reply();
  if (serverDown()) {
    const last = m && m.hasData ? ` The last report this page got from ${m.label} is ${MM.ago(m.age).replace(" ago", "")} old, from ${MM.dayClock(m.lastSeen)}; the values below are from that report.` : "";
    return `<div class="banner downbox"><b>Page server not answering</b> since ${MM.clock(rep.failedSince / 1000)}. This page cannot get new reports from ${MM.hub}, so whether ${m ? m.label : "this machine"} is still reporting is not known.${last}</div>`
      + (m && !m.hasData && m.state !== "loading" ? `<div class="banner downbox"><b>${m.label}</b> · ${absent(m)} (at the page server's last answer). ${m.state === "never" ? `${MM.hub} had no report from this machine.` : `Its last report could not be read: ${m.error || "no reason given"}.`}</div>` : "");
  }
  if (!m || m.state === "loading") return `<div class="banner downbox"><b>${m ? m.label : "?"}</b> · Loading… Waiting for the first answer from the page server.</div>`;
  if (m.state === "never") return `<div class="banner downbox"><b>${m.label}</b> · Never reported. ${MM.hub} has no report from this machine yet.</div>`;
  if (m.state === "bad") return `<div class="banner downbox"><b>${m.label}</b> · Bad data. The last report from this machine could not be read: ${m.error || "no reason given"}.</div>`;
  if (isStale(m)) return `<div class="banner downbox"><b>${m.label}</b> · ${MM.info(m.id).away_note ? MM.info(m.id).away_note + " " : ""}${absent(m)}, at ${MM.dayClock(m.lastSeen)}. Values below are its last report.</div>`;
  return "";
}
function machine(m) {
  const ban = machineBanners(m);
  if (!m || !m.hasData) return ban;
  const its = items(m), sel = selection(m, its).shown;
  return `${ban}
    <div class="mview ${isStale(m) ? "stale" : ""}">
      <aside class="side"><div class="sh">${compactBtn()}<b>${m.label}</b><span class="muted num">load ${loadText(m, 1)}</span>${setBtn(selKey(m.id))}</div>${setSlide(selKey(m.id), m.gpus.length)}${sidebar(m, its, sel)}</aside>
      <section class="right">${grid(m, its, sel)}</section></div>`;
}
function toggle(id) {
  if (current === "overview") { writeSel(OKEY, ovSel(ovItems()), id); return render(); }
  const m = MM.byId[current]; if (!m || !m.hasData) return;
  writeSel(selKey(m.id), selection(m, items(m)), id); render();
  if (id === "procs") MM.refreshNow();
}

// ---- hover: one time cursor across every plot of the tab (a machine's plots, or the Overview's small plots), with
// each plot's values at that moment. Mouse, pen and touch (tap or drag) all drive it. The pointer's last position is
// kept, so a refresh redraws the cursor where it was. Times come from the window the plots were drawn with.
let ptr = null;          // {x, y, type} of the last pointer over the page, or null
let plotEls = [];        // [{el, xh, ro, st}], cached after each render
let timeEls = [];        // the Overview panels' header time slots
function cacheHover(view) {
  plotEls = [...view.querySelectorAll("[data-plot]")].map((el) => ({ el, xh: el.querySelector(".xh"), ro: view.querySelector(`[data-ro="${el.dataset.plot}"]`), st: plotStore.get(el.dataset.plot) }));
  timeEls = [...view.querySelectorAll("[data-ht]")];
}
function nearest(m, xpos) { let bi = -1, bd = 1e9; m.x.forEach((x, i) => { if (x != null && Math.abs(x - xpos) < bd) { bd = Math.abs(x - xpos); bi = i; } }); return bd <= 2 ? bi : -1; }
function hoverAt(x, y) {
  const el = x == null ? null : document.elementFromPoint(x, y);
  const pv = el && el.closest("[data-plot]");
  if (!pv) {
    for (const p of plotEls) { if (p.xh) p.xh.style.display = "none"; if (p.ro) p.ro.textContent = ""; }
    for (const t of timeEls) t.textContent = "";
    return;
  }
  const r = pv.getBoundingClientRect(), frac = Math.max(0, Math.min(1, (x - r.left) / r.width)), xpos = frac * (MM.N - 1);
  const when = MM.clock(MM.builtNow - (MM.N - 1 - xpos) * MM.STEP);
  for (const t of timeEls) t.textContent = `at ${when}`;
  for (const p of plotEls) {
    if (p.xh) { p.xh.style.display = "block"; p.xh.style.left = (frac * 100).toFixed(2) + "%"; }
    if (!p.st || !p.ro) continue;
    const i = nearest(p.st.m, xpos);
    const vals = p.st.p.series.filter((s) => !REF.has(s.name)).map((s) => `${s.name ? unesc(shortName(s.name)) + " " : ""}${i < 0 ? "–" : s.fmt(s.data[i])}`).join(" · ");
    p.ro.textContent = p.st.small ? vals : `${when}: ${vals}`;
  }
}
let mouseDown = false, pending = false, lastDownType = null;
document.addEventListener("pointermove", (e) => { ptr = { x: e.clientX, y: e.clientY, type: e.pointerType }; hoverAt(ptr.x, ptr.y); });
document.addEventListener("pointerdown", (e) => {
  ptr = { x: e.clientX, y: e.clientY, type: e.pointerType }; lastDownType = e.pointerType; hoverAt(ptr.x, ptr.y);
  if (e.pointerType === "mouse" && e.button === 0) mouseDown = true;
});
document.addEventListener("pointerup", () => { mouseDown = false; if (pending) { pending = false; render(); } });
document.addEventListener("scroll", () => { if (ptr && ptr.type !== "mouse") { ptr = null; hoverAt(null); } }, { capture: true, passive: true });
document.documentElement.addEventListener("pointerleave", (e) => { if (e.pointerType === "mouse") { ptr = null; hoverAt(null); } });

// ---- the full command of a process: resting the mouse on any row of the CPU or GPU
// processes table for 0.25 s shows its whole command, with PID and user. The pop-up is drawn by the page (not a browser
// title), lives outside the view so a refresh never removes it, and follows the process by its key across refreshes.
const procRows = new Map();   // the rows drawn now: key -> { sec, p, m }
// a process's key: machine, table, PID, and on the GPU table its GPU and context type (one PID can run a compute and a
// graphics context on the same GPU); a row without a PID is keyed by its place
const procKey = (sec, p, m, i) => `${m.id}|${sec}|${p.pid ?? "row" + i}|${sec === "gpu" ? `${p.gpu ?? ""}|${p.type ?? ""}` : ""}`;
const CMD_DELAY = 250;
const cmdPop = { key: null, timer: null, shown: false, last: null, el: null };
function cmdPopEl() {
  if (!cmdPop.el) { cmdPop.el = document.createElement("div"); cmdPop.el.className = "cmdpop"; cmdPop.el.hidden = true; cmdPop.el.setAttribute("role", "tooltip"); document.body.append(cmdPop.el); }
  return cmdPop.el;
}
function cmdPopHide() {
  clearTimeout(cmdPop.timer); cmdPop.timer = null; cmdPop.key = null; cmdPop.shown = false; cmdPop.last = null;
  if (cmdPop.el) cmdPop.el.hidden = true;
  document.querySelectorAll("#view .pt tr.cpon").forEach((t) => t.classList.remove("cpon"));
}
const rowOf = (key) => document.querySelector(`#view .pt tr[data-pk="${CSS.escape(key)}"]`);
function cmdPopDraw(place = true) {   // the content (and place) for cmdPop.key; a process gone since keeps its text and says so
  const el = cmdPopEl(), row = rowOf(cmdPop.key), d = procRows.get(cmdPop.key) || null;
  if (d) cmdPop.last = d;
  const x = d || cmdPop.last; if (!x) return cmdPopHide();
  const { sec, p, m } = x, gl = sec === "gpu" && p.gpu != null ? m.gpus.find((g) => g.index === p.gpu) : null;
  const head = [`PID ${p.pid ?? "–"}`, p.user ?? "–", sec === "gpu" ? (gl ? gLabel(gl) : p.gpu != null ? `GPU ${p.gpu}` : null) : null].filter(Boolean).join(" · ");
  el.innerHTML = `<div class="cph">${head}${d ? "" : `<span class="cpe">ended</span>`}</div><div class="cpc">${p.cmd ?? "–"}</div>${p.redacted ? `<div class="cpn">Its arguments are not shown by the collector.</div>` : ""}`;
  el.hidden = false; cmdPop.shown = true;
  document.querySelectorAll("#view .pt tr.cpon").forEach((t) => t !== row && t.classList.remove("cpon"));
  if (row) row.classList.add("cpon");   // the row the pop-up describes, also after a refresh re-sorts the table
  if (!place) return;   // a refresh: it stays where it is, so it never jumps when the table re-sorts; the highlight moves
  const tb = (row || document.querySelector("#view .pt"))?.closest(".ptw"); if (!tb) return cmdPopHide();
  const wb = tb.getBoundingClientRect(), gap = 4, pad = 8;
  let rb = (row || tb).getBoundingClientRect();   // a row scrolled out of the table's view: next to the pointer instead
  if ((!row || rb.bottom < wb.top || rb.top > wb.bottom) && ptr) rb = { top: ptr.y - 8, bottom: ptr.y + 8 };
  el.style.maxWidth = Math.max(260, Math.min(760, innerWidth - 2 * pad)) + "px";
  el.style.left = "0px"; el.style.top = "0px";
  const pw = el.offsetWidth, ph = el.offsetHeight;
  const left = Math.max(pad, Math.min(wb.left, innerWidth - pw - pad));
  const below = rb.bottom + gap, above = rb.top - gap - ph;
  const top = below + ph <= innerHeight - pad || above < pad ? Math.min(below, innerHeight - ph - pad) : above;
  el.style.left = left + "px"; el.style.top = Math.max(pad, top) + "px";
}
const rowKeyAt = (x, y) => { const t = x == null ? null : document.elementFromPoint(x, y), tr = t ? t.closest("#view .pt tr[data-pk]") : null; return tr ? tr.dataset.pk : null; };
function cmdPopAt(x, y, type, buttons) {   // what is under the pointer decides: a row starts (or keeps) its timer, anything else hides
  if (type && type !== "mouse") return;
  if (buttons) return cmdPopHide();   // a button held: selecting text, dragging a panel or a divider
  const key = rowKeyAt(x, y);
  if (!key) return cmdPopHide();
  if (key === cmdPop.key) return;   // the same row: nothing to redo (a refresh redraws it through cmdPopSync)
  const wasShown = cmdPop.shown;
  clearTimeout(cmdPop.timer); cmdPop.key = key; cmdPop.last = null;
  if (wasShown) return cmdPopDraw();   // already showing: another row switches it at once
  if (cmdPop.el) cmdPop.el.hidden = true;
  cmdPop.timer = setTimeout(() => {   // after the rest: the row under the pointer now (a refresh may have re-sorted the table)
    cmdPop.timer = null;
    if (mouseDown) return cmdPopHide();
    const now = ptr && ptr.type === "mouse" ? rowKeyAt(ptr.x, ptr.y) : null;
    if (!now) return cmdPopHide();
    cmdPop.key = now; cmdPopDraw();
  }, CMD_DELAY);
}
function cmdPopSync() { if (cmdPop.shown) cmdPopDraw(false); }   // after a refresh: same process, new place and values
document.addEventListener("pointermove", (e) => cmdPopAt(e.clientX, e.clientY, e.pointerType, e.buttons));
document.addEventListener("pointerdown", (e) => { if (e.pointerType !== "mouse" || !cmdPop.shown) cmdPopHide(); });   // a press before it shows cancels it
document.documentElement.addEventListener("pointerleave", () => cmdPopHide());
// the reader scrolling closes it (a wheel, not the scroll a refresh restores, which would move another row under the pointer)
document.addEventListener("wheel", () => cmdPopHide(), { capture: true, passive: true });
addEventListener("keydown", (e) => {   // Escape, or the keyboard scrolling a table (not typing in the search box)
  const typing = e.target.closest?.("input, textarea, select, [contenteditable]");
  if (e.key === "Escape" || (!typing && /^(Page(Up|Down)|Home|End|Arrow(Up|Down)| )$/.test(e.key))) cmdPopHide();
});
addEventListener("blur", () => cmdPopHide());
// ---- keeping the reader's place across a refresh: scroll positions, keyboard focus and text selection ----------
function focusKey() {
  const a = document.activeElement; if (!a || a === document.body) return null;
  const root = a.closest("#tabs, #view"); if (!root) return null;
  const k = ["data-sgc", "data-compact", "data-psearch", "data-psort", "data-psb", "data-cgrip", "data-toggle", "data-id", "data-set", "data-gsq", "data-pmenu", "data-flip", "data-reset", "data-dvd", "data-cp", "data-hole-fill", "data-hole-rm"].find((x) => a.hasAttribute(x)); if (!k) return null;
  const v = a.getAttribute(k), cls = a.classList[0] || "";
  const same = (r) => [...r.querySelectorAll(`[${k}]`)].filter((e) => e.getAttribute(k) === v && (e.classList[0] || "") === cls);
  return { root: root.id, i: same(root).indexOf(a), same };
}
function refocus(f) {
  if (!f) return;
  const list = f.same(document.getElementById(f.root)), el = list[f.i] || list[0];
  if (el && el !== document.activeElement) el.focus({ preventScroll: true });
}
const pathOf = (n) => { const p = []; while (n && n !== document.body) { const par = n.parentNode; if (!par) return null; p.unshift([...par.childNodes].indexOf(n)); n = par; } return n ? p : null; };
const nodeAt = (p) => { let n = document.body; for (const i of p) { n = n && n.childNodes[i]; } return n || null; };
function keepSelection() {
  const s = getSelection(); if (!s.rangeCount || s.isCollapsed) return null;
  const a = pathOf(s.anchorNode), b = pathOf(s.focusNode);
  return a && b ? { a, ao: s.anchorOffset, b, bo: s.focusOffset } : null;
}
function restoreSelection(k) {
  if (!k) return;
  const a = nodeAt(k.a), b = nodeAt(k.b); if (!a || !b) return;
  const len = (n) => (n.nodeType === 3 ? n.length : n.childNodes.length);
  try { getSelection().setBaseAndExtent(a, Math.min(k.ao, len(a)), b, Math.min(k.bo, len(b))); } catch {}
}

let drawn = null;   // the view last drawn; a refresh of the same view keeps the scroll positions
let lastHTML = { tabs: null, view: null };
// The size picker is drawn over the grid, next to its grip and inside the panel area, so a short tile never cuts it off
function placeSizePop() {
  const p = document.querySelector(".szpop"), gr = p && document.querySelector(`.cgrip[data-cgrip="${CSS.escape(p.dataset.szid)}"]`), grid = gr?.closest(".gridA");
  if (!p || !grid) return;
  if (p.parentElement !== grid) grid.append(p);
  const G = grid.getBoundingClientRect(), b = gr.getBoundingClientRect(), w = p.offsetWidth, h = p.offsetHeight;
  let x = b.right - w, y = b.top - h - 6;
  if (y < G.top) y = b.bottom + 6;
  x = Math.max(G.left, Math.min(x, G.right - w)); y = Math.max(G.top, Math.min(y, G.bottom - h));
  Object.assign(p.style, { left: x - G.left + "px", top: y - G.top + "px", right: "auto", bottom: "auto" });
}
// Auto's columns depend on the panel area's size, read from the last draw; when a draw changed that size (the left panel
// made compact, the tab bar's height), the grid is drawn again at once, not on the next tick
let refitAt = 0;
function fitAreaCheck() {
  const a = document.querySelector(".mview .right"); if (!a || phone()) return;
  if ((Math.abs(a.clientWidth - AREA.w) > 2 || Math.abs(a.clientHeight - AREA.h) > 2) && Date.now() - refitAt > 500) { refitAt = Date.now(); lastHTML.view = null; requestAnimationFrame(() => render()); }
}
function render(fromTick) {
  if (fromTick === true && (mouseDown || dragging || grip || panelDrag)) { pending = true; return; }   // never redraw under a selection or divider being dragged
  const view = document.getElementById("view"), tabsEl = document.getElementById("tabs");
  const m = MM.byId[current];
  const same = drawn === current;
  if (!same) cmdPopHide();   // another machine or the overview: the pop-up belonged to the old table
  const fk = focusKey(), sk = keepSelection();
  const skey = (e) => (e.dataset.item ? "dp:" + e.dataset.item : e.className) + (e.closest(".dp") && !e.dataset.item ? ":" + e.closest(".dp").dataset.item : "");
  const keep = same ? new Map([...view.querySelectorAll(".space, .side, .right, .dp")].map((e) => [skey(e), [e.scrollLeft, e.scrollTop]])) : new Map();
  const sx = scrollX, sy = scrollY;
  plotStore.clear(); procRows.clear();
  const th = tabs();
  let vh;
  try { vh = current !== "overview" ? machine(m) : overview(); }
  catch (e) { console.error(e); vh = `<div class="banner downbox"><b>This view could not be drawn.</b> ${MM.esc(e.message || e)}</div>`; }
  if (th !== lastHTML.tabs) { tabsEl.innerHTML = th; lastHTML.tabs = th; }
  view.className = "mtab";
  document.body.classList.add("full");
  document.body.classList.toggle("compact", LAYOUT.compact);   // every view fills the window: the left column and the grid scroll on their own
  if (vh !== lastHTML.view) { view.innerHTML = vh; lastHTML.view = vh; }   // unchanged parts are not rebuilt
  drawn = current;
  if (same) {
    view.querySelectorAll(".space, .side, .right, .dp").forEach((e) => { const k = keep.get(skey(e)); if (k) [e.scrollLeft, e.scrollTop] = k; });
    if (scrollX !== sx || scrollY !== sy) scrollTo(sx, sy);
  }
  fitParts(); placeSizePop(); fitAreaCheck();
  cacheHover(view);
  refocus(fk); restoreSelection(sk);
  const sb = document.querySelector("[data-psearch]");
  if (sb && document.activeElement === sb && psearch.caret != null) sb.setSelectionRange(psearch.caret, psearch.caretEnd ?? psearch.caret, psearch.dir || "none");
  if (ptr) hoverAt(ptr.x, ptr.y);
  cmdPopSync();
}
document.getElementById("tabs").onclick = (e) => { const b = e.target.closest(".tab"); if (b) go(b.dataset.id); };
document.getElementById("view").onclick = (e) => {
  const pm = e.target.closest("[data-pmenu],[data-flip],[data-reset]");
  if (pm) {
    if (pm.dataset.pmenu) openMenu = openMenu === pm.dataset.pmenu ? null : pm.dataset.pmenu;
    else if (pm.dataset.reset) { layOf(pm.dataset.reset).w = {}; saveLay(pm.dataset.reset); }
    else { const [kind, key] = pm.dataset.flip.split("|"), st = layOf(kind); st.hide = st.hide.includes(key) ? st.hide.filter((k) => k !== key) : [...st.hide, key]; saveLay(kind); }
    lastHTML.view = null; return render();
  }
  const so = e.target.closest("[data-psort]");
  if (so) { const [sec, k] = so.dataset.psort.split("|"), st = psort[sec]; if (st.k === k) st.d = -st.d; else { st.k = k; st.d = TEXT_COLS.has(k) ? 1 : -1; } lastHTML.view = null; return render(); }
  if (e.target.closest("[data-psb]")) {
    psearch.open = !psearch.open; lastHTML.view = null; render();
    if (psearch.open) document.querySelector("[data-psearch]")?.focus({ preventScroll: true });
    return;
  }
  const t = e.target.closest("[data-toggle]"); if (t) return toggle(t.dataset.toggle);
  if (setClick(e)) return;
  if (e.target.closest("[data-compact]")) { LAYOUT.setCompact(!LAYOUT.compact); lastHTML.view = null; render(); return requestAnimationFrame(fitParts); }
  if (lastDownType === "touch" && e.target.closest("[data-plot]")) return;   // a tap on a small plot shows its readout
  const c = e.target.closest("[data-id]"); if (c) go(c.dataset.id);
};
document.getElementById("view").onkeydown = (e) => {   // small plots and disk rows open their machine from the keyboard
  if (e.key !== "Enter" && e.key !== " ") return;
  const c = e.target.closest("[data-id]"); if (!c || c.tagName === "BUTTON") return;
  e.preventDefault(); go(c.dataset.id);
};
addEventListener("keydown", (e) => {
  if (e.key === "Escape" && openMenu) {
    const was = openMenu; openMenu = null; lastHTML.view = null; render();
    [...document.querySelectorAll("#view [data-pmenu]")].find((b) => b.dataset.pmenu === was)?.focus({ preventScroll: true });
  }
});
// a click anywhere outside an open Plots menu (the tab bar included) closes it
document.addEventListener("click", (e) => { if (openMenu && !e.target.closest(".pmenu-w")) { openMenu = null; lastHTML.view = null; render(); } });
// a focused divider moves with the arrow keys, 5% of its two plots per press
document.addEventListener("keydown", (e) => {
  const d = e.target.closest?.(".dvd"); if (!d) return;
  const step = { ArrowUp: -1, ArrowLeft: -1, ArrowDown: 1, ArrowRight: 1 }[e.key]; if (!step) return;
  e.preventDefault();
  const db = d.parentElement, row = db.classList.contains("sbs"), all = [...db.querySelectorAll(":scope > .part")];
  const sizes = all.map((p) => { const r = p.getBoundingClientRect(); return row ? r.width : r.height; });
  const ia = all.indexOf(d.previousElementSibling), ib = all.indexOf(d.nextElementSibling), pair = sizes[ia] + sizes[ib];
  sizes[ia] = Math.max(40, Math.min(pair - 40, sizes[ia] + step * pair * 0.05)); sizes[ib] = pair - sizes[ia];
  const st = layOf(d.dataset.dvd), tot = sizes.reduce((s, v) => s + v, 0);
  all.forEach((p, i) => (st.w[p.dataset.part] = +((sizes[i] / tot) * all.length).toFixed(3)));
  saveLay(d.dataset.dvd); lastHTML.view = null; render();
});
// dividers: drag to move the boundary between two parts; double-click to share the space evenly again
let dragging = null;
document.addEventListener("pointerdown", (e) => {
  const d = e.target.closest(".dvd"); if (!d || e.button !== 0) return;
  e.preventDefault();
  const db = d.parentElement, row = db.classList.contains("sbs"), all = [...db.querySelectorAll(":scope > .part")];
  const size = (el) => { const r = el.getBoundingClientRect(); return row ? r.width : r.height; };
  const sizes = all.map(size);   // measure every part first, then set: setting one moves the others
  const grows = all.map((p) => p.style.flexGrow);
  all.forEach((p, i) => (p.style.flexGrow = sizes[i]));
  const a = d.previousElementSibling, b = d.nextElementSibling;
  dragging = { d, row, a, b, all, grows, moved: false, kind: d.dataset.dvd, start: row ? e.clientX : e.clientY, sa: sizes[all.indexOf(a)], sb: sizes[all.indexOf(b)] };
  d.setPointerCapture(e.pointerId); d.classList.add("on");
});
document.addEventListener("pointermove", (e) => {
  const g = dragging; if (!g) return;
  const delta = (g.row ? e.clientX : e.clientY) - g.start; if (Math.abs(delta) >= 3) g.moved = true;
  const na = Math.max(40, Math.min(g.sa + g.sb - 40, g.sa + delta));
  g.a.style.flexGrow = na; g.b.style.flexGrow = g.sa + g.sb - na;
});
function endDrag() {
  const g = dragging; if (!g) return;
  dragging = null; g.d.classList.remove("on");
  if (!g.moved) { g.all.forEach((p, i) => (p.style.flexGrow = g.grows[i])); return; }   // a plain click: nothing changes
  const st = layOf(g.kind), tot = g.all.reduce((s, p) => s + +p.style.flexGrow, 0);
  if (tot > 0) for (const p of g.all) st.w[p.dataset.part] = +((+p.style.flexGrow / tot) * g.all.length).toFixed(3);
  saveLay(g.kind); lastHTML.view = null; render();
}
document.addEventListener("pointerup", endDrag);
document.addEventListener("pointercancel", endDrag);
document.addEventListener("dblclick", (e) => { const d = e.target.closest(".dvd"); if (d) { layOf(d.dataset.dvd).w = {}; saveLay(d.dataset.dvd); lastHTML.view = null; render(); } });
// ---- panel size and drag to swap ----------------
// The ◢ grip at a panel's bottom right: drag it right or down and the size snaps to 1 or 2 cells (an outline shows the size
// it will take); a click opens the size grid, where hovering lights up a size and a click sets it.
// A panel's title bar drags it: a half-size copy follows the pointer, and the panel under it shows "⇄ Swap"; dropping there
// swaps the two in the view's order. Both are stored with the layout on the hub.
const viewKey = () => (current === "overview" ? OKEY : selKey(current));
// A new size from the size grid or the grip; panels in the way move the same way as in a drop
function setSize(id, w, h) {
  const back = document.activeElement?.closest?.(".szpop, .cgrip");   // a size picked from the keyboard: focus goes back to the grip
  const v = viewKey(), P = placed[v], r = P && P.pos[id];
  sizeOpen = null; sizeMsg = null;
  if (r && (r[2] !== w || r[3] !== h)) {
    const x = Math.max(0, Math.min(r[0], P.cols - w)), y = P.fixed ? Math.max(0, Math.min(r[1], P.rows - h)) : r[1];
    const res = movePanel({ ...P.pos, [id]: [r[0], r[1], w, h] }, id, x, y, P.cols, P.fixed ? P.rows : NO_LIMIT);
    if (res.ok) LAYOUT.setPos(v, { ...LAYOUT.pos(v), ...res.pos });
    else { sizeOpen = id; sizeMsg = { fail: `${w}x${h}`, text: `No room for ${sizeName(w, h)}` }; }   // the grid stays open and says why
  }
  lastHTML.view = null; render();
  if (back) document.querySelector(`.cgrip[data-cgrip="${CSS.escape(id)}"]`)?.focus({ preventScroll: true });
}
const paintGrid = (pop, w, h) => {
  pop.querySelectorAll(".sgc").forEach((c) => c.classList.toggle("on", +c.dataset.sgw <= w && +c.dataset.sgh <= h));
  const no = pop.dataset.fail === `${w}x${h}`, l = pop.querySelector(".sgl");   // the size that did not fit keeps saying so
  l.textContent = no ? `No room for ${sizeName(w, h)}` : sizeName(w, h); l.classList.toggle("bad", no);
};
document.addEventListener("pointerover", (e) => { const c = e.target.closest?.(".szpop .sgc"); if (c) paintGrid(c.closest(".szpop"), +c.dataset.sgw, +c.dataset.sgh); });
document.addEventListener("pointerout", (e) => {
  const p = e.target.closest?.(".szpop"); if (p && !p.contains(e.relatedTarget)) paintGrid(p, ...p.dataset.cur.split("x").map(Number));
});
document.addEventListener("click", (e) => {
  const c = e.target.closest(".szpop .sgc");
  if (c) return setSize(c.closest(".szpop").dataset.szid, +c.dataset.sgw, +c.dataset.sgh);
  if (sizeOpen && !e.target.closest(".szpop, .cgrip")) { sizeOpen = null; lastHTML.view = null; render(); }
});
addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  if (panelDrag) return endPanelDrag(false);
  if (grip) { if (grip.moved) e.preventDefault(); return cancelGrip(); }   // the grip drag stops; the size stays as it was
  if (sizeOpen) { const was = sizeOpen; sizeOpen = null; lastHTML.view = null; render(); document.querySelector(`.cgrip[data-cgrip="${CSS.escape(was)}"]`)?.focus({ preventScroll: true }); }
});
document.addEventListener("keydown", (e) => {   // the grip from the keyboard: Enter or Space opens the size grid
  const g = e.target.closest?.(".cgrip"); if (!g || (e.key !== "Enter" && e.key !== " ")) return;
  e.preventDefault(); sizeOpen = sizeOpen === g.dataset.cgrip ? null : g.dataset.cgrip; sizeMsg = null; lastHTML.view = null; render();
  document.querySelector(sizeOpen ? ".szpop .sgc[tabindex='0']" : `.cgrip[data-cgrip="${CSS.escape(g.dataset.cgrip)}"]`)?.focus({ preventScroll: true });
});
// ---- dragging a panel: while dragging, the page shows where the panel lands and where each panel it would
// cover goes, before the drop. A drop the grid has no room for changes nothing. On the phone (900 px or less) panels are
// one per row: dropping on a panel puts it in that panel's place, and the others move the same way.
const trackPx = (t) => t.split(" ").map(parseFloat).filter(Number.isFinite);
function gridGeom(gridEl) {
  const r = gridEl.getBoundingClientRect(), cs = getComputedStyle(gridEl);
  const cw = trackPx(cs.gridTemplateColumns), rh = trackPx(cs.gridTemplateRows), gap = parseFloat(cs.rowGap) || 10;
  const at = (a, i) => (i < a.length ? a[i] : a[a.length - 1] || 340);
  const box = (x, y, w, h) => {
    let left = r.left, top = r.top, width = (w - 1) * gap, height = (h - 1) * gap;
    for (let i = 0; i < x; i++) left += at(cw, i) + gap;
    for (let i = 0; i < y; i++) top += at(rh, i) + gap;
    for (let i = x; i < x + w; i++) width += at(cw, i);
    for (let i = y; i < y + h; i++) height += at(rh, i);
    return { left, top, width, height };
  };
  const cellAt = (px, py) => {
    let x = 0, a = r.left; while (x < cw.length - 1 && px > a + cw[x] + gap / 2) { a += cw[x] + gap; x++; }
    let y = 0, b = r.top; while (y < NO_LIMIT && py > b + at(rh, y) + gap / 2) { b += at(rh, y) + gap; y++; }
    return [x, y];
  };
  return { box, cellAt, cw, rh, gap };
}
let grip = null, panelDrag = null;
const dpAt = (x, y) => document.elementFromPoint(x, y)?.closest(".gridA > .dp") || null;
document.addEventListener("pointerdown", (e) => {
  if (e.button !== 0) return;
  const g = e.target.closest(".cgrip");
  if (g) {
    const dp = g.closest(".dp"), P = placed[viewKey()], r = P && P.pos[dp.dataset.item]; if (!r) return;
    grip = { dp, id: dp.dataset.item, x: e.clientX, y: e.clientY, moved: false, P, r, G: gridGeom(dp.parentElement) };
    g.setPointerCapture(e.pointerId); e.preventDefault(); return;
  }
  const head = e.target.closest(".gridA > .dp > .dh");
  if (!head || e.target.closest("button, input, a, .pmenu-w")) return;
  if (head.parentElement.parentElement.children.length < 2) return;   // nothing to move around
  const dp = head.parentElement, P = placed[viewKey()], r = P && P.pos[dp.dataset.item]; if (!r) return;
  e.preventDefault();
  const G = gridGeom(dp.parentElement), [cx, cy] = G.cellAt(e.clientX, e.clientY);
  panelDrag = { src: dp, id: dp.dataset.item, P, G, x0: e.clientX, y0: e.clientY, on: false, grab: [cx - r[0], cy - r[1]], res: null, tgt: null };
});
// the panel area (the right side, which scrolls): the preview is drawn only inside it, and a drop outside it changes nothing
const area = () => document.querySelector(".mview .right");
const inArea = (x, y) => { const a = area()?.getBoundingClientRect(); return !!a && x >= a.left && x <= a.right && y >= a.top && y <= a.bottom; };
const layer = () => {
  let l = document.querySelector(".droplayer");
  if (!l) { l = document.createElement("div"); l.className = "droplayer"; l.setAttribute("aria-hidden", "true"); document.body.append(l); }
  const a = area()?.getBoundingClientRect();
  if (a) l.style.clipPath = `inset(${a.top}px ${innerWidth - a.right}px ${innerHeight - a.bottom}px ${a.left}px)`;
  return l;
};
// near the top or bottom edge of the panel area while dragging, it scrolls, and the preview follows
let scrollTimer = null, lastPtr = null;
function edgeScroll() {
  const p = lastPtr, a = phone() ? document.scrollingElement : area();   // on the phone the page itself scrolls
  if (!a || !p || !(panelDrag?.on || grip?.moved)) { scrollTimer = null; return; }
  const r = phone() ? { top: 0, bottom: innerHeight } : a.getBoundingClientRect(), edge = 48;
  const v = p.y < r.top + edge && p.y >= r.top - 20 ? -Math.ceil((r.top + edge - p.y) / 4) : p.y > r.bottom - edge && p.y <= r.bottom + 20 ? Math.ceil((p.y - (r.bottom - edge)) / 4) : 0;
  if (v) a.scrollTop += v;
  scrollTimer = requestAnimationFrame(edgeScroll);
}
document.addEventListener("scroll", () => {   // scrolled while dragging (by the edge or the wheel): the preview is drawn again
  if (!lastPtr || !(panelDrag?.on || grip?.moved)) return;
  if (panelDrag) panelDrag.res = null;
  document.dispatchEvent(new PointerEvent("pointermove", { clientX: lastPtr.x, clientY: lastPtr.y, bubbles: true }));
}, true);
const putBox = (el, b) => Object.assign(el.style, { left: b.left + "px", top: b.top + "px", width: b.width + "px", height: b.height + "px" });
const panelName = (id) => document.querySelector(`.gridA > .dp[data-item="${CSS.escape(id)}"] .dn2`)?.textContent || id;
function dropPreview(d, size) {   // where the panel lands, and where each covered panel goes
  const L = layer(); L.textContent = "";
  document.querySelectorAll(".gridA > .dp.moving").forEach((el) => { el.classList.remove("moving", "sliding"); el.style.transform = ""; });
  const res = d.res; if (!res) return;
  const land = document.createElement("div"); land.className = "landbox" + (res.ok ? "" : " bad");
  const t = document.createElement("span"); t.textContent = !res.ok ? "No room here" : size ? sizeName(...size) : `${panelName(d.id)} lands here`;
  land.append(t); putBox(land, d.G.box(...res.pos[d.id])); L.append(land);
  if (!res.ok) return;
  if (!size) {   // a drag: the covered panels themselves slide to their new places
    for (const id of res.moved) {
      const el = document.querySelector(`.gridA > .dp[data-item="${CSS.escape(id)}"]`); if (!el) continue;
      const from = d.G.box(...d.P.pos[id]), to = d.G.box(...res.pos[id]);
      el.classList.add("moving", "sliding"); el.style.transform = `translate(${to.left - from.left}px, ${to.top - from.top}px)`;
    }
    return;
  }
  for (const id of res.moved) {
    const g = document.createElement("div"); g.className = "movebox";
    const b = document.createElement("b"); b.textContent = panelName(id);
    const s = document.createElement("span"); s.textContent = "moves here";
    g.append(b, s); putBox(g, d.G.box(...res.pos[id])); L.append(g);
    document.querySelector(`.gridA > .dp[data-item="${CSS.escape(id)}"]`)?.classList.add("moving");
  }
}
document.addEventListener("pointermove", (e) => {
  if (grip || panelDrag) { lastPtr = { x: e.clientX, y: e.clientY }; if (!scrollTimer) scrollTimer = requestAnimationFrame(edgeScroll); }
  if (grip) {
    if (Math.abs(e.clientX - grip.x) + Math.abs(e.clientY - grip.y) > 4) grip.moved = true;
    if (!grip.moved) return;
    const { P, r } = grip; grip.G = gridGeom(grip.dp.parentElement);
    if (!inArea(e.clientX, e.clientY)) { grip.res = null; grip.size = null; return dropPreview(grip); }
    const [cx, cy] = grip.G.cellAt(e.clientX, e.clientY);
    const maxW = P.fixed ? P.cols : Math.min(AUTO_MAX, P.cols), maxH = P.fixed ? P.rows : AUTO_MAX;
    const w = Math.max(1, Math.min(maxW, P.cols - r[0], cx - r[0] + 1)), h = Math.max(1, Math.min(maxH, (P.fixed ? P.rows : NO_LIMIT) - r[1], cy - r[1] + 1));
    grip.size = [w, h];
    grip.res = movePanel({ ...P.pos, [grip.id]: [r[0], r[1], w, h] }, grip.id, r[0], r[1], P.cols, P.fixed ? P.rows : NO_LIMIT);
    document.body.classList.add("panel-dragging");
    return dropPreview(grip, grip.size);
  }
  const d = panelDrag; if (!d) return;
  if (!d.on) {
    if (Math.hypot(e.clientX - d.x0, e.clientY - d.y0) < 6) return;
    d.on = true; mouseDown = true; d.src.classList.add("dragsrc"); document.body.classList.add("panel-dragging");
    if (phone()) {   // one per row: a small copy follows the finger
      const r = d.src.getBoundingClientRect(), gh = d.src.cloneNode(true);
      gh.className = "dp ghost"; gh.removeAttribute("data-item"); gh.querySelectorAll("[data-plot]").forEach((x) => x.removeAttribute("data-plot"));
      gh.style.width = r.width + "px"; gh.style.height = r.height + "px"; gh.setAttribute("aria-hidden", "true");
      document.getElementById("view").append(gh); d.ghost = gh;   // inside the page, so it keeps the panel styles
    }
  }
  if (d.ghost) { d.ghost.style.left = e.clientX + 14 + "px"; d.ghost.style.top = e.clientY + 14 + "px"; }
  const P = d.P, r = P.pos[d.id], rmax = P.fixed ? P.rows : NO_LIMIT;
  if (phone()) {   // one per row: the panel under the pointer is the target
    let t = dpAt(e.clientX, e.clientY); if (t === d.src) t = null;
    if (t !== d.tgt) { d.tgt?.classList.remove("droptgt"); t?.classList.add("droptgt"); d.tgt = t; }
    const q = t && P.pos[t.dataset.item];
    d.res = q ? movePanel(P.pos, d.id, Math.min(q[0], P.cols - r[2]), q[1], P.cols, rmax) : null;
    return;
  }
  d.G = gridGeom(d.src.parentElement);
  if (!inArea(e.clientX, e.clientY)) { d.res = null; return dropPreview(d); }   // over the left panel or the tabs: no drop
  const [cx, cy] = d.G.cellAt(e.clientX, e.clientY);
  const tx = Math.max(0, Math.min(P.cols - r[2], cx - d.grab[0])), ty = Math.max(0, Math.min(P.fixed ? P.rows - r[3] : P.rows, cy - d.grab[1]));
  if (d.res && d.res.pos[d.id][0] === tx && d.res.pos[d.id][1] === ty) return;
  d.res = tx === r[0] && ty === r[1] ? null : movePanel(P.pos, d.id, tx, ty, P.cols, rmax);
  dropPreview(d);
});
function endPanelDrag(commit) {
  const d = panelDrag; panelDrag = null; if (!d) return;
  mouseDown = false;
  d.ghost?.remove(); d.src.classList.remove("dragsrc"); d.tgt?.classList.remove("droptgt"); document.body.classList.remove("panel-dragging");
  document.querySelector(".droplayer")?.remove();
  document.querySelectorAll(".gridA > .dp.moving").forEach((el) => { el.classList.remove("moving", "sliding"); el.style.transform = ""; });
  if (commit && d.on && d.res && d.res.ok) { const v = viewKey(); LAYOUT.setPos(v, { ...LAYOUT.pos(v), ...d.res.pos }); }
  lastHTML.view = null; render();
}
function cancelGrip() {
  grip = null; document.querySelector(".droplayer")?.remove(); document.body.classList.remove("panel-dragging");
  document.querySelectorAll(".gridA > .dp.moving").forEach((el) => el.classList.remove("moving"));
  lastHTML.view = null; render();
}
document.addEventListener("pointerup", (e) => {
  if (grip) {
    const g = grip; grip = null; document.querySelector(".droplayer")?.remove(); document.body.classList.remove("panel-dragging");
    if (g.moved) { if (g.size && g.res && g.res.ok && inArea(e.clientX, e.clientY)) return setSize(g.id, ...g.size); lastHTML.view = null; return render(); }
    sizeOpen = sizeOpen === g.id ? null : g.id; sizeMsg = null; lastHTML.view = null; return render();
  }
  if (panelDrag) endPanelDrag(phone() || inArea(e.clientX, e.clientY));
});
document.addEventListener("pointercancel", () => {
  if (grip) cancelGrip();
  if (panelDrag) endPanelDrag(false);
});
document.addEventListener("input", (e) => {
  if (!e.target.matches?.("[data-psearch]")) return;
  const t = e.target;
  psearch.q = t.value; psearch.caret = t.selectionStart; psearch.caretEnd = t.selectionEnd; psearch.dir = t.selectionDirection;
  lastHTML.view = null; render();
});
document.addEventListener("selectionchange", () => {   // the caret and selection, kept across the redraws (Home, arrows, Ctrl+A)
  const a = document.activeElement;
  if (a && a.matches?.("[data-psearch]")) { psearch.caret = a.selectionStart; psearch.caretEnd = a.selectionEnd; psearch.dir = a.selectionDirection; }
});
document.addEventListener("keydown", (e) => {   // a heading sorts from the keyboard too
  const so = e.target.closest?.("[data-psort]"); if (!so || (e.key !== "Enter" && e.key !== " ")) return;
  e.preventDefault(); so.click();
});
// the process list is fetched only for the machine on screen with its Processes panel on (it is about 60 KB a reading)
MM.setWantProcs(() => (current !== "overview" && (LAYOUT.panels(current) || []).includes("procs") ? [current] : []));
addEventListener("hashchange", () => { current = MM.route(); render(); MM.refreshNow(); });
MM.onTick(() => render(true));
LAYOUT.onChange(() => { if (!openMenu && !sizeOpen) { lastHTML.view = null; render(true); } });   // a change made in another browser
// wait for the shared layout at most 1.5 s, so a slow answer never leaves the page blank; it is drawn again when it lands
const layoutLoaded = LAYOUT.load();
Promise.race([layoutLoaded, new Promise((r) => setTimeout(r, 1500))]).then(() => { render(); MM.start(); });
layoutLoaded.then(() => { lastHTML.view = null; render(true); });
