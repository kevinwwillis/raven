// The page's layout, stored on the hub (/api/layout) and
// shared by every browser. For each view ("overview" or a machine): the panels turned on, in their order; each panel's
// place on the grid, [column, row, width, height]; the grid size ("auto" or [columns, rows]); whether the GPUs
// share one panel; the Plots menu choices per kind of panel; whether the left panel is compact.
// Each change is sent at once as a PATCH of that one part, so two browsers changing different parts never undo each
// other; the reply to the newest change is adopted. The layout is read again every 15 s and when the tab comes back, so
// a change made on the phone shows on the PC.
// Each browser's old choices (kept in its own storage by older versions) are moved up once; see load().
const LAYOUT = (() => {
  let L = { views: {}, plots: {}, compact: false }, seq = 0, gen = 0, changed = () => {}, queue = Promise.resolve();
  const obj = (v) => (v && typeof v === "object" && !Array.isArray(v) ? v : null);
  async function req(method, body, q = "") {
    const ac = new AbortController(), t = setTimeout(() => ac.abort(), 8000);
    try {
      const r = await fetch("api/layout" + q, { method, cache: "no-store", signal: ac.signal,
        headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined });
      if (!r.ok) { const e = new Error(`layout ${method}: HTTP ${r.status}`); e.status = r.status; throw e; }
      return await r.json();
    } finally { clearTimeout(t); }
  }
  const view = (v) => (L.views[v] ||= {});
  const adopt = (d) => { L = { views: obj(d.views) || {}, plots: obj(d.plots) || {}, compact: d.compact === true }; };
  // the layout as stored: the page adds empty Plots entries for kinds it draws, which are not a change
  const norm = (x) => JSON.stringify({ views: x.views, compact: x.compact,
    plots: Object.fromEntries(Object.entries(x.plots).filter(([, v]) => Object.keys(v?.w || {}).length || (v?.hide || []).length)) });
  const MOVED = "mm-layout-moved";   // this browser's old choices were moved up to the hub
  const moved = () => { try { return localStorage.getItem(MOVED) === "1"; } catch { return true; } };
  const markMoved = () => { try { localStorage.setItem(MOVED, "1"); } catch {} };
  // this browser's choices from before the shared layout, or null when it has none
  function fromBrowser() {
    const get = (k) => { try { return JSON.parse(localStorage.getItem(k)); } catch { return null; } };
    const views = {};
    const ids = (a) => (Array.isArray(a) ? [...new Set(a.filter((x) => typeof x === "string" && x && x.length <= 200))] : null);
    const ov = ids(get("mm-ov-sel")); if (ov) views.overview = { panels: ov };
    for (const m of MM.ids) { const p = ids(get("mm-sel:" + m)); if (p) views[m] = { panels: p }; }
    const plots = {};
    for (const [k, v] of Object.entries(obj(get("mm-panels")) || {})) {
      const w = Object.fromEntries(Object.entries(obj(v?.w) || {}).filter(([, x]) => Number.isFinite(x) && x >= 0.01 && x <= 100));
      const hide = Array.isArray(v?.hide) ? v.hide.filter((x) => typeof x === "string" && x && x.length <= 40) : [];
      if (k.length <= 40 && (Object.keys(w).length || hide.length)) plots[k] = { w, hide };
    }
    return Object.keys(views).length || Object.keys(plots).length ? { views, plots, compact: false } : null;
  }
  // The first browser to load creates the shared layout from its old choices (a create that fails if the hub already has
  // one). Every other browser adds the views and Plots kinds the hub does not have yet, once. Nothing is overwritten.
  async function load() {
    let d;
    try { d = await req("GET"); } catch { const old = fromBrowser(); if (old) adopt(old); return; }   // the hub not answering
    adopt(d);
    const old = moved() ? null : fromBrowser();
    if (!old) return;
    if (!d.stored) {
      try { adopt(await req("PUT", old, "?create=1")); markMoved(); return; }
      catch (e) { if (e.status !== 409) return; try { adopt(await req("GET")); } catch { return; } }
    }
    const sent = [];
    for (const [v, x] of Object.entries(old.views)) if (!L.views[v]?.panels) { view(v).panels = x.panels; sent.push(send({ view: v, panels: x.panels })); }
    for (const [k, x] of Object.entries(old.plots)) if (!L.plots[k]) { L.plots[k] = x; sent.push(send({ plots: k, w: x.w, hide: x.hide })); }
    if ((await Promise.all(sent)).every((x) => x === true)) markMoved();   // only once the hub has every one; else tried again next load
  }
  // one change at a time, in order, so the hub ends on the newest; a read started before a change is not adopted
  // A change the hub did not get (no answer) is kept and sent again before the next read, so it is never undone by that
  // read; one the hub refused (a 4xx) is dropped.
  const unsent = [];
  // resolves true once the hub has the change, "queued" when the hub did not answer (sent again later), false when refused
  function send(change) {
    const my = ++seq; gen++;
    const done = queue.then(() => req("PATCH", change)).then((d) => { if (my === seq) adopt(d); return true; },
      (e) => { if (!(e.status >= 400 && e.status < 500)) { unsent.push(change); return "queued"; } return false; });
    queue = done;
    return done;
  }
  async function refresh() {
    if (unsent.length) { for (const c of unsent.splice(0)) send(c); return; }   // first get the hub the changes it missed
    const g = gen, s0 = seq;
    try {
      await queue;
      const d = await req("GET");
      if (g !== gen || s0 !== seq || !d.stored) return;
      const before = norm(L); adopt(d);
      if (norm(L) !== before) changed();
    } catch {}
  }
  setInterval(refresh, 15000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
  return {
    load, onChange: (f) => (changed = f),
    panels: (v) => L.views[v]?.panels,                 // undefined: the view shows its default panels
    setPanels(v, ids) { view(v).panels = ids; send({ view: v, panels: ids }); },
    pos: (v) => L.views[v]?.pos || {},                 // {id: [column, row, width, height]}
    setPos(v, pos) {   // the view's places after a change (a drop moves several panels); null: none. Only what changed is sent.
      const old = view(v).pos || {};
      if (pos === null) { view(v).pos = {}; send({ view: v, pos: null }); return; }
      const diff = {};
      for (const [k, r] of Object.entries(pos)) if (JSON.stringify(old[k]) !== JSON.stringify(r)) diff[k] = r;
      for (const k of Object.keys(old)) if (!(k in pos)) diff[k] = null;
      view(v).pos = pos;
      if (Object.keys(diff).length) send({ view: v, pos: diff });
    },
    grid: (v) => L.views[v]?.grid ?? "auto",
    setGrid(v, g) { view(v).grid = g; send({ view: v, grid: g }); },
    combine: (v) => L.views[v]?.combine === true,
    setCombine(v, b) { view(v).combine = !!b; send({ view: v, combine: !!b }); },
    view: (v) => structuredClone(L.views[v] || {}),   // a whole view, for an undo
    showViews(vs) { for (const [v, x] of Object.entries(vs)) L.views[v] = structuredClone(x); },   // on this page only (a refused copy put back)
    setViews(vs) { for (const [v, x] of Object.entries(vs)) L.views[v] = structuredClone(x); return send({ views: vs }); },   // true once stored   // whole views at once
    plots: () => L.plots,
    savePlots(kind) { const p = L.plots[kind] || { w: {}, hide: [] }; send({ plots: kind, w: p.w, hide: p.hide }); },
    get compact() { return L.compact; },
    setCompact(b) { L.compact = !!b; send({ compact: L.compact }); },
  };
})();
