// Kadem live dashboard (#149): one audience screen. Both directions as a live band (what flows now) over a trace
// (the call so far), the capacity of the narrowest link at the bottom. Operator controls live in the drawer.
"use strict";
const REDUCED = matchMedia("(prefers-reduced-motion: reduce)").matches;
const model = new KADEM.Model();
const ICON = {};
for (const t of [1, 2, 3]) fetch(`/dashboard/dashboard-tier-${t}.svg`).then((r) => r.text()).then((s) => { ICON[t] = s; }).catch(() => {});
// The scene scales down as one piece on screens smaller than it was drawn for (dashboard.css --u); the drawings
// take the same factor from the scene's font size (24 px at full size).
let K = 1;
const scale = () => { K = (parseFloat(getComputedStyle(UI.$(".scene")).fontSize) || 24) / 24; };
const W_LO = 6, W_HI = 112; // 64 kbps ~ 112 px, 1,1 ~ 28 px, 0,1 ~ 6 px (at full size)
const widthOf = (k) => K * (k == null ? W_LO : W_LO + (W_HI - W_LO) * Math.max(0, Math.min(1, Math.log(k / 0.1) / Math.log(64 / 0.1))) ** 1.6);

const lanes = KADEM.DIRS.map((d) => {
  const n = UI.$("#tpl").content.firstElementChild.cloneNode(true);
  n.querySelector("h2").textContent = d.name;
  UI.$("#lanes").appendChild(n);
  const [from, to] = d.name.split(" → ");
  return { n, d, from, to, band: n.querySelector("svg.band"), trace: n.querySelector("svg.trace"), w: W_LO, phase: 0, lastTier: null, capUntil: 0, iconTier: null, pktBytes: null, epoch: 0 };
});

function band(L, v, dt, still) {
  const svg = L.band, W = svg.clientWidth, H = svg.clientHeight;
  if (!W || !H) return;
  const cy = H / 2 + 8 * K, R = 32 * K, xl = R + 2, xr = W - R - 2, len = xr - xl - 2 * R;
  L.w += (widthOf(v.linkKbps) - L.w) * Math.min(1, dt / 240);
  if (!REDUCED && !still) L.phase += dt; // a stale stream holds the drawing still: nothing is known to flow
  const w = Math.min(L.w, H - 8 * K) / 2, live = v.state === "live", at = (u) => xl + R + u;
  let s = `<rect class="bed" x="${xl}" y="${cy - w}" width="${xr - xl}" height="${2 * w}" rx="${Math.min(w, 16)}"/>`;
  if (live && v.tier === 1) {
    let d = "";
    for (let u = 0; u <= len; u += 3) {
      const tt = (u / K) * 6 - L.phase, env = 0.6 + 0.4 * Math.sin(tt / 700) * Math.sin(tt / 230);
      d += `${u ? "L" : "M"}${at(u).toFixed(1)},${(cy + (w - 8 * K) * env * Math.sin(tt / 55)).toFixed(1)}`;
    }
    s += `<path class="wave" d="${d}"/>`;
  } else if (live && v.tier === 2) {
    const gap = 40 * K, off = (L.phase / 1000 * 125 * K) % gap, sz = 12 * K;
    for (let u = off; u < len; u += gap) s += `<rect class="blk" x="${at(u) - sz / 2}" y="${cy - sz / 2}" width="${sz}" height="${sz}" rx="2"/>`;
  } else if (live && v.tier === 3) {
    s += `<line class="thread" x1="${at(0)}" x2="${at(len)}" y1="${cy}" y2="${cy}"/>`;
    // the relay sees no content (text and prosody are sealed end to end), so a packet shows only its size
    const gap = 420 * K, off = (L.phase / 1000 * 36 * K) % gap;
    const label = "metin paketi" + (L.pktBytes != null ? ` · ${L.pktBytes} B` : ""), cw = K * (32 + label.length * 13), ch = 44 * K, top = Math.max(0, cy - ch - 14 * K);
    for (let u = off; u < len; u += gap) {
      if (u < cw / 2 || u > len - cw / 2) continue; // a card never covers the end circles
      s += `<circle class="pkt-pin" cx="${at(u)}" cy="${cy}" r="${5 * K}"/><rect class="pkt" x="${at(u) - cw / 2}" y="${top}" width="${cw}" height="${ch}" rx="${8 * K}"/>`
        + `<text class="pkt-t" x="${at(u)}" y="${top + ch / 2 + 8 * K}" text-anchor="middle">${label}</text>`;
    }
  }
  s += `<circle class="node" cx="${xl}" cy="${cy}" r="${R}"/><text class="node-t" x="${xl}" y="${cy + 11 * K}" text-anchor="middle">${L.from}</text>`;
  s += `<circle class="node" cx="${xr}" cy="${cy}" r="${R}"/><text class="node-t" x="${xr}" y="${cy + 11 * K}" text-anchor="middle">${L.to}</text>`;
  svg.innerHTML = s;
}

