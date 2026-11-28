# Demo: sahne sırası ve komutlar

Sahnede hangi makinede hangi komutun hangi sırayla koşacağı, tarayıcıda hangi sayfanın açık olacağı ve
kaydırıcıların hangi değere çekileceği. Relay'in sunucuda kurulumu ve tünel ayrıntıları `docs/server.md`'de;
burada yalnız bölüm numarasıyla anılır. Sunucu adresi bu belgede yoktur, `<sunucu>` yazılır.

Beklenen sayılar `main` d34a939 üzerinde Mac'te ölçüldü (28 Kas 2026, senaryo sesleri Piper yer tutucusu);
Sahne 1 d532a3c'de (#56 dahil) yeniden ölçüldü, aynı.
Gerçek kayıtlarla ve Windows'ta değişebilir; prova sonunda bu belgedeki sayıları ölçülenle güncelleyin.

Henüz `main`'de olmayan ve sahneyi etkileyen işler:
- #45 karşılaştırma paneli, harita ve canlı arama görünümü (`/panel`, `/live`). Birleşene kadar merkezde
  `/panel` geçici bir listedir ve canlı aramanın sesi Windows'ta çalınmaz.
- #43 Windows'ta Piper, faster-whisper ve Mimi (CUDA). Birleşene kadar Windows'taki Kadem açık yük üretici
  Mimi'yi yükleyemezse kademe 2'yi atlar (1, sonra 3).

## Kim nerede

