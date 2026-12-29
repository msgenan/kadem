<p>
<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/hero-phone.jpg">
  <img src="docs/assets/hero.jpg" width="100%" alt="Kadem, geçit çifti. Bağlantı daraldığında arama kopmasın. Gece İstanbul sokağında, ekranında sinyal çubukları olan bir telefon tutan el.">
</picture>
</p>

# Kadem

Bağlantı daraldığında kopmayan telefon görüşmesi. Kadem iki sıradan telefonun arasındaki dar hatta oturur: hattı sürekli
ölçer, görüşmeyi hattın taşıyabileceği boyuta kendiliğinden indirir, hat düzelince geri çıkarır. Telefonlara uygulama
kurulmaz; kullanıcı yalnız aramayı yapar.

Afette baz istasyonu ayakta kalsa bile arkasındaki hat daralabilir; sıradan arama o hatta sığmaz, ya kopar ya da ses
gitmez.

**Ne gösterildi**

- **Görüşme kopmadı.** İki gerçek telefonla iki tam turda hat daraltılıp açıldı, relay'de düşen kare 0.
- **40 sentetik arayanın 40'ı ulaştı,** Kadem kapalıyken 4'ü. 32 kbps'lik tek hatta, kuru koşu.
- **64 kbps'ten 0,12 kbps'e.** Telefon sesi 64 kbps, en dar kademedeki anlam paketi 0,12 kbps ölçüldü; o kademede ses
  değil, konuşmanın yazısı gider ve karşıda okunur.

