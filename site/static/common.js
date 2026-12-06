// Shared engine: turns /api/machines (the full files, every 10 s) and /api/now (the values
// now, at each machine's interval) into machine state, and offers formatters, status thresholds and the SVG chart
// helper. app.js only draws.
// A machine's current values come from its now file when that is newer than its full file, and each plot gets one extra
// point at the now file's time (the live edge), which the next 10 s point replaces. A machine without a now file (not yet
// upgraded) is drawn from its full file alone, as before.
// Every string that comes from a machine's file is HTML-escaped here, in normalize(), so the model app.js draws from
// holds no raw machine text. Any field may be missing, null or of the wrong type: it becomes null ("–" on the page).
(() => {
  const N = 360;           // 1 hour at 10 s
  const STEP = 10;         // seconds per point
  const POLL_MS = 10000;
  const FULL_AFTER_S = 1.5;  // poll /api/machines this long after each 10 s boundary of the hub's clock: the new point is in by then
  const NOW_AFTER_S = 0.6;   // and /api/now this long after each multiple of the fastest interval
  const NOW_MIN_MS = 1000;
  const GAP_S = 60;        // a gap between readings longer than this breaks the line (the collector's own limit)
  const SKIP_MOUNTS = new Set(["/boot/efi", "/boot"]);
  // The machines and the hub's name come from raven.toml, served by the page server as config.js (window.RAVEN_CONFIG).
  const CONFIG = window.RAVEN_CONFIG || { hub: "hub", machines: [] };
  const clamp = (x, a, b) => Math.max(a, Math.min(b, x));

  // ---- safe reading of untrusted machine data -------------------------------------------------------
  const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "`": "&#96;" };
  const esc = (s, max = 300) => String(s).slice(0, max).replace(/[&<>"'`]/g, (c) => ESC[c]);
  // config text is escaped too, like everything else that ends up in the page's HTML
  const MACHINES = CONFIG.machines.map((m) => [m.id, esc(m.label, 40)]);
  const INFO = Object.fromEntries(CONFIG.machines.map((m) => [m.id, { ...m, label: esc(m.label, 40), away_note: esc(m.away_note || "") }]));
  const CMD_MAX = 1024;   // a process's command line is kept whole: the collector caps it at 512
  const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);
  const str = (v) => (typeof v === "string" || typeof v === "number" ? esc(v) : null);
  const arr = (v) => (Array.isArray(v) ? v : []);
  const obj = (v) => (v && typeof v === "object" && !Array.isArray(v) ? v : {});
  const objs = (v) => arr(v).filter((x) => x && typeof x === "object" && !Array.isArray(x));   // list entries that are objects
  const own = (o, k) => (Object.prototype.hasOwnProperty.call(o, k) ? o[k] : undefined);
  const last = (a) => { for (let i = a.length - 1; i >= 0; i--) if (a[i] != null) return a[i]; return null; };
  // sum of several series point by point; null where every part is null
  const sumSeries = (arrs, len) => Array.from({ length: len }, (_, i) => {
    let s = null; for (const a of arrs) { const v = a[i]; if (v != null) s = (s ?? 0) + v; } return s;
  });
  const physical = (iface) => /^(en|eth|wl|ww)/.test(iface);   // bridges, taps, tailscale0 and tunnels ride on these

  // The hour history with one more point at the now reading's time: each series gets the now value that matches it (as the
  // collector would store it), every other series a null. Only when the now reading is newer than the last 10 s point.
  function liveHist(H, nd) {
    const t = arr(H.t), lastT = last(t.map(num)), ts = num(nd.ts), n = t.length;
    if (!n || lastT == null || ts == null || ts <= lastT + 0.5) return H;
    const ext = (a, v) => { const b = arr(a).slice(0, n); while (b.length < n) b.push(null); b.push(num(v)); return b; };
    const keyed = (h, f) => Object.fromEntries(Object.keys(obj(h)).map((k) => [k, ext(own(obj(h), k), f(k))]));
    const keyed2 = (h, f) => Object.fromEntries(Object.keys(obj(h)).map((k) => {
      const sub = obj(own(obj(h), k)), v = obj(f(k));
      return [k, Object.fromEntries(Object.keys(sub).map((s) => [s, ext(own(sub, s), own(v, s))]))];
    }));
    const cpu = obj(nd.cpu), th = obj(cpu.threads_pct);
    const g = Object.fromEntries(objs(nd.gpus).filter((x) => num(x.index) != null).map((x) => [String(x.index), x]));
    const nets = Object.fromEntries(objs(nd.net).filter((x) => typeof x.iface === "string").map((x) => [x.iface, { rx: x.rx_Bps, tx: x.tx_Bps }]));
    const dks = Object.fromEntries(objs(nd.disks).filter((x) => typeof x.mount === "string").map((x) => [x.mount, { r: x.read_Bps, w: x.write_Bps, b: x.busy_pct }]));
    const gk = (f) => (k) => { const x = own(g, k); return x ? f(x) : null; };
    return { ...H, t: [...t, ts], cpu: ext(H.cpu, cpu.pct), mem: ext(H.mem, obj(nd.mem).used), swap: ext(H.swap, obj(nd.swap).used),
      cpu_temp: ext(H.cpu_temp, cpu.temp_c), cpu_threads: keyed(H.cpu_threads, (k) => own(th, k)),
      gpu: keyed(H.gpu, gk((x) => x.util)), gpu_temp: keyed(H.gpu_temp, gk((x) => x.temp_c)), gpu_power: keyed(H.gpu_power, gk((x) => x.power_w)),
      gpu_mem: keyed(H.gpu_mem, gk((x) => x.mem_used_mib)), net: keyed2(H.net, (k) => own(nets, k)), disk: keyed2(H.disk, (k) => own(dks, k)) };
  }
  const NOW_KEYS = ["ts", "received", "cpu", "mem", "swap", "load", "uptime_s", "gpus", "disks", "unmounted", "net"];

  // A process list with every string escaped and every number checked; null fields stay null.
  const STATE = { running: "R", sleeping: "S", "disk-sleep": "D", stopped: "T", "tracing-stop": "t", zombie: "Z", dead: "X", idle: "I", parked: "P", waking: "W" };
  function procsOf(p, ts) {
    const s = (v) => (typeof v === "string" ? esc(v) : null), sc = (v) => (typeof v === "string" ? esc(v, CMD_MAX) : null);
    const cpu = objs(p.cpu).map((r) => ({
      pid: num(r.pid), user: s(r.user), name: s(r.name), state: typeof r.state === "string" ? (own(STATE, r.state) ? STATE[r.state] : esc(r.state.slice(0, 1).toUpperCase())) : null,
      threads: num(r.threads), rss: num(r.rss), mem: num(r.mem_pct), cpu: num(r.cpu_pct), cmd: sc(r.cmd), redacted: r.redacted === true,
      age: num(r.start) != null && ts != null ? Math.max(0, ts - r.start) : null,
    }));
    const cpuBy = new Map(cpu.map((r) => [r.pid, r.cpu]));
    const gpu = p.gpu == null ? null : objs(p.gpu).map((r) => ({
      pid: num(r.pid), user: s(r.user), gpu: num(r.gpu), vram: num(r.gpu_mem), use: num(r.gpu_util), cmd: sc(r.cmd) ?? s(r.name), type: s(r.type),
      cpu: cpuBy.get(num(r.pid)) ?? null, redacted: r.redacted === true,
    }));
    return { ok: p.ok === true, error: s(p.error), total: num(p.total), runnable: num(p.running), shown: num(p.shown), first: p.sort === "cpu_time",
      cpu, gpu, gpuError: s(p.gpu_error) };
  }

  function normalize(entry, est, nowEntry) {
    const [id, label] = MACHINES.find(([i]) => i === entry.machine) || [];
    const m = { id, label, state: entry.state, error: str(entry.error), hasData: false };
    const ageAtFetch = num(entry.age_s);
    m.age = ageAtFetch == null ? null : ageAtFetch + est.elapsed;
    if (entry.state === "never" || entry.state === "bad" || !entry.data || typeof entry.data !== "object") {
      if (entry.state !== "never") m.state = "bad";
      return m;
    }
    let d = entry.data;
    // While the machine's now file is live (the server allows each machine twice its own interval), the current values
    // come from it, whatever its time against the full file: the numbers then move exactly at the set interval, also
    // when the interval does not divide 10 s or is longer than 10 s (the full file still lands every 10 s, for the
    // plots' points). The machine's state still follows the full file, so a stalled history shows as stale.
    const nd = nowEntry && nowEntry.state === "live" ? obj(nowEntry.data) : null;
    m.liveEdge = false;
    if (nd && num(nd.ts) != null) {
      // ts and received stay the full file's: together they map the machine's clock onto the hub's for every point
      d = { ...d, ...Object.fromEntries(NOW_KEYS.filter((k) => k !== "received" && k !== "ts").map((k) => [k, nd[k]])), hist: liveHist(obj(d.hist), nd) };
      m.liveEdge = true;
    }
    m.state = m.age != null && m.age <= est.liveS ? "live" : "stale";
    m.hasData = true;
    m.received = num(d.received);
    m.lastSeen = est.now - (m.age ?? 0);
    const cpu = obj(d.cpu), mem = obj(d.mem), swap = obj(d.swap);
    m.cpu = num(cpu.pct); m.threads = num(cpu.cores); m.cpuTemp = num(cpu.temp_c);
    m.threadsNow = obj(cpu.threads_pct);   // thread number -> percent busy; empty from a collector that does not report threads
    m.mem_total = num(mem.total) > 0 ? mem.total : null; m.memUsed = num(mem.used);
    m.swap_total = num(swap.total); m.swapUsed = num(swap.used);
    const kindName = { zram: "zram", file: "swap file", partition: "swap partition" };
    m.swapAreas = objs(swap.areas).map((a) => ({
      name: str(a.name), kind: (typeof a.kind === "string" && own(kindName, a.kind)) || "swap", size: num(a.size), used: num(a.used),
    })).filter((a) => a.size);
    if (!m.swapAreas.length && m.swap_total) m.swapAreas = [{ name: null, kind: "swap", size: m.swap_total, used: m.swapUsed }];
    m.load = arr(d.load).slice(0, 3).map(num);
    // the running processes: only in the now file, and only for a machine the page asked for (wantProcs)
    m.procs = nd && obj(nd.processes).ok !== undefined ? procsOf(obj(nd.processes), num(nd.ts))
      : nd && askedProcs.includes(id) ? { ok: false, error: "its collector does not send them yet", cpu: [], gpu: null } : null;
    m.uptime_s = num(d.uptime_s);

    // history: x position of each reading on the 1-hour axis (0 = 60 min ago, N-1 = now), from the hub's clock
    const H = obj(d.hist);
    const ts = num(d.ts);
    const offset = m.received != null && ts != null ? m.received - ts : 0;    // machine clock -> hub clock
    const t = arr(H.t).map(num);
    const len = t.length;
    m.x = t.map((tt) => (tt == null ? null : N - 1 - (est.now - (tt + offset)) / STEP));
    const ser = (v) => { const a = arr(v); return Array.from({ length: len }, (_, i) => num(a[i])); };
    m.cpuHist = ser(H.cpu); m.memHist = ser(H.mem); m.swapHist = ser(H.swap); m.cpuTempHist = ser(H.cpu_temp);
    const ht = obj(H.cpu_threads);
    m.threadHist = Object.keys(ht).filter((k) => /^\d+$/.test(k)).sort((a, b) => a - b).map((k) => ({ n: +k, data: ser(ht[k]) }));
    const hg = obj(H.gpu), hgt = obj(H.gpu_temp), hgp = obj(H.gpu_power), hgm = obj(H.gpu_mem), hd = obj(H.disk), hn = obj(H.net);

    m.gpusRead = Array.isArray(d.gpus);    // null: the machine has GPUs it could not read, which is not "no GPU"
    m.gpus = objs(d.gpus).map((g, i) => {
      const idx = num(g.index) ?? i;
      const name = typeof g.name === "string" ? g.name.replace(/^NVIDIA (GeForce )?/, "") : g.name;
      const mib = 2 ** 20;
      return {
        index: idx, name: str(name) ?? "GPU", util: num(g.util), temp: num(g.temp_c), power: num(g.power_w), power_limit: num(g.power_limit_w),
        mem_used: num(g.mem_used_mib) == null ? null : g.mem_used_mib * mib, mem_total: num(g.mem_total_mib) == null ? null : g.mem_total_mib * mib,
        utilHist: ser(own(hg, String(idx))), tempHist: ser(own(hgt, String(idx))), powerHist: ser(own(hgp, String(idx))),
        memHist: ser(own(hgm, String(idx))).map((v) => (v == null ? null : v * mib)), memHistKnown: own(hgm, String(idx)) !== undefined,
      };
    });

    // network: each interface; the graph and totals use the physical interfaces only (the others ride on them)
    const nets = objs(d.net).filter((n) => typeof n.iface === "string");
    m.netIfaces = nets.map((n) => ({ iface: esc(n.iface), rx: num(n.rx_Bps), tx: num(n.tx_Bps), phys: physical(n.iface) }));
    const phys = nets.filter((n) => physical(n.iface));
    m.physIfaces = phys.map((n) => esc(n.iface));
    const sumNow = (k) => phys.reduce((s, n) => (num(n[k]) == null ? s : (s ?? 0) + n[k]), null);
    m.rx = sumNow("rx_Bps"); m.tx = sumNow("tx_Bps");
    m.netHist = Object.fromEntries(phys.map((n) => [esc(n.iface), { rx: ser(obj(own(hn, n.iface)).rx), tx: ser(obj(own(hn, n.iface)).tx) }]));
    m.rxHist = sumSeries(phys.map((n) => ser(obj(own(hn, n.iface)).rx)), len);
    m.txHist = sumSeries(phys.map((n) => ser(obj(own(hn, n.iface)).tx)), len);

    // disks: bind mounts of one device are one disk ("also at"); /boot and /boot/efi are left out
    const disks = [], seen = new Map();
    for (const raw of objs(d.disks)) {
      if (typeof raw.mount !== "string" || SKIP_MOUNTS.has(raw.mount)) continue;
      const dev = typeof raw.dev === "string" ? raw.dev : null;
      if (dev && seen.has(dev)) { seen.get(dev).also.push(esc(raw.mount)); continue; }
      const h = obj(own(hd, raw.mount));
      const e = {
        mount: esc(raw.mount), dev: dev == null ? null : esc(dev), fstype: str(raw.fstype), ro: raw.ro === true,
        size: num(raw.size), used: num(raw.used), avail: num(raw.avail), r: num(raw.read_Bps), w: num(raw.write_Bps), busy: num(raw.busy_pct),
        r_hist: ser(h.r), w_hist: ser(h.w), b_hist: ser(h.b), also: [], smartKnown: Object.prototype.hasOwnProperty.call(raw, "smart"), smartPassed: obj(raw.smart).passed === true ? true : obj(raw.smart).passed === false ? false : null,
      };
      // used % as df shows it: used / (used + available), so blocks reserved for root count as full
      e.pct = e.used != null && e.avail != null && e.used + e.avail > 0 ? (e.used / (e.used + e.avail)) * 100 : null;
      if (dev) seen.set(dev, e);
      disks.push(e);
    }
    m.disks = disks;
    m.disksReported = Array.isArray(d.disks);
    m.diskRHist = sumSeries(disks.map((x) => x.r_hist), len);
    m.diskWHist = sumSeries(disks.map((x) => x.w_hist), len);
    m.diskR = disks.reduce((s, x) => (x.r == null ? s : (s ?? 0) + x.r), null);
    m.diskW = disks.reduce((s, x) => (x.w == null ? s : (s ?? 0) + x.w), null);
    m.unmounted = objs(d.unmounted).map((u) => ({ label: str(u.label) ?? str(u.model) ?? str(u.dev) ?? "unnamed disk" }));
    return m;
  }

  // ---- fetching -------------------------------------------------------------------------------------
  let machines = MACHINES.map(([id, label]) => ({ id, label, state: "loading", hasData: false }));
  let byId = Object.fromEntries(machines.map((m) => [m.id, m]));
  let lastReply = null;     // /api/machines: { serverNow, at (Date.now() ms), liveS, entries }
  let nowReply = null;      // /api/now: the same shape
  let failedSince = null;   // Date.now() ms of the first failed fetch since the last good one
  let failure = null;
  let builtNow = null;      // hub time (s) at which the machines' x positions were computed (the plots' "now")
  const subs = [];
  const newest = () => (nowReply && (!lastReply || nowReply.at > lastReply.at) ? nowReply : lastReply);
  const now = () => { const r = newest(); return r ? r.serverNow + (Date.now() - r.at) / 1000 : Date.now() / 1000; };

  function rebuild() {
    if (!lastReply) return;
    const est = { now: now(), elapsed: (Date.now() - lastReply.at) / 1000, nowElapsed: nowReply ? (Date.now() - nowReply.at) / 1000 : 0, liveS: lastReply.liveS };
    builtNow = est.now;
    const ents = Object.fromEntries(lastReply.entries.map((e) => [e && e.machine, e]));
    const nows = Object.fromEntries((nowReply ? nowReply.entries : []).map((e) => [e && e.machine, e]));
    machines = MACHINES.map(([id, label]) => {
      try { return normalize(ents[id] || { machine: id, state: "bad", error: "missing from the server's reply" }, est, own(nows, id)); }
      catch (e) { return { id, label, state: "bad", hasData: false, error: "the report could not be drawn" }; }
    });
    byId = Object.fromEntries(machines.map((m) => [m.id, m]));
  }
  async function fetchApi(path) {
    const ac = new AbortController(), kill = setTimeout(() => ac.abort(), 8000);   // a hung server counts as not answering
    let r;
    try { r = await fetch(path, { cache: "no-store", signal: ac.signal }); }
    catch (e) { throw new Error(e.name === "AbortError" ? "the page server did not answer within 8 s" : "the page server could not be reached"); }
    finally { clearTimeout(kill); }
    if (!r.ok) throw new Error(`the page server answered ${r.status}`);
    const j = await r.json();
    if (!j || typeof j !== "object" || num(j.now) == null || !Array.isArray(j.machines)) throw new Error("the page server sent an unreadable reply");
    return { serverNow: j.now, at: Date.now(), liveS: num(j.live_s) ?? 30, entries: j.machines };
  }
  async function poll() {
    try { lastReply = await fetchApi("api/machines"); failedSince = null; failure = null; }
    catch (e) { failedSince ??= Date.now(); failure = esc(e.message || "no answer"); }
    rebuild();   // also on failure: the ages grow, so machines turn stale on their own
    subs.forEach((f) => f());
  }
  let wantProcs = () => [];   // the machines whose process list the page shows (set by app.js)
  let askedProcs = [];        // the machines the last /api/now reply was asked to include processes for
  async function pollNow() {
    const ids = wantProcs().filter((id) => MACHINES.some(([i]) => i === id));
    try { nowReply = await fetchApi("api/now" + (ids.length ? "?procs=" + ids.map(encodeURIComponent).join(",") : "")); askedProcs = ids; }
    catch (e) { return; }      // the 10 s poll reports a server that does not answer; until then the now values just age
    rebuild();
    subs.forEach((f) => f());
  }
  // The fastest interval among machines whose now file is live (at least 1 s); 10 s while none is.
  function nowPeriod() {
    // the set interval counts too, so a machine switched to a faster interval is polled at once at the new rate
    const ivs = (nowReply ? nowReply.entries : []).filter((e) => e && e.state === "live").flatMap((e) => [num(e.running_s), num(e.set_s)]).filter((v) => v != null && v > 0);
    return Math.max(NOW_MIN_MS, (ivs.length ? Math.min(...ivs) : POLL_MS / 1000) * 1000);
  }
  // ms until the next multiple of `period` ms on the hub's clock, plus `after` seconds
  function until(periodMs, after) {
    const t = now(), p = periodMs / 1000, next = Math.floor((t - after) / p) * p + p + after;
    return Math.max(200, (next - t) * 1000);
  }
  let timer = null, nowTimer = null;
  function schedule() { clearTimeout(timer); timer = setTimeout(async () => { await poll(); schedule(); }, until(POLL_MS, FULL_AFTER_S)); }
  function scheduleNow() {   // paused while the tab is hidden; the full poll keeps its 10 s rhythm as before
    clearTimeout(nowTimer); nowTimer = null;
    if (document.hidden) return;
    nowTimer = setTimeout(async () => { await pollNow(); scheduleNow(); }, until(nowPeriod(), NOW_AFTER_S));
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden) { poll().then(pollNow); schedule(); scheduleNow(); } });

  // ---- status ---------------------------------------------------------------------------------------
  const pct = (a, b) => (a != null && b ? (a / b) * 100 : null);
  const swapPcts = (m) => m.swapAreas.map((a) => pct(a.used, a.size));
  function status(m) {
    if (m.state !== "live") return { level: m.state === "bad" ? "bad" : "down", reasons: [] };
    const r = []; let level = "ok";
    const bump = (lv) => { if (lv === "bad" || (lv === "warn" && level === "ok")) level = lv; };
    const c = (cls) => bump(cls === "lv-bad" ? "bad" : cls === "lv-warn" ? "warn" : "ok");
    c(lv.cpu(m.cpu)); c(lv.mem(pct(m.memUsed, m.mem_total)));
    for (const p of swapPcts(m)) c(lv.swap(p));
    for (const d of m.disks) c(lv.disk(d.pct));
    c(lv.cputemp(m.cpuTemp));
    for (const g of m.gpus) c(lv.gputemp(g.temp));
    return { level, reasons: r };
  }
  // CSS class for a value's warning color 
  const lv = {
    cpu: (v) => (v == null ? "" : v >= 90 ? "lv-warn" : ""),
    mem: (p) => (p == null ? "" : p >= 95 ? "lv-bad" : p >= 85 ? "lv-warn" : ""),
    swap: (p) => (p == null ? "" : p >= 80 ? "lv-bad" : p >= 50 ? "lv-warn" : ""),
    disk: (p) => (p == null ? "" : p >= 95 ? "lv-bad" : p >= 90 ? "lv-warn" : ""),
    cputemp: (t) => (t == null ? "" : t >= 85 ? "lv-bad" : t >= 75 ? "lv-warn" : ""),
    gputemp: (t) => (t == null ? "" : t >= 85 ? "lv-bad" : t >= 78 ? "lv-warn" : ""),
  };

  // ---- formatting -----------------------------------------------------------------------------------
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  function bytes(b, dec) {
    if (b == null) return "–"; let i = 0; let x = b;
    while (Math.abs(x) >= 1000 && i < units.length - 1) { x /= 1000; i++; }
    return `${x.toFixed(dec ?? (x >= 100 ? 0 : x >= 10 ? 1 : 2))} ${units[i]}`;
  }
  // Memory, swap and GPU memory in binary units (128 GB of RAM reads as 128, as the system tools show it)
  function mem(b, dec) {
    if (b == null) return "–"; let i = 0; let x = b;
    while (Math.abs(x) >= 1024 && i < units.length - 1) { x /= 1024; i++; }
    return `${x.toFixed(dec ?? (x >= 100 ? 0 : x >= 10 ? 1 : 2))} ${units[i]}`;
  }
  const rate = (b) => (b == null ? "–" : bytes(b) + "/s");
  const fix = (v, d = 0, unit = "") => (v == null ? "–" : v.toFixed(d) + unit);
  // Times in the viewer's own time zone and clock style (12- or 24-hour, from the browser's language), with the zone's
  // short name ("7:37:41 PM EST"), so a page opened from another time zone never shows times in the wrong zone.
  const T = { hour: "numeric", minute: "2-digit", second: "2-digit", timeZoneName: "short" };
  const clock = (ts) => new Date(ts * 1000).toLocaleTimeString(undefined, T);
  const bareClock = (ts) => new Date(ts * 1000).toLocaleTimeString(undefined, { ...T, timeZoneName: undefined });   // tight spots
  const shortClock = (ts) => new Date(ts * 1000).toLocaleTimeString(undefined, { ...T, second: undefined });
  const dayClock = (ts) => new Date(ts * 1000).toLocaleString(undefined, { ...T, second: undefined, month: "short", day: "numeric" });
  function duration(s) {
    if (s == null) return "–";
    const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), mi = Math.floor((s % 3600) / 60);
    return d ? `${d} d ${h} h` : h ? `${h} h ${mi} min` : `${mi} min`;
  }
  const ago = (s) => (s == null ? "–" : s < 60 ? `${Math.round(s)} s ago` : s < 5400 ? `${Math.round(s / 60)} min ago` : s < 172800 ? `${(s / 3600).toFixed(1)} h ago` : `${Math.round(s / 86400)} days ago`);

  // ---- SVG line/area chart --------------------------------------------------------------------------
  // series: [{data, x?, color, fill?, dash?, opacity?}]. x: position of each point on 0..N-1 (default: its index).
  // A null value, or a gap of more than GAP_S between readings, breaks the line. max: number or "auto".
  function chart(series, { max = 100, h = 60, grid = true, cls = "" } = {}) {
    let mx = max;
    if (max === "auto") { mx = 0; for (const s of series) for (const v of s.data) if (v != null && v > mx) mx = v; mx = mx * 1.1 || 1; }
    const W = N - 1;
    const y = (v) => (h - (clamp(v, 0, mx) / mx) * (h - 2) - 1).toFixed(1);
    let out = `<svg class="mm-chart ${cls}" viewBox="0 0 ${W} ${h}" preserveAspectRatio="none" aria-hidden="true">`;
    if (grid) for (const f of [0.25, 0.5, 0.75]) out += `<line x1="0" x2="${W}" y1="${(h * f).toFixed(1)}" y2="${(h * f).toFixed(1)}" class="mm-grid"/>`;
    for (const s of series) {
      const segs = []; let cur = []; let px = null;
      s.data.forEach((v, i) => {
        const x = s.x ? s.x[i] : i;
        if (v == null || x == null || x < -1 || x > W + 1) { if (cur.length) segs.push(cur); cur = []; px = null; return; }
        if (px != null && x - px > GAP_S / STEP) { segs.push(cur); cur = []; }
        cur.push([x.toFixed(2), y(v)]); px = x;
      });
      if (cur.length) segs.push(cur);
      for (const seg of segs) {
        const d = seg.map(([xx, yy], k) => `${k ? "L" : "M"}${xx} ${yy}`).join("");
        if (s.fill) out += `<path d="${d}L${seg[seg.length - 1][0]} ${h}L${seg[0][0]} ${h}Z" fill="${s.color}" opacity="${s.fill}"/>`;
        out += `<path d="${d}" fill="none" stroke="${s.color}" stroke-width="${s.width || 1.5}" vector-effect="non-scaling-stroke"${s.dash ? ' stroke-dasharray="4 3"' : ""}${s.opacity != null ? ` opacity="${s.opacity}"` : ""}/>`;
      }
    }
    return out + "</svg>";
  }

  // Tab routing by #hash so a reload keeps the tab.
  function route() { const h = location.hash.slice(1); return MACHINES.some(([i]) => i === h) ? h : "overview"; }

  // The interval a machine reports running at: its now file's when that is live, else its full file's (a machine
  // without the loop collector pushes every 10 s); null when neither is live.
  function runningInterval(id) {
    const e = (nowReply ? nowReply.entries : []).find((x) => x && x.machine === id);
    if (e && e.state === "live" && num(e.running_s) != null) return num(e.running_s);
    const f = (lastReply ? lastReply.entries : []).find((x) => x && x.machine === id);
    return f && f.state === "live" && f.data ? num(f.data.interval_s) : null;
  }

  window.MM = {
    runningInterval, setWantProcs: (f) => { wantProcs = f; },
    refreshNow: () => pollNow().then(scheduleNow),   // after a settings change: fetch the now values and the new rates at once
    get machines() { return machines; }, get byId() { return byId; },
    hub: esc(CONFIG.hub, 40), hubText: String(CONFIG.hub).slice(0, 40), ids: MACHINES.map(([i]) => i), info: (id) => INFO[id] || { id, label: id, away_note: "", color: 0 },
    N, STEP, onTick: (f) => subs.push(f), start: () => { poll().then(() => { schedule(); return pollNow(); }).then(scheduleNow); }, now, get builtNow() { return builtNow ?? now(); },
    reply: () => { const r = lastReply && newest(); return { ok: failedSince == null && lastReply != null, failedSince, failure, at: r && r.at, serverNow: r && r.serverNow }; },
    status, lv, pct, swapPcts, bytes, mem, rate, fix, clock, bareClock, shortClock, dayClock, duration, ago, chart, last, esc, route,
  };
})();
