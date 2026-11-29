// Kadem live dashboard (#149): operator drawer. Closed on load; "Kontroller" button or O opens, Esc closes, ?open opens.
// Link presets and slider: PUT /api/links/{dir} on the data source (contract 4.4). Demo call: the #150 control process
// on 127.0.0.1:8700 (?demo=<url> overrides): GET /api/demo/status, POST /api/demo/call, POST /api/demo/hangup.
// "Kıyas (Kadem'siz)" posts /api/demo/call?mode=direct (#172): the phones bridged in Asterisk without Kadem, which
// needs only the PBX check. While a call or hangup request is in flight every button is locked (#153).
"use strict";

const DRAWER = (() => {
  const PRESETS = [
    { id: "normal", name: "Normal hat", link_kbps: 64, latency_ms: 20, loss_pct: 0 },
    { id: "yogun", name: "Yoğun", link_kbps: 8, latency_ms: 150, loss_pct: 1 },
    { id: "daralmis", name: "Daralmış", link_kbps: 1.5, latency_ms: 300, loss_pct: 2 },
    { id: "afet", name: "Afet", link_kbps: 0.4, latency_ms: 600, loss_pct: 5 },
    { id: "kopuk", name: "Kopuk", link_kbps: 0.01, latency_ms: 600, loss_pct: 100 },
  ];
  const tierOf = (k) => (0.9 * k >= 6 ? 1 : 0.9 * k >= 1.1 ? 2 : 3);
  const hint = (p) => (p.loss_pct >= 100 ? "hiçbir şey geçmez" : `${KADEM.kbps(p.link_kbps)} kbps · kademe ${tierOf(p.link_kbps)}`);
  const MIN = 0.2, MAX = 128;
  const toSlider = (k) => Math.round(1000 * Math.log(Math.max(MIN, k) / MIN) / Math.log(MAX / MIN));
  const fromSlider = (v) => { const k = MIN * Math.pow(MAX / MIN, v / 1000); return k >= 10 ? Math.round(k) : Math.round(k * 10) / 10; };

  const CHECK_NAME = { relay: "Relay", gateway_a: "Geçit A", gateway_b: "Geçit B", tunnel_a: "Tünel A · 9092", tunnel_b: "Tünel B · 9093", pbx: "Santral" };
  const CALL_NAME = { idle: "Arama yok", dialing: "Aranıyor", active: "Görüşme sürüyor", unknown: "Arama durumu bilinmiyor" };
  const DEMO = (KADEM.params.get("demo") || "http://127.0.0.1:8700").replace(/\/$/, "");
  const POLL_MS = 2000;
  // Which demo buttons are locked, from the last status and the request in flight (null, "call", "direct", "hangup").
  // A direct call needs only the PBX, as the server's admit() does; any request in flight locks all three.
  const locks = (demo, busyReq) => {
    if (!demo) return { call: true, direct: true, hangup: true };
    const s = demo.call.state, busy = s === "dialing" || s === "active", inFlight = busyReq !== null;
    const pbxOk = !!demo.checks.pbx && demo.checks.pbx.state === "ok";
    return { call: !demo.ready || busy || inFlight, direct: !pbxOk || s !== "idle" || inFlight, hangup: !busy || inFlight };
  };

  const ic = (d) => `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
  const I = { // Lucide (ISC)
    sliders: '<line x1="21" x2="14" y1="4" y2="4"/><line x1="10" x2="3" y1="4" y2="4"/><line x1="21" x2="12" y1="12" y2="12"/><line x1="8" x2="3" y1="12" y2="12"/><line x1="21" x2="16" y1="20" y2="20"/><line x1="12" x2="3" y1="20" y2="20"/><line x1="14" x2="14" y1="2" y2="6"/><line x1="8" x2="8" y1="10" y2="14"/><line x1="16" x2="16" y1="18" y2="22"/>',
    x: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
    phone: '<path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72 12.84 12.84 0 0 0 .7 2.81 2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 2.81.7A2 2 0 0 1 22 16.92z"/>',
    off: '<path d="M10.68 13.31a16 16 0 0 0 3.41 2.6l1.27-1.27a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 2.81.7 2 2 0 0 1 1.72 2v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.42 19.42 0 0 1-3.33-2.67m-2.67-3.34a19.79 19.79 0 0 1-3.07-8.63A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72 12.84 12.84 0 0 0 .7 2.81 2 2 0 0 1-.45 2.11L8.09 9.91"/><line x1="22" x2="2" y1="2" y2="22"/>',
  };

  function mount(model, toggleHost) {
    const btn = document.createElement("button");
    btn.className = "drawer-toggle"; btn.type = "button";
    btn.setAttribute("aria-controls", "drawer"); btn.setAttribute("aria-expanded", "false");
    btn.innerHTML = ic(I.sliders) + "Kontroller <kbd>O</kbd>";
    toggleHost.appendChild(btn);

    const el = document.createElement("aside");
    el.className = "drawer"; el.id = "drawer"; el.setAttribute("aria-label", "Operatör kontrolleri"); el.inert = true;
    el.innerHTML = `
      <div class="dr-head"><h2>Operatör</h2><button class="dr-close" type="button" aria-label="Kapat">${ic(I.x)}</button></div>
      <section class="dr-sec">
        <h3>Demo araması <small data-f="fake"></small></h3>
        <dl class="dr-checks"></dl>
        <div class="dr-call"><div class="dr-state" role="status"></div>
          <div class="dr-btns"><button class="btn primary" data-a="call" type="button">${ic(I.phone)}Aramayı başlat</button>
          <button class="btn" data-a="direct" type="button" title="Telefonlar santralde doğrudan bağlanır, Kadem devrede değil">${ic(I.phone)}Kıyas (Kadem'siz)</button>
          <button class="btn stop" data-a="hangup" type="button">${ic(I.off)}Kapat</button></div>
          <div class="dr-why" role="alert"></div></div>
      </section>
      ${KADEM.DIRS.map((d, i) => `<section class="dr-sec" data-i="${i}">
        <h3>${d.name} hattı <small class="num" data-f="now"></small></h3>
        <div class="dr-presets" role="group" aria-label="${d.name} hazır ayarlar">${PRESETS.map((p) =>
          `<button class="preset" type="button" data-id="${p.id}" aria-pressed="false"><b>${p.name}</b><span class="num">${hint(p)}</span></button>`).join("")}</div>
        <label class="dr-manual"><span>Elle</span><input type="range" min="0" max="1000" step="1" aria-label="${d.name} hat hızı"><output class="num">—</output></label>
        <div class="dr-err" role="alert"></div>
      </section>`).join("")}
      <div class="dr-foot"><button class="dr-reset" type="button">İki yönü de otomatik senaryoya döndür</button><span class="dr-why dr-reset-why" role="status"></span></div>`;
    document.body.appendChild(el);

    const setOpen = (open) => {
      document.body.classList.toggle("drawer-open", open);
      el.inert = !open; btn.setAttribute("aria-expanded", String(open));
      watch(open);
      if (open) el.querySelector(".dr-close").focus(); else btn.focus();
    };
    btn.addEventListener("click", () => setOpen(!document.body.classList.contains("drawer-open")));
    el.querySelector(".dr-close").addEventListener("click", () => setOpen(false));
    document.addEventListener("keydown", (e) => {
      if (e.target.closest && e.target.closest("input, textarea")) return;
      if (e.key === "o" || e.key === "O") setOpen(!document.body.classList.contains("drawer-open"));
      if (e.key === "Escape") setOpen(false);
    });

    // link controls
    const secs = KADEM.DIRS.map((d, i) => {
      const s = el.querySelector(`.dr-sec[data-i="${i}"]`);
      const st = { d, s, range: s.querySelector("input"), out: s.querySelector("output"), dragging: false, preset: null };
      const send = async (body, id) => {
        s.querySelector(".dr-err").textContent = "";
        try { await KADEM.putLink(d.dir, body); st.preset = id; }
        catch { s.querySelector(".dr-err").textContent = "Aktarıcı ayarı almadı, tekrar deneyin"; }
        render();
      };
      s.querySelectorAll(".preset").forEach((b) => b.addEventListener("click", () => {
        const p = PRESETS.find((x) => x.id === b.dataset.id);
        send({ link_kbps: p.link_kbps, latency_ms: p.latency_ms, loss_pct: p.loss_pct }, p.id);
      }));
      st.range.addEventListener("input", () => { st.dragging = true; st.out.textContent = KADEM.kbps(fromSlider(st.range.value)) + " kbps"; });
      st.range.addEventListener("change", () => { st.dragging = false; send({ link_kbps: fromSlider(st.range.value) }, null); });
      return st;
    });
    // back to the fake monitor's scenario; the real relay has none and says so
    el.querySelector(".dr-reset").addEventListener("click", async () => {
      const r = await fetch(KADEM.API_BASE + "/api/scenario", { method: "POST" }).catch(() => null);
      el.querySelector(".dr-reset-why").textContent = r && r.ok ? "" : "Bu veri kaynağında otomatik senaryo yok";
      if (r && r.ok) secs.forEach((x) => { x.preset = null; });
      render();
    });

    // demo call: status polled while the drawer is open; a request in flight locks every button
    let demo = null, busyReq = null, why = "", pollWhy = ""; // why: the last request's error; pollWhy: the last poll's
    let direct = false; // the call up now was started here as the comparison; the status does not carry the mode
    const renderDemo = () => {
      const checks = el.querySelector(".dr-checks"), state = el.querySelector(".dr-state");
      const callBtn = el.querySelector('[data-a="call"]'), directBtn = el.querySelector('[data-a="direct"]');
      const hangBtn = el.querySelector('[data-a="hangup"]');
      el.querySelector('[data-f="fake"]').textContent = demo && demo.fake ? "yerel deneme (--fake)" : "";
      const lk = locks(demo, busyReq);
      callBtn.disabled = lk.call; directBtn.disabled = lk.direct; hangBtn.disabled = lk.hangup;
      if (!demo) {
        checks.innerHTML = "";
        state.innerHTML = `Demo denetimi kapalı<small>uv run python -m kadem.gateway.demo prepare</small>`;
        el.querySelector(".dr-why").textContent = why || pollWhy;
        return;
      }
      checks.innerHTML = Object.entries(demo.checks).map(([k, c]) =>
        `<div class="check" data-s="${UI.esc(c.state)}"><i></i><dt>${CHECK_NAME[k] || UI.esc(k)}</dt><dd>${UI.esc(c.detail)}</dd></div>`).join("");
      const busy = demo.call.state === "dialing" || demo.call.state === "active";
      if (!busy && busyReq === null) direct = false;
      state.innerHTML = busyReq === "hangup" ? "Kapatılıyor" : busyReq === "call" ? "Arama başlatılıyor"
        : busyReq === "direct" ? "Kıyas araması başlatılıyor"
        : (CALL_NAME[demo.call.state] || UI.esc(demo.call.state)) + (busy && direct ? " · Kadem'siz kıyas" : "") + (demo.call.detail && demo.call.detail.toLowerCase() !== (CALL_NAME[demo.call.state] || "").toLowerCase()
          ? `<small>${UI.esc(demo.call.detail)}</small>` : "");
      const down = Object.entries(demo.checks).filter(([, c]) => c.state !== "ok").map(([k]) => CHECK_NAME[k] || k);
      el.querySelector(".dr-why").textContent = why || (!busy && down.length ? "Hazır değil: " + down.join(", ") : "");
    };
    const poll = async () => {
      try {
        const r = await fetch(DEMO + "/api/demo/status");
        demo = r.ok ? await r.json() : null;
        pollWhy = r.ok ? "" : `Demo denetimi cevap vermedi (${r.status})`; // cleared by the next good poll
      } catch { demo = null; pollWhy = ""; }
      renderDemo();
    };
    const post = async (what) => {
      busyReq = what; why = ""; renderDemo();
      try {
        const path = what === "direct" ? "call?mode=direct" : what;
        const r = await fetch(`${DEMO}/api/demo/${path}`, { method: "POST" });
        const body = await r.json().catch(() => ({}));
        if (body.status) demo = body.status;
        else if (body.checks) demo = body;
        if (r.ok && what !== "hangup") direct = what === "direct";
        if (!r.ok) why = body.error ? body.error.charAt(0).toUpperCase() + body.error.slice(1) : `İstek reddedildi (${r.status})`;
      } catch { why = "Demo denetimine ulaşılamadı"; }
      busyReq = null; renderDemo();
    };
    el.querySelector('[data-a="call"]').addEventListener("click", () => post("call"));
    el.querySelector('[data-a="direct"]').addEventListener("click", () => post("direct"));
    el.querySelector('[data-a="hangup"]').addEventListener("click", () => post("hangup"));
    let pollT = null;
    const watch = (open) => {
      clearInterval(pollT); pollT = null;
      if (open) { poll(); pollT = setInterval(() => { if (busyReq === null) poll(); }, POLL_MS); }
    };
    renderDemo();

    function render() {
      secs.forEach((x, i) => {
        const v = model.dirs[i].view;
        x.s.querySelector('[data-f="now"]').textContent = v.linkKbps != null ? `şu an ${KADEM.kbps(v.linkKbps)} kbps${v.tier ? " · kademe " + v.tier : ""}` : "hat yok";
        x.s.querySelectorAll(".preset").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.id === x.preset)));
        if (!x.dragging && v.linkKbps != null) { x.range.value = toSlider(v.linkKbps); x.out.textContent = KADEM.kbps(v.linkKbps) + " kbps"; }
      });
    }
    if (KADEM.params.has("open")) setOpen(true);
    return { render };
  }
  return { mount, locks };
})();
