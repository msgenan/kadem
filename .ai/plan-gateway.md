# Kadem geçit planı (28 Kas 19:40, sahip kararlarıyla)

Kaynaklar: `.ai/research/gateway-change-map.md` (iş bölümü), `gateway-architecture.md` (mimari, kapasite),
`gateway-pbx.md` (santral), `gateway-telecom.md` (çerçeve, sayılar, jüri soruları). Eski uygulama demosu
`snapshot-app-1800` etiketinde ve main'de yedek; eski sahneler bozulmaz.

## Ne gösteriyoruz
Uygulamasız Kadem: iki sıradan telefon santral üzerinden konuşur; aradaki dar hattı (afette daralan baz
istasyonu omurgası) Kadem geçit çifti taşır. Bağlantı daraldıkça her yön kendi kademesine iner (Opus, Mimi,
anlam), kopmaz. Canlı panelde yön başına: bant, kademe, kbps, paket boyutu,
gecikme, kayıp, "bu hatta kaç arama sığar" (G.711 / AMR / Kadem).

## Mimari (bu gece)
```
telefon A -> santral -> [bacak A] geçit A (Mac: Whisper, Mimi, Opus, Piper)
                                   | a-b ve b-a, ayrı relay çağrıları (sunucu, dar hat simülasyonu)
telefon B <- santral <- [bacak B] geçit B (Windows, GPU)
```
- Her yön relay'de ayrı çağrı (`link a-b` / `b-a`): relay çağrı modeli değişmez, sözleşme eklemeli.
- Modeller dizüstülerde (sunucu: 4 eski vCPU, 3,8 GB, GPU yok; Whisper large orada çalışmaz).
- Telefon bacağı (K1): sunucuda Asterisk santrale SIP ile kaydolur, aramayı açar, sesi AudioSocket ile `ssh -R`
  tüneli üzerinden dizüstüdeki geçide verir (8 kHz, 20 ms kareler). Yedek: tarayıcıda JsSIP.
- Üretim hikâyesi (sunumda): çağrı işçileri + paylaşılan GPU model sunucuları, yakın geçit baz istasyonunda (MEC),
  uzak geçit IMS ses katmanında; çok aramanın kareleri tek başlıkta toplanır.

## İşler
| # | İş | Bağımlı | Hat |
|---|---|---|---|
| G1 | `ortak` sözleşme v2: geçit rolü, iki bacaklı çift, 8 kHz bacak, ölçüm mesajı, pencere/sığan arama | - | ortak (sahip + Salih onayı) |
| G2 | Telefon sesi araçları: akışlı 8k<->16k/24k dönüştürücü, 8 kHz yazı kanalı | G1 (adlar) | ses |
| G3 | Akışlı konuşma bölütleyici (VAD) ve yankı kapısı | - | ses |
| G4 | Telefon bacağı: AudioSocket sunucusu (Python) + sahte WAV telefon | G1 | ses |
| G5 | Santral kurulumu ve çalışma kılavuzu (`docs/gateway.md`), sır yok | K1, görevli bilgisi | sahip + ses |
| G6 | Gönderen bacak: 8 kHz -> kademe 1/2/3, otomatik iniş-çıkış | G2, G3 | ses |
| G7 | Alan bacak: çözme, oynatma tamponu, Piper; yankı kapısını besler | G2, G3 | ses |
| G8 | Geçit süreci + eşleştirme; relay yön başına ölçüm ve "sığan arama" | G4, G6, G7 | ses |
| G9 | Canlı ölçüm paneli (görsel iş, Opus; sahip görünümü onaylar) | G1, G8 ölçüm anahtarları | merkez (Salih) |
| G10 | Mimi akış durumu: akış başına ayrı model (iki eşzamanlı kademe 2 birbirini bozar) | - | ses |
| G11 | Güvenlik/KVKK: dar hatta ChaCha20-Poly1305, içeriksiz log, numara özeti, açılış anonsu | G1 | ses |
| G12 | Ölçüm: `kadem.eval --telephone` (8 kHz WER), hat üstü gerçek bayt | G2 | ses |
| G13 | Yük üretici `--to` ile a-b hattını sentetik genel aramalarla doldurur (kapasite gösterimi) | G1, G8 | merkez |

Kritik yol: G1 -> (G2, G3, G10) -> (G6, G7) -> G8 -> demo. G4/G5 santral tarafında paralel, G9 sahte veriyle
paralel başlar. Santral yetişmezse: iki sahte telefon + panel. Geçit yetişmezse: eski uygulama demosu.

## Saatler
1. **19:30-20:30 · N0 karar ve ilk deneme**: sahip kararları (K1-K4), görevlilerden dahili/SIP bilgisi;
   santral yankı testi (5 dk: arama ulaşıyor mu, ses iki yönlü mü); G1 taslağı.