// trace: time axis = the call so far (at least 10 s, at most 60 s), so it fills from the first second
const Y_MIN = 0.05, Y_MAX = 100, T1 = 6 / 0.9, T2 = 1.1 / 0.9;
function trace(L, hist, now, callMs) {
  const svg = L.trace, W = svg.clientWidth, H = svg.clientHeight;
  if (!W || !H) return;
  const R = 32 * K, xl = R + 2, xr = W - R - 2, pw = xr - xl;
  const span = Math.max(5_000, Math.min(60_000, callMs ?? 5_000));
  const x = (t) => xl + pw * (1 - (now - t) / span);
  const PH = H - 34 * K; // plot height; the labels live under it, never on the lines
  const y = (v) => { const c = Math.min(Y_MAX, Math.max(Y_MIN, v || Y_MIN)); return PH * (1 - (Math.log(c) - Math.log(Y_MIN)) / (Math.log(Y_MAX) - Math.log(Y_MIN))); };
  let s = `<rect class="zone2" x="${xl}" y="${y(T1)}" width="${pw}" height="${y(T2) - y(T1)}"/>`;
  for (const v of [T1, T2]) s += `<line class="tline" x1="${xl}" x2="${xr}" y1="${y(v)}" y2="${y(v)}"/>`;
  const pts = hist.filter((h) => now - h.t <= span);
  if (pts.length > 1) {
    let ridge = "", tx = "";
    pts.forEach((h, i) => {
      const xi = Math.max(xl, x(h.t)), xn = i + 1 < pts.length ? x(pts[i + 1].t) : x(now);
      ridge += `${i ? "L" : "M"}${xi.toFixed(1)},${y(h.link).toFixed(1)} L${xn.toFixed(1)},${y(h.link).toFixed(1)} `;
      if (h.txs != null) tx += `${i && pts[i - 1].txs != null ? "L" : "M"}${xi.toFixed(1)},${y(h.txs).toFixed(1)} L${xn.toFixed(1)},${y(h.txs).toFixed(1)} `;
    });
    s += `<path class="ridge" d="${ridge}"/><path class="tx" d="${tx}"/>`;
  }
  if (pts.length > 1) s += `<text class="tlbl" x="${xl}" y="${H}">son ${Math.round(span / 1000)} sn</text>`
    + `<text class="tlbl" x="${xr}" y="${H}" text-anchor="end"><tspan class="lg-hat">— hat</tspan>   <tspan class="lg-tx">— Kadem'in gönderdiği</tspan></text>`;
  svg.innerHTML = s;
}

