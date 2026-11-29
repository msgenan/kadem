# Kadem

![Python 3.12+](docs/assets/badges/python.svg) ![uv](docs/assets/badges/uv.svg) ![FastAPI](docs/assets/badges/fastapi.svg) ![Asterisk AudioSocket](docs/assets/badges/asterisk.svg) ![Opus](docs/assets/badges/opus.svg) ![Mimi](docs/assets/badges/mimi.svg) ![Whisper](docs/assets/badges/whisper.svg) ![Piper](docs/assets/badges/piper.svg) ![pytest](docs/assets/badges/pytest.svg) ![Ruff](docs/assets/badges/ruff.svg) ![pyright](docs/assets/badges/pyright.svg)

Bağlantı daraldığında kopmayan telefon görüşmesi. Kadem iki sıradan telefonun arasındaki dar hatta oturan bir ses
katmanıdır: hattı sürekli ölçer, görüşmeyi hattın taşıyabileceği boyuta kendiliğinden indirir, hat düzelince geri
çıkarır. Telefonlara uygulama kurulmaz; kullanıcı yalnız aramayı yapar.

IZUVERSE Hackathon (İZÜ IEEE, 28-29 Kasım 2026) için geliştirildi.

## Ne yapıyor

Görüşmenin her yönü kendi kademesindedir; bir yön inerken öbürü yerinde kalabilir.

| Kademe | Ne gider | Veri hızı (kodek) | Karşıda ne duyulur |
|---|---|---|---|
| 1 · Normal ses | Opus, telefon bandı | 16 kbps, hat daralınca 6 kbps | Normal telefon sesi |
| 2 · Yapay zekâ kodeki | Mimi kodları (sahnede 16 codebook) | 2,2 kbps (16), taban 1,1 kbps (8) | Daha az net ama aynı kişinin sesi |
| 3 · Anlam modu | Ses yok: yazı + konuşma hızı + ana alanlar | ~0,1-0,15 kbps | Cümle bitince karşıda Piper ile okunur |

Hızlar `docs/contract.md` bölüm 3'tendir ve kodek veri hızıdır (başlıklar hariç). Kademe 3 bas-konuş gibidir:
cümle konuşan susunca yazıya çevrilir ve karşıda okunur; ayrıntı ve dürüst sınırlar [docs/qa.md](docs/qa.md)'de.

Kullanım alanları: deprem ve sel sonrası daralan baz istasyonu omurgası, kırsal ve zayıf kapsama, uydu bağlantısı
(her bayt pahalı), kalabalık alanlar (stadyum, miting).

## Neden üç kademe

![Kademe merdiveni: kademe 1 Opus 16 kbps (taban 6), kademe 2 Mimi 2,2 kbps (taban 1,1), kademe 3 anlam paketi ~0,1-0,15 kbps; altta sahne çizelgesi 64, 10, 4, 0,6, 4, 64 kbps.](docs/assets/tier-ladder.svg)

Her kademe bir öncekinin sığmadığı hatta çalışır ve bir öncekinin taşıdığı bir şeyi bırakır:

- **Kademe 1** telefon kalitesidir; tabanı 6 kbps. Hat bunun altına inince Opus sesi kesik kesik gelir.
- **Kademe 2** sesi bir sinir ağı kodekiyle (Mimi) 1,1-2,2 kbps'e sıkıştırır: kelimeler bulanıklaşır ama ses,
  ton ve kimin konuştuğu kalır. Kademe 1'in ~3-5 katı daha dar hatta sığar.
- **Kademe 3** sesi hiç göndermez; konuşmanın kendisini (yazı) ve konuşma hızını taşır. Kademe 2'nin ~10-20 katı
  daha dar hatta sığar. Ses kaybolur, söylenen kaybolmaz.

İki kademe yetmez: 1'den doğrudan 3'e inmek sesin ve kişinin kaybı demektir, hat buna gerek olmadan da 1-2 kbps
taşıyabilir. Daha fazla kademe de gerekmez: her adım hattı kabaca 3-20 kat daraltır ve arada kalan hız
kademe içinde karşılanır (kademe 1'de 16 → 6 kbps, kademe 2'de 16 → 8 codebook).

## Mimari

