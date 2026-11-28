// Kadem live dashboard (G9): reads the relay's WS /ws/monitor (contract 4.4 v2 + 4.5) and shows both directions.
// Data source: ?ws=<url> overrides; otherwise the page's own origin, so the relay's /dashboard needs nothing.
"use strict";

const WS_URL = new URLSearchParams(location.search).get("ws")
  || (location.protocol === "https:" ? "wss:" : "ws:") + "//" + location.host + "/ws/monitor";
const DEBUG = new URLSearchParams(location.search).has("debug");
const API_BASE = WS_URL.replace(/^ws/, "http").replace(/\/ws\/monitor.*$/, "");

// Contract 4.5: the A->B column pairs peers.gw-a legs[dir="a-b"] with links.a-b.
const DIRS = [
  { dir: "a-b", peer: "gw-a", name: "A → B", peers: "gw-a → gw-b" },
  { dir: "b-a", peer: "gw-b", name: "B → A", peers: "gw-b → gw-a" },
];
const TIER_NAME = { 1: "Normal ses", 2: "Yapay zekâ codec'i", 3: "Anlam paketi" };
const VERDICT = { good: "Hat iyi", ok: "Hat orta", bad: "Hat kötü", unknown: "Hat ölçülüyor" };
const SLOTS_MAX = 18; // call slots drawn per row; more are written as "+N"
const HISTORY_MS = 60_000;
// Chart y axis: log kbps. Tier bands follow admission (0.9 × link ≥ tier rate).
const Y_MIN = 0.2, Y_MAX = 80, T1_FLOOR = 6 / 0.9, T2_FLOOR = 1.1 / 0.9;
const SLIDER_MIN = 0.2, SLIDER_MAX = 128;
// Network presets, like DevTools throttling but on the relay link (PUT /api/links/{dir}, contract 4.4).
// Normal keeps the relay's default 20 ms latency, as scripts/stage_link.py does. Kopuk: link_kbps must stay
// above 0, so it is the smallest rate with 100 % loss.
const PRESETS = [
  { id: "normal", name: "Normal hat", link_kbps: 64, latency_ms: 20, loss_pct: 0 },
  { id: "yogun", name: "Yoğun", link_kbps: 8, latency_ms: 150, loss_pct: 1 },
  { id: "daralmis", name: "Daralmış", link_kbps: 1.5, latency_ms: 300, loss_pct: 2 },
  { id: "afet", name: "Afet", link_kbps: 0.4, latency_ms: 600, loss_pct: 5 },
  { id: "kopuk", name: "Kopuk", link_kbps: 0.01, latency_ms: 600, loss_pct: 100 },
];
// Tier a link admits on its own (admission: 0.9 × link ≥ tier rate), the same rule as the relay.
function expectedTier(p) {
  if (p.loss_pct >= 100) return null;
  return 0.9 * p.link_kbps >= 6 ? 1 : 0.9 * p.link_kbps >= 1.1 ? 2 : 3;
}
function presetHint(p) {
  const t = expectedTier(p);
  return t === null ? "hiçbir şey geçmez" : `kademe ${t} beklenir`;
}

const ICONS = { // Lucide (ISC), inlined so the page runs offline
  loader: '<path d="M21 12a9 9 0 1 1-6.219-8.56"/>',
  unplug: '<path d="m19 5 3-3"/><path d="m2 22 3-3"/><path d="M6.3 20.3a2.4 2.4 0 0 0 3.4 0L12 18l-6-6-2.3 2.3a2.4 2.4 0 0 0 0 3.4Z"/><path d="M7.5 13.5 10 11"/><path d="M10.5 16.5 13 14"/><path d="m12 6 6 6 2.3-2.3a2.4 2.4 0 0 0 0-3.4l-2.6-2.6a2.4 2.4 0 0 0-3.4 0Z"/>',
  "phone-off": '<path d="M10.68 13.31a16 16 0 0 0 3.41 2.6l1.27-1.27a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 2.81.7 2 2 0 0 1 1.72 2v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.42 19.42 0 0 1-3.33-2.67m-2.67-3.34a19.79 19.79 0 0 1-3.07-8.63A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72 12.84 12.84 0 0 0 .7 2.81 2 2 0 0 1-.45 2.11L8.09 9.91"/><line x1="22" x2="2" y1="2" y2="22"/>',
  signal: '<path d="M2 20h.01"/><path d="M7 20v-4"/><path d="M12 20v-8"/><path d="M17 20V8"/><path d="M22 4v16"/>',
};
function icon(name, size = 20, cls = "ic") {
  return `<svg class="${cls}" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name] || ""}</svg>`;
}

