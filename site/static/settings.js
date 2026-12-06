// Settings button and modal:
// a gear in the Overview card's top right corner, and a modal with a slider for the default update interval and, per
// machine, an "Own interval" tick box with its own slider. Changes apply as they are made (no Save button): each one is
// sent to the page server (PUT /api/settings), which stores it on the hub for every browser; each machine picks up its
// interval on its next push. Each row says what the machine reports running at. Each change is sent on its own
// (PATCH {"default": s} or {"machine": id, "s": s or null}) and merged on the server, so a browser that opened the modal
// earlier never undoes another browser's change to a different machine; "Reset all" replaces everything (PUT).
(() => {
  const MIN = 1, MAX = 60, DEF0 = 10, PRESETS = [1, 2, 5, 10, 30, 60];
  let S = null;            // the stored settings {default, machines: {id: s}}, as the server last returned them
  let loadErr = null;      // why the settings could not be read, or null
  let saveErr = null;      // why the last change was not saved, or null
  const clamp = (v) => Math.min(MAX, Math.max(MIN, Math.round(v)));
  const fmt = (s) => `${s} s`;
  const eff = (id) => (S.machines[id] ?? S.default);
  // the slider runs 1-60 s on a square-root scale, so 1, 2 and 5 s are not crowded into the first few pixels
  const toPos = (s) => Math.round(((Math.sqrt(s) - 1) / (Math.sqrt(MAX) - 1)) * 1000);
  const fromPos = (p) => clamp((1 + (p / 1000) * (Math.sqrt(MAX) - 1)) ** 2);

  function clean(d) {
    const ok = (v) => Number.isInteger(v) && v >= MIN && v <= MAX;
    if (!d || typeof d !== "object" || !ok(d.default)) throw new Error("the page server sent settings this page can't read");
    const machines = {};
    for (const [id, v] of Object.entries(d.machines || {})) if (ok(v)) machines[id] = v;
    return { default: d.default, machines };
  }
  async function call(method, body) {
    const ac = new AbortController(), kill = setTimeout(() => ac.abort(), 8000);
    try {
      const r = await fetch("api/settings", { method, cache: "no-store", signal: ac.signal,
        headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined });
      const text = await r.text();
      if (!r.ok) { let why = text.trim(); try { why = JSON.parse(text).error || why; } catch {} throw new Error(`the page server refused it (HTTP ${r.status}${why ? ": " + String(why).slice(0, 160) : ""})`); }
      return clean(JSON.parse(text));
    } catch (e) {
      throw new Error(e.name === "AbortError" ? "the page server did not answer" : e.message.startsWith("the page server") ? e.message : "the page server could not be reached");
    } finally { clearTimeout(kill); }
  }
  async function load() {
    lastRead = Date.now();
    // a change being sent wins over a read
    try { const d = await call("GET"); if (!inflight) { S = stored = d; } loadErr = null; } catch (e) { loadErr = e.message; }
    draw();
  }
  // Changes are sent one after another and shown at once. The server's reply to the last change made replaces what is
  // shown; a refused change is reported, and once nothing more is waiting the stored settings are shown again.
  let saving = Promise.resolve(), seq = 0, stored = null, inflight = 0;
  function local(c) {
    if (c.machines) return { default: c.default, machines: { ...c.machines } };
    const t = { default: S.default, machines: { ...S.machines } };
    if ("default" in c) t.default = c.default; else if (c.s == null) delete t.machines[c.machine]; else t.machines[c.machine] = c.s;
    return t;
  }
  function save(c) {
    if (stored == null) stored = S;
    const mine = ++seq; inflight++;
    S = local(c); saveErr = null; draw();
    saving = saving.then(async () => {
      let ok = false;
      try { stored = await call(c.machines ? "PUT" : "PATCH", c); ok = true; } catch (e) { saveErr = e.message; }
      inflight--;
      if (mine === seq) { S = stored; draw(); if (ok && !saveErr) flash(); MM.refreshNow?.(); }
    });
  }

  // ---- the button: over the Overview card's top right corner. The card is redrawn on every refresh, so the button
  // lives in the bar, outside the card, and is placed over it.
  const gear = `<svg viewBox="0 0 24 24" width="17" height="17" aria-hidden="true"><path fill="currentColor" d="M19.4 13a7.5 7.5 0 0 0 0-2l2.1-1.6-2-3.5-2.5 1a7.6 7.6 0 0 0-1.7-1L15 3.3h-4l-.4 2.6a7.6 7.6 0 0 0-1.7 1l-2.5-1-2 3.5L6.6 11a7.5 7.5 0 0 0 0 2l-2.1 1.6 2 3.5 2.5-1a7.6 7.6 0 0 0 1.7 1l.4 2.6h4l.4-2.6a7.6 7.6 0 0 0 1.7-1l2.5 1 2-3.5zM13 15.5a3.5 3.5 0 1 1 0-7 3.5 3.5 0 0 1 0 7z" transform="translate(-1 0)"/></svg>`;
  const bar = document.querySelector(".bar-top"), tabsEl = document.getElementById("tabs");
  const btn = document.createElement("button");
  btn.className = "setbtn"; btn.type = "button"; btn.title = "Settings"; btn.setAttribute("aria-haspopup", "dialog");
  btn.innerHTML = gear + `<span class="vh">Settings</span>`;
  bar.append(btn);
  function place() {
    const ov = tabsEl.querySelector(".tab.ov");
    if (!ov) { btn.hidden = true; return; }
    const b = bar.getBoundingClientRect(), o = ov.getBoundingClientRect();
    btn.hidden = false;
    btn.style.left = o.right - b.left - 34 + "px";
    btn.style.top = o.top - b.top + 5 + "px";
  }
  new MutationObserver(place).observe(tabsEl, { childList: true });
  new ResizeObserver(place).observe(tabsEl);
  place();

  // ---- the modal ----
  const dlg = document.createElement("dialog");
  dlg.className = "setdlg";
  dlg.setAttribute("aria-labelledby", "setttl");
  document.body.append(dlg);
  let flashT = 0;
  function flash() { const f = dlg.querySelector(".saved"); if (!f) return; f.textContent = "Saved"; f.classList.add("on"); clearTimeout(flashT); flashT = setTimeout(() => f.classList.remove("on"), 1400); }

  function status(id) {
    const m = MM.byId[id];
    const want = eff(id), run = MM.runningInterval ? MM.runningInterval(id) : null;
    if (!m || m.state !== "live") return `<span class="st lv-bad">not reporting; the change takes effect when it reports again</span>`;
    if (run == null) return `<span class="st">running at: not reported</span>`;
    if (run === want) return `<span class="st">running at ${fmt(run)}</span>`;
    return `<span class="st wait">running at ${fmt(run)}; switches at its next push</span>`;
  }
  const slider = (name, val, dis) => `<span class="sld ${dis ? "dis" : ""}"><input type="range" min="0" max="1000" value="${toPos(val)}" aria-label="${name}" aria-valuetext="${fmt(val)}" ${dis ? "disabled" : ""}><span class="ticks" aria-hidden="true">${PRESETS.map((p) => `<i style="left:${toPos(p) / 10}%">${p}</i>`).join("")}</span></span><b class="num sv">${fmt(val)}</b>`;

  function body() {
    let h = `<div class="dh"><h2 id="setttl">Settings</h2><span class="saved" aria-live="polite"></span><button type="button" class="x" aria-label="Close">✕</button></div><section class="grp"><h3>Update interval</h3>`;
    h += `<p class="lead">How often each machine reads its values and sends them here, and how often this page shows them. Changes apply as you make them, to every browser. 1 s to 60 s. The plots keep 10 s points; their right end moves at the interval.</p>`;
    if (loadErr) return h + `<p class="err lv-bad">Settings could not be read: ${MM.esc(loadErr)}.</p><div class="foot"><button type="button" class="retry">Try again</button></div></section>`;
    if (!S) return h + `<p class="lead">Loading…</p></section>`;
    if (saveErr) h += `<p class="err lv-bad" role="alert">Not saved: ${MM.esc(saveErr)}. The settings shown are the stored ones.</p>`;
    h += `<div class="defrow"><span class="lbl">Default for all machines</span><span class="sw" data-id="__def">${slider("Default interval", S.default, false)}</span></div>`;
    h += `<div class="mrows">` + MM.machines.map((m) => {
      const own = S.machines[m.id] != null;
      return `<div class="mrow" data-id="${MM.esc(m.id)}"><span class="lbl">${m.label}</span><label class="own"><input type="checkbox" ${own ? "checked" : ""}> Own interval</label><span class="sw">${slider(m.label + " interval", eff(m.id), !own)}</span>${status(m.id)}</div>`;
    }).join("") + `</div>`;
    return h + `<div class="foot"><button type="button" class="reset">Reset all to ${fmt(DEF0)}</button></div></section>`;
  }
  // The modal is rebuilt only when what it shows changes shape (loading, an error, the rows); otherwise the controls are
  // updated in place, so keyboard focus, a click in progress and a slider being dragged are never disturbed.
  let shape = null;
  function draw() {
    if (!dlg.open) return;
    const now = loadErr ? "load-error" : !S ? "loading" : "rows|" + (saveErr || "") + "|" + MM.machines.map((m) => m.id).join(",");
    if (now !== shape) {
      const kind = (e) => (e.tagName === "BUTTON" ? "b:" + e.className : "i:" + e.type);
      const a = document.activeElement, focused = a && dlg.contains(a) ? (a.closest("[data-id]")?.dataset.id ?? "") + "|" + kind(a) : null;
      dlg.innerHTML = body(); shape = now;
      if (focused) {
        const [rid, ...rest] = focused.split("|"), k = rest.join("|"), row = rid ? dlg.querySelector(`[data-id="${CSS.escape(rid)}"]`) : dlg;
        (row && [...row.querySelectorAll("button,input")].find((e) => kind(e) === k) || dlg.querySelector(".x"))?.focus();
      }
      return;
    }
    if (!S) return;
    const setSlider = (sw, val, dis) => {
      const r = sw.querySelector("input[type=range]");
      if (!(dragging && r === document.activeElement)) { r.value = toPos(val); r.setAttribute("aria-valuetext", fmt(val)); sw.querySelector(".sv").textContent = fmt(val); }
      r.disabled = dis; sw.querySelector(".sld").classList.toggle("dis", dis);
    };
    setSlider(dlg.querySelector('.defrow .sw'), S.default, false);
    for (const row of dlg.querySelectorAll(".mrow")) {
      const id = row.dataset.id, own = S.machines[id] != null;
      row.querySelector(".own input").checked = own;
      setSlider(row.querySelector(".sw"), eff(id), !own);
      const st = row.querySelector(".st"), html = status(id);
      if (st.outerHTML !== html) st.outerHTML = html;
    }
  }
  let dragging = false;
  dlg.addEventListener("pointerdown", (e) => { if (e.target.type === "range") dragging = true; });
  addEventListener("pointerup", () => { dragging = false; });
  addEventListener("pointercancel", () => { dragging = false; });

  const idOf = (t) => t.closest("[data-id]")?.dataset.id;
  dlg.addEventListener("click", (e) => {
    if (e.target === dlg) return dlg.close();          // a click on the backdrop closes it
    const t = e.target.closest("button"); if (!t) return;
    if (t.classList.contains("x")) return dlg.close();
    if (t.classList.contains("retry")) { loadErr = null; draw(); return load(); }
    if (t.classList.contains("reset") && S) save({ default: DEF0, machines: {} });
  });
  dlg.addEventListener("input", (e) => {
    const t = e.target;
    if (t.type === "range") { const v = fromPos(+t.value); t.setAttribute("aria-valuetext", fmt(v)); t.closest(".sw").querySelector(".sv").textContent = fmt(v); }
  });
  dlg.addEventListener("change", (e) => {
    const t = e.target, id = idOf(t);
    if (!S || !id) return;
    if (t.type === "range") save(id === "__def" ? { default: fromPos(+t.value) } : { machine: id, s: fromPos(+t.value) });
    if (t.type === "checkbox") save({ machine: id, s: t.checked ? eff(id) : null });
  });
  // keys step whole seconds (the slider's own step is 1/1000 of its square-root scale): arrows ±1 s, Page Up/Down ±5 s,
  // Home/End 1 s/60 s
  dlg.addEventListener("keydown", (e) => {
    const t = e.target, id = idOf(t);
    if (t.type !== "range" || t.disabled || !S || !id) return;
    const cur = id === "__def" ? S.default : eff(id);
    const v = { ArrowLeft: cur - 1, ArrowDown: cur - 1, ArrowRight: cur + 1, ArrowUp: cur + 1, PageDown: cur - 5, PageUp: cur + 5, Home: MIN, End: MAX }[e.key];
    if (v == null) return;
    e.preventDefault();
    if (clamp(v) !== cur) save(id === "__def" ? { default: clamp(v) } : { machine: id, s: clamp(v) });
  });
  btn.addEventListener("click", () => { saveErr = null; shape = null; dlg.showModal(); draw(); dlg.querySelector(".x").focus(); load(); });
  dlg.addEventListener("close", () => btn.focus());
  // While the modal is open the stored settings are read again every few seconds (never while a change is being sent),
  // so a change made in another browser shows here and a change made here starts from it.
  let lastRead = 0;
  MM.onTick(() => {
    if (dlg.open && !inflight && !loadErr && Date.now() - lastRead > 4000) { lastRead = Date.now(); load(); } else draw();
  });                             // keep each row's "running at" current while the modal is open
})();
