/* Kadem destesine özel çizimler; her ölçü kayıt defterinden (values.js) gelir, elle sayı yok. */
(function () {
  'use strict';
  const D = window.DeckData;
  const NS = 'http://www.w3.org/2000/svg';

  /* Koşullu satırlar (values.js DECK_FLAGS): true göster, false kaldır, başka değer göster + KOŞULLU etiketi. */
  const FL = window.DECK_FLAGS || {};
  document.querySelectorAll('[data-if]').forEach((el) => {
    const s = FL[el.dataset.if];
    if (s === false) el.remove();
    else if (s !== true) el.classList.add('kosullu');
  });

  /* ölçü şeritleri: genişlik = değer / tam şerit */
  document.querySelectorAll('.mfill[data-bar]').forEach((el) => {
    const v = D.val(el.dataset.bar), of = D.val(el.dataset.of);
    el.style.width = (100 * Math.min(1, v / of)).toFixed(3) + '%';
  });

  /* Şerit (slayt 4) ve merdiven (slayt 6): parça i, kesim i..i+1 arasında. Kalınlık kbps ile doğrusal:
     data-of değeri 300 px (yoksa ilk değer), en ince 1,5 px. data-levels verilirse parçanın orta çizgisi o y'de.
     Her parçanın son T pikselinde kalınlık ve yükseklik bir sonrakine yumuşakça geçer. data-paint: parça başına sınıf. */
  document.querySelectorAll('svg[data-ribbon]').forEach((svg) => {
    const vals = svg.dataset.ribbon.split(' ').map((k) => D.val(k));
    const ref = svg.dataset.of ? D.val(svg.dataset.of) : vals[0];
    const cuts = svg.dataset.cuts.split(' ').map(Number);
    const n = vals.length;
    const levels = svg.dataset.levels ? svg.dataset.levels.split(' ').map(Number) : vals.map(() => 200);
    const paint = svg.dataset.paint ? svg.dataset.paint.split(' ') : vals.map((_, i) => (i ? 'r-pen' : 'r-ink'));
    const T = Number(svg.dataset.t || 90);
    const half = vals.map((v) => Math.max(.75, (v * 300) / ref / 2));
    const ease = (t) => t * t * (3 - 2 * t);
    const at = (arr, x) => {
      let i = 0;
      while (i < n - 1 && x >= cuts[i + 1]) i++;
      const b = cuts[i + 1];
      if (i < n - 1 && x > b - T) return arr[i] + (arr[i + 1] - arr[i]) * ease((x - (b - T)) / T);
      return arr[i];
    };
    const outline = (x0, x1) => {
      const xs = [];
      for (let x = x0; x < x1; x += 4) xs.push(x);
      xs.push(x1);
      const pt = (x, sign) => { const q = Math.min(x, x1 - .01); return `${x},${(at(levels, q) + sign * at(half, q)).toFixed(2)}`; };
      const top = xs.map((x) => pt(x, -1));
      const bot = xs.slice().reverse().map((x) => pt(x, 1));
      return 'M' + top.join(' L') + ' L' + bot.join(' L') + ' Z';
    };
    svg.textContent = '';
    for (let i = 0; i < n;) {
      let j = i;
      while (j + 1 < n && paint[j + 1] === paint[i]) j++;
      const p = document.createElementNS(NS, 'path');
      p.setAttribute('class', paint[i]);
      p.setAttribute('d', outline(cuts[i], cuts[j + 1]));
      svg.appendChild(p);
      i = j + 1;
    }
  });

  /* Kareler (slayt 8): alan bayt ile orantılı; kenar = data-full * kök(değer / data-of). */
  document.querySelectorAll('[data-sq-of]').forEach((box) => {
    const of = D.val(box.dataset.sqOf), full = Number(box.dataset.sqFull);
    box.querySelectorAll('[data-sq]').forEach((el) => {
      const side = Math.max(4, full * Math.sqrt(D.val(el.dataset.sq) / of));
      el.style.width = el.style.height = side.toFixed(1) + 'px';
    });
  });

  /* Arama noktaları (slayt 7): her nokta bir arama, sayı kayıt defterinden. */
  document.querySelectorAll('[data-calls]').forEach((el) => {
    const n = Math.round(D.val(el.dataset.calls));
    el.innerHTML = '<i></i>'.repeat(n);
  });
})();
