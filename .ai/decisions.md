# Kararlar ve gerekçeler (Kadem, IZUVERSE 28-29 Kasım 2026)

Yeni karar ilgili bölüme eklenir; tarih ve kim karar verdi yazılır. Kartlar bu dosyayı okur; karar değiştiren yalnız
kod lideri (sahip onayıyla) ya da sahiptir.

## Ürün ve demo
- **Demo = kanıt zinciri** (sahip, 28 Kas 10:12): Sahne 1 tek arama kopmuyor (Kadem kapalı/açık aynı şebekede), Sahne 2
  aynı tıkalı hatta 40 arayan (kapalı: ulaşan/meşgul; açık: hepsi + ilk bilgi süresi + birleşmiş olaylar), Sahne 3 Türkçe
  ölçüm tablosu. 112 paneli kendi başına özellik değil, anlam paketinin faydasını gösteren kanıt.
- **Yerel yazı her kademede** (sahip, 28 Kas 10:50, #20): konuşanın telefonunda ses temiz; Kadem açıkken telefon her
  kademede yerelde yazıya çevirir, intro/utterance paketleri sesin yanında gider; kademe 3 = ses yok, yalnız yazı.
- Gerçek şebeke yok, simülatör var; sahte arayanların sesi önceden kaydedilmiş ve yazıya çevrilmiş. Sunumda açıkça söylenir.
- Konuşanın sesini taklit etmek (ses klonlama) kapsam dışı; destede vaat yok.
- **Sayılar alt sınır** (sahip, 28 Kas 11:40, #31): "mahsur kalanlar var" = en az 1, hiç geçmiyorsa 255, "yaralı yok"
  = 0; `people` en büyük sayı (toplam değil). Merkez önceliği varlığı kaçırmasın diye.

## Teknik seçimler
| Parça | Seçim | Neden | Kanıt | Açık risk |
|---|---|---|---|---|
| Biçim | Tarayıcı + Python yerel uygulama | Mac/Windows aynı, modeller Python | — | Mikrofon yalnız localhost/https'te; Mac arayan localhost'ta |
| Kademe 1 | Opus 6 kbps (PyAV) | Aktarıcıyla tam kontrol | 5,74 kbps ölçüldü, #24 | — |
| Kademe 2 | **Mimi** 8 codebook 1,1 kbps (sahip, 28 Kas 11:00, #1) | Sunumdaki sayı, daha az veri | Dinlendi "gayet iyi"; tek örnek WER Mimi %42, EnCodec %32 | Mac'te gerçek zamanlı (CPU 24 ms / 320 ms, #34); Windows RTX 3050 ölçülmedi (#35) |
| Ses tanıma | Whisper large-v3-turbo, yerel (Mac mlx, Windows faster-whisper) | Türkçe güçlü, internetsiz | Kayıtta sayı yazımı dışında hatasız | Sessizlikte uydurma ("Altyazı M.K.") → VAD şart |
| Alan çıkarma | Kurallar | Hafif, internetsiz, testlenir | — | Kapsam; hedef 40 senaryodan 35 |
| Seslendirme | Piper tr_TR (dfki/fahrettin) | Hızlı, yerel | **Dinlenmedi** | Robotik olabilir; yedek tarayıcı sesi |
| Şebeke | Kendi aktarıcımız (relay) | İki OS, iki link yan yana, ölçülebilir | — | — |
| Birleştirme | 60 m / 10 dk kuralı | Basit, açıklanabilir | — | — |
| Harita | Leaflet + OSM | Ücretsiz | — | Tile'lar internet ister |

## Çalışma düzeni (sahip, 28 Kas 11:13)
- cmux kart hiyerarşisi: Süreç → Kod lideri → Oturum yöneticisi → geçici yazar/testçi (`.ai/cards/`).
- Modeller: süreç Opus high, lider Opus high, yönetici Opus, yazar/testçi zorluğa göre, genelde Opus; işler çok hızlı
  bitmeye başlarsa Sonnet'e düşülebilir (karar sahibin).
- **Main'e birleştirme:** kod lideri, CI yeşil ve testçiden geçmiş PR'ları birleştirir (sahip onayı, bu repo ve hackathon
  için). Sözleşme (`docs/contract.md`) değişiklikleri sahip ya da Salih onaylar.
- **Sözleşmede metin düzeltmesi** (sahip, 28 Kas 23:20): sözleşmede yalnız metni gerçek duruma uyduran PR (mesaj,
  alan, port, biçim, süre değişmez) testçiden ve CI'dan geçince lider sormadan birleştirir; içerik değişikliği yine
  sahip + Salih onayıyla.
- Commit İngilizce `feat:/fix:` önekli; takım reposu, AI ortak yazar satırı yok.
