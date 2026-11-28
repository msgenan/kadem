// Shared helpers for the 112 center pages (panel.html, live.html). Plain JS, no build step.
"use strict";

const Kadem = (() => {
  const HAZARDS = [[1, "yangın"], [2, "gaz"], [4, "su"], [8, "elektrik"], [16, "süren çökme"]];
  const TIERS = { 1: "Kademe 1 · Normal ses", 2: "Kademe 2 · Yapay zekâ codec'i", 3: "Kademe 3 · Anlam paketi" };
  const nf1 = new Intl.NumberFormat("tr-TR", { maximumFractionDigits: 1, minimumFractionDigits: 1 });
  const nf0 = new Intl.NumberFormat("tr-TR", { maximumFractionDigits: 0 });

  function esc(s) {
    return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  }

  function hazardNames(mask) {
    return HAZARDS.filter(([bit]) => mask & bit).map(([, name]) => name);
  }

  // Seconds with one decimal ("27,4"); null -> "—".
  function seconds(ms) {
    return ms == null ? "—" : nf1.format(ms / 1000);
  }

  function count(n) {
    return n == null ? "?" : nf0.format(n);
  }

  // Priority band: 4 most urgent ... 1 lowest. Thresholds follow kadem.center.priority weights
  // (one trapped person = 30 points).
  function band(score) {
    if (score >= 120) return 4;
    if (score >= 60) return 3;
    if (score >= 25) return 2;
    return 1;
  }
  // Hex twins of --p4..--p1 in tokens.css (Leaflet markers need plain values); keep the two in sync.
  const BAND_COLOR = { 4: "#ef5b4c", 3: "#ea8a3e", 2: "#d8bd4a", 1: "#8c8c94" };
  const BAND_NAME = { 4: "çok acil", 3: "acil", 2: "öncelikli", 1: "izle" };

  // Reconnecting websocket. `handlers`: onOpen(), onMessage(ev), onClose().
  function socket(path, handlers, binaryType) {
    let ws = null;
    let delay = 500;
    function open() {
      const proto = location.protocol === "https:" ? "wss:" : "ws:";
      ws = new WebSocket(`${proto}//${location.host}${path}`);
      if (binaryType) ws.binaryType = binaryType;
      ws.onopen = () => { delay = 500; handlers.onOpen?.(); };
      ws.onmessage = (ev) => handlers.onMessage?.(ev);
      ws.onclose = () => {
        handlers.onClose?.();
        setTimeout(open, delay);
        delay = Math.min(delay * 2, 5000);
      };
      ws.onerror = () => ws.close();
    }
    open();
    return { get raw() { return ws; } };
  }

  // Status in the header: a coloured dot plus plain text. ok=true green, false red, null grey (unknown).
  function setPill(el, ok, text) {
    el.className = `status${ok == null ? "" : ok ? " ok" : " bad"}`;
    el.textContent = text;
  }

  // Replace every <span data-ic="name"> under root with the inline Lucide icon (icons.js).
  function icons(root = document, size = 18) {
    if (typeof icon !== "function") return;
    root.querySelectorAll("[data-ic]").forEach((el) => { el.outerHTML = icon(el.dataset.ic, Number(el.dataset.size) || size); });
  }

  return { esc, hazardNames, seconds, count, band, BAND_COLOR, BAND_NAME, TIERS, socket, setPill, icons };
})();