![Kadem mimarisi: iki telefon santral üzerinden sunucudaki Asterisk'e bağlanır; Asterisk her telefon bacağını AudioSocket ile kendi geçidine verir; iki geçit arasındaki dar hat sunucudaki relay'dir, a-b ve b-a iki ayrı yön.](docs/assets/architecture.svg)

- **Santral** iki telefonu dışarı arar ve bacakları sunucudaki Asterisk'e verir; Asterisk sesi AudioSocket ile
  geçitlere aktarır.
- **Geçit** kendi telefonunun sesini dar hatta gönderir ve karşıdan geleni telefona çalar. Gönderen geçit hattı
  onaylardan ölçer, kademesini seçer, sesi yerelde yazıya çevirir (Whisper) ve her kademede yazıyı sesin yanında
  yollar; kademe 3'te yalnız yazı gider ve alan geçit onu Piper ile okur.
- **Relay** dar hattın kendisidir: bant, gecikme ve kayıp canlı ayarlanır; sahnede çizelgeyle daraltılır.
  Bir kademeye çıkış yalnız relay o kademeye yer ayırınca olur (sözleşme 4.2, 8.4).

Gerçek şebekede yakın geçit baz istasyonunun kenar sunucusunda (MEC), uzak geçit operatörün ses çekirdeğinde
(IMS) durur; demoda dizüstüler bu sunucuların yerini tutar. Bileşenler, mesajlar ve paket biçimi:
[docs/contract.md](docs/contract.md).

## Ölçümler

Her sayının yanında kaynağı var. Sahnede yalnız bu tablolardaki sayılar söylenir.

**Kopmama.** İki gerçek telefonla iki tam tur (28 Kas 22:39 ve 29 Kas 04:48): iki yönde 1 → 2 → 3 → 2 → 1, görüşme
kopmadı, relay'de düşen kare 0 (ilk turda 7 510 karenin 0'ı). Kaynak: `.ai/progress.md` 22:45 ve 05:15.

**Aynı hatta kaç görüşme sığar** (32 kbps hat, 40 sentetik arayan, kuru koşu). Kaynak: `docs/demo.md` Sahne 2.

| | Kadem kapalı | Kadem açık |
|---|---|---|
| Ulaşan | 4 / 40 | 40 / 40 |
| Meşgul duyan deneme | 216 | 0 |