2. **20:30-23:00 · N1 parçalar**: G1 birleşir; G2, G3, G10 paralel; G4 sahte telefon; G9 sahte veriyle başlar.
3. **23:00-01:30 · N2 iki yön**: G6, G7; G4 gerçek bacak; G11. Bitti: iki sahte telefon tek makinede iki yönlü
   kademe 1, kademe 3 yazı iki yönde.
4. **01:30-03:00 · N3 uçtan uca**: G8; iki gerçek telefon santral üzerinden; panel canlı veride; G12, G13.
5. **03:00-07:00 · nöbetli uyku**: yalnız risksiz iş (test, README, ölçüm tekrarı).
6. **07:00-09:00 · N4 prova**: iki tam prova; yedek video (geçit demosu + uygulama demosu); sayılar sunuma.
   **09:00 özellik kapanır**, 12:30 kod donar, 13:45 sahne kontrolü, 14:00 sunum.
7. **Sunumdan sonra · kapatma** (`docs/gateway.md` bölüm 6): önce `fw.sh down` (`iptables` kuralları geri),
   Asterisk durur ve `disable`; üretilen `pjsip.conf` / `pjsip_wizard.conf` ve `/etc/kadem` (`kadem.env`, betikler)
   silinir; görevliler dahilileri ve dışarı arama iznini geri alır.

## Sahip kararları (28 Kas 19:40)
- K1 telefon bacağı: **Asterisk sunucuda** (Ubuntu paketi, AudioSocket); santrale SIP ile iki dahili olarak kaydolur,
  ses `ssh -R` ile dizüstülerdeki geçitlere gider. Sunucuda SIP ve küçük bir RTP aralığı açılır, **yalnız santralin
  IP'sine** (erişim listesi); dışarı arama yalnız iki sabit numaraya (K2, 22:10), dahili şifreleri güçlü.
  JsSIP yolu yedek.
- K2 iki telefon (28 Kas 22:10'da değişti): **sistem arar**. Sunucudaki Asterisk santraldeki 201 / 202
  dahilileri üzerinden önce sahibi (bacak A, 9092), sonra Salih'i (bacak B, 9093) dışarı arar; geçit eşleştirmesi
  aynı (A `call`, B `meet`). Akış: `docs/gateway.md` bölüm 7. Eski hâli: "ikisi de arar, dış arama yok".
  Sunucuda `scripts/pbx/` betikleriyle kurulur: `render.sh` yapılandırmayı üretir (sihirbazlar `pjsip_wizard.conf`'ta,
  `qualify` kapalı), `call.sh pair` A'yı arar, A açınca B'yi arar; `call.sh echo-a/echo-b` yankı testi; `fw.sh
  up/down/show` güvenlik duvarı. Değerler (santral adresi, dahili, parola, numara) yalnız sunucuda
  `/etc/kadem/kadem.env` (root, `600`), sahip girer. Asterisk 20.6 kuruldu, iki dahili `Registered` (28 Kas).
- K3 kademe 1-2 sesi: **yalnız konuşurken** (VAD), karşıda hafif arka plan sesi.
- K4 kartlar: **lider + yönetici yeniden açılır**, yazar ve testçiler Opus (akşam kararıyla güncellendi); Salih G13 ve G9.

## Sahip kararları (28 Kas, akşam)
- Geçit B Salih'in Windows'u. G9 panel Salih'te.
- 112 yeni demodan ve geçit kodundan çıktı (19:56); merkez/112 paneli ve olay özeti yalnız yedek uygulama demosunda.
- K2 (22:10): ortak DID başka bir ekibin sesli asistanına gidiyor ve o kurala dokunulmaz; telefonlara dışarı
  aramayla ulaşılır (#139). Numaralar yalnız sunucuda; dahililerin dışarı arama izni ve bakiye görevlilere sorulur.
- Kota: kritik yol (G6, G7, G8) ve görsel iş Opus; testçiler ve mekanik işler Sonnet; aynı anda en çok 3 kart.

## Sahne planı
1. **İki yönlü görüşme ve canlı daraltma**: kademe 1 -> 2 -> 3 -> 2 -> 1.
2. **Aynı hatta kaç görüşme sığar**: G.711 / AMR / Kadem, yük üreticiyle (G13, #84).
3. **Ölçüm tablosu**: 8 kHz, bayt + WER (G12, #83).

## Riskler
- Santral ortak: dahili, SIP bilgisi, dahililerin dışarı arama izni (`callpermission`) ve bakiye görevlilere bağlı.
- 8 kHz telefon sesi Whisper ve Mimi kalitesini düşürür: ölçmeden sayı söylenmez (G12).
- Kademe 3 sırayla konuşma gibi çalışır (1,5-2,5 sn); yankı kapısı şart.
- 2 kbps altında başlıklar sesten pahalı: hat üstü gerçek bayt gösterilir, toplama (trunk) üretim hikâyesi.
- Sözleşme değişikliği kapanıştan önceki gece: yalnız eklemeli değişiklik.
