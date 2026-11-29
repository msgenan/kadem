# Kadem devir notu (29 Kas 05:20, ikinci kart sıfırlaması; Süreç kalır)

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
  hackathon sonunda silinir). Hackathon sonunda ayrıca silinecek: sunucu `/tmp/kadem190`
  (#190 sayaç betikleri, ses yok); `kadem-asbuf-a` servisi + dialplan geri alma (`docs/server.md` 9);
  worktree `kadem-wt-17b` (ses kayıtları, sahip kararıyla). Hiçbir değer repoya, issue'ya, mesaja, log'a girmez.
- Santral paneli ortak: yalnız 201/202 bizim; şifreyle girişi sahip yapar.

## Durum (29 Kas 05:20)
- N1, N2, N3 kapandı; açıklar N4 (09:00) altında. Main e863eda (#186).
- Gece birleşenler: #166 #167 #168 #169 #173 #175 #178 #179 #180 #181 #182 #185 #186. Kapanan eski issue'lar:
  #63 #57 #14 #11 #101 #137.
- **Tur 2 (04:48-04:54), gerçek iki telefon:** kopma yok; relay içi k1 23-33 ms, k2 110 ms; inişte tepe 0,35 sn; relay
  düşen kare 0. Kadem'siz kıyas araması ile k1 aynı (tavan santral/PSTN G.711). Sahip: pıt pıt yok, tekrar yok,
  takılma yok; kalan: genel netlik, cızırtı, gecikme hissi. Mimi 16 codebook (tur 2b): Salih "robot duymadı".
- Sunucu: relay main aeb5522 sonrası (#186 relay'i değiştirmedi); `call.sh direct` kurulu (kıyas araması);
  yedek `/etc/kadem/backup-2224`. Asterisk, 201/202 ve `/etc/kadem/kadem.env` aynı.
- Kuru koşu raporu: `~/projects/_output/kadem/dryrun-0400.md`. Dinleme sayfası: `~/projects/_output/kadem/listen/index.html`.
- Deste (#19) bitti: `~/projects/kadem-deck/sunum`. Yedek video yok (provadan çıkarılacak).
- Açık PR: yalnız taslak #146 (#130 ölçüm), #142 (#132 mühür + anons). Duran worktree'ler çok
  (`ls -d ~/projects/kadem-wt-*`); birleşmiş olanları yeni lider temizler, birleşmemişleri silme.

## Sıradaki adımlar (öncelik sırasıyla)
1. **P0, 09:00'a kadar:** #187 Mimi 16 sahnede (k2 5 kbps, b-a yanlış dönüş), #188 uyarlanabilir oynatma tamponu,
   #189 play_paced hatası, #190 gecikme + cızırtı ölçümü (son 08:30).
2. **P1, 11:00'e kadar:** #171 D sesi, #177, #191 16'ya hızlı dönüş.
3. **P2:** #183 kalanı, yedek video (provadan kayıt).
4. Prova 1: 07:00 (o anki main). Prova 2: ~11:00. 12:30 kod dondurma, 13:45 sahne kontrolü, 14:00 sunum.

## Kurallar (gece öğrenilen)
- Tur ve sahnede Mac sakin: CPU açlığı ses attırır (gece yük 42'de ses kaybı). En çok 4 aktif kart.
- API anahtarı Claude Code'da kredi hatası verdi: `~/.config/kadem/anthropic_api_key.off` (kapalı); doğrudan API
  çağrısı çalışıyor.
- Yalnız metin düzelten sözleşme PR'ını lider sormadan birleştirir (#158); anlam değiştiren sözleşme sahip + Salih onayıyla.

## Sıfırlama sırası
1. Lider: açık işler güvenli noktada dursun, dallar push edilsin, PR'lar ya birleşsin ya da açık listesi yazılsın.
2. Süreç: bu dosyayı son duruma günceller ve docs PR'ını açar; yeni lider birleştirir ve main'i `snapshot-gateway-<saat>` ile etiketler.
3. Bütün kartlar kapanır; `.ai/cards/open.sh` ile yeniden açılır; ilk mesaj: "ortak.md, sonra handoff.md oku".