// ------------------------------------------------------------------ pure: message -> view of one direction
const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);
function fmt(v, digits) {
  return v.toLocaleString("tr-TR", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}
function fmtKbps(v) {
  if (v === null) return "—";
  return fmt(v, v >= 10 ? 0 : v >= 1 ? 1 : 2);
}

function directionView(stats, d) {
  const link = stats && stats.links ? stats.links[d.dir] : undefined;
  if (!link) return { state: "nolink" };
  const win = link.window || {};
  const legs = (stats.peers && stats.peers[d.peer] && Array.isArray(stats.peers[d.peer].legs)) ? stats.peers[d.peer].legs : [];
  const leg = legs.find((l) => l && l.dir === d.dir && l.role !== "rx") || null;
  // tier: the sender's own report first, then the relay's call table, then the busiest tier in the window
  let tier = leg ? num(leg.tier) : null;
  if (tier === null) {
    const call = Object.values(link.calls || {})[0];
    tier = call ? num(call.tier) : null;
  }
  if (tier === null && win.by_tier) {
    const busiest = Object.entries(win.by_tier).sort((a, b) => (b[1].frames || 0) - (a[1].frames || 0))[0];
    tier = busiest ? Number(busiest[0]) : null;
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
    verdict: leg && leg.verdict ? leg.verdict : null,
    auto: leg ? leg.auto !== false : null,
    fits: link.fits || null,
  };
}

// ------------------------------------------------------------------ dom
const $ = (id) => document.getElementById(id);
const cols = DIRS.map((d) => {
  const node = $("dir-tpl").content.firstElementChild.cloneNode(true);
  const id = "dir-" + d.dir;
  node.querySelector(".dir-name").id = id;
  node.setAttribute("aria-labelledby", id);
  node.querySelector(".dir-name").textContent = d.name;
  node.querySelector(".dir-peers").textContent = d.peers;
  $("dirs").appendChild(node);
  const q = (s) => node.querySelector(s);
  const col = { d, node, q, history: [], lastTier: null, dragging: false, view: { state: "connecting" } };
  const range = q(".ctl-range");
  const label = q(".ctl-label");
  range.id = "range-" + d.dir;
  label.htmlFor = range.id;
  range.setAttribute("aria-label", d.name + " hat bandı");
  range.addEventListener("input", () => {
    col.dragging = true;
    const t = fmtKbps(fromSlider(range.value)) + " kbps";
    q(".ctl-val").textContent = t;
    range.setAttribute("aria-valuetext", t);
  });
  range.addEventListener("change", () => {
    col.dragging = false;
    selectPreset(col, null); // a hand-set rate is no preset any more
    putLink(d.dir, { link_kbps: fromSlider(range.value) });
  });
  const group = q(".presets");
  group.setAttribute("aria-label", d.name + " için hazır hat ayarları");
  for (const p of PRESETS) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "preset";
    b.dataset.id = p.id;
    b.setAttribute("aria-pressed", "false");
    b.innerHTML = `<span class="pn">${p.name}</span><span class="ph">${presetHint(p)}</span>`;
    b.title = `${fmtKbps(p.link_kbps)} kbps, ${p.latency_ms} ms, %${p.loss_pct} kayıp`;
    b.addEventListener("click", () => {
      selectPreset(col, p.id);
      const { link_kbps, latency_ms, loss_pct } = p;
      putLink(d.dir, { link_kbps, latency_ms, loss_pct });
    });
    group.appendChild(b);
  }
  return col;
});

const toSlider = (k) => Math.round(1000 * Math.log(k / SLIDER_MIN) / Math.log(SLIDER_MAX / SLIDER_MIN));
function fromSlider(v) {
  const k = SLIDER_MIN * Math.pow(SLIDER_MAX / SLIDER_MIN, v / 1000);
  return k >= 10 ? Math.round(k) : Math.round(k * 10) / 10;
}
function selectPreset(col, id) {
  col.preset = id;
  col.q(".presets").querySelectorAll(".preset").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.id === id)));
}

async function putLink(dir, fields) {
  try {
    const r = await fetch(`${API_BASE}/api/links/${encodeURIComponent(dir)}`, {
      method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(fields),
    });
    if (!r.ok) throw new Error(String(r.status));
  } catch (e) {
    showBanner("alert", `Hat ayarı gönderilemedi (${dir}). Aktarıcıya ulaşılamıyor.`);
  }
}

