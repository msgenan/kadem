# Kadem: soru-cevap kartı

Jüri ve soru-cevap için kısa cevaplar. Her sayının yanında kaynağı var; kaynağı olmayan sayı söylenmez. Sahnede
cevap ilk cümledir, gerisi soru derinleşirse.

## Ürün

**Kadem nedir?**
İki sıradan telefonun arasındaki dar hatta oturan bir ses katmanı. Hat daraldıkça görüşmeyi Opus sesten (kademe 1)
yapay zekâ kodekine (kademe 2, Mimi) ve oradan yazıya (kademe 3, anlam modu) indirir; hat düzelince geri çıkarır.
Görüşme kopmaz. Telefona uygulama kurulmaz.

**Neden üç kademe?**
Her kademe bir öncekinin sığmadığı hatta çalışır. Kademe 1'in tabanı 6 kbps; kademe 2 sesi ve kişiyi koruyarak
1,1-2,2 kbps'e iner; kademe 3 sesi bırakıp yalnız söyleneni ~0,1 kbps'te taşır (hızlar `docs/contract.md` 3;
kademe 3 ölçümü 138 B / 10 sn, `docs/demo.md` Sahne 3, #102). İki kademe yetmez: 1'den doğrudan yazıya inmek, hat
hâlâ 1-2 kbps taşıyabilecekken sesi ve kişiyi atmak olur. Daha fazlası gerekmez: aradaki hızlar kademe içinde
karşılanır (kademe 1'de 16 → 6 kbps, kademe 2'de 16 → 8 codebook).

**Neden yalnız yazı (SMS) değil?**
Ses doğaldır, kimin konuştuğunu ve tonu taşır; hat izin verdiği sürece ses gider. Yazı son kademedir, ilk değil.
Kullanıcı mod seçmez, uygulama açmaz: aynı telefon görüşmesi sürer.

**Nerede işe yarar?**
Deprem ve sel sonrası daralan baz istasyonu omurgası (ilk örnek), kırsal ve zayıf kapsama, uydu bağlantısı (her
bayt pahalı), kalabalık alanlar.

**Kademeyi kim seçer?**
Her yönün gönderen geçidi, karşıdan gelen onaylardan hattı ölçerek. İniş hemen olur; çıkış yalnız konuşma
sessizken denenir ve relay o kademeye yer ayırınca gerçekleşir (sözleşme 4.2, 8.4). İki yön bağımsızdır.

## Demo ve dürüstlük

**Demo gerçek mi?**
Santral gerçek, iki telefon gerçek, kademe inişi canlı. Dar hat bir simülatördür (relay): bant, gecikme ve kayıp
elle ve çizelgeyle ayarlanır. Baz istasyonu ve IMS entegrasyonu yok; modeller dizüstülerde koşar.

**Kopmadığını nasıl biliyorsunuz?**
İki gerçek telefonla iki tam tur (28 Kas 22:39, 29 Kas 04:48): iki yönde 1 → 2 → 3 → 2 → 1, görüşme kopmadı,
relay'de düşen kare 0; ilk turda 7 510 karenin 0'ı (`.ai/progress.md` 22:45, 05:15).

**Kadem'siz aynı hatta ne olur?**
32 kbps'lik hatta 40 arayandan Kadem kapalıyken 4'ü, açıkken 40'ı ulaştı; Kadem kapalıyken 216 deneme meşgul
duydu, açıkken 0 (kuru koşu, sentetik arayanlar; `docs/demo.md` Sahne 2). Aynı hatta relay'in hesabıyla G.711
görüşmesi sığmaz (0), AMR 2, kademe 1 4, kademe 2 26 sığar (aynı kaynak). Kıyas araması (Kadem'siz, doğrudan köprü)
sahnede normal telefon sesini gösterir; dar hattan geçmez.

**Ses ne kadar anlaşılır?**
Sentetik sesle (2 Piper sesi x 20 cümle, telefon bandı) kelime hata oranı: kaynak G.711 %8,5, kademe 1 Opus 6 kbps
%14,6, kademe 2 Mimi 8 codebook %22,8, kademe 3 %8,5 (`docs/demo.md` Sahne 3, #102). Bu sayılar sentetik sestir ve
öyle söylenir; gerçek seslerle tablo #17'de üretiliyor (README'de YER TUTUCU). Kademe 2 daha az nettir ama aynı kişinin sesidir; sahnede
16 codebook kullanılır.

**Gecikme ne kadar?**
Kademe 1: Kadem'in kendi payı (VAD, kodek, relay, alıcı) ölçüm düzeneğinde 284 ms (#154); ağızdan kulağa toplam #190
ile ölçülüyor: YER TUTUCU, henüz sayı yok, sahnede söylenmez. Kademe 3: konuşma bitiminden karşıda sese medyan 3,34 sn, sırayla konuşurken
(#130 Ölçüm 2, üç koşuda 3,2-3,4 sn; iki geçit tek makinede); bunun ~2,1 sn'si Whisper. İki kişi aynı anda
konuşursa cümleler birikir: aynı düzenekte medyan 10,4 sn, ama iki Whisper aynı GPU'yu paylaşıyordu ve ölçüm
şüpheli işaretli (#130). Bu yüzden kademe 3'te sırayla konuşulur; iki makineli sayı provada doğrulanır.

**Kademe 3 nasıl bir deneyim?**
Bas-konuş gibi: sırayla tek kişi, kısa cümle. Cümle konuşan susunca yazıya çevrilir ve karşıda okunur. Karşıda
okunan cümle bitmeden konuşulmaz (#201): okunan ses konuşanın mikrofonuna dönerse yankı kapısı konuşmayı
susturur. Kademe 2'den 3'e geçerken yarıda kalan cümle seslendirilmeyebilir (`docs/demo.md` Sahne 1).

**Tonlama korunuyor mu?**
Kısmen. Konuşma hızı karşıdaki sese uygulanır; perde, enerji ve vurgulu kelimeler pakette taşınır ama karşıdaki
sesi değiştirmez (#198). "Vurgu korunur" demiyoruz (`.ai/plan-final.md`, sunumdaki söz).

**Konuşanın sesi mi okunuyor?**
Hayır. Kademe 3'te karşı taraf yazıyı Türkçe bir Piper sesiyle duyar. Konuşanın sesini taklit etmek (ses klonlama)
kapsam dışı (`.ai/decisions.md`).

**Yapay zekâ yanlış duyarsa?**
Olur: Whisper sessizlikte cümle uydurabilir, bu yüzden yalnız konuşma algılanınca (VAD) yazıya çevrilir. Yer
adlarında yazım hatası görüldü. Kademe 1 ve 2'de yazı sesin yanında gider, karşı taraf sesi de duyar; kademe 3'te
ses yoktur, söylenen yazıya bağlıdır.

## Şebeke

**Gerçek şebekede nereye kurulur?**
Yakın geçit baz istasyonunun kenar sunucusunda (MEC), uzak geçit operatörün ses çekirdeğinde (IMS) durur. Şebeke
sesi zaten orada dönüştürüyor; telefon değişmez. Modeller paylaşılan GPU sunucularında koşar, çok aramanın kareleri
tek başlıkta toplanır. Demoda iki dizüstü bu iki sunucunun yerini tutuyor.

**Operatör buna neden izin versin?**
Kabul görmüş bir benzeri var: eCall, sesli aramanın yanında 140 baytlık asgari veri seti (konum, yön, zaman)
gönderir (`.ai/research/gateway-telecom.md`; 140 bayt kaynağı orada "doğrulanacak" diye işaretli). Kadem de aramanın
içinde kalır, yeni bir kanal açmaz.

**Hangi donanım lazım?**
Demoda geçit A bir Mac (Apple Silicon), geçit B bir Windows dizüstü (NVIDIA GPU); her ikisi Whisper, Mimi, Opus ve
Piper'ı yerelde koşar. Sunucu yalnız Asterisk ve relay'i koşar, GPU'su yoktur (`.ai/handoff.md`).

## Veri ve güvenlik

**KVKK açısından ne yapıyorsunuz?**
Konuşmayı saklamıyoruz: ses ve yazı kaydedilmez, günlüklere konuşma içeriği yazılmaz (tasarım kararı,
`.ai/handoff.md`). Modeller geçitlerde çalışır; normal görüşmede veri yurt dışına çıkmaz, hiçbir bulut servisine
gitmez. Demo numaraları sunucuda yalnız root'un okuyabildiği bir dosyadadır ve hackathon sonunda silinir.

**Hat şifreli mi?**
Mühür yazıldı ve test edildi: her kare ChaCha20-Poly1305 ile şifrelenir ve mühürlenir, anahtar çift kimliğinden
türetilir (sözleşme 8.4, `src/kadem/gateway/seal.py`). Sahnedeki geçit sürecinde henüz açık değil (#132); açılmadan
"hat şifreli" denmez.

## Patent ve fikri mülkiyet

**Patent başvurunuz var mı?**
Hayır. Önceki teknik araştırması da yapılmadı; "ilk biz yaptık" demiyoruz. Kullandığımız parçalar hazır ve açık
modeller (Opus, Mimi, Whisper, Piper). Bizim işimiz birleşim: aynı görüşmede yön başına kademe seçimi, kademeye
çıkışın hatta yer ayrılmasına bağlanması, her kademede sesin yanında giden yazı ve uygulamasız, şebeke tarafında
duran geçit. Korunabilir olup olmadığı patent araştırmasından sonra söylenir.

[Sahip: hackathon sonrası niyet, örneğin "önce bir operatörle pilot, sonra koruma" ya da başka bir cümle.]

**Modellerin lisansı ticari kullanıma uygun mu?**
Henüz doğrulanmadı; ürünleşmeden önce her model ve ses verisi için tek tek kontrol edilecek. Sahnede "evet"
denmez.
