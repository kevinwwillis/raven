// Runs site/static/common.js in node with a fake browser and a fake page server, then prints what the page would draw.
// Driven by test_common_js.py: argv[2] is a JSON file {machines: <api/machines reply>, now: <api/now reply>}.
const fs = require("fs"), vm = require("vm"), path = require("path");
const replies = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const delays = [];
const ctx = {
  window: {}, location: { hash: "" }, console,
  document: { hidden: false, addEventListener() {} },
  AbortController, Date, Math, JSON, Object, Array, Number, String, Set, Map, Error, Promise,
  setTimeout: (f, ms) => { delays.push(ms); return delays.length; }, clearTimeout() {},
  fetch: async (p) => ({ ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(replies[p === "api/now" ? "now" : "machines"])) }),
};
ctx.window.RAVEN_CONFIG = replies.config;   // what the page server serves as config.js
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "static", "common.js"), "utf8"), ctx);
const MM = ctx.window.MM;
MM.start();
setImmediate(async () => {
  for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r));
  const out = {};
  for (const m of MM.machines) {
    if (!m.hasData) { out[m.id] = { state: m.state }; continue; }
    out[m.id] = { state: m.state, liveEdge: m.liveEdge, cpu: m.cpu, memUsed: m.memUsed, uptime: m.uptime_s, xLen: m.x.length,
      cpuHist: m.cpuHist, memHist: m.memHist, thread0: (m.threadHist[0] || {}).data, gpuUtil: m.gpus.map((g) => g.utilHist),
      gpuNow: m.gpus.map((g) => g.util), rxHist: m.rxHist, diskB: m.disks.map((d) => d.b_hist), diskBusy: m.disks.map((d) => d.busy),
      lastX: m.x[m.x.length - 1] };
  }
  console.log(JSON.stringify({ machines: out, delays }));
  process.exit(0);
});
