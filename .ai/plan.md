# Kadem — hackathon planı (IZUVERSE, 28-29 Kasım 2026)

## Ne gösteriyoruz
Kadem: bağlantı daraldığında aramayı koparmayan, bağlantının taşıyabileceği boyuta kendiliğinden indiren katman.
Kademe 1 Opus 6 kbps, kademe 2 Mimi 1,1 kbps, kademe 3 anlam modu (yazı + tonlama + konum/kişi/yaralı; 10 sn ≈ 150 bayt).

Demo üç iddiayı ekranda sayıyla kanıtlar:
1. **Kopmuyor** — aynı daraltılmış şebekede Kadem kapalı arama kopar, Kadem açık arama geçer. Bant ve kademe çizgisi canlı akar; bağlantı düzelince kademe geri çıkar.
2. **Tıkalı hatta herkes geçiyor (112, deprem anı)** — 40 arayan aynı anda aynı daraltılmış hattan (gerçek aktarıcı) 112'yi arar. Kadem kapalı: ulaşan/meşgul sayısı. Kadem açık: ulaşan sayısı, ilk bilginin süresi, 40 bildirim → olaylar (birleştirme + öncelik). Birleştirme, anlam paketinin yazı ve alan taşımasının getirdiği ek faydadır.
3. **Anlam kaybolmuyor** — kendi seslerimizle 20 Türkçe cümle; her kademe için bayt ve kelime hata oranı tablosu.

Dürüstlük notları (sunumda söylenir): şebeke simülasyon; sahte arayanların sesi önceden kaydedilmiş ve yazıya önceden çevrilmiş (gerçekte her telefon kendi çevirisini aynı anda yapar).

## Mimari
- Mac = arayan, Windows = 112 operatörü. Her iki makinede aynı Python uygulaması (yerel uygulama); mikrofon/hoparlör tarayıcıda.
- Aktarıcı (şebeke simülatörü) Mac'te: bant, gecikme, kayıp, kapasite. Kadem kapalıyken yeni arama yalnız ses kapasitesi varsa kabul edilir, yoksa meşgul. Kadem açıkken her arama ölçer ve kademesini seçer.
- Stack: Python 3.12 + uv, FastAPI + WebSocket; Opus için PyAV; Mimi için `moshi`; ses tanıma Mac'te mlx-whisper, Windows'ta faster-whisper (large-v3-turbo); seslendirme Piper Türkçe (yedek: tarayıcı sesi); arayüz düz HTML/JS; harita Leaflet + OSM; ölçüm jiwer.
- Önce bas-konuş; akış yalnız iskelet sağlamsa gece.
- Paket şeması ve mesajlar `docs/contract.md`'de; M0'da sabitlenir, değişiklik issue ile.

## Hatlar
- **Ses hattı (Mac):** yerel uygulama, aktarıcı, üç kademe, ölçüm ve kendiliğinden geçiş, Kadem aç/kapa, ölçüm tablosu.
- **Merkez hattı (Windows):** 40 arayan senaryosu, yük üretici (Kadem açık/kapalı), merkez (alma, birleştirme, öncelik), karşılaştırma ekranı + harita.
- **Ortak:** sözleşme, entegrasyon, sunum (görsel kısım Opus), prova.

## Saatlik plan
Sınırlar: 29 Kas 09:00 özellik kapanır, 12:30 kod donar, 14:00 sunum (sıra erken olabilir).

1. **M0 · 28 Kas 10:15-11:00 — başlangıç**
   - Repo, `docs/contract.md`, AGENTS.md, issue'lar ve etiketler açılır.
   - Ses hattı: Mimi Türkçe denemesi. Merkez hattı: uv/Python, CUDA'da faster-whisper denemesi, Windows güvenlik duvarında Python izni.
   - İki makine etkinlik wifi'ında birbirini görüyor mu; görmüyorsa telefon hotspot'u.
   - Bitti: sözleşme main'de; Mimi kararı verildi (kötüyse yedek EnCodec 1,5 kbps); iki makine birbirine ulaşıyor.
