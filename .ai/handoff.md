# Kadem devir notu (28 Kas 22:47, kart sıfırlaması öncesi son hâl)

Yeni açılan her kart önce `.ai/cards/ortak.md`, sonra bu dosyayı okur. Ayrıntı gerekirse: `.ai/plan-gateway.md`,
`docs/contract.md`, `docs/gateway.md`, `docs/server.md`, `.ai/research/gateway-*.md`, `.ai/progress.md` (günlük).

## Ne yapıyoruz (tek paragraf)
Kadem uygulamasız çalışan bir ses katmanı: iki sıradan telefon görüşürken aradaki dar hat (afette daralan baz istasyonu
omurgası) daraldıkça her yön kendi kademesine iner: kademe 1 Opus, kademe 2 Mimi (yapay zekâ kodeki), kademe 3 anlam
(yazı + tonlama, karşıda Piper ile okunur). Görüşme kopmaz. **112 plandan tamamen çıktı.** Demo: sahip ile Salih
arasında iki telefonla görüşme; kullanım alanları (afet, kırsal, uydu, kalabalık) sunumda anlatılır.

## Mimari (demo)
```
santral (ncvav, ortak hesap) --dışarı arama--> sahibin telefonu  /  Salih'in telefonu
   | SIP (dahili 201 / 202)
sunucu: Asterisk (AudioSocket) + relay (dar hat simülasyonu, 127.0.0.1:8800, SSH tüneli)
   | ssh -R tünelleri
geçit A (Mac: Whisper, Mimi, Opus, Piper)  <-- a-b / b-a ayrı relay çağrıları -->  geçit B (Salih'in Windows'u, GPU)
```
Sunucu zayıf (4 eski vCPU, 3,8 GB, GPU yok): modeller dizüstülerde. Üretim hikâyesi: yakın geçit baz istasyonunda
(MEC), uzak geçit çekirdek şebekede (IMS); dizüstüler bu sunucuların yerini tutuyor.

## Sahip kararları (özet)
- K1 telefon bacağı sunucuda Asterisk; K2 **sistem arar** (santral sahibi ve Salih'i dışarı arar; ortak numara
  0212 945 42 34 başka ekibin asistanına gidiyor, 992 kuralına dokunulmaz); K3 ses yalnız konuşurken (VAD);
  K4 lider + yönetici, kritik yol Opus, testçi/mekanik Sonnet, kart sınırı yok, kota engel değil.
- Sorunsuz PR'ları lider sormadan birleştirir; sözleşme değişikliği sahip (+ Salih) onayıyla.
- Hat çerçevesi ikili (binary); hat şifreli (seal, ChaCha20-Poly1305); içeriksiz log; KVKK: saklamıyoruz, normal
  görüşmede veri yurt dışına çıkmaz.
- Sahne planı: 1 iki yönlü görüşme + canlı daraltma (1-2-3-2-1), 2 aynı hatta kaç görüşme sığar (G.711/AMR/Kadem,
  32 kbps, yük üretici), 3 ölçüm tablosu (8 kHz, bayt + WER). Panel ayrı pencere, SMS yedekte.

## Sırlar ve kişisel veri
- Mac: `/Users/msgenan/projects/kadem/.env` (git dışı): sunucu, Claude, SMS, santral, `PBX_EXT_A/B` + şifreleri.
- Sunucu: `/etc/kadem/kadem.env` (root, 600): dahili şifreleri + `KADEM_PHONE_A/B` (numaraları sahip yazar;
  hackathon sonunda silinir). Hiçbir değer repoya, issue'ya, mesaja, log'a girmez.
- Santral paneli ortak: yalnız 201/202 bizim; şifreyle girişi sahip yapar.

## Durum (22:47)
- N1, N2 bitti. N3 (son 29 Kas 03:00): 24 işin 13'ü kapalı. Main d5a9d10 (`snapshot-gateway` etiketi).
- **Sahne 1 gerçek telefonlarla çalışıyor.** 22:28 ilk görüşme; 22:39-22:42 tam tur: santral sahibi ve Salih'i aradı,
  geçit A (Mac) + B (Salih'in Windows'u), iki yönde kademe 1-2-3-2-1, kopma yok, 0 düşen kare (7 510), relay içi
  gecikme k1 ~85 ms, k2 ~200 ms, daralma anında 0,85-1,8 sn. İkili çerçeve: k1 hat üstü 31,5k -> 9,3k B/10 sn.
- Sunucu: Asterisk 20.6, 201/202 kayıtlı, iptables yalnız santral, relay a168e53, `/etc/kadem/kadem.env` numaralar
  dahil (hackathon sonu silinir). Mac'te geçit A ve tüneller kapalı (tura başlarken yeniden açılır; `docs/gateway.md`).
- Açık PR'lar:
  - #138 (#118 Mimi to_thread, dal `118-mimi-thread` 4337a25): testçi modelsiz onayladı, **main ile çakışıyor**,
    main'e göre güncellenip birleşecek.
  - #142 draft (#132 mühür + kısa anons, dal `132-app-seal` d58e59d): kalan gerçek model turu ve hat üstü bayt.
  - #146 draft (#130 ölçüm betiği, dal `130-tier3-latency` e0c3489): Ölçüm 3 ve Whisper düzeltmesi yapılmadı.
  - #124 (Salih, canlı panel): sahibin görünüm onayı bekliyor.
- Duran worktree'ler (birleşmemiş, silme): `kadem-wt-118`, `kadem-wt-130`, `kadem-wt-132`. Açık geçici kart yok.
- Yedek: eski uygulama demosu `snapshot-app-1800` etiketinde.

## Sıradaki adımlar (öncelik sırasıyla)
1. #144 kademe 1 kalitesi + gecikme (sahip izlenimi), #145 kademe geçişleri pürüzsüz.
2. #137 kuru koşu bulguları; #138 main'e göre güncelle ve birleştir; #143 sözleşme 1/8.3 metni.
3. #130 kademe 3 gecikmesi (#146'dan devam), #142 mühür turu; panel #124 sahip onayı.
4. Sahne 2 kapasite (#84), Sahne 3 ölçüm (#17, #18).
5. 03:00-07:00 nöbetli uyku; 07:00-09:00 iki prova + yedek video (#19); 09:00 özellik kapanışı, 12:30 kod dondurma,
   13:45 sahne kontrolü, 14:00 sunum.

## Sıfırlama sırası
1. Lider: açık işler güvenli noktada dursun, dallar push edilsin, PR'lar ya birleşsin ya da açık listesi yazılsın.
2. Süreç: bu dosyayı son duruma günceller; lider docs PR ile main'e alır ve main'i `snapshot-gateway-<saat>` ile etiketler.
3. Bütün kartlar kapanır; `.ai/cards/open.sh` ile yeniden açılır; ilk mesaj: "ortak.md, sonra handoff.md oku".
