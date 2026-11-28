// Kadem live dashboard (#149): the live model. Reads the relay's WS /ws/monitor (contract 4.4 v2 + 4.5), read-only.
// Data source: ?ws=<url> overrides; otherwise the page's own origin, so the relay's /dashboard needs nothing.
// Pure parts (directionView, kademFit, Model.push) take plain objects.
"use strict";

const KADEM = (() => {
  const params = new URLSearchParams(location.search);
  const WS_URL = params.get("ws")
    || (location.protocol === "https:" ? "wss:" : "ws:") + "//" + location.host + "/ws/monitor";
  const API_BASE = WS_URL.replace(/^ws/, "http").replace(/\/ws\/monitor.*$/, "");

  const DIRS = [
    { dir: "a-b", peer: "gw-a", name: "A → B" },
    { dir: "b-a", peer: "gw-b", name: "B → A" },
  ];
  const TIER = {
    1: { name: "Normal ses", codec: "Opus 16/6 kbps" },
    2: { name: "Yapay zekâ codec'i", codec: "Mimi 1,1 kbps" },
    3: { name: "Anlam paketi", codec: "Metin ~0,1 kbps" },
  };
  const HISTORY_MS = 60_000;
  const AVG_MS = 10_000; // tier 3 sends about one packet per 10 s: its drawn rate is the last 10 s average, not the 2 s window
  // The verdict reads the relay's data only (#149 fix): a call that leaves the relay's data and comes back with the
  // same call id is a break; a new call id is a new call; the panel's own stream going quiet is neither.
  const STALE_MS = 3_000; // no monitor message this long: the stream is stale (the panel's link, not the call)
  const END_MS = 3_000; // the relay showed no call this long, watched without a stream gap: the call is over

  // ---------------------------------------------------------------- formatting (tr-TR)
  const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);
  const fmt = (v, d) => v.toLocaleString("tr-TR", { minimumFractionDigits: d, maximumFractionDigits: d });
  function kbps(v) {
    if (v === null || v === undefined) return "—";
    return fmt(v, v >= 10 ? 0 : v >= 1 ? 1 : 2);
  }
  const pad = (n) => String(n).padStart(2, "0");
  function clock(ms) {
    const s = Math.max(0, Math.floor(ms / 1000));
    const h = Math.floor(s / 3600);
    return (h ? h + ":" + pad(Math.floor(s / 60) % 60) : pad(Math.floor(s / 60))) + ":" + pad(s % 60);
  }
  // Turkish dative after a number word: kademe 1'e, 2'ye, 3'e
  const tierDative = (t) => "kademe " + t + ({ 1: "'e", 2: "'ye", 3: "'e" }[t] || "");

  // ---------------------------------------------------------------- pure: one message -> one direction
  function directionView(stats, d) {
    const link = stats && stats.links ? stats.links[d.dir] : undefined;
    if (!link) return { state: "nolink" };
    const win = link.window || {};
    const peer = stats.peers && stats.peers[d.peer];
    const legs = peer && Array.isArray(peer.legs) ? peer.legs : [];
    const leg = legs.find((l) => l && l.dir === d.dir && l.role !== "rx") || null;
    let tier = leg ? num(leg.tier) : null;
    if (tier === null) {
      const call = Object.values(link.calls || {})[0];
      tier = call ? num(call.tier) : null;
    }
    const active = tier !== null && (Object.keys(link.calls || {}).length > 0 || (win.frames || 0) > 0 || leg !== null);
    return {
      state: active ? "live" : "idle",
      tier: active ? tier : null,
      linkKbps: num(link.link_kbps),
      txKbps: active ? num(win.tx_kbps) : null,
      payload: active ? num(win.payload_bytes_last) : null,
      delay: active ? num(win.delay_ms_p50) : null,
      loss: active ? num(win.loss_pct) : null,
      fits: link.fits || null,
    };
  }

  // Call ids the relay and the gateways report for the dashboard's two directions (contract 4.4 calls, 4.5 legs).
  function callIds(stats) {
    const ids = new Set();
    for (const d of DIRS) {
      const link = stats && stats.links ? stats.links[d.dir] : undefined;
      if (link && link.calls) Object.keys(link.calls).forEach((k) => ids.add(k));
      const peer = stats && stats.peers ? stats.peers[d.peer] : undefined;
      const legs = peer && Array.isArray(peer.legs) ? peer.legs : [];
      legs.forEach((l) => { if (l && l.dir === d.dir && l.call_id) ids.add(String(l.call_id)); });
    }
    return ids;
  }

  // Kadem's count: the best tier the link admits (admission 0.9 × link ≥ rate), one number, "~" when estimated.
  function kademFit(view) {
    const f = view && view.fits;
    if (!f || view.linkKbps === null) return null;
    const t = 0.9 * view.linkKbps >= 6 ? 1 : 0.9 * view.linkKbps >= 1.1 ? 2 : 3;
    const n = num(f[String(t)]);
    return n === null ? null : { tier: t, n, estimate: t === 3 };
  }

  // ---------------------------------------------------------------- stateful: history, averages, events, call clock
  class Model {
    constructor(now = Date.now()) {
      this.dirs = DIRS.map((d) => ({ d, view: { state: "connecting" }, hist: [], lastTier: null, lastLink: null }));
      this.created = now;
      this.lastMsg = null;
      this.conn = "connecting"; // connecting | live | waiting | lost
      this.epoch = 0; // +1 on every new call, so the screen can drop per-call state too
      this.#reset();
    }
    #reset() {
      this.dirs.forEach((c) => { c.hist = []; c.lastTier = null; c.lastLink = null; });
      this.events = []; // newest first: {t, dir, text}
      this.callStart = null;
      this.callEnd = null; // set when the relay shows no call for END_MS; the clock stops there
      this.breaks = 0;
      this.lastLive = null;
      this.quietFrom = null; // first message without a call, in an unbroken stream
      this.ids = new Set();
    }
    push(stats, now) {
      const gap = this.lastMsg !== null && now - this.lastMsg > STALE_MS;
      this.lastMsg = now;
      if (gap) this.quietFrom = null; // what the relay showed while the stream was away is unknown
      const views = this.dirs.map((c) => directionView(stats, c.d));
      const anyLive = views.some((v) => v.state === "live");
      if (anyLive) {
        const ids = callIds(stats), overlap = [...ids].some((k) => this.ids.has(k));
        const ended = this.callEnd !== null;
        const isNew = this.callStart === null || (ids.size ? !overlap && (this.ids.size > 0 || ended) : ended);
        if (isNew) { this.#reset(); this.epoch += 1; this.callStart = now; }
        else if (ended) {
          // the same call is back: a break only if the relay was watched without it for END_MS
          if (this.quietFrom !== null && now - this.quietFrom >= END_MS) this.breaks += 1;
          this.callEnd = null;
        }
        ids.forEach((k) => this.ids.add(k));
        this.lastLive = now;
        this.quietFrom = null;
      } else if (this.callStart !== null) {
        if (this.quietFrom === null) this.quietFrom = now;
        if (this.callEnd === null && (now - this.quietFrom >= END_MS || gap)) this.callEnd = this.lastLive;
      }
      this.dirs.forEach((c, i) => {
        const v = views[i];
        c.view = v;
        if (v.state !== "live") return;
        c.hist.push({ t: now, link: v.linkKbps, tx: v.txKbps, tier: v.tier, payload: v.payload, delay: v.delay, loss: v.loss });
        while (c.hist.length && now - c.hist[0].t > HISTORY_MS) c.hist.shift();
        // drawn rate: tier 3 is the 10 s average of its own samples, other tiers the 2 s window as is
        const h = c.hist[c.hist.length - 1];
        if (v.tier === 3) {
          // first 10 s on tier 3: no average yet, so nothing is drawn rather than a misleading curve
          const w = c.hist.filter((x) => x.tier === 3 && now - x.t <= AVG_MS);
          h.txs = now - w[0].t < AVG_MS - 500 ? null : w.reduce((a, x) => a + (x.tx || 0), 0) / w.length;
        } else h.txs = v.txKbps;
        this.#events(c, v, now);
      });
      this.conn = anyLive ? "live" : "waiting";
    }
    // no message for STALE_MS (or none yet): the screen must not look live
    stale(now) { return now - (this.lastMsg ?? this.created) > STALE_MS; }
    ended() { return this.callEnd !== null; }
    #events(c, v, now) {
      const name = c.d.name;
      if (c.lastLink !== null && v.linkKbps !== null && Math.abs(Math.log(v.linkKbps / c.lastLink)) > 0.1) {
        const verb = v.linkKbps < c.lastLink ? "düştü" : "çıktı";
        this.events.unshift({ t: now, dir: name, text: `hat ${kbps(v.linkKbps)} kbps'e ${verb}`, tierDone: false, link: v.linkKbps, tier: v.tier });
      }
      if (c.lastTier !== null && v.tier !== c.lastTier) {
        const step = `${tierDative(v.tier)} geçti`;
        // attach to this direction's link event of the last 5 s, as one sentence
        const recent = this.events.find((e) => e.dir === name && !e.tierDone && now - e.t < 5000);
        if (recent) { recent.text += ", " + step; recent.tierDone = true; recent.tier = v.tier; }
        else this.events.unshift({ t: now, dir: name, text: step, tierDone: true, link: null, tier: v.tier });
      }
      if (v.linkKbps !== null) c.lastLink = v.linkKbps;
      c.lastTier = v.tier;
      this.events.length = Math.min(this.events.length, 12);
    }
    // the call clock: stops when the call ends, holds at the last message while the stream is stale
    callMs(now) {
      if (this.callStart === null) return null;
      if (this.callEnd !== null) return this.callEnd - this.callStart;
      return (this.stale(now) ? this.lastMsg : now) - this.callStart;
    }
  }

  // ---------------------------------------------------------------- transport
  function connect(model, onUpdate) {
    let ws, retry = 0;
    const open = () => {
      ws = new WebSocket(WS_URL);
      ws.onopen = () => { retry = 0; };
      ws.onmessage = (e) => {
        try { model.push(JSON.parse(e.data), Date.now()); } catch { return; }
        onUpdate();
      };
      ws.onclose = () => {
        model.conn = model.lastMsg === null ? "connecting" : "lost";
        onUpdate();
        setTimeout(open, Math.min(5000, 500 * 2 ** retry++));
      };
    };
    open();
  }

  async function putLink(dir, body) {
    const r = await fetch(API_BASE + "/api/links/" + encodeURIComponent(dir), {
      method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
    });
    if (!r.ok) throw new Error("PUT " + r.status);
    return r.json();
  }

  return { DIRS, TIER, API_BASE, STALE_MS, END_MS, Model, connect, putLink, kbps, clock, kademFit, directionView, callIds, params };
})();