[Canlı sunum](https://msgenan.github.io/kadem/presentation/) · [Ölçümler](#ölçümler) · [Çalıştırma](#çalıştırma) ·
[Soru-cevap](docs/qa.md)

> **In English.** Kadem keeps an ordinary phone call alive when the link between two phones narrows. It measures the
> link and steps the call down from Opus voice to a neural codec (Mimi), and finally to text that is read aloud on the
> other side; when the link recovers, it steps back up. No app is installed on the phones. In two full rounds with two
> real phones the call never dropped.

**Muhammed Sabit Genan** ([@msgenan](https://github.com/msgenan)) ve **Salih Adıgüzel**
([@salihagz](https://github.com/salihagz)) tarafından IZUVERSE Hackathon (İZÜ IEEE, 28-29 Kasım 2026) için geliştirildi.
Python 3.12+, FastAPI, Asterisk AudioSocket, Opus, Mimi, Whisper ve Piper ile yazıldı.

## Üç kademe

<p>
<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/tier-ladder-phone.svg">
  <img src="docs/assets/tier-ladder.svg" width="100%" alt="Daralan şerit: bugünkü telefon sesi 64 kbps, kademe 1 Opus 6,21, kademe 2 Mimi 1,15, kademe 3 anlam paketi 0,12 kbps. Altta sahne çizelgesi: hat 64, 10, 4, 0,6, 4, 64 kbps; kademe 1, 1, 2, 3, 2, 1.">
</picture>
</p>

| Kademe | Ne gider | Veri hızı (kodek) | Karşıda ne duyulur |
|---|---|---|---|
| 1 · Normal ses | Opus, telefon bandı | 16 kbps, hat daralınca 6 kbps | Normal telefon sesi |
| 2 · Yapay zekâ kodeki | Mimi kodları (sahnede 16 codebook) | 2,2 kbps (16), taban 1,1 kbps (8) | Daha az net ama aynı kişinin sesi |
| 3 · Anlam modu | Ses yok: yazı + konuşma hızı + ana alanlar | ~0,1-0,15 kbps | Cümle bitince karşıda Piper ile okunur |

Görüşmenin her yönü kendi kademesindedir; bir yön inerken öbürü yerinde kalabilir. Kademe 3 bas-konuş gibidir: cümle,
konuşan susunca yazıya çevrilir ve karşıda okunur. Tablodaki hızlar [docs/contract.md](docs/contract.md) bölüm 3'tendir
ve kodek veri hızıdır (başlıklar hariç).

<details>
<summary>Neden üç kademe</summary>

Her kademe bir öncekinin sığmadığı hatta çalışır ve bir öncekinin taşıdığı bir şeyi bırakır:

- **Kademe 1** telefon kalitesidir; tabanı 6 kbps. Hat bunun altına inince Opus sesi kesik kesik gelir.
- **Kademe 2** sesi bir sinir ağı kodekiyle (Mimi) 1,1-2,2 kbps'e sıkıştırır: kelimeler bulanıklaşır ama ses, ton ve
  kimin konuştuğu kalır. Kademe 1'in ~3-5 katı daha dar hatta sığar.
- **Kademe 3** sesi hiç göndermez; konuşmanın kendisini (yazı) ve konuşma hızını taşır. Kademe 2'nin ~10-20 katı daha
  dar hatta sığar. Ses kaybolur, söylenen kaybolmaz.

İki kademe yetmez: 1'den doğrudan 3'e inmek sesin ve kişinin kaybı demektir, hat buna gerek olmadan da 1-2 kbps
taşıyabilir. Daha fazla kademe de gerekmez: her adım hattı kabaca 3-20 kat daraltır ve arada kalan hız kademe içinde
karşılanır (kademe 1'de 16 → 6 kbps, kademe 2'de 16 → 8 codebook).

</details>

Kullanım alanları: deprem ve sel sonrası daralan baz istasyonu omurgası, kırsal ve zayıf kapsama, uydu bağlantısı (her
bayt pahalı), kalabalık alanlar (stadyum, miting).

## Mimari

<p>
<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture-phone.svg">
  <img src="docs/assets/architecture.svg" width="100%" alt="Kadem mimarisi: iki telefon santral üzerinden sunucudaki Asterisk'e bağlanır; Asterisk her telefon bacağını AudioSocket ile kendi geçidine verir; iki geçit arasındaki dar hat sunucudaki relay'dir, a-b ve b-a iki ayrı yön.">
</picture>
</p>

- **Santral** iki telefonu dışarı arar ve bacakları sunucudaki Asterisk'e verir; Asterisk sesi AudioSocket ile geçitlere
  aktarır.
- **Geçit** kendi telefonunun sesini dar hatta gönderir ve karşıdan geleni telefona çalar. Gönderen geçit hattı
  onaylardan ölçer, kademesini seçer, sesi yerelde yazıya çevirir (Whisper) ve her kademede yazıyı sesin yanında yollar;
  kademe 3'te yalnız yazı gider ve alan geçit onu Piper ile okur.
- **Relay** dar hattın kendisidir: bant, gecikme ve kayıp canlı ayarlanır; sahnede çizelgeyle daraltılır. Bir kademeye
  çıkış yalnız relay o kademeye yer ayırınca olur (sözleşme 4.2, 8.4).

Gerçek şebekede yakın geçit baz istasyonunun kenar sunucusunda (MEC), uzak geçit operatörün ses çekirdeğinde (IMS)
durur; demoda dizüstüler bu sunucuların yerini tutar. Bileşenler, mesajlar ve paket biçimi:
[docs/contract.md](docs/contract.md).

## Ölçümler

**Kopmama.** İki gerçek telefonla iki tam tur (28 Kas 22:39 ve 29 Kas 04:48): iki yönde 1 → 2 → 3 → 2 → 1, görüşme
kopmadı, relay'de düşen kare 0 (ilk turda 7 510 karenin 0'ı). Kaynak: `.ai/progress.md` 22:45 ve 05:15.

**Aynı hatta kaç görüşme sığar.** 32 kbps hat, 40 sentetik arayan, kuru koşu. Kaynak: [docs/demo.md](docs/demo.md)
Sahne 2.

| | Kadem kapalı | Kadem açık |
|---|---|---|
| Ulaşan | 4 / 40 | 40 / 40 |
| Meşgul duyan deneme | 216 | 0 |

**Kademe başına bayt ve kelime hata oranı (WER).** Gerçek sesler, telefon bandı.

| Kademe | Bayt / 10 sn | kbps | WER | Gecikme |
|---|---|---|---|---|
| kaynak: G.711 8 kHz | 80 000 | 64,00 | %13,8 | 0 (doğrudan köprü) |
| 1 Opus 6 kbps | 7 768 | 6,21 | %25,8 | ~380 ms tek yön (prova 2, #190) |
| 2 Mimi 8 codebook | 1 442 | 1,15 | %46,3 | ses akışı; ölçülmedi |
| 2 Mimi 16 codebook | 2 852 | 2,28 | %25,8 | ses akışı; ölçülmedi |
| 3 Anlam paketi | 149 | 0,12 | %13,8 | konuşma sonundan karşıda 3,34 sn (medyan, sırayla konuşma, tek makine; #130 Ölçüm 2) |

Kademe 3'ün WER'i kaynağa eşittir, çünkü paket metnin kendisini taşır. Kademe 2'de 16 codebook, 8'in iki katı bayta
(Opus'un ~%40'ı) Opus 6 kbps ile aynı WER'i verir; varsayılan 16'dır (#204). Kademe 1 Opus 16 kbps bu tabloda
ölçülmedi.

<details>
<summary>Nasıl ölçüldü</summary>

- Kaynak: #17, Salih'in 29 Kas 08:50 koşusu, `python -m kadem.eval --telephone --voices sahip,salih`. İki insan sesi,
  11 + 12 cümle; telefon bandı = 8 kHz kayıt ve G.711 mu-law.
- WER Whisper large-v3-turbo ile, sayılar ve noktalama normalleştirilmiş.
- Gecikme: Kadem'in A → B yönünde Asterisk'ten Asterisk'e eklediği tek yön gecikme, prova 1 (#190).
- Sahnede yalnız bu bölümdeki sayılar söylenir; her sayının yanında kaynağı var.

</details>

## Çalıştırma

Gereken: [uv](https://docs.astral.sh/uv/), Python 3.12 (uv kurar); ffmpeg gerekmez (PyAV içinde gelir).

```sh
uv sync --extra models --extra mac     # macOS (Apple Silicon)
uv sync --extra models --extra cuda    # Windows / Linux, NVIDIA GPU
uv run python scripts/fetch_models.py  # modelleri yerel önbelleğe indirir (~3 GB)
```

- **Santralsiz deneme** (tek makine, iki sahte telefon): [docs/demo.md](docs/demo.md), "Yedek: santralsiz iki sahte
  telefon".
- **Sahnedeki demo** (santral, sunucu, iki geçit): başlatma sırası ve adımlar [docs/demo.md](docs/demo.md), santral ve
  tüneller [docs/gateway.md](docs/gateway.md), relay sunucusu [docs/server.md](docs/server.md).
- **Windows'ta** bilinen sorunlar ve çözümleri: [docs/windows.md](docs/windows.md).

<details>
<summary>Sahnedeki demonun kısa komutları</summary>

```sh
uv run python -m kadem.gateway --name b --peer-to a     # Windows
uv run python -m kadem.gateway --name a --peer-to b     # Mac
uv run python scripts/stage_link.py --steps 20:64:0:20,20:10:0:20,20:4:0:20,40:0.6:0:20,20:4:0:20,60:64:0:20
```

Ölçüm paneli `http://127.0.0.1:8800/dashboard`. Adres, dahili numara ve parolalar repoda yoktur; ekipte ayrıca
paylaşılır.

İlk sürüm olan uygulama demosu (tarayıcıda arayan sayfası, 112 merkezi, 40 arayanlı yük üretici) bozulmadan duruyor:
[docs/demo.md](docs/demo.md), "Yedek uygulama demosu".

</details>

## Sunum ve belgeler

IZUVERSE sunumu (16 slayt) tarayıcıda canlı deste: **<https://msgenan.github.io/kadem/presentation/>**. PDF sürümü
[docs/presentation/sunum.pdf](docs/presentation/sunum.pdf). Yerelde
[docs/presentation/index.html](docs/presentation/index.html) dosyasını açın; ok tuşlarıyla ilerler, `K` konuşmacı
görünümü, `?static` tüm slaytlar.

KVKK, baz istasyonu entegrasyonu, gecikme ve sınırlar: [docs/qa.md](docs/qa.md).

## Geliştirme

`uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest`; CI aynısını koşar. Ajanlarla
çalışma kuralları: [AGENTS.md](AGENTS.md). Kararlar ve gerekçeleri: `.ai/decisions.md`.

## Lisans

Kod [MIT](LICENSE) lisanslıdır. Kullanılan modellerin ve seslerin (Opus, Mimi, Whisper, Piper ve Piper sesleri) kendi
lisansları vardır ve bu repoya dahil değildir; kullanmadan önce her birinin lisansına bakın. Sunumun ve bu sayfanın yazı
tipi ve görsel kaynakları: [docs/presentation/THIRD_PARTY.md](docs/presentation/THIRD_PARTY.md).