function setFig(col, key, value, unit, cls = "") {
  const el = col.q(`[data-f="${key}"]`);
  el.innerHTML = value === "—" ? "—" : `${value}<span class="u">${unit}</span>`;
  el.className = "num " + (value === "—" ? "unset" : cls);
}

function renderCol(col, view) {
  const { q, node } = col;
  col.view = view;
  node.dataset.state = view.state;
  const tier = view.tier;
  // stair: the lit step is the current tier
  q(".stair").classList.toggle("idle", tier === null);
  const plate = q(".plate");
  if (col.lastTier === null && tier !== null) plate.style.transition = "none"; // first data: appear in place, no fake step
  q(".stair").dataset.tier = tier === null ? "" : String(tier); // moves the lit plate down or up the stair
  if (plate.style.transition) { void plate.offsetWidth; plate.style.transition = ""; }
  node.querySelectorAll(".step").forEach((s) => {
    const t = Number(s.dataset.t);
    s.classList.toggle("now", t === tier);
  });
  if (tier !== col.lastTier) {
    q(".tier-live").textContent = tier === null ? `${col.d.name}: görüşme yok` : `${col.d.name}: kademe ${tier}, ${TIER_NAME[tier]}`;
    col.lastTier = tier;
  }
  const verdict = q(".dir-verdict");
  if (view.state === "live" && view.verdict) {
    verdict.textContent = (VERDICT[view.verdict] || view.verdict) + (view.auto ? "" : ", kademe elle seçildi");
    verdict.className = "dir-verdict " + (view.verdict === "bad" ? "bad" : view.verdict === "good" ? "good" : "");
  } else {
    verdict.textContent = view.state === "live" ? "" : view.state === "idle" ? "Görüşme yok" : "";
    verdict.className = "dir-verdict";
  }

  // figures
  const lk = view.linkKbps ?? null;
  setFig(col, "link", lk === null ? "—" : fmtKbps(lk), "kbps");
  setFig(col, "tx", view.txKbps == null ? "—" : fmtKbps(view.txKbps), "kbps", "accent");
  setFig(col, "payload", view.payload == null ? "—" : String(view.payload), "bayt");
  setFig(col, "delay", view.delay == null ? "—" : fmt(view.delay, 0), "ms", view.delay != null && view.delay > 400 ? "warn" : "");
  setFig(col, "loss", view.loss == null ? "—" : "%" + fmt(view.loss, view.loss > 0 && view.loss < 10 ? 1 : 0), "", view.loss != null && view.loss > 5 ? "bad" : "");

  renderFits(col, view);
  if (!col.dragging && lk !== null) {
    q(".ctl-range").value = String(toSlider(Math.min(SLIDER_MAX, Math.max(SLIDER_MIN, lk))));
    q(".ctl-val").textContent = fmtKbps(lk) + " kbps";
    q(".ctl-range").setAttribute("aria-valuetext", fmtKbps(lk) + " kbps");
  }
  q(".ctl").hidden = lk === null;
}

// Kadem's count uses the best tier that fits the link, not the current one: tier selection lags the link by a
// second or two, and "Kadem: sığmaz" on a narrow link would be wrong.
function fitsValues(view) {
  const f = view.fits;
  if (!f) return null;
  const kTier = [1, 2, 3].find((t) => (num(f[String(t)]) || 0) > 0) || 3;
  return { kTier, g711: num(f.g711), amr: num(f.amr), kadem: num(f[String(kTier)]), t3: num(f["3"]) };
}

// One square per call that fits: the same square on every row and in both columns, so 1 vs 9 reads at a glance.
function renderSlots(el, v) {
  const n = v === null ? 0 : Math.min(v, SLOTS_MAX);
  const extra = v !== null && v > SLOTS_MAX ? v - SLOTS_MAX : 0;
  const key = `${v}`;
  if (el.dataset.key === key) return;
  el.dataset.key = key;
  el.innerHTML = v === 0 ? '<i class="slot empty"></i>'
    : "<i class=\"slot\"></i>".repeat(n) + (extra ? `<span class="more num">+${extra.toLocaleString("tr-TR")}</span>` : "");
}

