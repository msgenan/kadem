# Demo: sahne sırası ve komutlar

Sunumun ana demosu geçit demosudur: iki sıradan telefon santral üzerinden konuşur, aradaki dar hattı Kadem geçit
çifti taşır (`.ai/plan-gateway.md`, sözleşme bölüm 8). Eski uygulama demosu (arayan sayfası, 112 merkezi) bozulmadan
en altta, "Yedek uygulama demosu" başlığı altında durur.

Bu belgede adres, dahili numarası ve parola yoktur: `<sunucu>`, `<dahili-a>`, `<dahili-b>` yer tutucudur. Santralin
kurulumu, tüneller ve arıza tablosu `docs/gateway.md`'de, relay sunucusu `docs/server.md`'de; burada yalnız bölüm
numarasıyla anılır.

## Geçit demosu

### Kim nerede

| Makine | Pencere | Komut | Tarayıcı |
|---|---|---|---|
| Sunucu | — | relay servisi (`docs/server.md` 2) ve Asterisk (`docs/gateway.md` 1) | — |
| Mac (geçit A) | 1 | relay + AudioSocket tüneli (`docs/gateway.md` 3, macOS komutu) | — |
| Mac | 2 | `uv run python -m kadem.gateway --name a --peer-to b` | `http://127.0.0.1:8800/dashboard` (ölçüm paneli) |
| Mac | 3 | Sahne 1: `uv run python scripts/stage_link.py --steps ...` (tam komut Sahne 1'de) | `http://127.0.0.1:8800` (relay denetimi) |
| Windows (geçit B) | 1 | relay + AudioSocket tüneli (`docs/gateway.md` 3, Windows komutu) | — |
| Windows | 2 | `uv run python -m kadem.gateway --name b --peer-to a` | `http://127.0.0.1:8800/dashboard` |
| Windows | 3 | Sahne 2: `uv run python -m kadem.loadgen --to gw-b --link a-b --kadem on` | — |
| Telefon 1 | — | `<dahili-a>`'yı arar (geçit A, `call` yolu) | — |
| Telefon 2 | — | `<dahili-b>`'yi arar (geçit B, `meet` yolu, karşı tarafı bekler) | — |

Relay'de iki link vardır: `a-b` (geçit A'nın gönderdiği yön) ve `b-a` (geçit B'nin). Her yön kendi darboğazı, kendi
kabulü ve kendi kademesidir (sözleşme 8.1); geçitler bağlanınca linkler varsayılanla (64 kbps) oluşur.

Bayraklar (`--help`): geçit `--name`, `--peer-to`, `--mode {call,meet}`, `--ext`, `--dial`, `--kadem/--no-kadem`,
`--audio-port`, `--relay`, `--mimi-streams`, `--no-warm`. Adı alfabede önce gelen geçit `call`, öbürü `meet` yolunu
kullanır; dahililer öntanımlı olarak geçit adlarıdır (`a`, `b`). Santraldeki dahili adı farklıysa `--ext` ve
`--dial` ile verin (`docs/gateway.md` 5, "No such extension"). Relay adresi `KADEM_RELAY_URL` (tünelle öntanımlı
`ws://127.0.0.1:8800`), AudioSocket portu `KADEM_GATEWAY_AUDIO_PORT` ya da `--audio-port` (öntanımlı 9092; iki
makinede de 9092, Windows tüneli sunucuda 9093'e bağlar).

Henüz `main`'de olmayan ve sahneyi etkileyen işler:
- #124 ölçüm paneli (`/dashboard`, G9). Birleşene kadar relay'de bu sayfa yoktur; yön başına kademe ve hız için
  relay denetim sayfası (`http://127.0.0.1:8800`) kullanılır.
- G11 mühür: `KADEM_GATEWAY_KEY` geçit sürecine bağlandığında iki geçitte de aynı değer ayarlanır (değer repoya ve
  sohbete yazılmaz); yalnız birinde varsa karşı taraf hiçbir kareyi açamaz (sözleşme 8.4, "Seal").

### Prova öncesi kontrol listesi

1. **Kod.** İki makinede `git pull` ile `main`, `uv sync --extra models --extra mac` (Windows'ta `--extra cuda`);
   modeller önbellekte değilse `uv run python scripts/fetch_models.py` (internet ister, sahnede yapılmaz).
2. **Relay.** Sunucuda `main` güncel ve servis yeni başlatılmış (`docs/server.md` 5 ve 6): `a-b` ve `b-a` varsayılana
   döner, önceki provadan kalan kayıp ya da gecikme kalmaz.
3. **Santral.** Asterisk iki dahiliyle kayıtlı, yankı testi geçti (`docs/gateway.md` 1 "Başlat ve doğrula", 2).
4. **Tüneller.** İki makinede tünel penceresi açık; `curl -s http://127.0.0.1:8800/api/links` JSON döner (PowerShell'de
   `curl.exe`), sunucuda `ss -ltn | grep -E '9092|9093'` iki satır gösterir (`docs/gateway.md` 3).
5. **Geçitler ısınmış.** Geçit açılışta Whisper, Mimi, Opus ve Piper'ı yükler; günlükte sırayla
   `gw-a: models warm in ... s`, `gw-a: phones on 127.0.0.1:9092`, `gw-a: on the relay, link a-b` görünmeli (B için
   `gw-b`, `b-a`). Kuru koşuda iki geçit aynı Mac'te ~3,5 dakikada ısındı; geçitleri sahneden en az 5 dakika önce
   açın. `Mimi not warmed` uyarısı kademe 2'nin atlanacağını, `Piper not warmed` kademe 3 yazısının okunmayacağını
   söyler.
6. **Saat.** Mac'te `sntp time.apple.com`, sunucuda `timedatectl` (`docs/server.md` 7); fark gecikme ölçümüne eklenir.
7. **Ses.** Telefonların sesi salona verilecekse hoparlör bağlantısı; panel projektörde 1920x1080.
8. **Ölçüm tablosu hazır.** Sahne 3'ün tablosu sahneden önce üretilir (aşağıda).

### Başlatma sırası

1. Sunucu: relay ve Asterisk servis olarak koşar (`docs/server.md` 2, `docs/gateway.md` 1).
2. Mac ve Windows: tünel (`docs/gateway.md` 3).
3. Windows: `uv run python -m kadem.gateway --name b --peer-to a`.
4. Mac: `uv run python -m kadem.gateway --name a --peer-to b`.
5. İki makinede tarayıcıda `http://127.0.0.1:8800/dashboard`; Mac'te ayrıca relay denetim sayfası.
6. Kontrol listesinin 5. maddesi: iki geçit de "on the relay" yazdı.
7. Telefon 2 `<dahili-b>`'yi arar (geçit B hafif bir çalma sesiyle bekletir, en çok 60 sn), sonra telefon 1
   `<dahili-a>`'yı arar. Sıra ters de olabilir (sözleşme 8.3). Günlükte iki tarafta `dialling ...` ve
   `playing ...` satırları çiftin kurulduğunu gösterir; iki yön kademe 1'de başlar.

### Sahne sırası (son plan, 29 Kas)

1. **Kıyas: Kadem'siz arama** (aşağıda). Aynı santral ve telefonlar, Kadem yok: salon normal telefon sesini (G.711
   tavanı) duyar. Bu arama relay'in dar hattından geçmez; "aynı hatta Kadem'siz görüşme sığmaz" sayısı Sahne 2'nin
   tablosundan gelir.
2. **Sahne 1: Kadem'li 1 → 2 → 3 → 2 → 1.** Aynı iki telefon, hat daralır, görüşme kopmaz.
3. Sahne 2 ve Sahne 3 ondan sonra, eskisi gibi.

Sahnede kademe 2 16 Mimi codebook'la koşar (sahip kararı): iki geçit de `KADEM_MIMI_WIDE_K=16` ile açılır
(ya da `--mimi-wide-k 16`).

### Kıyas: Kadem'siz doğrudan arama (#173)

Sunucuda `root` olarak `/etc/kadem/call.sh direct` (ya da demo kontrolünden `POST /api/demo/call?mode=direct`):
santral iki telefonu arar ve iki G.711 bacağını doğrudan köprüler; geçit, relay ve Kadem yoktur. Akış, kurulum ve
durdurma `docs/gateway.md` 7, "Kıyas araması". Telefonlar kısa konuşur, salon normal telefon sesini duyar; sonra
telefonlar kapatılır ve Sahne 1 aynı iki telefonla `call.sh pair` üzerinden Kadem'li başlar.

### Sahne 1: iki yönlü görüşme, hat daralıyor, kopmuyor

Ekranda ölçüm paneli. Telefonlar konuşurken Mac'in 3. penceresinde sahne çizelgesi (k3 penceresi 40 sn):

```sh
uv run python scripts/stage_link.py --steps 20:64:0:20,20:10:0:20,20:4:0:20,40:0.6:0:20,20:4:0:20,60:64:0:20
```

Çizelge iki linki (`a-b,b-a`) birlikte sürer: 64 → 10 → 4 → 0,6 → 4 → 64 kbps, her adımda kayıp %0 ve gecikme
20 ms. Adımlar 20 sn; yalnız 0,6 kbps adımı (kademe 3) 40 sn ve son 64 kbps adımı 60 sn (kademe 1'e dönüş ve Opus
genişlemesi görünsün diye). Öntanımlı çizelge (argümansız) aynı sırayı 0,6 adımı 20 sn ile koşar; sahnede yukarıdaki tam komut
kullanılır. Bir adımı erken bitirmek için Enter; `--manual` ile her adım Enter'a basılana kadar sürer. Adımları
önceden görmek için aynı komuta `--dry-run` ekleyin (hiçbir şey göndermez). Kendi çizelgeniz için
`--steps saniye:kbps[:kayıp[:gecikme_ms]],...` ya da `--schedule dosya.json`; kayıp ve gecikmeyi her adımda yazın,
yazılmayan alan relay'de önceki değerinde kalır.

| Adım | Linkler | Beklenen (kuru koşu, iki geçit tek Mac'te, sahte telefonlar) |
|---|---|---|
| 1 | 64 kbps | İki yön kademe 1 (Opus), kayıp yok, gecikme ~86 ms |
| 2 | 10 kbps | Kademe 1 kalır, Opus 16'dan 6 kbps'e iner |
| 3 | 4 kbps | Birkaç saniye kayıp ve kuyruk, sonra kademe 2 (Mimi, 16 codebook) |
| 4 | 0,6 kbps, 40 sn | Kademe 3: ses gitmez, her konuşma bir yazı paketi olur, karşı geçit Piper ile okur |
| 5 | 4 kbps | Sessizlikte yukarı deneme, kabul edilince kademe 2 |
| 6 | 64 kbps, 60 sn | Kademe 1'e döner, gecikme ~86 ms; Opus 16 kbps'e genişler |

**Kademe 3'te konuşma düzeni (4. adım).** Sırayla tek kişi konuşur; kısa cümle; karşıda okunan cümle bitmeden
konuşmayın (okuma cümle sonundan ~1,5-2 sn sonra başlar, 2-5 sn sürer; #201). k3'te ve k3'ten k2'ye dönüşte
bas-konuş gibi konuşun: cümlenizi söyledikten sonra karşının cevabını duymadan yeni cümleye başlamayın. Kimse kendi
cümlesinin karşıdaki okumasını duymaz, bu yüzden yalnız "okuma bitince konuş" yetmez: siz konuşurken karşının okuması
bekler, dönüşte k2 sesinin önüne geçer ve onu birkaç saniye geciktirir (#201, #206).
Cümle konuşma bitince yazıya çevrilir ve karşıda okunur (sakin sırada konuşma sonundan karşıda sese ~3,3 sn).
İki kişi aynı anda konuşursa cümleler birikir ve gecikme ~10 sn'ye çıkar; sahnede bu durum oluşmamalı. Kademe 2'de
başlayıp 0,6 kbps'e taşan cümle seslendirilmez: 0,6 adımına geçerken yeni cümleye başlamayın.

**Operatör notu (6. adım).** Kademe 1'e dönünce cümle aralarında 2-3 sn susun: genişleme (6 kbps'ten üst hıza
çıkış) yalnız sessizlikte denenir, ~30 sn sürer.

**Operatör notu.** 3. adımda (4 kbps, iniş) iki geçidin günlüğünde de `<çağrı>: tier 2 at 16 codebooks` satırı
görünmeli (`a-b` Mac'te, `b-a` Windows'ta). Görünmüyorsa o geçit 8 codebook'ta kalmıştır: `KADEM_MIMI_WIDE_K=16`
ayarlı değil ya da geçit eski sürümde (dd86437 ya da sonrası gerekir).
4. adımda (kademe 3) `gw-a` günlüğündeki `sender ...-a-b: utterance N s` satırında N cümle süresine (4-5 sn) yakın
olmalı. N 0,6-0,9 sn ise ya da satır hiç yoksa ve 0-3 sn önce `receiver [...-b-a] ... (tier 3), spoken` satırı varsa
bu yankı kapısı çarpışmasıdır (#201): karşı tarafın okunan cümlesi konuşmanın üstüne geldi ve konuşma susturuldu.

Kuru koşuda (main `aeb5522`, adımlar 20 sn) iki yön de 1 → 2 → 3 → 2 → 1 merdivenini yaptı; inişler 1-5 sn, 64 kbps'e
dönüş 1-6 sn sürdü. `b-a` yönü 4 kbps'e inişte ~12 sn kademe 1'de kaldı (#184 bunu hedefler). Yukarı çıkış yalnız
sessizlikte denenir ve kabul gerektirir (sözleşme 8.4); son adım bu yüzden 40 sn.
İlk provada iki ayrı makinede yeniden ölçün; yukarı çıkış yavaşsa 6. adımda konuşmaya ara verin.

Sahne bitince telefonları kapatın; iki geçit de çiftin bittiğini (`pair ... over`) yazar. Linkleri 64 kbps'e geri alın.

### Sahne 2: aynı hatta kaç görüşme sığar

Ekranda ölçüm paneli, `a-b` sütunu: "bu hatta kaç arama sığar" G.711 / AMR / Kadem. Sahne 1'in çifti kapandıktan
sonra, hazırlık:

```sh
curl -s -X PUT http://127.0.0.1:8800/api/links/a-b -H 'Content-Type: application/json' -d '{"link_kbps":32,"loss_pct":0,"latency_ms":20}'
```

(PowerShell: `Invoke-RestMethod -Method Put -ContentType "application/json" -Body '{"link_kbps":32,"loss_pct":0,"latency_ms":20}' http://127.0.0.1:8800/api/links/a-b`.)
Yük üreticinin senaryo sesleri yoksa önce `uv run python scripts/make_placeholder_audio.py`.

Sonra sırayla (her biri ~35 sn, sonunda özet basar):

```sh
uv run python -m kadem.loadgen --to gw-b --link a-b --kadem off
uv run python -m kadem.loadgen --to gw-b --link a-b --kadem on
```

Yük üretici aramaları `live:false` gönderir; geçit B onları sayar ve yutar, hiçbir telefona bağlamaz (sözleşme 7,
8.3). Kuru koşuda (32 kbps, yer tutucu seslerle) ölçülen:

| | Kadem kapalı | Kadem açık |
|---|---|---|
| Arayan | 40 | 40 |
| Ulaşan | 4 | 40 |
| Meşgul duyan deneme / vazgeçen | 216 / 36 | 0 / 0 |
| Kademe dağılımı | 1: 4 | 1: 4, 2: 4, 3: 32 |
| Kare (ulaştı / düştü) | — | 636 / 0 |

Relay'in `a-b` için hesapladığı sığan arama (`fits`, sözleşme 4.4) 32 kbps'te: G.711 0, AMR 2, G.729 4, kademe 1 4,
kademe 2 26, kademe 3 ~290 (kademe 3 tahmindir: ölçülen ortalama hız, ilk 10 sn'de 0,11 kbps). Panel bu sayıları
gösterir. Kadem açık taraftaki 68 meşgul sinyali kademe düşürmedir, hiçbir arayan meşgul duymaz.

Sahne bitince `a-b`'yi 64 kbps'e geri alın.

### Sahne 3: telefon sesinde kademe başına bayt ve WER (önceden)

Tablo sahnede üretilmez (iki sesle 40 kayıt dakikalar sürer). Mac'te önceden:

```sh
uv run python -m kadem.eval --telephone        # yalnız bazı sesler için --voices a,b; çıktı yolu --out
```

Her kayıt 8 kHz'e iner ve G.711 gidiş-dönüşünden geçer, sonra her kademeden; çıktı `out/eval.md` (git'e girmez).
Kayıtlar `recordings/eval/<ses>/<id>.wav`; kayıt yoksa `--synth` Piper yer tutucularını üretir. Sentetik sesle (2
Piper sesi × 20 cümle, #102) ölçülen:

| Kademe | Bayt / 10 sn | Hat üstü bayt / 10 sn | kbps | WER |
|---|---|---|---|---|
| kaynak: G.711 8 kHz | 80 000 | — | 64,00 | %8,5 |
| 1 Opus 6 kbps | 7 765 | 31 587 | 6,21 | %14,6 |
| 2 Mimi 8 codebook | 1 452 | 5 921 | 1,16 | %22,8 |
| 3 Anlam paketi | 138 | 430 | 0,11 | %8,5 |

Bu sayılar sentetik sestir; sahnede öyle söylenir. Kendi kayıtlarımız gelince aynı komutla yeniden üretin, sunumdaki
sayılar oradan gelir. Hat üstü bayt JSON + base64 `frame` mesajıdır (WebSocket, TCP, IP başlıkları hariç).

### Yedek: santralsiz iki sahte telefon

Santral, AudioSocket tüneli ya da sunucu yetişmezse telefonların yerini `scripts/fake_phone.py dial` tutar: Asterisk
gibi geçide bağlanır, WAV'ı gerçek zamanlı söyler, geçidin cevabını bir WAV'a yazar (`docs/gateway.md` 4). Geçitler
ve relay aynı kalır; Sahne 1-2 panelde aynen görünür, yalnız telefon sesi salonda canlı duyulmaz (çıktı WAV'ları
sonra çalınabilir).

Her makinede kendi geçidine, önce B (bekleyen taraf), sonra A:

```sh
uv run python scripts/fake_phone.py dial <b-girdi.wav> <b-cikti.wav> --port 9092    # Windows, geçit B
uv run python scripts/fake_phone.py dial <a-girdi.wav> <a-cikti.wav> --port 9092    # Mac, geçit A
```

İki geçit tek makinedeyse ikincisine `--audio-port 9093` verin ve onun sahte telefonu `--port 9093` ile arasın.
Girdi WAV'ı herhangi bir örnekleme hızında olabilir (8 kHz'e çevrilir); Sahne 1 çizelgesine yetmesi için en az
~70 sn konuşma. Kayıtlar `recordings/` altında durur, git'e girmez.

### Sorun çıkarsa

- **Geçit "relay connection lost".** Geçit relay'e kendisi yeniden bağlanır (kuru koşuda ~4 sn); çift biter,
  telefonlar yeniden arar.
- **Telefon geçide ulaşmıyor.** Tünel kapalı ya da port yanlış: `docs/gateway.md` 5 (AudioSocket satırları).
- **Kademe 2 yüklenmedi** (`Mimi not warmed`). Geçit kademe 1'den 3'e iner; sahne yine akar.
- **Santral yok.** Yukarıdaki iki sahte telefon yedeği.
- **Geçit demosu hiç ayağa kalkmıyor.** Yedek videoya, sonra aşağıdaki yedek uygulama demosuna geçin.

## Yedek uygulama demosu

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

### Kim nerede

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

### Prova öncesi kontrol listesi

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

### Başlatma sırası

1. Sunucu: relay servis olarak zaten koşar (`docs/server.md` 2, doğrulama aynı bölümde).
2. Mac ve Windows: tünel (`docs/server.md` 3). `KADEM_RELAY_URL` varsayılanında kalır (`docs/server.md` 4).
3. Windows: `uv run python -m kadem.center`, tarayıcıda `http://127.0.0.1:8900/panel`. Merkez varsayılan olarak
   yalnız `127.0.0.1`'i dinler; panel başka bir makineden açılacaksa bilerek `KADEM_CENTER_HOST=0.0.0.0` verin
   (`POST /api/reset` korumasız).
4. Mac: `uv run python -m kadem.edge`, tarayıcıda `http://127.0.0.1:8700` (arayan) ve
   `http://127.0.0.1:8800` (relay denetimi, link `main` seçili).
5. Kontrol listesinin 5. ve 7. maddeleri: merkez `112` olarak bağlı, deneme araması kademe 2'ye inip çıktı.

### Sahne 1: kopmuyor (Mac, link `main`)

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

### Sahne 2: tıkalı hatta herkes geçiyor (Windows, linkler `kapali` ve `acik`)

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

### Sahne 3: anlam kaybolmuyor (Mac, önceden)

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

### Sorun çıkarsa

- **Tünel düştü.** Tünel penceresinde komutu yeniden çalıştırın. Merkez relay'e kendisi yeniden bağlanır; arayan
  sayfasını yenileyin ("aktarıcı yok" yazıyorsa).
- **Sunucuya ulaşılamıyor ya da ağ 22'yi kesiyor.** Relay Mac'te (`docs/server.md` 8): tünelleri kapatın, Mac'te
  `KADEM_RELAY_HOST=0.0.0.0 uv run python -m kadem.relay` (varsayılan yalnız `127.0.0.1:8800`'dür; Windows'un
  bağlanması için ağa açmak gerekir, macOS güvenlik duvarı sorarsa izin verin, demodan sonra relay'i kapatın), Windows'ta
  `$env:KADEM_RELAY_URL = "ws://<mac-ip>:8800"` ile merkezi ve yük üreticiyi yeniden başlatın. Linkler varsayılandır;
  Sahne 2'nin linklerini yeniden kurun.
- **Merkez `112` olarak bağlanamıyor (`peer_in_use`).** Bir dinleyici ya da ikinci merkez açık; kapatın.
- **Kademe 2 yüklenmiyor.** Arayan sayfasında kademe 1 ve 3'ü elle seçin; yük üretici kendisi 1 ve 3 ile devam eder.
- **Relay yeniden başladı.** Bütün linkler varsayılana döner (`main` 64 kbps), `kapali` ve `acik` silinir; edge ve
  merkezi yeniden bağlayın, Sahne 2 hazırlığını tekrarlayın.
- **Canlı demo çöker.** Yedek videoya geçin. Her sahnenin ekran kaydı prova sırasında alınır; videolar repoya
  girmez.
