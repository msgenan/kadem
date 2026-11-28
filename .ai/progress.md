# Kadem ilerleme (Süreç kartı tutar)

## Şu an
- **Saat:** 28 Kas 12:49
- **Aktif kilometre taşı:** M1 iskelet (son 13:00); M0 (son 11:00) kapanmadı.
- **Durum:** Genel ÇOK İYİ. M1 tamam; M2 kodu birleşti (plan 18:00). M0'da #2 (Salih kapatacak), #3 açık.
  M3/M4 PR'ları testçide: #43, #44, #45; #15 yazarda.
- **En büyük risk:** #3 ağ doğrulanmadan M1 bitti ölçütü ("Mac'te söylenen cümle Windows'ta duyuluyor") sınanamaz.
  İkinci risk: #40/#41 testçisiz birleşti (lider incelemesi).
- **Çalışan:** #15 yazarda; testçide #43 (#35), #44 (#18), #45 (#16). Sahip kararı: Salih'in PR'ları da testçiden geçer.
- **Atama:** sahip #11-#15, #17, #12, #13, #27, #29; Salih #2, #7, #8, #16, #18, #35 (Windows kodek ölçümü); ikisi #3, #19.
- **Sahipten bekleyen:** gerçek mikrofon denemesi; #3 ağ (Salih ile).
- **Salih'e not (lider):** merkez peer_in_use'da yeniden bağlanmalı, busy nedenlerini ayırmalı.
- **Öndeyiz (ses hattı):** M1 ses tamam; M2'den #9, #10 kapandı, #11 aşama 1 bitti; M3'ten #14 Mimi codec birleşti (issue #15 ve #35 bitince kapanır). **Gerideyiz (merkez):** #7.
- **Sıradaki sabit an:** 13:00 öğle, 14:00-16:00 mentörler.

## Günlük
- 11:20 Süreç kartı açıldı. Kilometre taşları: M0 2 açık/2 kapalı, M1 4/1, M2 5/0, M3 3/0, M4 2/0, M5 1/0.
  Açık PR: #25 (7-senaryo). Main son commit 45fe4f2.
- 11:21 Lider: main 45fe4f2, bekleyen ses PR'ı yok. #25 incelendi, içerik uygun, CI kırmızı (pyright piper.__file__ tipi,
  dal main gerisinde), yorum PR'da. #27 açıldı (ortak, P2, sözleşme ses yolu örneği). Yöneticiye #4 ve #9 verildi.
  Risk: #12 -> #10 bağımlılığı.
- 11:29 Lider: PR #28 AnlamPacket birleşti, #9 kapandı, main 4750290 (10 sn <=148 bayt, 50 test). #29 açıldı (ortak: vurgu MSB
  önce, n_words, sözlük v1), #27 ile tek docs PR'ı, sahip onayı bekliyor. #4 yazarda; #10 yöneticiye.
- 11:41 Lider: PR #30 relay birleşti, #4 kapandı, main 5ca5b3e (30 test, canlı daraltma denendi). PR #31 (#10) testçi
  onaylı, sahip kararıyla düzeltme turunda (sayılar alt sınır, 'mahsur var' = en az 1). #6 yazarda. #29'da sözleşme
  açıklamaları birikiyor, sahip onayı bekliyor.
- 11:46 Lider: PR #31 alan çıkarma birleşti, #10 kapandı (118 test, senaryo 40/40, eşik 35). #32 edge testçide, #11 aşama 1
  yazarda. #25 CI hâlâ kırmızı.
- 11:47 Lider: PR #32 edge birleşti, #6 kapandı, main 7ea44fa (bas-konuş + kademe 1 relay üstünden uçtan uca, 118/118).
  M1 ses hattı tamam. #14 Mimi yazara verildi. Sıra: #11 aşama 2, #15.
- 11:57 Lider: PR #33 (#11 aşama 1, main c42745e) ve PR #34 (#14 Mimi codec, main 2bb17f0; Mac CPU 0,08x gerçek zamanlı)
  birleşti. Sahip kararıyla akış yavaşladı, yeni görev sahibe sorulacak. Atamalar yapıldı (yukarıda). Açık kart yok.