function renderFits(col, view) {
  const { q } = col;
  const fv = fitsValues(view);
  const vals = fv ? { g711: fv.g711, amr: fv.amr, kadem: fv.kadem } : { g711: null, amr: null, kadem: null };
  q(".fits-title").textContent = view.linkKbps != null
    ? `${fmtKbps(view.linkKbps)} kbps hatta kaç görüşme sığar` : "Bu hatta kaç görüşme sığar";
  const kt = q(".kadem-tier");
  kt.textContent = fv ? `kademe ${fv.kTier}` + (fv.kTier === 3 ? ", tahmini" : "") : "";
  kt.hidden = !fv;
  for (const [k, v] of Object.entries(vals)) {
    const row = q(`.fit-row[data-k="${k}"]`);
    renderSlots(row.querySelector(".slots"), v);
    const b = row.querySelector("b");
    row.classList.toggle("zero", v === 0);
    row.classList.toggle("unset", v === null);
    const est = k === "kadem" && fv && fv.kTier === 3 ? "~" : "";
    b.textContent = v === null ? "—" : v === 0 ? "sığmaz" : est + v.toLocaleString("tr-TR");
  }
  q(".fit-more").textContent = fv && fv.kTier < 3 && fv.t3 !== null
    ? `Yalnız anlam paketiyle ~${fv.t3.toLocaleString("tr-TR")} görüşme sığardı`
    : "";
}

// ------------------------------------------------------------------ chart: link kbps falls through the tier bands
const SVGNS = "http://www.w3.org/2000/svg";
function drawChart(col, now) {
  const svg = col.q(".chart");
  const w = svg.clientWidth || 800, h = svg.clientHeight || 200;
  const padL = 132, padR = 8, padT = 6, padB = 6;
  const iw = w - padL - padR, ih = h - padT - padB;
  const ly = (k) => {
    const c = Math.min(Y_MAX, Math.max(Y_MIN, k));
    return padT + ih * (1 - (Math.log(c) - Math.log(Y_MIN)) / (Math.log(Y_MAX) - Math.log(Y_MIN)));
  };
  const lx = (t) => padL + iw * (1 - (now - t) / HISTORY_MS);
  const bands = [
    { t: 1, top: Y_MAX, bot: T1_FLOOR }, { t: 2, top: T1_FLOOR, bot: T2_FLOOR }, { t: 3, top: T2_FLOOR, bot: Y_MIN },
  ];
  let out = "";
  for (const b of bands) {
    const y0 = ly(b.top), y1 = ly(b.bot);
    out += `<rect class="band b${b.t}" x="${padL}" y="${y0}" width="${iw}" height="${y1 - y0}"/>`;
    out += `<text class="band-label${b.t === col.view.tier ? " now" : ""}" x="${padL - 16}" y="${(y0 + y1) / 2 + 7}" text-anchor="end">Kademe ${b.t}</text>`;
  }
  // Kadem's chosen tier over time: its band is shaded for as long as Kadem was on it
  const pts = col.history.filter((p) => now - p.t <= HISTORY_MS);
  const band = Object.fromEntries(bands.map((b) => [b.t, [ly(b.top), ly(b.bot)]]));
  for (let i = 0; i < pts.length; i++) {
    const p = pts[i];
    if (!p.tier) continue;
    let j = i;
    while (j + 1 < pts.length && pts[j + 1].tier === p.tier) j++;
    const x0 = Math.max(padL, lx(p.t)), x1 = j + 1 < pts.length ? lx(pts[j + 1].t) : padL + iw;
    const [y0, y1] = band[p.tier];
    out += `<rect class="was" x="${x0.toFixed(1)}" y="${y0}" width="${Math.max(0, x1 - x0).toFixed(1)}" height="${y1 - y0}"/>`;
    i = j;
  }
  for (const k of [T1_FLOOR, T2_FLOOR]) {
    out += `<line class="floor" x1="${padL}" x2="${padL + iw}" y1="${ly(k)}" y2="${ly(k)}"/>`;
  }
  const step = (key) => {
    let d = "", prev = null;
    for (const p of pts) {
      const v = p[key];
      if (v === null) { prev = null; continue; }
      const x = lx(p.t).toFixed(1), y = ly(v).toFixed(1);
      d += prev === null ? `M${x},${y}` : `H${x}V${y}`;
      prev = y;
    }
    if (prev !== null) d += `H${(padL + iw).toFixed(1)}`;
    return d;
  };
  out += `<path class="ln link" d="${step("link")}"/>`;
  svg.setAttribute("viewBox", `0 0 ${w} ${h}`);
  svg.innerHTML = out;
  const v = col.view;
  svg.setAttribute("aria-label", v.linkKbps == null ? "Hat bandı grafiği: veri yok"
    : `Hat bandı ${fmtKbps(v.linkKbps)} kbps` + (v.tier ? `, Kadem kademe ${v.tier}` : ""));
}

