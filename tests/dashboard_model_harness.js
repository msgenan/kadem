// Test harness for tests/test_dashboard_model.py: loads web/relay/dashboard-model.js as the page does (one
// global KADEM), runs a list of steps (pushes of monitor messages, reads) and prints what the screen reads.
"use strict";
const vm = require("vm");
const fs = require("fs");
const [modelPath, stepsJson] = process.argv.slice(2);
const ctx = { location: { search: "", protocol: "http:", host: "127.0.0.1:8810" }, URLSearchParams, console };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(modelPath, "utf8") + "\n;globalThis.KADEM = KADEM;", ctx);
const K = ctx.KADEM;
const stats = (ids, tier = 1) => {
  const links = {}, peers = {};
  for (const [dir, peer] of [["a-b", "gw-a"], ["b-a", "gw-b"]]) {
    const calls = {};
    ids.forEach((id) => { calls[id] = { tier }; });
    links[dir] = { link_kbps: 64, calls, window: { frames: ids.length ? 25 : 0, tx_kbps: ids.length ? 16 : 0 },
      fits: { g711: 0, amr: 4, "1": 9, "2": 52, "3": 523 } };
    peers[peer] = { type: "metrics", legs: [] };
  }
  return { links, peers };
};
const m = new K.Model(0);
const out = [];
for (const s of JSON.parse(stepsJson)) {
  if (s.push) for (let t = s.push.from; t <= s.push.to; t += 500) m.push(stats(s.push.ids, s.push.tier), t);
  if (s.read !== undefined) out.push({ at: s.read, callMs: m.callMs(s.read), breaks: m.breaks, ended: m.ended(),
    stale: m.stale(s.read), epoch: m.epoch, events: m.events.length });
}
console.log(JSON.stringify(out));