2. **M1 · 11:00-13:00 — iskelet**
   - Ses hattı: yerel uygulama + aktarıcı (bant/kayıp/kapasite) + kademe 1 Opus bas-konuş + Kadem aç/kapa düğmesi.
   - Merkez hattı: 40 arayan senaryosu (Türkçe metinler, tek İstanbul mahallesinde gerçek koordinatlar, ~6 olay), merkez alma uç noktası + liste + sayaç; ses için geçici Piper kayıtları.
   - Bitti: Mac'te söylenen cümle Windows'ta duyuluyor; merkez 40 bildirimi listeliyor.
3. **13:00-16:00 — öğle + mentörler (ikiniz de katılın)**
   - Ajanlar iyi tanımlı issue'larda çalışır: paket kodlayıcı + testleri (ses), birleştirme kuralı + testleri ve Leaflet iskeleti (merkez).
   - Mentörlere: ağ, sahne düzeni, sponsor (Solveline STT/TTS) kullanımının puana etkisi.
4. **M2 · 16:00-18:00 — anlam modu ve yük üretici**
   - Ses hattı: kademe 3 (ses tanıma → yazı + tonlama + konum/kişi/yaralı → ≤200 bayt paket; karşıda yazı + seslendirme).
   - Merkez hattı: yük üretici 40 arayanı aktarıcıdan geçirir (iki mod); sayaçlar: ulaşan, meşgul, ilk bilgi süresi; birleştirme + öncelik.
   - Bitti: paket boyutu ekranda, karşıda okunuyor; Kadem kapalı/açık sayaçları ölçülüyor.
5. **M3 · 19:00-23:00 — geçiş ve karşılaştırma ekranı**
   - Ses hattı: kademe 2 (Mimi), bağlantı ölçümü, histerezisli kendiliğinden geçiş, canlı bant + kademe grafiği.
   - Merkez hattı: ikiye bölünmüş karşılaştırma ekranı + harita; canlı arama olaylara katılıyor.
   - Bitti: Sahne 1 ve Sahne 2 baştan sona oynuyor.
6. **M4 · 23:00-03:00 — ölçüm ve gerçek kayıtlar**
   - Ses hattı: 20 cümle kaydı + ölçüm tablosu (Sahne 3); iskelet sağlamsa akış.
   - Merkez hattı: 40 arayanın gerçek ses kayıtları (iki ses) ve önceden yazıya çevirme; panel durumları (boş, yükleniyor, hata).
   - Bitti: tablo hazır; üç sahne bir kez uçtan uca koştu.
7. **03:00-07:00 — nöbetli uyku** (biri 03-05, öbürü 05-07). Uyanık olan yalnız risksiz iş: README, testler.
8. **M5 · 07:00-09:00 — prova ve kapanış**
   - İki tam prova + düzeltmeler; ölçülen sayılar sunuma; **yedek demo videosu**.
   - 09:00 özellik kapanır.
9. **29 Kas 10:00-12:30** — sunum son hâli, prova, mentörlere demo; yalnız küçük düzeltme. 12:30 kod donar.
10. **13:45** — iki dizüstü, hotspot, mikrofon, ses kontrolü. **14:00 sunum.**

## Issue akışı
- Etiketler: `hat:ses`, `hat:merkez`, `ortak`, `P0/P1/P2`; kilometre taşları M0-M5 (son saatleriyle).
- Issue = ajan brifi: amaç, dosyalar, sözleşmedeki yer, bitti ölçütü, nasıl denenir.
- Dal `<no>-kisa-ad`, PR "Closes #n", öbürü göz atar ve birleştirir; main her an demo yapılabilir.
- Commit İngilizce, `feat:/fix:` önekli; Claude ortak yazar olarak geçmez.

## Riskler
- Mimi Türkçede kötü → EnCodec 1,5 kbps, sunumdaki sayı güncellenir.
- Piper Windows'ta sorun → tarayıcı sesi (Türkçe ses paketi M0'da kontrol).
- Harita tile'ları internetsiz → önbellek ya da sabit görsel.
- Canlı demo çöker → yedek video.
- Mac diskinde 16 GB boş: model indirmeleri ~4 GB, dikkat.
