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
  const SLOW_MS = 15000;
  K.icons(document);

  // Kademe merdiveni: the current tier is the lit step, tiers this call already used are marked.
  const tiersSeen = new Set();
  function renderTier(tier, active) {
    const stair = $("tier");
    stair.dataset.t = tier ?? "";
    stair.classList.toggle("idle", !active);
    if (active && tier) tiersSeen.add(tier);
    stair.querySelectorAll(".step").forEach((el) => {
      const t = Number(el.dataset.t);
      el.classList.toggle("now", !!active && t === tier);
      el.classList.toggle("was", !!active && t !== tier && tiersSeen.has(t));
    });
    stair.setAttribute("aria-label", active && tier ? `${K.TIERS[tier] || `Kademe ${tier}`}, şu an` : "Kademe: arama yok");
  }

  function setField(id, value) {
    const el = $(id);
    el.textContent = value;
    el.classList.toggle("unset", value === "—");
  }

  // --- state snapshot (call, fields, incident) ----------------------------------------------

  function liveReport(state) {
    const live = (state.reports || []).filter((r) => r.live);
    return live.filter((r) => !r.ended).at(-1) || live.at(-1) || null;
  }

  function renderState(state) {
    gotState = true;
    K.setPill($("relay"), !!state.relay?.connected, state.relay?.connected ? "Aktarıcı bağlı" : "Aktarıcı bağlı değil");
    showBanner(state.relay?.connected ? "" : "Aktarıcıya (relay) bağlı değil: yeni arama gelmez. Merkez yeniden bağlanmayı deniyor.");
    const r = liveReport(state);
    if (!r) {
      $("who").textContent = "Canlı arama bekleniyor";
      renderTier(null, false);
      $("live-chip").hidden = true;
      if (!utterances.length) showEmpty("Henüz canlı arama yok", "Mac'teki arayan 112'yi aradığında yazı burada akar", "phone");
      return;
    }
    if (r.call_id !== current) {
      current = r.call_id;
      utterances = r.text ? [{ kind: "utterance", text: r.text, tier: r.tier }] : [];
      seededUntil = r.text ? r.received_ms : null;
      seen = new Set();
      unavailable.clear();
      tiersSeen.clear();
      renderTranscript();
    }
    $("who").textContent = `${r.label || r.caller_id || r.call_id}${r.ended ? " · kapandı" : ""}`;
    $("live-chip").hidden = r.ended;
    renderTier(r.tier, !r.ended);
    const nf5 = (v) => v.toLocaleString("tr-TR", { minimumFractionDigits: 5, maximumFractionDigits: 5 });
    setField("f-loc", r.lat == null ? "—" : `${nf5(r.lat)}, ${nf5(r.lon)}`);
    setField("f-people", r.people == null ? "—" : K.count(r.people));
    setField("f-trapped", r.trapped == null ? "—" : K.count(r.trapped));
    setField("f-injured", r.injured == null ? "—" : K.count(r.injured));
    const hz = K.hazardNames(r.hazards);
    setField("f-hazards", hz.length ? hz.join(", ") : "—");
    setField("f-first", r.t_first_info_ms == null ? "—" : `${K.seconds(r.t_first_info_ms - r.t_call_ms)} sn`);
    renderIncident(state, r);
    if (!utterances.length) {
      if (r.kadem) showEmpty("Arayan konuşunca yazı burada akar", "Her konuşma telefonda yazıya çevrilip sesin yanında gelir", "mic");
      else showEmpty("Kadem kapalı: bu aramada yazı yok", "Bilgi yalnız seste; sesi açıp dinleyin", "volume");
    }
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
    el.innerHTML = `<b class="big num">${Math.round(inc.priority)}</b><div class="tx"><b>Sırada ${idx + 1}., ${K.esc(K.BAND_NAME[K.band(inc.priority)])}</b>puan, ` +
      (others > 0 ? `${inc.reports} kişi aynı binayı bildiriyor` : "bu konumdan ilk bildirim") + "</div>";
  }

  // --- transcript ---------------------------------------------------------------------------

  function showEmpty(text, sub, ic) {
    $("transcript").innerHTML = `<div class="empty">${ic ? icon(ic, 32) : ""}${K.esc(text)}${sub ? `<small>${K.esc(sub)}</small>` : ""}</div>`;
  }

  function renderTranscript() {
    const el = $("transcript");
    const items = utterances.filter((u) => u.text);
    if (!items.length) return;
    el.innerHTML = items.map((u) => `<div class="utt"><small>${u.kind === "intro" ? "İlk bilgi" : K.esc(K.TIERS[u.tier] || "")}</small><p>${K.esc(u.text)}</p></div>`).join("");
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
      $("audio-label").textContent = "Sesi aç";
      return;
    }
    const ctx = new AudioContext({ sampleRate: SAMPLE_RATE });
    audio = { ctx, next: 0 };
    $("audio-label").textContent = "Sesi kapat";
    $("audio-note").textContent = unavailable.size ? $("audio-note").textContent : "Kademe 1 (Opus) ve kademe 2 (Mimi) sesi merkezde çözülüp çalınıyor.";
  });

  function showBanner(text) {
    const b = $("banner");
    b.hidden = !text;
    b.innerHTML = text ? `${icon("unplug", 22)}<span>${K.esc(text)}</span>` : "";
  }

  // --- wiring --------------------------------------------------------------------------------

  showEmpty("Merkeze bağlanılıyor", "", "loader");
  setTimeout(() => { if (!gotState) showEmpty("Merkezden yanıt yok", "Merkez çalışıyor mu? Sayfa yeniden bağlanmayı deniyor.", "alert"); }, SLOW_MS);

  // Before the first connection the pills say "bağlanıyor"; "koptu" only after a connection was lost.
  let statusOpened = false, audioOpened = false;
  K.socket("/ws/panel", {
    onOpen() { statusOpened = true; K.setPill($("ws"), true, "Durum canlı"); showBanner(""); },
    onMessage(ev) { try { renderState(JSON.parse(ev.data)); } catch (err) { console.error(err); } },
    onClose() {
      if (statusOpened) K.setPill($("ws"), false, "Durum: bağlantı koptu");
      else K.setPill($("ws"), null, "Durum: bağlanıyor");
      K.setPill($("relay"), null, "Aktarıcı: bilinmiyor");
      showBanner(statusOpened ? "Merkez bağlantısı koptu; yeniden bağlanılıyor." : "Merkeze bağlanılamıyor; yeniden deneniyor.");
      if (!gotState) showEmpty("Merkeze bağlanılamıyor", "Merkez çalışıyor mu? Sayfa yeniden bağlanmayı deniyor.", "alert");
    },
  });

  K.socket("/ws/live", {
    onOpen() { audioOpened = true; K.setPill($("wsl"), true, "Ses akışı bağlı"); },
    onMessage(ev) {
      if (typeof ev.data === "string") { try { onText(JSON.parse(ev.data)); } catch (err) { console.error(err); } }
      else onPcm(ev.data);
    },
    onClose() {
      if (audioOpened) K.setPill($("wsl"), false, "Ses akışı koptu");
      else K.setPill($("wsl"), null, "Ses akışı: bağlanıyor");
    },
  }, "arraybuffer");
})();