**Kademe başına bayt ve kelime hata oranı** (gerçek sesler, telefon bandı). Kaynak: #17, gerçek sesler, telefon
bandı (Salih'in 29 Kas 08:50 koşusu, `python -m kadem.eval --telephone --voices sahip,salih`). İki insan sesi, 11 + 12
cümle; telefon bandı = 8 kHz kayıt ve G.711 mu-law. WER Whisper large-v3-turbo ile, sayılar ve noktalama
normalleştirilmiş. Gecikme: Kadem'in A → B yönünde Asterisk'ten Asterisk'e eklediği tek yön gecikme, prova 1 (#190).

| Kademe | Bayt / 10 sn | kbps | WER | Gecikme |
|---|---|---|---|---|
| kaynak: G.711 8 kHz | 80 000 | 64,00 | %13,8 | 0 (doğrudan köprü) |
| 1 Opus 6 kbps | 7 768 | 6,21 | %25,8 | ~380 ms tek yön (prova 2, #190) |
| 2 Mimi 8 codebook | 1 442 | 1,15 | %46,3 | ses akışı; ölçülmedi |
| 2 Mimi 16 codebook | 2 852 | 2,28 | %25,8 | ses akışı; ölçülmedi |
| 3 Anlam paketi | 149 | 0,12 | %13,8 | konuşma sonundan karşıda 3,34 sn (medyan, sırayla konuşma, tek makine; #130 Ölçüm 2) |

Kademe 1 Opus 16 kbps bu tabloda ölçülmedi. Kademe 3'ün WER'i kaynağa eşittir, çünkü paket metnin kendisini taşır.
Kademe 2'de 16 codebook, 8'in iki katı bayta (Opus'un ~%40'ı) Opus 6 kbps ile aynı WER'i verir; varsayılan 16'dır (#204).

## Çalıştırma

Gereken: [uv](https://docs.astral.sh/uv/), Python 3.12 (uv kurar); ffmpeg gerekmez (PyAV içinde gelir).

```sh
uv sync --extra models --extra mac     # macOS (Apple Silicon)
uv sync --extra models --extra cuda    # Windows / Linux, NVIDIA GPU
uv run python scripts/fetch_models.py  # modelleri yerel önbelleğe indirir (~3 GB)
```

**Santralsiz deneme** (tek makine, iki sahte telefon): [docs/demo.md](docs/demo.md), "Yedek: santralsiz iki sahte
telefon". **Sahnedeki demo** (santral, sunucu, iki geçit): başlatma sırası ve sahne adımları
[docs/demo.md](docs/demo.md), santral ve tüneller [docs/gateway.md](docs/gateway.md), relay sunucusu
[docs/server.md](docs/server.md). Kısaca:

```sh
uv run python -m kadem.gateway --name b --peer-to a     # Windows
uv run python -m kadem.gateway --name a --peer-to b     # Mac
uv run python scripts/stage_link.py --steps 20:64:0:20,20:10:0:20,20:4:0:20,40:0.6:0:20,20:4:0:20,60:64:0:20
```

Ölçüm paneli `http://127.0.0.1:8800/dashboard`. Adres, dahili numara ve parolalar repoda yoktur; ekipte ayrıca
paylaşılır.

İlk sürüm olan uygulama demosu (tarayıcıda arayan sayfası, 112 merkezi, 40 arayanlı yük üretici) bozulmadan
duruyor: [docs/demo.md](docs/demo.md), "Yedek uygulama demosu".

**Windows notları** (RTX dizüstünde denendi, [#35](https://github.com/msgenan/kadem/issues/35)):
- `--extra cuda` tek başına yetmez, `--extra models` de gerekir: faster-whisper cuBLAS/cuDNN'i torch'un
  `torch/lib` klasöründen alır ve torch yoksa açık bir hata verir.
- Kullanıcı klasörü Türkçe karakterliyse (`C:\Users\çağrı`) Piper'ın espeak-ng verisi 8.3 kısa yol
  ile açılır. Birimde 8.3 adları kapalıysa çalışmaz (günlükte uyarı çıkar); projeyi ASCII bir yola kur.
- Kullanıcı klasörü adında ASCII dışı karakter varsa uv'nin Python kurulumu "Missing expected target directory
  for Python minor version link" hatasıyla bozulur: `UV_PYTHON_INSTALL_DIR`'ı ASCII bir yola ayarla, örneğin
  `setx UV_PYTHON_INSTALL_DIR C:\uv\python`.
- faster-whisper'a dosya yolu değil 16 kHz float32 numpy dizisi verilir: PyAV 19'da `transcribe(yol)`
  `metadata_errors` `TypeError`'ı verir.
- Windows'ta PyTorch'ta Triton yoktur: Mimi CUDA'da `torch.compile` olmadan koşar (CUDA graph'lar açık,
  320 ms için encode + decode ~11 ms). İlk çağrı ~300 ms sürer; açılışta bir kez ısıtılır.

## Sık sorulanlar

KVKK, baz istasyonu entegrasyonu, gecikme ve sınırlar: [docs/qa.md](docs/qa.md).

## Sunum

IZUVERSE sunumu (16 slayt), tarayıcıda canlı deste: **<https://msgenan.github.io/kadem/presentation/>**
ya da repoda [docs/presentation/index.html](docs/presentation/index.html) (yerelde açın; ok tuşlarıyla ilerler, `K`
konuşmacı görünümü, `?static` tüm slaytlar). PDF sürümü: [docs/presentation/sunum.pdf](docs/presentation/sunum.pdf).
Font ve görsel kaynakları:
[docs/presentation/THIRD_PARTY.md](docs/presentation/THIRD_PARTY.md).

## Geliştirme

`uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest`; CI aynısını koşar.
Ajanlarla çalışma kuralları: [AGENTS.md](AGENTS.md). Kararlar ve gerekçeleri: `.ai/decisions.md`.

## Lisans

Kod [MIT](LICENSE) lisanslıdır. Kullanılan modellerin ve seslerin (Opus, Mimi, Whisper, Piper ve Piper sesleri) kendi
lisansları vardır ve bu repoya dahil değildir; kullanmadan önce her birinin lisansına bakın. Sunumun yazı tipi ve görsel
kaynakları: [docs/presentation/THIRD_PARTY.md](docs/presentation/THIRD_PARTY.md).
