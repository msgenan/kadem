# Kadem son plan (29 Kas 05:50, sahip onaylı; Süreç + lider ortak)

Neden: kopmama kanıtlı, alt kademelerde anlaşılırlık zayıf. k3 cümle yolu sakin sırada 3,3 sn, eşzamanlı konuşmada
medyan 10,4 sn; k2'den k3'e taşan cümle seslendirilmiyor. k2 telefon yolunda WER %47,7 (8 codebook) / %28,6 (16).
Bu saatten sonra yeni ses yolu işi yok; anlaşılırlık sahne düzeni ve dürüst anlatımla korunur.

## Adımlar
1. **06:40'a kadar · son kod (lider, yönetici):** #187 (#196), #189 (#193), #195 (#197) birleşti; #198 (#171 D sesi)
   testçide 06:35. Bitti: hepsi sunucuya ve iki geçite kurulu, geçitler 0996655 ya da sonrası, iki geçitte
   `KADEM_MIMI_WIDE_K=16` (sahip kararı: sahnede k2 16).
2. **06:40'a kadar · sahne düzeni (yönetici, docs PR, kod yok):** k3 penceresi (0,6 kbps adımı) 20 -> 35-40 sn;
   k3'te sırayla tek kişi, kısa cümle, cümle arası 3-4 sn; Kadem'siz/Kadem'li kıyas (#173) ana sahne olarak
   `docs/demo.md`'ye. Bitti: docs PR birleşti.
3. **07:00-07:45 · prova 1 (sahip + Salih):** sıra Kadem'siz kıyas -> Kadem'li 1-2-3-2-1; k2 16 (istenirse bir kez 8 ile
   kıyas); #190 ses paketi yakalama (onaylı, sunucuda çözülür, silinir); ekran kaydı (yedek video ham malzemesi).
   Bitti: kayıt + #190 ölçümü elde.
4. **07:45-09:00 · sayıları sabitle:** kademe başına "ne anlaşıldı, kaç sn" tablosu (dryrun kaydı yazarla ~45 dk;
   Salih #194 aracıyla 8/16 satırları ~07:20); destedeki her sayı ölçümle eşlenir. Provadan sonra küçük PR:
   varsayılan 16 + sözleşme 8.4 cümlesi + deste DECK_FLAGS Mimi16. Bitti: tablo ve deste sayıları kaynaklı.
5. **09:00 · özellik kapanışı:** yalnız hata düzeltilir.
6. **09:00-11:00 · sunum kartı (Opus):** yedek video kurgusu (en çok 2 dk), README jüri sayfası (ne, mimari, çalıştırma,
   ölçüm tablosu), soru-cevap kartı (patent, KVKK, baz istasyonu/MEC-IMS, neden üç kademe). Deste düzeltmesi: k3 TONLAMA satırı
   (`kadem-deck/sunum/index.html` ~122: "Hız, ses perdesi, enerji, vurgulu kelimeler") yalnız hız sese uygulanıyor (perde ve enerji
   hiç uygulanmadı, vurgu #198 ile çıktı); önerilen satır: "Tonlama: konuşma hızı karşıdaki
   sese uygulanır; perde, enerji ve vurgulu kelimeler pakette taşınır (ekranda)". En çok 4 aktif kart.
7. **11:00 · prova 2:** süreli tam sunum; sahip anlatır, Salih daraltma + panel; her risk için B planı (video,
   sahte telefonlu yedek demo, SMS).
8. **12:30 kod dondurma, 13:45 sahne kontrolü (Mac sakin, kartlar kapalı), 14:00 sunum.**

## Kesilenler
#188, #191, #183, #130 (sahne düzeni çözer; ölçülen değer gösterilir). #177 opsiyonel (Salih). Jüri telefonunu
arama yok (sahip: anlık aranamaz).

## Sunumdaki söz
k1 normal görüşme (tavan şebeke G.711) · k2 daha az net ama anlaşılır (ölçülen WER) · k3 bas-konuş gibi, cümle ~3 sn
sonra karşıda okunur, yazısı ekranda (tonlama hızı korunur; 'vurgu korunur' denmez, #198 sonrası vurgu bitleri sesi değiştirmiyor) · Kadem'siz: aynı hatta görüşme yok.