- 11:58 Lider: #11 ve #14 bilerek açık. #11 aşama 2 sahip onayında. #14'ün kalan maddesi (kademe 2'ye zorlanmış aramada Windows'ta
  ses anlaşılır) #15 ve #35 bitince kapanır.
- 12:02 Lider: PR #36 center iskeleti (Salih, #8 kapandı) ve PR #37 sözleşme açıklamaları (#27, #29 kapandı) birleşti, main f5a99d2.
  #38 açıldı (ortak, P0, M2), sahip (a) seçeneğini onayladı. Yönetici kart açamıyor: sahip yönetici bölmesine 'aç' yazmalı.
- 12:12 Lider: PR #39 birleşti, #38 kapandı, main 7a1ea19 (call_incoming'e link, merkeze call_busy_notice; sözleşme güncel,
  sahip onaylı). Merkezin notice işlemesi Salih'te. #11 aşama 2 sürüyor. Sahip için durum sayfası kuruldu (Süreç scratchpad).
- 12:30 M1 sayımı: açık P0 yalnız #7, PR #25 yeşil (CLEAN). M0: #2, #3 açık. Yeşil PR'lar: #40 (#13, Salih), #41 (#12, Salih),
  #42 (#11 aşama 2). Gecikme yok; kesme önerisi gerekmiyor.
- 12:31 Lider: PR #25 birleşti (main 578c02e), #7 kapandı; M1 P0 kodu tamam, kalan #3 ağ denemesi. #2'yi Salih kapatacak (#35 sürüyor).
  #42 testçide; sıra #42, #40, #41.
- 12:40 Lider: PR #42 birleşti (#11 aşama 2, main 89165a3): Kadem açıkken her kademede intro+utterance, kademe 3 sessiz,
  dinleyici Piper ile okuyor. #11 Windows tarafı (#16 /live + #35) için açık. #15 sahip onayında.
- 12:49 Lider: PR #40 (#13) ve #41 (#12) birleşti, main 9a50f1f (lider incelemesi, testçisiz). Sahip kararı: Salih'in PR'ları da
  testçiden geçer. Testçide #43, #44, #45; #15 yazarda.
- 12:57 Sahip: öğle arasında da bilgisayar başındalar; onay gereken işler beklemez.
- 13:00 Sahip: hackathon kaynakları (sunucu, SMS, santral, Claude API) için lider ayrı araştırma kartı açacak; rapor sonrası lider
  gözden geçirir, sahiple karar. Süreç önerisi: önce sunucu (#3 riski), SMS mentör yanıtından sonra.
- 13:01 Lider: araştırma issue #48 açıldı, yöneticiye verildi (Opus); rapor sonrası lider + sahip karar.
- 14:35 Lider: PR #50 birleşti, #48 kapandı (main 1b4028d, .ai/research-resources.md). Öneri: 1) relay sunucuda + SSH tüneli
  (~1 sa, uv kurulumu sahip onayı), 2) sunuma tek SMS + kodek karşılaştırması, 3) Claude olay özeti (P2), 4) teyit SMS/TTS
  isteğe bağlı, 5) canlı SMS kademesi ve santral yok. Kararlar sahipte. Sürüyor: #49, #17.
- 14:48 Süreç kontrolü: #44 birleşti (b018ad3, #18 kayıt aracı). Açık PR: #43, #45, #49, #51. Liderden son mesaj ~14:25.
- 14:56 Lider: PR #52 relay sunucuda birleşti (systemd, yalnız 127.0.0.1:8800, SSH tüneli; iki tünelden arama geçti; docs/server.md).
  #3 yalnız Windows merkezin tünel araması için açık (Salih anahtar eklemeli). Testçide #49, #51. Salih: #43 README adı, #45 sözleşme
  eki + metin. Demo notu: peer 112 tekil, dinleyici açıkken merkez bağlanamaz.