// ------------------------------------------------------------------ states
let everOpen = false, attempts = 0, lastMsgAt = 0, ws = null;
function setConn(text, cls) {
  const c = $("conn"), t = "Ölçüm akışı: " + text;
  if (c.textContent !== t) c.textContent = t;
  c.className = "status " + (cls || "");
}
function showBanner(ic, text, small) {
  const b = $("banner");
  if (!b.hidden && b.dataset.text === text) return; // role=alert: announce once, not on every retry
  b.dataset.text = text;
  b.innerHTML = icon(ic, 24) + `<span>${text}</span>` + (small ? `<small>${small}</small>` : "");
  b.hidden = false;
}
function hideBanner() { $("banner").hidden = true; $("banner").dataset.text = ""; }

function setNote(col, ic, title, sub) {
  const n = col.q(".chart-note");
  if (!title) { n.hidden = true; return; }
  n.innerHTML = icon(ic, 24, "ic" + (ic === "loader" ? " spin" : "")) + `<div><b>${title}</b>${sub ? `<small>${sub}</small>` : ""}</div>`;
  n.hidden = false;
}

function onStats(stats) {
  const now = performance.now();
  if (now - lastMsgAt > 3000) setConn("canlı", "ok");
  lastMsgAt = now;
  for (const col of cols) {
    const view = directionView(stats, col.d);
    if (view.state === "nolink") {
      renderCol(col, { state: "nolink", tier: null, linkKbps: null, fits: null });
      setNote(col, "signal", "Bu yönde hat yok", `${col.d.peer} aktarıcıya henüz bağlanmadı.`);
      col.history.push({ t: now, link: null, tier: null });
    } else {
      if (view.state === "live") smooth(col, view, now);
      renderCol(col, view);
      setNote(col, view.state === "idle" ? "phone-off" : null, view.state === "idle" ? "Bu yönde görüşme yok" : "",
        view.state === "idle" ? "Hat hazır; telefon açılınca ölçüm başlar." : "");
      col.history.push({ t: now, link: view.linkKbps, tier: view.tier });
    }
    while (col.history.length && now - col.history[0].t > HISTORY_MS + 2000) col.history.shift();
  }
}

// Tier 3 sends one packet per ~10 s, so the relay's 2 s window is mostly empty: show the 10 s mean rate and
// keep the last packet size and delay instead of flashing to zero between packets.
function smooth(col, view, now) {
  col.raw = (col.raw || []).filter((p) => now - p.t <= 10_000 && p.tier === view.tier);
  col.raw.push({ t: now, tx: view.txKbps, tier: view.tier });
  if (view.tier === 3) {
    const xs = col.raw.map((p) => p.tx).filter((v) => v !== null);
    view.txKbps = xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null;
  }
  col.sticky = col.sticky || {};
  for (const k of ["payload", "delay"]) {
    if (view[k] !== null) col.sticky[k] = view[k];
    else view[k] = col.sticky[k] ?? null;
  }
}

function connect() {
  attempts += 1;
  try { ws = new WebSocket(WS_URL); } catch (e) { scheduleReconnect(); return; }
  ws.onopen = () => { everOpen = true; attempts = 0; setConn("canlı", "ok"); hideBanner(); document.body.classList.remove("stale"); };
  ws.onmessage = (e) => { try { onStats(JSON.parse(e.data)); } catch (err) { /* a broken message is skipped */ } };
  ws.onclose = () => { ws = null; scheduleReconnect(); };
}
function scheduleReconnect() {
  if (everOpen) {
    setConn("koptu", "bad");
    document.body.classList.add("stale");
    showBanner("unplug", "Ölçüm akışı koptu. Son değerler gösteriliyor; yeniden bağlanılıyor.");
  } else if (attempts >= 3) {
    setConn("ulaşılamıyor", "bad");
    showBanner("unplug", "Ölçüm akışına ulaşılamıyor. Aktarıcı açık mı?", DEBUG ? WS_URL : "");
    for (const col of cols) setNote(col, "unplug", "Veri gelmiyor", "Aktarıcıya bağlanılamadı; yeniden deneniyor.");
  }
  setTimeout(connect, Math.min(5000, 500 * 2 ** Math.min(attempts, 4)));
}

function tick() {
  const now = performance.now();
  if (everOpen && ws && now - lastMsgAt > 3000) setConn("bekleniyor", "");
  for (const col of cols) drawChart(col, now);
}

for (const col of cols) {
  renderCol(col, { state: "connecting", tier: null, linkKbps: null, fits: null });
  setNote(col, "loader", "Ölçüm akışına bağlanılıyor", "");
}
connect();
setInterval(tick, 250);
