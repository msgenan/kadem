/* Every figure in the deck lives here. f = format (data.js), label = chart label, src = where the number comes from.
   Only measured numbers (owner rule). M = #17 telephone run with real voices (bytes, kbps, WER; the one WER source, lead decision 29 Nov),
   R = real phone round 1, F = relay fits (src/kadem/relay/capacity.py), P = PR #135 (hat üstü, yalnız yedek).
   TUR 2: kademe 1 artık Opus 16 NB (#170). Tur 2 sayıları gelince yalnız bu dosya değişir: yuk[1], wer.t1, tur.*. */
(function () {
  const M = '#17, gerçek sesler, telefon bandı: kadem.eval --telephone --voices sahip,salih (8 kHz + G.711), 2 ses, 11 + 12 cümle, Whisper large-v3-turbo, 29 Kas 08:50';
  const R = 'gerçek telefon turu 1: iki telefon santral üzerinden, kademe 1-2-3-2-1';
  const P = 'PR #135, kadem.eval --telephone, sentetik Piper sesi, 40 cümle';
  const W = P + '; hat üstü = röle ikili çerçevesi (9 B başlık + yük), WS/TCP/IP başlıkları hariç, alt sınır';
  const F = 'relay fits, src/kadem/relay/capacity.py (sözleşme 4.4); yalnız yük, başlıklar hariç';

  /* Sahne 2 hat hızı (sahip kararı; Salih #84'te başka seçerse yalnız bu satır) ve capacity.py sabitleri */
  const hat = 32;
  const share = 0.9;                                   // ADMISSION_SHARE
  const rez = { 1: 6.0, 2: 1.1 };                      // TIER_KBPS: kabul kademe 1 için 6 kbps ayırır (Opus 16 olsa da)
  const t3def = 0.11;                                  // TIER3_KBPS_DEFAULT
  const legacy = { g711: 64.0, amr: 12.2, g729: 8.0 }; // LEGACY_KBPS
  /* M: yük, bayt / 10 sn. Kademe 1 = Opus 6 kbps taban, kademe 2 = Mimi 8 codebook (#17). */
  const yuk = { 1: 7768, 2: 1442, 3: 149 };
  /* P: yalnız yedek slayttaki hat üstü karşılaştırması (eski koşu, kendi yüküyle) */
  const yukP = { 1: 7752, 2: 1450, 3: 138 };
  const hatBin = { 1: 9278, 2: 1739, 3: 155 };
  const ek = [1, 2, 3].map((k) => hatBin[k] / yukP[k] - 1);
  const kbps = (b) => (b * 8) / 10 / 1000;              // bayt / 10 sn -> kbps
  const fit = (kbps, per) => Math.max(0, Math.floor((kbps + 1e-9) / per));

  /* Koşullu satırlar: true göster, false kaldır, 'bekliyor' göster + KOŞULLU etiketi (prova için).
     Sunumdan önce ikisi de true ya da false olmalı. */
  window.DECK_FLAGS = {
    seal: false,         // #142 sunumdan çıktı (29 Kas); mühür main'e birleşirse true; birleşmezse false (KVKK slaytındaki şifreleme satırı)
    mimi16: true,        // #174, #187: sahip kararı 29 Kas, K=16 varsayılan açık (kademe 2: hat izin verdikçe 16 katman)
  };

  window.DECK_DATA = {
    values: {
      /* M: hız (kbps) = yük x 8 / 10 sn */
      'kbps.g711': { v: 64, f: 'n0', label: 'Bugünkü telefon sesi, G.711', src: 'G.711 sabit hızı' },
      'kbps.t1': { v: kbps(yuk[1]), f: 'n2', label: 'Kademe 1, Opus (taban)', src: M + '; yük x 8 / 10 sn' },
      'kbps.t1.genis': { v: 16, f: 'n0', label: 'Kademe 1, Opus geniş hız', src: 'sözleşme 3 ve 8.4, #170: hat izin verdikçe 16 kbps' },
      'kbps.t2': { v: kbps(yuk[2]), f: 'n2', label: 'Kademe 2, Mimi', src: M + '; yük x 8 / 10 sn' },
      'kbps.t3': { v: kbps(yuk[3]), f: 'n2', label: 'Kademe 3, anlam', src: M + '; yük x 8 / 10 sn' },
      'mimi.katman': { v: 16, f: 'n0', label: 'Mimi katmanı, hat izin verdikçe', src: '#174 (birleşirse)' },

      /* M: yük bayt / 10 sn */
      'bayt.kaynak': { v: 80000, f: 'n0', label: 'Telefon sesi, G.711', src: 'G.711: 64 kbps x 10 sn / 8' },
      'bayt.t1': { v: yuk[1], f: 'n0', label: 'Kademe 1, Opus (taban)', src: M },
      'bayt.t2': { v: yuk[2], f: 'n0', label: 'Kademe 2, Mimi', src: M },
      'bayt.t3': { v: yuk[3], f: 'n0', label: 'Kademe 3, anlam', src: M },

      /* M: kelime hata oranı. Kademe 1 Opus 16 kbps bu tabloda ölçülmedi. */
      'wer.kaynak': { v: 0.138, f: 'p1', label: 'Telefon sesi, G.711', src: M },
      'wer.t1': { v: 0.258, f: 'p1', label: 'Kademe 1, Opus 6', src: M },
      'wer.t2': { v: 0.463, f: 'p1', label: 'Kademe 2, Mimi 8 katman', src: M },
      'wer.t2.16': { v: 0.258, f: 'p1', label: 'Kademe 2, Mimi 16 katman', src: M },
      'wer.t3': { v: 0.138, f: 'p1', label: 'Kademe 3, anlam', src: M },
      'eval.ses': { v: 2, f: 'n0', label: 'Gerçek ses', src: M },
      'eval.cumle': { v: 23, f: 'n0', label: 'Cümle (11 + 12)', src: M },

      /* Sahne 1 çizelgesi (lider kararı, 29 Kas): hat adımları ve beklenen kademe */
      'kbps.t1.taban': { v: 6, f: 'n0', label: 'Kademe 1, Opus taban', src: 'sözleşme 3: kabulün ayırdığı taban' },
      's1.hat.1': { v: 64, f: 'n0', label: 'Sahne 1 hat adımı 1 (kbps)', src: 'lider kararı, Sahne 1 çizelgesi' },
      's1.kad.1': { v: 1, f: 'n0', label: 'Sahne 1 adım 1 kademe', src: 'lider kararı, Sahne 1 çizelgesi' },
      's1.hat.2': { v: 10, f: 'n0', label: 'Sahne 1 hat adımı 2 (kbps)', src: 'lider kararı, Sahne 1 çizelgesi' },
      's1.kad.2': { v: 1, f: 'n0', label: 'Sahne 1 adım 2 kademe', src: 'lider kararı, Sahne 1 çizelgesi' },
      's1.hat.3': { v: 4, f: 'n0', label: 'Sahne 1 hat adımı 3 (kbps)', src: 'lider kararı, Sahne 1 çizelgesi' },
      's1.kad.3': { v: 2, f: 'n0', label: 'Sahne 1 adım 3 kademe', src: 'lider kararı, Sahne 1 çizelgesi' },
      's1.hat.4': { v: 0.6, f: 'n1', label: 'Sahne 1 hat adımı 4 (kbps)', src: 'lider kararı, Sahne 1 çizelgesi' },
      's1.kad.4': { v: 3, f: 'n0', label: 'Sahne 1 adım 4 kademe', src: 'lider kararı, Sahne 1 çizelgesi' },
      's1.hat.5': { v: 4, f: 'n0', label: 'Sahne 1 hat adımı 5 (kbps)', src: 'lider kararı, Sahne 1 çizelgesi' },
      's1.kad.5': { v: 2, f: 'n0', label: 'Sahne 1 adım 5 kademe', src: 'lider kararı, Sahne 1 çizelgesi' },
      's1.hat.6': { v: 64, f: 'n0', label: 'Sahne 1 hat adımı 6 (kbps)', src: 'lider kararı, Sahne 1 çizelgesi' },
      's1.kad.6': { v: 1, f: 'n0', label: 'Sahne 1 adım 6 kademe', src: 'lider kararı, Sahne 1 çizelgesi' },

      /* R: gerçek telefon turu */
      'tur.ek.ms': { v: 380, f: 'n0', label: "Kadem'in eklediği tek yön gecikme (ms)", src: 'prova 2, A->B, Asterisk->Asterisk, latency-hiss.md 6 (prova 1: 420; B->A 455-535 ms)' },
      'tur.k1ms': { v: 26, f: 'n0', label: 'Bunun kademe 1 röle içi payı (ms)', src: R },
      'tur.kopma': { v: 0, f: 'n0', label: 'Kopma', src: R },

      /* F: hatta sığan arama */
      'fit.hat': { v: hat, f: 'n0', label: 'Hat (kbps)', src: 'sahip kararı, Sahne 2 hat hızı' },
      'fit.g711': { v: fit(hat, legacy.g711), f: 'n0', label: 'G.711', src: F },
      'fit.amr': { v: fit(hat, legacy.amr), f: 'n0', label: 'AMR', src: F },
      'fit.g729': { v: fit(hat, legacy.g729), f: 'n0', label: 'G.729', src: F },
      'fit.t1': { v: fit(share * hat, rez[1]), f: 'n0', label: 'Kademe 1', src: F + '; hattın %90’ı ile kabul, 6 kbps ayrılır' },
      'fit.t2': { v: fit(share * hat, rez[2]), f: 'n0', label: 'Kademe 2', src: F + '; hattın %90’ı ile kabul' },
      'fit.t3': { v: fit(hat, t3def), f: 'n0', label: 'Kademe 3 (tahmin)', src: F + '; tahmin, 0,11 kbps' },

      /* P: hat üstü (yalnız yedek slayt, eski koşu) */
      'p.bayt.t1': { v: yukP[1], f: 'n0', label: 'Kademe 1 yük', src: P },
      'p.bayt.t2': { v: yukP[2], f: 'n0', label: 'Kademe 2 yük', src: P },
      'p.bayt.t3': { v: yukP[3], f: 'n0', label: 'Kademe 3 yük', src: P },
      'hat.t1': { v: hatBin[1], f: 'n0', label: 'Kademe 1 hat üstü, ikili', src: W },
      'hat.t2': { v: hatBin[2], f: 'n0', label: 'Kademe 2 hat üstü, ikili', src: W },
      'hat.t3': { v: hatBin[3], f: 'n0', label: 'Kademe 3 hat üstü, ikili', src: W },
      'hat.baslik': { v: 9, f: 'n0', label: 'İkili çerçeve başlığı (bayt / kare)', src: 'PR #125/#135, frames.HEADER_BYTES (sözleşme 4.3)' },
      'hat.ek.min': { v: Math.min(...ek), f: 'p0', label: 'Hat üstü ek yük, en düşük', src: W + '; hat.tN / yük - 1' },
      'hat.ek.max': { v: 100 * Math.max(...ek), f: 'n0', label: 'Hat üstü ek yük, en yüksek (yüzde)', src: W + '; hat.tN / yük - 1' },
    },
  };
})();
