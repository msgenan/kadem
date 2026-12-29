# Windows notları

RTX dizüstünde denendi ([#35](https://github.com/msgenan/kadem/issues/35)). Kurulum komutları
[README](../README.md#çalıştırma)'de.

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
