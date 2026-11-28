// Sahne 2 comparison panel: Kadem off | Kadem on, fed by WS /ws/panel (contract 6.2).
"use strict";

(() => {
  const K = Kadem;
  const SIDE_TEXT = {
    off: { title: "Kadem <b>KAPALI</b>", sub: "Simüle hat, bugünkü gibi: yalnız normal ses, hat dolunca meşgul" },
    on: { title: "Kadem <b>AÇIK</b>", sub: "Ses → yapay zekâ codec'i → anlam paketi" },
  };
  const TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
  const ATTRIBUTION = '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> katkıcıları';
  const DEFAULT_VIEW = [[40.98, 28.728], 16]; // Avcılar, the scenario neighbourhood
  // Offline backdrop: one image exported by hand from openstreetmap.org (Share → Image) for this
  // box, saved as vendor/avcilar-osm.png. Used only when tiles fail; never bulk-download tiles.
  const OFFLINE_IMAGE = "/static/vendor/avcilar-osm.png";
  const OFFLINE_BOUNDS = [[40.9735, 28.7195], [40.9862, 28.737]];

  const sidesEl = document.getElementById("sides");
  const tpl = document.getElementById("side-tpl");
  const relayPill = document.getElementById("relay");
  const wsPill = document.getElementById("ws");
  const banner = document.getElementById("banner");
  let gotState = false;

  const sides = {};
  for (const name of ["off", "on"]) {
    const node = tpl.content.firstElementChild.cloneNode(true);
    node.classList.add(name);
    node.querySelector("h2").innerHTML = SIDE_TEXT[name].title;
    node.querySelector(".side-head p").textContent = SIDE_TEXT[name].sub;
    sidesEl.appendChild(node);
    const f = (key) => node.querySelector(`[data-f="${key}"]`);
    sides[name] = { name, node, f, map: null, markers: new Map(), selected: null, fitted: 0, userMoved: false };
  }

  // --- map ---------------------------------------------------------------------------------

  function initMap(side) {
    const note = side.f("map-note");
    if (!window.L) {
      note.textContent = "Harita kütüphanesi yüklenemedi; olay listesi tam çalışıyor.";
      return;
    }
    const map = L.map(side.node.querySelector(".map"), { zoomControl: false, attributionControl: true });
    map.setView(...DEFAULT_VIEW);
    L.control.zoom({ position: "topright" }).addTo(map);
    map.attributionControl.setPrefix(false);
    L.control.scale({ position: "bottomleft", imperial: false }).addTo(map);
    let loaded = 0;
    let failed = 0;
    const tiles = L.tileLayer(TILE_URL, { maxZoom: 19, attribution: ATTRIBUTION });
    tiles.on("tileload", () => { loaded++; side.f("tile-note").hidden = true; });
    tiles.on("tileerror", () => { failed++; if (!loaded && failed >= 2) goOffline(side, tiles); });
    tiles.addTo(map);
    side.map = map;
    // Leaflet measures its box once; when the page opens hidden or the window resizes, measure
    // again and refit, otherwise the fit is computed for a 0-px map and shows the whole world.
    new ResizeObserver(() => {
      map.invalidateSize();
      if (!side.userMoved) { side.fitted = 0; renderMap(side, side.incidents || []); }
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
  // The incident dots and the list keep working either way.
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

  function radius(reports) {
    return 9 + 5 * Math.sqrt(reports);
  }

  function renderMap(side, incidents) {
    side.incidents = incidents;
    const note = side.f("map-note");
    if (!side.map) return;
    const located = incidents.filter((i) => i.lat != null && i.lon != null);
    const seen = new Set();
    // `idx` is the list rank (all incidents), so the map's #N matches the list.
    incidents.forEach((inc, idx) => {
      if (inc.lat == null || inc.lon == null) return;
      seen.add(inc.id);
      const color = K.BAND_COLOR[K.band(inc.priority)];
      const style = { radius: radius(inc.reports), color: inc.live ? "#f43f5e" : "#0d1117", weight: inc.live ? 4 : 2, fillColor: color, fillOpacity: 0.85 };
      let m = side.markers.get(inc.id);
      if (!m) {
        m = L.circleMarker([inc.lat, inc.lon], style).addTo(side.map);
        m.on("click", () => select(side, inc.id, false));
        side.markers.set(inc.id, m);
      } else {
        m.setLatLng([inc.lat, inc.lon]);
        m.setStyle(style);
        m.setRadius(style.radius);
      }
      const tip = `<b>#${idx + 1} · ${Math.round(inc.priority)} puan</b><br>${inc.reports} bildirim${inc.live ? " · CANLI" : ""}`;
      if (m.getTooltip()) m.setTooltipContent(tip);
      else m.bindTooltip(tip, { direction: "top", offset: [0, -6] });
      if (inc.id === side.selected) m.bringToFront();
    });
    for (const [id, m] of side.markers) {
      if (!seen.has(id)) { m.remove(); side.markers.delete(id); }
    }
    const box = side.map.getSize();
    if (located.length && located.length !== side.fitted && !side.userMoved && box.x > 0 && box.y > 0) {
      const bounds = L.latLngBounds(located.map((i) => [i.lat, i.lon]));
      side.map.fitBounds(bounds.pad(0.35), { maxZoom: 17, animate: side.fitted > 0 });
      side.fitted = located.length;
    }
    if (located.length) {
      note.hidden = true;
    } else if (incidents.length) {
      note.hidden = false;
      note.textContent = side.name === "off"
        ? "Konum yok: Kadem kapalıyken adres ancak ses dinlenince öğrenilir."
        : "Olayların konumu henüz gelmedi.";
    } else {
      note.hidden = false;
      note.textContent = gotState ? "Henüz olay yok." : "Merkeze bağlanılıyor…";
    }
  }

  // --- list --------------------------------------------------------------------------------

  function partsHtml(inc) {
    const p = inc.priority_parts || {};
    const out = [];
    const item = (label, value, pts) => `<span>${label} <b>${value}</b>${pts ? ` <em>+${Math.round(pts)}</em>` : ""}</span>`;
    out.push(item("Enkaz altında", K.count(inc.trapped), p.trapped));
    out.push(item("Yaralı", K.count(inc.injured), p.injured));
    const hz = K.hazardNames(inc.hazards);
    out.push(item("Tehlike", hz.length ? K.esc(hz.join(", ")) : "yok", p.hazards));
    out.push(item("Bildirim", inc.reports, p.reports));
    return out.join("");
  }

  function incidentHtml(inc, idx) {
    const color = K.BAND_COLOR[K.band(inc.priority)];
    const chips = [];
    if (inc.live) chips.push('<span class="chip live">CANLI</span>');
    if (inc.reports >= 2) chips.push(`<span class="chip">${inc.reports} kişi aynı binayı bildiriyor</span>`);
    let title;
    if (inc.lat == null) {
      title = `${K.esc(inc.labels[0] || "Arayan")} <span class="chip warn">konum bilinmiyor · ses dinlenmeli</span>`;
    } else {
      title = `${K.esc(K.BAND_NAME[K.band(inc.priority)])} · ${inc.people == null ? "kişi sayısı bilinmiyor" : `${K.count(inc.people)} kişi`}`;
    }
    const parts = inc.lat == null && !inc.text ? '<div class="parts"><span>Anlam paketi yok: bilgi yalnız seste</span></div>' : `<div class="parts">${partsHtml(inc)}</div>`;
    return `<li data-id="${K.esc(inc.id)}" style="--pc:${color}" class="${inc.id === sides[inc.side].selected ? "sel" : ""}">
      <div class="rank num">${idx + 1}</div>
      <div class="score"><b class="num">${Math.round(inc.priority)}</b><small>puan</small></div>
      <div class="body">
        <div class="title">${title}${chips.join("")}</div>
        ${parts}
        ${inc.text ? `<div class="text">“${K.esc(inc.text)}”</div>` : ""}
      </div></li>`;
  }

  function renderList(side, incidents) {
    const list = side.f("list");
    const empty = side.f("empty");
    list.innerHTML = incidents.map(incidentHtml).join("");
    const reports = incidents.reduce((n, i) => n + i.reports, 0);
    side.f("list-s").textContent = incidents.length ? `${reports} bildirim → ${incidents.length} olay` : "";
    empty.hidden = incidents.length > 0;
    list.hidden = incidents.length === 0;
    if (!gotState) empty.textContent = "Merkeze bağlanılıyor…";
    else empty.textContent = side.name === "off"
      ? "Henüz ulaşan arama yok."
      : "Henüz bildirim yok. Yük üretici başlayınca olaylar burada belirir.";
  }

  function select(side, id, fromList) {
    side.selected = side.selected === id ? null : id;
    side.f("list").querySelectorAll("li").forEach((li) => li.classList.toggle("sel", li.dataset.id === side.selected));
    const m = side.markers.get(id);
    if (side.selected && m && fromList) { side.map.panTo(m.getLatLng()); m.openTooltip(); }
    if (side.selected && !fromList) side.f("list").querySelector(`li[data-id="${CSS.escape(id)}"]`)?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  for (const side of Object.values(sides)) {
    side.f("list").addEventListener("click", (ev) => {
      const li = ev.target.closest("li[data-id]");
      if (li) select(side, li.dataset.id, true);
    });
  }

  // --- counters ----------------------------------------------------------------------------

  function renderCounters(side, c) {
    const f = side.f;
    f("callers").textContent = K.count(c.callers);
    f("calls-s").textContent = c.calls ? `${c.calls} arama hatta alındı${c.live ? ` · ${c.live} canlı` : ""}` : "";
    f("reached").textContent = K.count(c.reached);
    f("reached-bar").style.width = c.callers ? `${(100 * c.reached) / c.callers}%` : "0";
    f("busy").textContent = K.count(c.busy);
    // "meşgul yok" only when nothing else to say; both facts go on separate lines (CSS pre-line)
    const busyLines = [];
    if (c.busy_signals) busyLines.push(`${c.busy_signals} meşgul sinyali`);
    if (c.fallbacks) busyLines.push(`${c.fallbacks} kademe düşürme`);
    f("busy-s").textContent = busyLines.length ? busyLines.join("\n") : "meşgul yok";
    f("first").innerHTML = c.first_info_median_ms == null ? "—" : `${K.seconds(c.first_info_median_ms)}<span class="unit">sn</span>`;
    f("first-s").textContent = c.first_info_ms?.length ? `ilk aramadan · ${c.first_info_ms.length} arayan` : "ilk aramadan ilk bilgiye";
  }

  const EMPTY_COUNTERS = { callers: 0, calls: 0, reached: 0, busy: 0, busy_signals: 0, first_info_ms: [], first_info_median_ms: null, live: 0 };

  function render(state) {
    gotState = true;
    K.setPill(relayPill, state.relay?.connected, state.relay?.connected ? "Aktarıcı bağlı" : "Aktarıcı bağlı değil");
    showBanner(state.relay?.connected ? "" : "Aktarıcıya (relay) bağlı değil: yeni aramalar gelmez. Merkez yeniden bağlanmayı deniyor.");
    for (const side of Object.values(sides)) {
      const incidents = (state.incidents || []).filter((i) => i.side === side.name);
      renderCounters(side, state.sides?.[side.name] || EMPTY_COUNTERS);
      renderList(side, incidents);
      renderMap(side, incidents);
    }
  }

  function showBanner(text) {
    banner.hidden = !text;
    banner.textContent = text;
  }

  // --- wiring ------------------------------------------------------------------------------

  for (const side of Object.values(sides)) initMap(side);
  for (const side of Object.values(sides)) { renderList(side, []); renderMap(side, []); }

  K.socket("/ws/panel", {
    onOpen() {
      K.setPill(wsPill, true, "Panel canlı");
      sidesEl.classList.remove("stale");
    },
    onMessage(ev) {
      try { render(JSON.parse(ev.data)); } catch (err) { console.error("bad state", err); }
    },
    onClose() {
      K.setPill(wsPill, false, "Panel: bağlantı koptu");
      relayPill.className = "pill";
      relayPill.textContent = "Aktarıcı: bilinmiyor";
      if (gotState) sidesEl.classList.add("stale");
      showBanner("Merkez bağlantısı koptu. Son görülen durum soluk gösteriliyor; yeniden bağlanılıyor…");
    },
  });

  document.getElementById("reset").addEventListener("click", async () => {
    if (!confirm("Tüm aramalar ve olaylar silinsin mi? (provalar arası)")) return;
    for (const side of Object.values(sides)) { side.fitted = 0; side.userMoved = false; side.selected = null; }
    await fetch("/api/reset", { method: "POST" });
  });
})();
