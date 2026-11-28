# Kartların ortak kuralları

Kadem hackathon projesinde (IZUVERSE, 28 Kas 10:10 – 29 Kas 14:00) her kart bu dosyayı ilk iş okur.

## Okunacaklar
`AGENTS.md` (repo kuralları), `docs/contract.md` (sözleşme), `.ai/plan.md` (saatlik plan), `.ai/decisions.md` (kararlar
ve gerekçeleri). Sahibe Türkçe konuş, emoji kullanma. Sahibin takım arkadaşı Salih (`salihagz`, Windows) merkez hattını
kendi ajanlarıyla yazar; onun dallarına ve worktree'lerine dokunulmaz.

## Hiyerarşi
```
Süreç  <-  Kod lideri  <-  Oturum yöneticisi  ->  Yazar (geçici), Testçi (geçici)
```
- Herkes yalnız bir üstüne rapor verir, yalnız bir altına görev verir. Sahip her karta doğrudan yazabilir.
- Süreç ve lider kod yazmaz. Yönetici kod yazmaz, yalnız kart açar/kapatır ve sonucu taşır.
- Yazar ve testçi tek bir görev için açılır; işi bitince son raporunu yollar ve oturumunu kapatır (`/exit`).

## Mesajlaşma
- Kartların cmux surface kimlikleri `.ai/cards/surfaces.env` dosyasında (`SUREC=surface:N` gibi). Mesaj:
  `cmux agent message <surface> --from <kart-adı> "<metin>"`. Gelen mesajları `cmux agent inbox` ile oku.
- Asla başka bir kartın terminaline yazma (`cmux send` yok); yalnız `agent message`.
- Mesaj kısa ve somut: ne bitti (issue/PR numarası), ne doğrulandı, ne açık, ne lazım. Dosya içeriği yapıştırma; yol ver.

## Sınırlar
- Sözleşme değişikliği yalnız `ortak` etiketli issue ile ve sahip ya da Salih onayıyla.
- Sır, kişisel bilgi, büyük dosya, ses kaydı git'e girmez. Push öncesi pre-commit (gitleaks) koşar.
- Bağlamını koru: hedefli oku, aynı dosyayı tekrar okuma, uzun çıktıyı özetle.
- Belirsizlikte varsayma: üstüne sor.
