# Kadem

Bağlantı daraldığında kopmayan arama. Kadem, her sesli görüşmeye eklenen bir katmandır: bağlantıyı sürekli ölçer
ve görüşmeyi bağlantının taşıyabileceği boyuta kendiliğinden indirir, bağlantı düzelince geri çıkarır.

| Kademe | Bağlantı | Ne gider | Veri hızı |
|---|---|---|---|
| 1 · Normal ses | iyi | Opus ile sıkıştırılmış ses | 6 kbps |
| 2 · Yapay zekâ codec'i | zayıf | Mimi ile sıkıştırılmış ses | 1,1 kbps |
| 3 · Anlam modu | tıkalı | yazı + tonlama + konum, kişi, yaralı | 10 sn konuşma ≈ 150 bayt |

Örnek senaryo deprem anında 112: tıkalı hatta Kadem'li aramalar geçer, merkez aynı binayı bildirenleri tek olayda
birleştirip operatöre öncelik sırasıyla gösterir. Kararı her zaman operatör verir.

IZUVERSE Hackathon (İZÜ IEEE, 28-29 Kasım 2026) için geliştirildi.

## Demo
1. **Kopmuyor:** aynı daraltılmış şebekede Kadem kapalı arama kopar, Kadem açık arama kademe inerek geçer.
2. **Tıkalı hatta herkes geçiyor:** 40 arayan aynı hattan 112'yi arar; Kadem kapalı ve açık yan yana sayılır.
3. **Anlam kaybolmuyor:** Türkçe cümlelerde her kademenin bayt ve kelime hata oranı.

Şebeke bir simülatördür (`kadem.relay`); bant, gecikme ve kayıp ayarlanabilir. Bütün modeller cihazda çalışır.

## Kurulum
Gereken: [uv](https://docs.astral.sh/uv/), Python 3.12 (uv kurar), ffmpeg gerekmez (PyAV içinde gelir).

```sh
uv sync --extra models --extra mac     # macOS (Apple Silicon)
uv sync --extra models --extra cuda    # Windows / Linux, NVIDIA GPU
uv run python scripts/fetch_models.py  # modelleri yerel önbelleğe indirir (~3 GB)
uvx pre-commit install                 # commit öncesi kontroller (gitleaks kurulu olmalı)
```

**Windows notları** (RTX dizüstünde denendi, [#35](https://github.com/msgenan/kadem/issues/35)):
- `--extra cuda` tek başına yetmez, `--extra models` de gerekir: faster-whisper cuBLAS/cuDNN'i torch'un
  `torch/lib` klasöründen alır ve torch yoksa açık bir hata verir.
- Kullanıcı klasörü Türkçe karakterliyse (`C:\Users\çağrı`) Piper'ın espeak-ng verisi 8.3 kısa yol
  ile açılır. Birimde 8.3 adları kapalıysa çalışmaz (günlükte uyarı çıkar); projeyi ASCII bir yola kur.
- Kullanıcı klasörü adında Türkçe ya da başka ASCII dışı karakter varsa uv'nin Python kurulumu "Missing expected
  target directory for Python minor version link" hatasıyla bozulur: `UV_PYTHON_INSTALL_DIR`'ı ASCII bir yola
  ayarla, örneğin kalıcı olarak `setx UV_PYTHON_INSTALL_DIR C:\uv\python`.
- faster-whisper'a dosya yolu değil 16 kHz float32 numpy dizisi verilir: PyAV 19'da `transcribe(yol)`
  `metadata_errors` `TypeError`'ı verir.
- Windows'ta PyTorch'ta Triton yoktur: Mimi CUDA'da `torch.compile` olmadan koşar (CUDA graph'lar açık,
  320 ms için encode + decode ~11 ms). Merkez açılışta Mimi'yi bir kez ısıtmalıdır (ilk çağrı ~300 ms).

## Çalıştırma
Çalıştırma komutları her bileşen yazıldıkça burada güncellenir. Bileşenler ve aralarındaki sözleşme:
[docs/contract.md](docs/contract.md).

```sh
uv run python -m kadem.relay             # aktarıcı, :8800 (denetim sayfası tarayıcıda)
uv run python -m kadem.edge              # arayan uygulaması, http://127.0.0.1:8700
uv run python -m kadem.edge.listener     # geçici 112 dinleyicisi (merkezin /live'ı gelene kadar)
```

Başka makinedeki aktarıcı için `KADEM_RELAY_URL=ws://<ip>:8800` verin.

**Arayan sayfası.** Kadem açıkken kademe elle seçilir (1 Opus, 2 Mimi, 3 anlam modu; otomatik seçim
ayrı işte gelir). Arama kabul edilince `intro` paketi (konum + sayılar), her bas-konuştan sonra telefonda
yazıya çevrilmiş `utterance` paketi gider; kademe 3'te ses hiç gönderilmez. Son paketin boyutu ve yazısı
sayfada görünür. İlk açılışta Whisper ve Mimi arka planda yüklenir (birkaç saniye).

**Arayanın konumu.** Dizüstünün tarayıcı konumu salonu gösterir; bu yüzden edge sabit bir nokta gönderir:
`KADEM_CALLER_LAT` / `KADEM_CALLER_LON` (derece). Varsayılan Avcılar'da senaryo olaylarına birkaç yüz metre
uzak bir nokta (40.98100, 28.72150); canlı aramayı bir senaryo olayıyla birleştirmek için o olayın
koordinatını verin.

**Dinleyici.** Gelen her paketin yazısını, alanlarını ve boyutunu yazar; kademe 3'te yazıyı Piper ile
arayanın hızında okur ve çalar (Windows'ta `winsound`, macOS'ta `afplay`). Aramanın tamamı
`recordings/<call_id>.wav` dosyasına yazılır. `--no-speak` yalnız yazı, `--no-play` yalnız dosya.

## Geliştirme
`uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest` — CI aynısını koşar.
Ajanlarla çalışma kuralları: [AGENTS.md](AGENTS.md).