- 15:08 Lider: PR #49 birleşti, #15 kapandı (main d34a939): %0-15 kayıpta gidip gelme yok, bant 64->3->0,8->64'te kademe
  1->2->3->2->1; Sahne 1 parçaları main'de. #51 ölçüm aracı birleşti (Refs #17, insan kaydı bekliyor). #54 sözleşme (sahip onaylı).
  Salih'in tünel anahtarı eklendi. Yeni #55 (P1, Mimi thread no_grad). Açık kart yok. Bekleyen: #3 Windows tünel araması, #43, #45.
- 15:45 Lider: PR #45 Salih paneli + sözleşme 6.1/6.2 eki birleşti (sahip onaylı; #16, #47 kapandı, main a0254da). Meşgul alt satırı
  küçük fix (Sonnet). #43 Salih: README adı + çakışma. #58 demo.md testçide; sunum yazarda (Higgsfield üretimi başladı).
- 15:45 Lider: panel-mesgul fix'i Opus'a çevrildi (sahip kuralı: görsel iş Opus).
- 17:14 Süreç kontrolü (lider özeti gelmeden): main 902a8a4. Birleşenler: #60/#61 panel ve arayan sayfası yeniden tasarım, #62/#65/#67 Claude
  ile olay özeti, #64 README, #66 düzeltme. Yeni issue: #68 (merkez /live kademe 2 sessiz, PR #69), #63, #57 (taşsız). M3 2/3,
  M0'da yalnız #3. Genel İYİ'ye indi: iki makine uçtan uca denenmedi, #68.
- 17:15 Lider düzeltmesi: iki makine uçtan uca DENENDİ (16:45-16:55, sunucu relay + tünel): kademe 1 260 kare 0 kayıp Windows merkeze
  ulaştı, kademe 3 yazı merkezde göründü. Eksik: Salih kulak teyidi, kademe 2 sesi (#68, PR #69 testçide), otomatik kademe adımı.
  Açık kartlar: testci-68, yazar-63, yazar-19-sunum (Higgsfield varyantı sahipte). Genel yeniden ÇOK İYİ.
- 17:20 Lider: PR #69 birleşti, #68 kapandı (main c04b68e): merkez /live kademe 2 çözüyor; Mac'te 1-2-3-2-1 tek çağrıda kesintisiz,
  kademe 2 WER 0,26. Windows'ta Salih main'i çekince demo adım 7 tekrar (CUDA için #43, yoksa CPU).
- 17:31 M2 sayımı (son 18:00): açık P0 #35 (PR #43 Salih, Windows CUDA) ve #11 (Windows ucu); ikisi #43'e bağlı. Öneri: 18:00'e
  birleşmezse #35 ve #11 M3'e (23:00) kaysın; kesme yok, demo Mac'te ve Windows CPU'da çalışıyor. Taşsız: #57 (P1), #63 (P2).
- 17:31 Lider: #63 -> M3, #57 -> M4 (isteğe bağlı). #35/#11 Windows ucunun M3'e kayması sahibe soruluyor.
- 17:49 Lider: PR #43 birleşti (Salih Windows kodekleri, squash, main 34eef2e). #35 Salih'in Windows ölçüm tablosuyla, #11/#14 Windows
  demo adım 7 (kademe 2 sesi) yapılınca kapanır. M3'e kaydırma sorusu düştü. Takip: CUDA'da Mimi ilk kare ~300 ms.
- 18:00 M2 süresi doldu: açık #11, #35 (Salih'in Windows adımlarına bağlı, risk yok). Sahip mentörlerden santral/SIP geçidi önerisi
  getirdi; Süreç zaman sınırlı deneme önerdi, lidere iletim sahip onayını bekliyor.
- 19:08 Sahip kararı: mevcut iş donduruldu, yeni plana geçiş (baz istasyonu-omurga geçidi, santral/SIP). Lidere: kartları güvenli
  noktada durdur, dalları push et, progress'i main'e işle, 'snapshot-app-1800' etiketi, sonra lider ve yönetici kapansın.