// Small shared helpers for the screen and the drawer.
const UI = (() => {
  const $ = (s, r = document) => r.querySelector(s);
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  function status(el, model) {
    const text = {
      connecting: "Ölçüm akışına bağlanıyor",
      waiting: "Bağlı, görüşme bekleniyor",
      live: "Canlı ölçüm",
      lost: "Ölçüm akışı koptu, yeniden bağlanıyor",
    }[model.conn];
    el.dataset.s = model.conn;
    if (model.conn !== "connecting" && model.conn !== "lost" && model.stale(Date.now())) {
      el.dataset.s = "lost";
      el.innerHTML = "<i></i>Ölçüm akışı durdu";
      return;
    }
    el.innerHTML = `<i></i>${text}`;
  }

  // Capacity of one link: legacy counts as is, Kadem one number at the tier the link admits.
  function capacity(v) {
    if (!v || !v.fits || v.linkKbps == null) return null;
    const kf = KADEM.kademFit(v);
    return kf && { link: v.linkKbps, g711: v.fits.g711, amr: v.fits.amr, kadem: kf };
  }
  // The capacity strip reads one link: the narrowest one (the bottleneck), so the number is the honest lower bound.
  function narrowest(model) {
    let best = null;
    model.dirs.forEach((c) => {
      const v = c.view;
      if (v.linkKbps == null || !v.fits) return;
      if (!best || v.linkKbps < best.v.linkKbps) best = { v, name: c.d.name };
    });
    return best;
  }

  return { $, esc, status, capacity, narrowest };
})();
