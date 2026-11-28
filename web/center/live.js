// Live call view: text from WS /ws/live (and the state snapshot), decoded PCM from WS /ws/live.
"use strict";

(() => {
  const K = Kadem;
  const $ = (id) => document.getElementById(id);
  const SAMPLE_RATE = 24000; // contract section 2
  const JITTER_S = 0.15;

  let gotState = false;
  let current = null; // call_id of the live call on screen
  let utterances = []; // [{kind, text, tier}]
  // The snapshot's report text already holds every packet up to its `received_ms`; /ws/live
  // messages at or before that time are duplicates of it.
  let seededUntil = null;
  let seen = new Set(); // `${received_ms}|${text}` of packets already shown
  let audio = null; // {ctx, next}
  const unavailable = new Map(); // tier -> reason

  // --- state snapshot (call, fields, incident) ----------------------------------------------

  function liveReport(state) {
    const live = (state.reports || []).filter((r) => r.live);
    return live.filter((r) => !r.ended).at(-1) || live.at(-1) || null;
  }

  function renderState(state) {
    gotState = true;
    K.setPill($("relay"), state.relay?.connected, state.relay?.connected ? "Aktarıcı bağlı" : "Aktarıcı bağlı değil");
    const r = liveReport(state);
    if (!r) {
      $("who").textContent = "Canlı arama bekleniyor";
      $("tier").hidden = true;
      $("live-chip").hidden = true;
      if (!utterances.length) showEmpty("Henüz canlı arama yok. Mac'teki arayan 112'yi aradığında yazı burada akar.");
      return;
    }
    if (r.call_id !== current) {
      current = r.call_id;
      utterances = r.text ? [{ kind: "utterance", text: r.text, tier: r.tier }] : [];
      seededUntil = r.text ? r.received_ms : null;
      seen = new Set();
      unavailable.clear();
      renderTranscript();
    }
    $("who").textContent = `${r.label || r.caller_id || r.call_id}${r.ended ? " · kapandı" : ""}`;
    $("live-chip").hidden = r.ended;
    $("tier").hidden = false;
    $("tier").dataset.t = r.tier;
    $("tier").textContent = K.TIERS[r.tier] || `Kademe ${r.tier}`;
    $("f-loc").textContent = r.lat == null ? "—" : `${r.lat.toFixed(5)}, ${r.lon.toFixed(5)}`;
    $("f-people").textContent = r.people == null ? "—" : K.count(r.people);
    $("f-trapped").textContent = r.trapped == null ? "—" : K.count(r.trapped);
    $("f-injured").textContent = r.injured == null ? "—" : K.count(r.injured);
    const hz = K.hazardNames(r.hazards);
    $("f-hazards").textContent = hz.length ? hz.join(", ") : "—";
    $("f-first").textContent = r.t_first_info_ms == null ? "—" : `${K.seconds(r.t_first_info_ms - r.t_call_ms)} sn`;
    renderIncident(state, r);
    if (!utterances.length) showEmpty(r.kadem ? "Arayan konuşunca yazı burada akar." : "Kadem kapalı: bu aramada yazı yok, yalnız ses.");
  }

  function renderIncident(state, r) {
    const el = $("incident");
    const all = state.incidents || [];
    const mine = all.find((i) => i.report_ids.includes(r.call_id));
    const ranked = mine ? all.filter((i) => i.side === mine.side) : [];
    const idx = mine ? ranked.indexOf(mine) : -1;
    if (idx < 0) {
      el.className = "note";
      el.textContent = "Arama henüz bir olaya katılmadı.";
      return;
    }
    const inc = mine;
    el.className = "incident";
    el.style.setProperty("--pc", K.BAND_COLOR[K.band(inc.priority)]);
    const others = inc.reports - 1;
    el.innerHTML = `<b class="big num">${Math.round(inc.priority)}</b> puan · sırada <b>${idx + 1}.</b><br>` +
      (others > 0 ? `${others} başka arayanla aynı olayda (${inc.reports} kişi aynı binayı bildiriyor)` : "Bu konumdan ilk bildirim");
  }

  // --- transcript ---------------------------------------------------------------------------

  function showEmpty(text) {
    $("transcript").innerHTML = `<div class="empty">${K.esc(text)}</div>`;
  }

  function renderTranscript() {
    const el = $("transcript");
    const items = utterances.filter((u) => u.text);
    if (!items.length) return;
    el.innerHTML = items.map((u) => `<div class="utt"><small>${u.kind === "intro" ? "ilk bilgi" : K.esc(K.TIERS[u.tier] || "")}</small>${K.esc(u.text)}</div>`).join("");
    el.scrollTop = el.scrollHeight;
  }

  function onText(msg) {
    if (msg.type === "audio_unavailable") {
      unavailable.set(msg.tier, msg.reason);
      $("audio-note").textContent = `Kademe ${msg.tier} sesi çözülmüyor (${msg.reason}); yazı akmaya devam ediyor.`;
      return;
    }
    if (msg.type !== "text") return;
    if (msg.call_id !== current) { current = msg.call_id; utterances = []; seededUntil = null; seen = new Set(); }
    if (!msg.text) return;
    if (seededUntil != null && msg.received_ms != null && msg.received_ms <= seededUntil) return;
    const key = `${msg.received_ms}|${msg.text}`;
    if (seen.has(key)) return;
    seen.add(key);
    utterances.push({ kind: msg.kind, text: msg.text, tier: msg.tier });
    renderTranscript();
  }

  // --- audio ---------------------------------------------------------------------------------

  function onPcm(buf) {
    const pcm = new Int16Array(buf);
    let peak = 0;
    const f32 = new Float32Array(pcm.length);
    for (let i = 0; i < pcm.length; i++) { f32[i] = pcm[i] / 32768; peak = Math.max(peak, Math.abs(f32[i])); }
    $("meter").style.width = `${Math.min(100, peak * 140)}%`;
    if (!audio || !pcm.length) return;
    const b = audio.ctx.createBuffer(1, f32.length, SAMPLE_RATE);
    b.copyToChannel(f32, 0);
    const src = audio.ctx.createBufferSource();
    src.buffer = b;
    src.connect(audio.ctx.destination);
    const now = audio.ctx.currentTime;
    if (audio.next < now) audio.next = now + JITTER_S;
    src.start(audio.next);
    audio.next += b.duration;
  }

  $("audio-btn").addEventListener("click", async () => {
    if (audio) {
      await audio.ctx.close();
      audio = null;
      $("audio-btn").textContent = "Sesi aç";
      return;
    }
    const ctx = new AudioContext({ sampleRate: SAMPLE_RATE });
    audio = { ctx, next: 0 };
    $("audio-btn").textContent = "Sesi kapat";
    $("audio-note").textContent = unavailable.size ? $("audio-note").textContent : "Kademe 1 (Opus) sesi merkezde çözülüp çalınıyor.";
  });

  // --- wiring --------------------------------------------------------------------------------

  K.socket("/ws/panel", {
    onOpen() { K.setPill($("ws"), true, "Durum canlı"); $("banner").hidden = true; },
    onMessage(ev) { try { renderState(JSON.parse(ev.data)); } catch (err) { console.error(err); } },
    onClose() {
      K.setPill($("ws"), false, "Durum: bağlantı koptu");
      $("relay").className = "pill";
      $("relay").textContent = "Aktarıcı: bilinmiyor";
      $("banner").hidden = false;
      $("banner").textContent = "Merkez bağlantısı koptu; yeniden bağlanılıyor…";
      if (!gotState) showEmpty("Merkeze bağlanılamıyor…");
    },
  });

  K.socket("/ws/live", {
    onOpen() { K.setPill($("wsl"), true, "Ses akışı bağlı"); },
    onMessage(ev) {
      if (typeof ev.data === "string") { try { onText(JSON.parse(ev.data)); } catch (err) { console.error(err); } }
      else onPcm(ev.data);
    },
    onClose() { K.setPill($("wsl"), false, "Ses akışı koptu"); },
  }, "arraybuffer");
})();