const drawer = DRAWER.mount(model, UI.$("#tog"));
const KT = { 1: "kademe 1 · normal ses", 2: "kademe 2 · yapay zekâ codec'i", 3: "kademe 3 · tahmini" };
function render() {
  const now = Date.now();
  UI.status(UI.$("#status"), model);
  const ms = model.callMs(now), ended = model.ended(), stale = model.stale(now);
  // the panel's own stream is away: a quiet note in the corner, the drawing held still and dimmed
  document.body.classList.toggle("stale", stale);
  const vd = UI.$("#verdict");
  vd.className = "verdict" + (ms === null ? " wait" : model.breaks ? " bad" : "");
  vd.textContent = ms === null ? "Görüşme bekleniyor" : model.breaks === 0 ? "Hiç kopmadı" : `${model.breaks} kez kesildi`;
  UI.$("#clockbox").className = "clock" + (ms === null || ended ? " wait" : "");
  UI.$("#clock-l").textContent = ms === null ? "İki telefon bağlanınca başlar" : ended ? "Görüşme bitti" : "Görüşme süresi";
  UI.$("#clock").textContent = KADEM.clock(ms ?? 0);
  model.dirs.forEach((c, i) => {
    const L = lanes[i], v = c.view, q = (k) => L.n.querySelector(`[data-f="${k}"]`);
    const numEl = q("n");
    if (L.epoch !== model.epoch) { L.epoch = model.epoch; L.lastTier = null; L.capUntil = 0; L.pktBytes = null; }
    if (v.tier && L.lastTier !== null && v.tier !== L.lastTier) {
      if (!REDUCED) { numEl.classList.add("swap"); setTimeout(() => { numEl.textContent = v.tier; numEl.classList.remove("swap"); }, 200); }
      else numEl.textContent = v.tier;
      const e = model.events.find((x) => x.dir === L.d.name);
      q("cap").textContent = (e ? e.text.charAt(0).toUpperCase() + e.text.slice(1) : `Kademe ${v.tier}`) + " · görüşme sürüyor";
      q("cap").classList.add("show");
      L.capUntil = now + 4000;
    } else if (L.lastTier === null || !v.tier) numEl.textContent = v.tier ?? ""; // a direction gone idle drops its digit
    if (now > L.capUntil) q("cap").classList.remove("show");
    L.lastTier = v.tier || null;
    // one packet per ~10 s: keep the last size seen, the 2 s window is often empty
    if (v.tier !== 3) L.pktBytes = null;
    else if (v.payload != null) L.pktBytes = v.payload;
    if (v.tier !== L.iconTier || !q("name").querySelector(".ic")?.innerHTML) {
      q("name").innerHTML = v.tier ? `<span class="ic" aria-hidden="true">${ICON[v.tier] || ""}</span>${KADEM.TIER[v.tier].name}` : "";
      L.iconTier = v.tier;
    }
    q("name").className = v.tier ? "nm" : "nm none";
    if (!v.tier) q("name").textContent = "Bu yönde görüşme yok";
    q("codec").textContent = v.tier ? KADEM.TIER[v.tier].codec : "";
    q("rate").innerHTML = v.linkKbps != null ? `<small>hat</small><span class="v"><b>${KADEM.kbps(v.linkKbps)}</b><span>kbps</span></span>` : `<span class="none">Hat ölçülmedi</span>`;
    const mine = model.callStart === null ? [] : model.events.filter((e) => e.dir === L.d.name).slice(0, 3);
    q("log").innerHTML = mine.map((e) => `<li><time>${KADEM.clock(e.t - model.callStart)}</time><span>${e.link != null ? KADEM.kbps(e.link) + " kbps · " : ""}kademe ${e.tier}</span></li>`).join("");
    L.band.setAttribute("aria-label", `${L.d.name}: hat ${KADEM.kbps(v.linkKbps ?? null)} kbps${v.tier ? ", kademe " + v.tier : ""}`);
    trace(L, c.hist, ms === null ? now : model.callStart + ms, ms); // a held clock holds the trace too
  });
  const nb = UI.narrowest(model), cap = nb && UI.capacity(nb.v);
  const set = (k, t) => { UI.$(`[data-c="${k}"]`).textContent = t; };
  if (!cap) { UI.$("#cap-h").innerHTML = "Hat bekleniyor<small>Hat ölçülünce kaç görüşme sığdığı burada görünür</small>"; ["g711", "amr", "kadem"].forEach((k) => set(k, "")); set("kt", "kademe hatta göre seçilir"); }
  else {
    UI.$("#cap-h").innerHTML = `Bu hatta kaç görüşme sığar?<small>En dar yön ${nb.name} · <b class="num">${KADEM.kbps(cap.link)} kbps</b></small>`;
    set("g711", cap.g711); set("amr", cap.amr); set("kadem", cap.kadem.n.toLocaleString("tr-TR")); set("kt", KT[cap.kadem.tier]);
  }
  drawer.render();
}
let last = performance.now();
function frame(t) {
  const dt = Math.min(100, t - last); last = t;
  const still = model.stale(Date.now());
  model.dirs.forEach((c, i) => band(lanes[i], c.view, dt, still));
  requestAnimationFrame(frame);
}
let hideT;
addEventListener("pointermove", () => { document.body.classList.add("pointer"); clearTimeout(hideT); hideT = setTimeout(() => document.body.classList.remove("pointer"), 3000); });
addEventListener("resize", () => { scale(); render(); });
scale();
KADEM.connect(model, render);
setInterval(render, 250);
render();
requestAnimationFrame(frame);
