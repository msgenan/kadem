// Sahne 2 comparison panel: Kadem off | Kadem on, fed by WS /ws/panel (contract 6.2).
"use strict";

(() => {
  const K = Kadem;
  const SIDE_TEXT = {
    off: { state: "kapalı", sub: "Simüle hat: yalnız normal ses, hat dolunca meşgul" },
    on: { state: "açık", sub: "Simüle hat: hat daraldıkça ses, codec, anlam paketi" },
  };
  const TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
  const ATTRIBUTION = '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> katkıcıları';
  const DEFAULT_VIEW = [[40.98, 28.728], 16]; // Avcılar, the scenario neighbourhood
  // Offline backdrop: one image exported by hand from openstreetmap.org (Share → Image) for this
  // box, saved as vendor/avcilar-osm.png. Used only when tiles fail; never bulk-download tiles.
  const OFFLINE_IMAGE = "/static/vendor/avcilar-osm.png";
  const OFFLINE_BOUNDS = [[40.9735, 28.7195], [40.9862, 28.737]];
  const SLOW_MS = 15000; // "taking longer than expected" on the first connection

  const sidesEl = document.getElementById("sides");
  const tpl = document.getElementById("side-tpl");
  const relayPill = document.getElementById("relay");
  const wsPill = document.getElementById("ws");
  const banner = document.getElementById("banner");
  let gotState = false;
  let slow = false;
  K.icons(document.querySelector("header.top"));

  const sides = {};
  for (const name of ["off", "on"]) {
    const node = tpl.content.firstElementChild.cloneNode(true);
    node.classList.add(name);
    node.querySelector(".state").textContent = SIDE_TEXT[name].state;
    node.querySelector(".side-head p").textContent = SIDE_TEXT[name].sub;
    sidesEl.appendChild(node);
    const f = (key) => node.querySelector(`[data-f="${key}"]`);
    sides[name] = { name, node, f, map: null, markers: new Map(), selected: null, fitted: 0, userMoved: false, incidents: [] };
  }

  // --- map ---------------------------------------------------------------------------------

  function initMap(side) {
    if (!window.L) {
      side.noMap = true;
      return;
    }
    const map = L.map(side.node.querySelector(".map"), { zoomControl: false, attributionControl: true });
    map.setView(...DEFAULT_VIEW);
    L.control.zoom({ position: "topleft" }).addTo(map);
    map.attributionControl.setPrefix(false);
    let loaded = 0;
    let failed = 0;
    const tiles = L.tileLayer(TILE_URL, { maxZoom: 19, attribution: ATTRIBUTION });
    tiles.on("tileload", () => { loaded++; if (!side.offline) side.f("tile-note").hidden = true; });
    tiles.on("tileerror", () => { failed++; if (!loaded && failed >= 2) goOffline(side, tiles); });
    tiles.addTo(map);
    side.map = map;
    // Leaflet measures its box once; when the page opens hidden or the window resizes, measure
    // again and refit, otherwise the fit is computed for a 0-px map and shows the whole world.
    new ResizeObserver(() => {
      map.invalidateSize();
      if (!side.userMoved) { side.fitted = 0; renderMap(side, side.incidents); }
    }).observe(side.node.querySelector(".map"));
    if (!navigator.onLine) goOffline(side, tiles);
    // Any drag or zoom by the operator (wheel, +/- buttons, double click, keys, pinch) stops the
    // auto-fit. Leaflet's zoomstart cannot tell these from our animated fitBounds (it fires a frame
    // later), so watch the inputs themselves.
    const moved = () => { side.userMoved = true; };
    const box = side.node.querySelector(".map");
    for (const type of ["wheel", "dblclick", "keydown", "touchstart"]) {
      box.addEventListener(type, moved, { passive: true });
    }
    box.addEventListener("click", (ev) => { if (ev.target.closest(".leaflet-control-zoom")) moved(); });
    map.on("dragstart", moved);
  }

  // Tiles failed: drop them, show the hand-exported image if it is there, else a plain grid.
  // The incident numbers and the list keep working either way.
  function goOffline(side, tiles) {
    if (side.offline) return;
    side.offline = true;
    tiles.remove();
    side.node.querySelector(".map").classList.add("offline");
    const note = side.f("tile-note");
    note.hidden = false;
    note.textContent = "İnternet yok: sade harita. Noktalar ve liste çalışıyor.";
    const img = new Image();
    img.onload = () => {
      L.imageOverlay(OFFLINE_IMAGE, OFFLINE_BOUNDS, { attribution: ATTRIBUTION }).addTo(side.map).bringToBack();
      note.textContent = "İnternet yok: kaydedilmiş harita görüntüsü. Noktalar ve liste çalışıyor.";
    };
    img.src = OFFLINE_IMAGE;
  }

  const markerSize = (reports) => Math.round(28 + 6 * Math.sqrt(reports));

  function markerIcon(inc, idx, selected) {
    const size = markerSize(inc.reports);
    const cls = ["mk", inc.live ? "live" : "", selected ? "sel" : ""].join(" ").trim();
    return L.divIcon({
      className: "",
      iconSize: [size, size],
      html: `<div class="${cls}" style="--pc:${K.BAND_COLOR[K.band(inc.priority)]};font-size:${Math.round(size * 0.44)}px">${idx + 1}</div>`,
    });
  }

  function setMapNote(side, html) {
    const note = side.f("map-note");
    note.hidden = !html;
    if (html) note.innerHTML = html;
  }

  function renderMap(side, incidents) {
    side.incidents = incidents;
    const located = incidents.filter((i) => i.lat != null && i.lon != null);
    side.f("legend").hidden = !located.length || !side.map;
    if (located.length && side.map) {
      setMapNote(side, "");
    } else if (incidents.length) {
      setMapNote(side, side.name === "off"
        ? `${icon("map-off", 32)}Haritada nokta yok<small>Simüle hatta adres ancak ses dinlenince öğrenilir</small>`
        : `${icon("map-pin", 32)}Konumlar henüz gelmedi`);
    } else {
      setMapNote(side, ""); // loading and empty are told once, in the list
    }
    if (side.noMap) {
      if (located.length) setMapNote(side, `${icon("map-off", 32)}Harita kütüphanesi yüklenemedi<small>Öncelik listesi tam çalışıyor</small>`);
      return;
    }
    if (!side.map) return;
    const seen = new Set();
    // `idx` is the list rank (all incidents), so the map's number matches the list.
    incidents.forEach((inc, idx) => {
      if (inc.lat == null || inc.lon == null) return;
      seen.add(inc.id);
      const selected = inc.id === side.selected;
      let m = side.markers.get(inc.id);
      if (!m) {
        m = L.marker([inc.lat, inc.lon], { icon: markerIcon(inc, idx, selected), keyboard: false }).addTo(side.map);
        m.on("click", () => select(side, m.incId, false));
        side.markers.set(inc.id, m);
      } else {
        m.setLatLng([inc.lat, inc.lon]);
        m.setIcon(markerIcon(inc, idx, selected));
      }
      m.incId = inc.id;
      // higher ranks on top; the selected one above all
      m.setZIndexOffset(selected ? 10000 : 1000 - idx);
      const tip = `<b>${idx + 1}. ${K.esc(K.BAND_NAME[K.band(inc.priority)])}, ${Math.round(inc.priority)} puan</b><br>${inc.reports} bildirim${inc.live ? ", canlı" : ""}`;
      if (m.getTooltip()) m.setTooltipContent(tip);
      else m.bindTooltip(tip, { direction: "top", offset: [0, -markerSize(inc.reports) / 2] });
    });
    for (const [id, m] of side.markers) {
      if (!seen.has(id)) { m.remove(); side.markers.delete(id); }
    }
    const box = side.map.getSize();
    if (located.length && located.length !== side.fitted && !side.userMoved && box.x > 0 && box.y > 0) {
      const bounds = L.latLngBounds(located.map((i) => [i.lat, i.lon]));
      const rail = side.node.querySelector(".rail").offsetWidth;
      side.map.fitBounds(bounds, { paddingTopLeft: [64, 64], paddingBottomRight: [rail + 64, 64], maxZoom: 17, animate: side.fitted > 0 });
      side.fitted = located.length;
    }
  }

  // --- list --------------------------------------------------------------------------------

  function partsText(inc) {
    const p = inc.priority_parts || {};
    const hz = K.hazardNames(inc.hazards);
    const html = `Enkaz altında <b class="num">${K.count(inc.trapped)}</b> · Yaralı <b class="num">${K.count(inc.injured)}</b>` +
      (hz.length ? ` · <b>${K.esc(hz.join(", "))}</b>` : "");
    const title = `Puan: enkaz +${Math.round(p.trapped || 0)}, yaralı +${Math.round(p.injured || 0)}, tehlike +${Math.round(p.hazards || 0)}, bildirim +${Math.round(p.reports || 0)}`;
    return { html, title };
  }

  // Contract 6.2 `summary` replaces the first report's quote (the template quotes it too). Two lines
  // in the list, the whole text on the selected row; the source is a small label in front.
  const SUMMARY_SOURCE = { claude: "Claude", template: "şablon" };
  function summaryHtml(inc) {
    if (!inc.summary) return inc.text ? `<div class="quote">“${K.esc(inc.text)}”</div>` : "";
    const src = SUMMARY_SOURCE[inc.summary_source] || inc.summary_source || "";
    return `<p class="sum" title="${K.esc(inc.summary)}"><span class="src">${K.esc(src)}</span>${K.esc(inc.summary)}</p>`;
  }

  function incidentHtml(inc, idx) {
    const b = K.band(inc.priority);
    const color = K.BAND_COLOR[b];
    const live = inc.live ? '<span class="live-tag">Canlı</span>' : "";
    const sel = inc.id === sides[inc.side].selected ? " sel" : "";
    if (inc.lat == null) {
      const body = inc.text
        ? `<div class="quote">“${K.esc(inc.text)}”</div>`
        : '<div class="quote">Bilgi yalnız seste, operatör dinlemeli</div>';
      return `<li data-id="${K.esc(inc.id)}" class="unknown${sel}" style="--pc:${color}" tabindex="0">
        <span class="rank num">${idx + 1}</span>
        <div class="body"><div class="title">${K.esc(inc.labels[0] || "Arayan")}<span class="meta">konum yok</span>${live}</div>${body}</div>
        <div class="score"><b class="num">${Math.round(inc.priority)}</b><small>puan</small></div></li>`;
    }
    const people = inc.people == null ? "kişi bilinmiyor" : `${K.count(inc.people)} kişi`;
    const parts = partsText(inc);
    return `<li data-id="${K.esc(inc.id)}" class="${sel.trim()}" style="--pc:${color}" tabindex="0">
      <span class="rank num">${idx + 1}</span>
      <div class="body">
        <div class="title">${people}<span class="meta num">${inc.reports > 1 ? `${inc.reports} kişi aynı binayı bildiriyor` : "tek bildirim"}</span>${live}</div>
        <div class="parts" title="${parts.title}">${parts.html}</div>
      </div>
      <div class="score"><b class="num">${Math.round(inc.priority)}</b><small>${K.esc(K.BAND_NAME[b])}</small></div>
      ${summaryHtml(inc)}</li>`;
  }

  function renderList(side, incidents) {
    const list = side.f("list");
    const empty = side.f("empty");
    const html = incidents.map(incidentHtml).join("");
    // Every snapshot calls this; redraw only when a row changed, and give keyboard focus back to the
    // same incident, otherwise a focused row loses focus to <body> on each update.
    if (html !== side.listHtml) {
      const focused = list.contains(document.activeElement) ? document.activeElement.closest("li[data-id]")?.dataset.id : null;
      list.innerHTML = html;
      side.listHtml = html;
      if (focused) list.querySelector(`li[data-id="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
    }
    const reports = incidents.reduce((n, i) => n + i.reports, 0);
    side.f("list-s").textContent = incidents.length ? `${reports} bildirim, ${incidents.length} olay` : "";
    empty.hidden = incidents.length > 0;
    list.hidden = incidents.length === 0;
    if (!gotState) {
      empty.innerHTML = slow
        ? `${icon("alert", 28)}Merkezden yanıt yok<small>Merkez çalışıyor mu? Yeniden bağlanılıyor.</small>`
        : `${icon("loader", 28)}Merkeze bağlanılıyor`;
    } else if (side.name === "off") {
      empty.innerHTML = `${icon("phone-off", 28)}Henüz ulaşan arama yok<small>Yük üretici <b>--kadem off</b> ile başlayınca ulaşan aramalar burada sıralanır</small>`;
    } else {
      empty.innerHTML = `${icon("phone", 28)}Henüz bildirim yok<small>Yük üretici <b>--kadem on</b> ile başlayınca olaylar burada belirir</small>`;
    }
  }

  function select(side, id, fromList) {
    side.selected = side.selected === id ? null : id;
    side.f("list").querySelectorAll("li").forEach((li) => li.classList.toggle("sel", li.dataset.id === side.selected));
    renderMap(side, side.incidents);
    const m = side.markers.get(id);
    if (side.selected && m && fromList) { side.map.panTo(m.getLatLng()); m.openTooltip(); }
    if (side.selected && !fromList) side.f("list").querySelector(`li[data-id="${CSS.escape(id)}"]`)?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  for (const side of Object.values(sides)) {
    const list = side.f("list");
    list.addEventListener("click", (ev) => {
      const li = ev.target.closest("li[data-id]");
      if (li) select(side, li.dataset.id, true);
    });
    list.addEventListener("keydown", (ev) => {
      if (ev.key !== "Enter" && ev.key !== " ") return;
      const li = ev.target.closest("li[data-id]");
      if (li) { ev.preventDefault(); select(side, li.dataset.id, true); }
    });
  }

  // --- counters and the strip -------------------------------------------------------------

  // Signature: every caller is a dot on a log time axis (call -> first info); the unreached sit in a gutter.
  // Dots that would overlap stack upwards. The strip keeps its height, so when a side's dots would
  // not fit, both sides' dots shrink alike (same scale, so the two strips stay comparable). No dot is
  // ever dropped: the caption says every dot is a caller.
  const STRIP = { H: 88, AX: 66, R: 6, STEP: 13, CAP: 16 };
  const STRIP_SCALES = [1, 0.85, 0.7, 0.6, 0.5, 0.42];

  function stripLayout(side, c, scale) {
    const W = Math.max(side.f("strip").clientWidth, 400);
    const G0 = W - 300, X0 = 4, X1 = G0 - 40;
    const lo = Math.log10(0.05), hi = Math.log10(30);
    const x = (ms) => X0 + ((Math.log10(Math.max(ms, 50) / 1000) - lo) / (hi - lo)) * (X1 - X0);
    const R = STRIP.R * scale, STEP = STRIP.STEP * scale;
    const times = (c.first_info_ms || []).slice().sort((a, b) => a - b);
    const dots = [];
    for (const t of times) {
      const cx = x(t);
      let row = 0;
      while (dots.some((p) => p.row === row && Math.abs(p.cx - cx) < STEP)) row++;
      dots.push({ cx, row });
    }
    const miss = Math.max(0, (c.callers || 0) - times.length);
    const perRow = Math.max(1, Math.floor((W - G0 - 8) / STEP));
    const cy = (row) => STRIP.AX - R - 2 - row * STEP;
    const dotRows = dots.reduce((n, p) => Math.max(n, p.row + 1), 0);
    const gutterRows = Math.ceil(miss / perRow);
    // the gutter sits under the right-aligned caption, the time axis does not
    const fits = (!dotRows || cy(dotRows - 1) - R >= 0) && (!gutterRows || cy(gutterRows - 1) - R >= STRIP.CAP);
    return { W, G0, X0, X1, x, R, STEP, cy, dots, times, miss, perRow, fits };
  }

  function stripSvg(side, c, scale) {
    const { W, G0, X0, X1, x, R, STEP, cy, dots, times, miss, perRow } = stripLayout(side, c, scale);
    const color = side.name === "off" ? "var(--off)" : "var(--on)";
    let marks = dots.map((p) => `<circle cx="${p.cx.toFixed(1)}" cy="${cy(p.row).toFixed(1)}" r="${R}" fill="${color}"/>`).join("");
    for (let i = 0; i < miss; i++) {
      const gx = G0 + 8 + (i % perRow) * STEP;
      marks += `<circle cx="${gx.toFixed(1)}" cy="${cy(Math.floor(i / perRow)).toFixed(1)}" r="${R - 0.5 * scale}" fill="none" stroke="var(--muted)" stroke-width="${1.5 * Math.max(scale, 0.7)}"/>`;
    }
    const { H, AX } = STRIP;
    const ticks = [[100, "0,1 sn"], [1000, "1 sn"], [10000, "10 sn"]].map(([ms, l]) =>
      `<line x1="${x(ms)}" x2="${x(ms)}" y1="${AX}" y2="${AX + 5}" stroke="var(--line-strong)"/><text x="${x(ms)}" y="${AX + 20}" text-anchor="middle">${l}</text>`).join("");
    const label = `Her nokta bir arayan: aramadan ilk bilgiye geçen süre. ${times.length} arayan bilgi verdi, ${miss} arayan ulaşmadı.`;
    side.f("strip").innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${label}">
      <text class="cap" x="${W}" y="12" text-anchor="end">Her nokta bir arayan: aramadan ilk bilgiye</text>
      <line x1="${X0}" x2="${X1}" y1="${AX}" y2="${AX}" stroke="var(--line-strong)"/>${ticks}
      <line x1="${G0}" x2="${W}" y1="${AX}" y2="${AX}" stroke="var(--line-strong)" stroke-dasharray="3 4"/>
      <text x="${G0}" y="${AX + 20}">ulaşmadı: ${miss}</text>${marks}</svg>`;
  }

  // Both strips with one scale: the largest at which every side's dots fit (else the smallest).
  function renderStrips() {
    const shown = Object.values(sides).filter((s) => gotState && s.counters?.callers);
    for (const s of Object.values(sides)) if (!shown.includes(s)) s.f("strip").innerHTML = "";
    if (!shown.length) return;
    const scale = STRIP_SCALES.find((k) => shown.every((s) => stripLayout(s, s.counters, k).fits)) ?? STRIP_SCALES.at(-1);
    for (const s of shown) stripSvg(s, s.counters, scale);
  }

  function renderCounters(side, c) {
    const f = side.f;
    const known = gotState;
    f("callers").textContent = known ? K.count(c.callers) : "—";
    f("reached").textContent = known ? K.count(c.reached) : "—";
    f("first").innerHTML = c.first_info_median_ms == null ? "—" : `${K.seconds(c.first_info_median_ms)}<span class="unit">sn</span>`;
    let notes = "";
    if (known && c.callers) {
      notes = side.name === "off"
        ? `<div><b>${K.count(c.busy)}</b> arayan meşgul aldı</div><div>${K.count(c.busy_signals)} meşgul sinyali</div>`
        // #59: on the Kadem-on side a step-down is not a busy signal; name busy signals only when there are some
        : `<div><b>${K.count(c.fallbacks)}</b> arayan kademe düşürdü</div>${c.busy_signals ? `<div>${K.count(c.busy_signals)} meşgul sinyali</div>` : ""}`;
      if (c.live) notes += `<div><span class="live-tag">${c.live} canlı arama</span></div>`;
    } else if (known) {
      notes = "<div>Henüz arama yok</div>";
    }
    f("notes").innerHTML = notes;
    side.node.classList.toggle("nodata", !known || !c.callers);
  }

  const EMPTY_COUNTERS = { callers: 0, calls: 0, reached: 0, busy: 0, busy_signals: 0, fallbacks: 0, first_info_ms: [], first_info_median_ms: null, live: 0 };

  function render(state) {
    gotState = true;
    K.setPill(relayPill, !!state.relay?.connected, state.relay?.connected ? "Aktarıcı bağlı" : "Aktarıcı bağlı değil");
    showBanner(state.relay?.connected ? "" : "Aktarıcıya (relay) bağlı değil: yeni aramalar gelmez. Merkez yeniden bağlanmayı deniyor.");
    for (const side of Object.values(sides)) {
      const incidents = (state.incidents || []).filter((i) => i.side === side.name);
      side.counters = state.sides?.[side.name] || EMPTY_COUNTERS;
      renderCounters(side, side.counters);
      renderList(side, incidents);
      renderMap(side, incidents);
    }
    renderStrips();
  }

  function showBanner(text) {
    banner.hidden = !text;
    banner.innerHTML = text ? `${icon("unplug", 22)}<span>${K.esc(text)}</span>` : "";
  }

  // --- wiring ------------------------------------------------------------------------------

  for (const side of Object.values(sides)) initMap(side);
  const paintWaiting = () => {
    for (const side of Object.values(sides)) { renderCounters(side, EMPTY_COUNTERS); renderList(side, []); renderMap(side, []); }
    renderStrips();
  };
  paintWaiting();
  setTimeout(() => { if (!gotState) { slow = true; paintWaiting(); } }, SLOW_MS);
  new ResizeObserver(() => { if (gotState) renderStrips(); }).observe(sidesEl);

  let panelUp = false; // "koptu" only for a connection that was up
  K.socket("/ws/panel", {
    onOpen() {
      panelUp = true;
      K.setPill(wsPill, true, "Panel canlı");
      sidesEl.classList.remove("stale");
    },
    onMessage(ev) {
      try { render(JSON.parse(ev.data)); } catch (err) { console.error("bad state", err); }
    },
    onClose() {
      K.setPill(wsPill, false, panelUp ? "Panel: bağlantı koptu" : "Panel: bağlanılamıyor");
      K.setPill(relayPill, null, "Aktarıcı: bilinmiyor");
      if (gotState) sidesEl.classList.add("stale");
      showBanner(gotState
        ? "Merkez bağlantısı koptu. Son görülen durum soluk gösteriliyor; yeniden bağlanılıyor."
        : "Merkeze bağlanılamıyor. Merkez çalışıyor mu? Yeniden deneniyor.");
    },
  });

  document.getElementById("reset").addEventListener("click", async () => {
    if (!confirm("Tüm aramalar ve olaylar silinsin mi? (provalar arası)")) return;
    for (const side of Object.values(sides)) { side.fitted = 0; side.userMoved = false; side.selected = null; }
    await fetch("/api/reset", { method: "POST" });
  });
})();