| Makine | Pencere | Komut | Tarayıcı |
|---|---|---|---|
| Sunucu | — | relay servisi (`docs/server.md` 2) | — |
| Mac (arayan) | 1 | tünel (`docs/server.md` 3) | — |
| Mac | 2 | `uv run python -m kadem.edge` | `http://127.0.0.1:8700` arayan, `http://127.0.0.1:8800` relay denetimi |
| Mac | 3 | Sahne 3 için `uv run python -m kadem.eval` (önceden) | `out/eval.md` |
| Windows (112) | 1 | tünel (`docs/server.md` 3) | — |
| Windows | 2 | `uv run python -m kadem.center` | `http://127.0.0.1:8900/panel` (#45 ile `/live` da) |
| Windows | 3 | `uv run python -m kadem.loadgen --link kapali --kadem off` | — |
| Windows | 4 | `uv run python -m kadem.loadgen --link acik --kadem on` | — |

Relay'de üç link vardır: `main` canlı arama (Sahne 1), `kapali` ve `acik` 40 arayanın iki yarısı (Sahne 2). Hepsi
aynı relay'de ama birbirinden bağımsız darboğazlardır.

## Prova öncesi kontrol listesi

Her provadan ve sunumdan önce, yukarıdan aşağı:

1. **Kod.** İki makinede de `git pull` ile `main` ve `uv sync --extra models --extra mac` (Windows'ta
   `--extra cuda`). Modeller önbellekte değilse `uv run python scripts/fetch_models.py` (internet ister, sahnede
   yapılmaz).
2. **Sunucudaki relay.** Sunucuda `main` güncel mi (`docs/server.md` 6, koşan sürüm `cat ~/kadem/REVISION`).
   Temiz başlangıç için servisi yeniden başlatın (`docs/server.md` 5); bu linkleri varsayılana döndürür ve
   `kapali` ile `acik`'i siler.
3. **Saat.** Mac'te `sntp time.apple.com`, sunucuda `timedatectl` (`docs/server.md` 7). Saat farkı Sahne 1'deki
   gecikme ölçümüne eklenir.
4. **Tüneller açık.** İki makinede de tünel penceresi açık; her birinde
   `curl -s http://127.0.0.1:8800/api/links` JSON dönmeli (PowerShell'de `curl.exe`).
5. **112 tek.** Relay'de `112` adında yalnız bir peer olabilir; ikincisi `peer_in_use` ile reddedilir. Merkez
   açılmadan önce hiçbir makinede `python -m kadem.edge.listener` koşmuyor olmalı. Merkez günlüğünde
   `connected to relay ws://127.0.0.1:8800 as 112` satırı görünmeli.
6. **Senaryo sesleri (Windows).** `recordings/scenario/` altında 40 WAV (24 kHz mono). Gerçek kayıt:
   `uv run python scripts/record_scenario.py record --from c01 --to c40`, sonra
   `uv run python scripts/record_scenario.py transcribe` (yazıları `data/scenario/transcripts.json`'a yazar; #18).
   Kayıt yoksa yer tutucu: `uv run python scripts/make_placeholder_audio.py`.
7. **Modeller ısınmış.** Edge açılışta Whisper ve Mimi'yi arka planda yükler; sayfada ve günlükte bunun bittiğini
   gösteren bir işaret yoktur, bu yüzden edge'i açtıktan sonra bir deneme araması yapın (Kadem açık, kademe 2'ye
   kadar inip çıksın). Yük üretici Kadem açıkken Mimi'yi her çalıştırmada baştan yükler ve bir deneme kodlaması
   yapar; uyarı basarsa kademe 2 atlanır.
8. **Merkez temiz.** Her Sahne 2'den önce `curl -X POST http://127.0.0.1:8900/api/reset`
   (PowerShell: `Invoke-RestMethod -Method Post http://127.0.0.1:8900/api/reset`).
9. **Mikrofon ve hoparlör.** Arayan sayfası yalnız `127.0.0.1`/`localhost` üzerinden mikrofon ister; izin verin.
   Windows'ta ses çıkışı salon hoparlörüne bağlı.
10. **Ölçüm tablosu hazır.** Sahne 3'ün tablosu sahneden önce üretilir (aşağıda).

## Başlatma sırası

1. Sunucu: relay servis olarak zaten koşar (`docs/server.md` 2, doğrulama aynı bölümde).
2. Mac ve Windows: tünel (`docs/server.md` 3). `KADEM_RELAY_URL` varsayılanında kalır (`docs/server.md` 4).
3. Windows: `uv run python -m kadem.center`, tarayıcıda `http://127.0.0.1:8900/panel`.
4. Mac: `uv run python -m kadem.edge`, tarayıcıda `http://127.0.0.1:8700` (arayan) ve
   `http://127.0.0.1:8800` (relay denetimi, link `main` seçili).
5. Kontrol listesinin 5. ve 7. maddeleri: merkez `112` olarak bağlı, deneme araması kademe 2'ye inip çıktı.

## Sahne 1: kopmuyor (Mac, link `main`)

Ekranda arayan sayfası ve relay denetim sayfası yan yana. Kaydırıcıyı **konuşurken** çekin: edge hattı yalnız
gönderdiği karelerin ack'lerinden ölçer, sessizken ölçüm yoktur.

Bant değerleri: 64 kbps hazır düğmesi; 3 kbps kaydırıcıyla. 0,8 kbps kaydırıcıyla verilemez (adım 1 kbps), Mac'te
ayrı bir pencereden:

```sh
curl -s -X PUT http://127.0.0.1:8800/api/links/main -H 'Content-Type: application/json' -d '{"link_kbps":0.8}'
```

Komut yazmak istemezseniz 1 kbps hazır düğmesi de kademe 3'e indirir, biraz daha geç (ölçülen ~4,5 sn): Mimi'nin
1,16 kbps'i 1 kbps'e sığmaz ama kuyruk 0,8'deki kadar hızlı büyümez.

**1a. Kadem kapalı (bugünkü telefon).**

| Adım | Relay `main` | Arayan sayfası | Beklenen |
|---|---|---|---|
| 1 | 64 kbps | Kadem kapalı, "112'yi ara", bas-konuş | Bağlanır, kademe 1, kayıp yok |
| 2 | konuşurken 3 kbps | konuşmaya devam | 2 sn içinde gecikme 600 ms'yi geçer, sonra kareler düşer; ölçümde 25 sn'de 389 karenin 166'sı düştü, gecikme 1,6 sn. Ses karşıda kesik kesik |
| 3 | 3 kbps | kapat, yeniden ara | Hemen **meşgul** (`no_capacity`): 6 kbps, 3 kbps'nin %90'ına sığmaz |

**1b. Kadem açık, kademe otomatik.**

| Adım | Relay `main` | Arayan sayfası | Beklenen (ölçülen) |
|---|---|---|---|
| 1 | 64 kbps | Kadem açık, "Otomatik" seçili (varsayılan), ara, bas-konuş | Kademe 1 |
| 2 | konuşurken 3 kbps | konuşmaya devam | ~2,5 sn sonra **kademe 2** (Mimi); yukarı deneme `tier_busy` alır, kademe 2'de kalır |
| 3 | konuşurken 0,8 kbps (`curl`) | konuşmaya devam | ~3,5 sn sonra **kademe 3**: ses gitmez, her bas-konuştan sonra yazı paketi gider |
| 4 | 64 kbps | bas-konuş aralıklı | ~2,5 sn sonra **kademe 2**, ~9 sn sonra **kademe 1** |
| 5 | 64 kbps | kapat | 3 kbps adımında kademe 2'ye inene kadar birkaç kare düşer (ölçümde 7-9), sonra kayıp yok |

Sıra: kademe 1 → 2 → 3 → 2 → 1. Grafik hat genişliğini, iletilen hızı ve kademe çizgisini canlı çizer.
Kademe 3'te Windows'ta merkez yazıyı alır; #45 birleşince `/live`'da yazı akar ve kademe 1 sesi çalar.

Kısa karşılaştırma isterseniz: 3 kbps'te Kadem kapalı arama meşgul alır, aynı hatta Kadem açık arama kademe 2'de
bağlanır (edge meşgul alınca aynı aramayı bir alt kademeden yeniden ister).

Sahne bitince `main`'i 64 kbps'e geri alın.

## Sahne 2: tıkalı hatta herkes geçiyor (Windows, linkler `kapali` ve `acik`)

Ekranda merkez paneli. Hazırlık (sahneden önce, sırayla):

1. Merkezi sıfırlayın (kontrol listesi 8).
2. Linkleri 32 kbps'e alın. Relay denetim sayfasında "yeni link adı" ile `kapali` ve `acik` ekleyip kaydırıcıyı
   32'ye çekin ya da Windows'ta:

   ```powershell
   foreach ($l in "kapali","acik") { Invoke-RestMethod -Method Put -ContentType "application/json" -Body '{"link_kbps":32}' "http://127.0.0.1:8800/api/links/$l" }
   ```

Sahnede iki PowerShell penceresinde aynı anda:

```powershell
uv run python -m kadem.loadgen --link kapali --kadem off
uv run python -m kadem.loadgen --link acik --kadem on
```

İkisi de ~35 sn sürer ve sonunda özet basar. Beklenen (Mac'te ölçüldü, yer tutucu seslerle):

| | Kadem kapalı (`kapali`) | Kadem açık (`acik`) |
|---|---|---|
| Arayan | 40 | 40 |
| Ulaşan | 4 | 40 |
| Meşgul (vazgeçen) | 36 (216 meşgul deneme) | 0 |
| Kademe dağılımı | 1: 4 | 1: 4, 2: 4, 3: 32 |
| İlk bilgi, medyan (merkez) | 6,9 sn | 0,31 sn |

32 kbps'te Kadem kapalı yalnız 4 arama sığar (4 × 6 = 24 ≤ 28,8); her arama en az 30 sn tutar, öbürleri 5 sn
arayla 6 kez dener ve vazgeçer. Kadem açık tarafta 68 meşgul sinyali kademe düşürmedir, hiçbir arayan meşgul
duymaz. #45 panelinde 40 bildirim 6 olaya birleşir (o PR'da 54 kbps ile doğrulandı); 32 kbps'te panel sayılarını
ilk provada bu tabloyla karşılaştırın.

Canlı aramanın da olaylardan birine katılması için Mac'te edge'i o olayın koordinatıyla başlatın
(`KADEM_CALLER_LAT`, `KADEM_CALLER_LON`, `README.md`).

## Sahne 3: anlam kaybolmuyor (Mac, önceden)

Tablo sahnede üretilmez: iki sesle 40 kayıt Mac'te ~6 dakika sürer. Kayıtlar `recordings/eval/<ses>/<id>.wav` (kimlikler
`data/eval/sentences.json`'da, ses başına bir klasör); kayıt yoksa Piper yer tutucularını kendisi üretir.

```sh
uv run python -m kadem.eval            # tüm sesler; yalnız bazıları için --voices a,b
```

Çıktı `out/eval.md` (git'e girmez); sahnede bu dosyanın tablosu gösterilir, altındaki "Sunuma girecek sayılar"
sunuma taşınır. Yer tutucu seslerle (Piper, iki hız, 20'şer cümle) ölçülen:

| Kademe | Ne gider | Bayt / 10 sn | kbps | WER |
|---|---|---|---|---|
| kaynak | Sıkıştırmasız ses (PCM 16 bit) | 480 000 | 384,00 | %9,8 |
| 1 | Opus 6 kbps | 7 778 | 6,22 | %15,7 |
| 2 | Mimi 8 codebook | 1 449 | 1,16 | %19,5 |
| 3 | Anlam paketi (yalnız metin + alanlar) | 138 | 0,11 | %9,8 |

Kendi seslerimizle kaydedince tabloyu yeniden üretin; sunumdaki sayılar gerçek kayıtlardan gelir.

## Sorun çıkarsa

- **Tünel düştü.** Tünel penceresinde komutu yeniden çalıştırın. Merkez relay'e kendisi yeniden bağlanır; arayan
  sayfasını yenileyin ("aktarıcı yok" yazıyorsa).
- **Sunucuya ulaşılamıyor ya da ağ 22'yi kesiyor.** Relay Mac'te (`docs/server.md` 8): tünelleri kapatın, Mac'te
  `uv run python -m kadem.relay` (varsayılan `0.0.0.0:8800`, macOS güvenlik duvarı sorarsa izin verin), Windows'ta
  `$env:KADEM_RELAY_URL = "ws://<mac-ip>:8800"` ile merkezi ve yük üreticiyi yeniden başlatın. Linkler varsayılandır;
  Sahne 2'nin linklerini yeniden kurun.
- **Merkez `112` olarak bağlanamıyor (`peer_in_use`).** Bir dinleyici ya da ikinci merkez açık; kapatın.
- **Kademe 2 yüklenmiyor.** Arayan sayfasında kademe 1 ve 3'ü elle seçin; yük üretici kendisi 1 ve 3 ile devam eder.
- **Relay yeniden başladı.** Bütün linkler varsayılana döner (`main` 64 kbps), `kapali` ve `acik` silinir; edge ve
  merkezi yeniden bağlayın, Sahne 2 hazırlığını tekrarlayın.
- **Canlı demo çöker.** Yedek videoya geçin. Her sahnenin ekran kaydı prova sırasında alınır; videolar repoya
  girmez.
