# Ekip kaynakları araştırması (issue #48)

Ekibe verilen dört kaynağın Kadem'e katkısı: ekip sunucusu, SMS API, santral API ve Claude API. Kod ve sözleşme
değişikliği yok. Erişim bilgileri (sunucu adı/adresi, belge adresleri, hesaplar) bu dosyada yok, olmayacak; hepsi
sahibin yerel `.env`'inde.

Durum (28 Kas, yazar-48): sunucu salt okunur incelendi, SMS ve santral belgeleri okundu (API çağrısı yapılmadı,
SMS gönderilmedi, arama başlatılmadı, ayar değiştirilmedi). Claude gecikmesi sahip onayıyla 10 kısa çağrıyla
ölçüldü. Etkinlik alanında internet var (sahip): internetsiz kalma riski düşük, yedekler yalnız ağ kesintisi için.

## 1. Ekip sunucusu (Ubuntu)

### Ölçüm (28 Kas ~14:30, Mac'in o anki ağından; hotspot ölçülmedi)
| Ölçüm | Sonuç |
|---|---|
| OS | Ubuntu 24.04.4 LTS, çekirdek 6.8 |
| CPU / RAM / disk | 4 çekirdek Xeon E5-2697 v2 (x86_64), 3,8 GB RAM (3,2 GB boş), 29 GB boş disk |
| GPU | yok |
| Python / uv | Python 3.12.3 var, uv yok |
| Dinleyen portlar | yalnız 22 (SSH); 80, 443, 8800, 8900'de dinleyen yok |
| Güvenlik duvarı | ufw etkin değil; sağlayıcı tarafında ayrı bir duvar olup olmadığı dinleyici açmadan anlaşılamaz |
| Saat | NTP etkin ve senkron (UTC); Mac'in NTP ofseti -4 ms; iki saatin kaba karşılaştırması 33 ms'nin altında |
| Mac → sunucu RTT | 20 ping: en az 19,7, ortalama 28,4, en çok 97,2 ms; kayıp %0 |
| Sunucu → internet | api.anthropic.com bağlantısı 40 ms, github.com 92 ms, pypi.org 45 ms |
| Yük | boşta (load 0,08) |

### Katkı
- **#3 riskini çözer.** Relay sunucuda koşarsa edge (Mac), merkez ve yük üretici (Windows) yalnız **dışarı doğru**
  bağlanır; etkinlik wifi'ı istemcileri birbirinden ayırsa (client isolation) bile iki dizüstünün birbirini görmesi
  gerekmez. Bugünkü ağda 22 açık ve RTT ~28 ms.
- **Kod değişikliği gerekmez.** Relay'in bağımlılıkları yalnız `fastapi`, `uvicorn`, `pydantic` (modül başlarına
  bakıldı); sunucudaki Python 3.12 yeter, uv kurulması gerekir (kurulum sahip onayıyla, bu issue'da yapılmadı).
  Merkez de bugün ağır içe aktarma yapmıyor (`kadem.center` yalnız fastapi + `kadem.codecs.anlam`); Mimi çözme
  merkeze gelirse GPU'suz 4 çekirdek ve 3,8 GB RAM'de ölçülmeden önerilmez.
- **Sahne 2 için de geçerli:** yük üretici 40 arayanı aynı relay'den geçirir; tek ortak darboğaz sunucuda olur.

### Bilinen etkiler
- **Saat farkı gecikme ölçümüne girer.** Edge gecikmeyi `t_deliver_ms - t_send_ms` olarak hesaplıyor
  (`src/kadem/edge/measure.py`, PR #49): `t_send_ms` Mac'in saati, `t_deliver_ms` relay'in saati. Relay Mac'teyken
  ikisi aynı saat; sunucuya taşınınca saat farkı doğrudan gecikmeye eklenir (eksi ise `max(0, ...)` ile sıfırlanır).
  Kademe seçimi 300 ms (iyi) / 600 ms (kötü) eşikleriyle çalışıyor (`tier_select.py`). Bugün iki saat de senkron ve
  fark ölçüm hassasiyetinin altında, yani risk düşük; ama etkinlik ağı NTP'yi keserse fark büyür. **Prova öncesi iki
  tarafta saat kontrolü** (Mac: `sntp time.apple.com`, Ubuntu: `timedatectl`).
- **Gerçek ağ gecikmesi simülasyona eklenir.** Relay'in `latency_ms` değeri gerçek yolun (~14 ms tek yön) üstüne
  biner; Sahne 1 sayıları "simüle edilen + gerçek" olur. Ölçülen RTT'nin en çok değeri 97 ms: dalgalanma 300 ms
  eşiğinin altında.
- **Kimlik doğrulama yok.** Relay `PUT /api/links/{name}` ve merkez `POST /api/reset` korumasız; ufw kapalı
  olduğundan sunucuda 8800/8900 açılırsa büyük ihtimalle doğrudan internete açılır. Port açılmamalı.

### Önerilen kurulum
SSH tüneli: Mac ve Windows `ssh -N -L 8800:127.0.0.1:8800 <sunucu>` ile bağlanır, relay sunucuda yalnız
`127.0.0.1:8800`'ü dinler. `KADEM_RELAY_URL` varsayılan `ws://127.0.0.1:8800` olarak kalır, internete port açılmaz,
yalnız bugün zaten açık olan 22 gerekir (Windows 10/11'de OpenSSH istemcisi yerleşik). Sunucuda parola ile giriş
var; tünel için anahtar kurmak daha rahat (sahip kararı).

### Merkez paneli jüriye açılabilir mi
Teknik olarak evet (merkez hafif, sunucu internete iyi bağlı), ama **önerilmez**: korumasız `POST /api/reset`, ufw
kapalı, jüri telefonlarından gelen trafik ve canlı sahnede yeni bir hata kaynağı. Panel projektörde zaten görünüyor.
İstenirse salt okunur ayrı bir sayfa ya da ekran görüntüsü QR'ı; bu ayrı bir issue olur.

### İş süresi ve risk
- İş: ~1 sa (uv kurulumu, `uv sync`, relay'i başlatmak, iki makinede tünel, bir prova). Sahip onayı gerekir.
- Risk: etkinlik ağı 22'yi keserse hotspot; ağ kesilirse relay Mac'e geri döner (`KADEM_RELAY_URL` boş
  bırakmak yeter). Sunucu **yedekli bir seçenek**, tek yol değil. Hotspot'tan RTT prova sırasında ölçülmeli.

## 2. SMS API ("kademe 4")

### Belgeden (yalnız okundu)
| Soru | Belgede |
|---|---|
| Kodlama | yalnız üç seçenek: Default (0), Türkçe (1), Unicode (2); ikili / UDH gönderimi yok |
| Tek SMS sınırı | Default 155, Türkçe 150, Unicode 65 karakter; 2 SMS: 301 / 293 / 129 karakter |
| Gelen SMS | `GetMO` (`/mo/list-request`): kısa numaraya anahtar kelimeyle gelen mesajları tarih aralığıyla **yoklama**; tarih biçimi dakika çözünürlüğünde (`yyyy-MM-dd HH:mm`). Gelen SMS için webhook görünmüyor |
| Push | yalnız gönderilen SMS'in teslim raporu (`pushSettings.url`) |
| Sınırlar | eş zamanlı istek sınırı ve günlük rapor sorgu sınırı hata kodları var; sayı belgede yok |
| Kota / kredi | `Credit` uç noktası var, çağrılmadı |
| Teslim süresi | belgede yok; SMS gönderilmediği için ölçülmedi |
| Sponsor puanı | mentöre sorulacak (plan.md 13:00 maddesi) |

### Ölçüm (`data/scenario/callers.json`, 40 arayan, `kadem.codecs.anlam.encode`, main df0f4a8)
| Ne | Sonuç |
|---|---|
| intro paketi (konum + sayılar) | 14 bayt (40/40) |
| utterance paketi (konum + sayılar + tonlama + deflate yazı) | en az 66, ortanca 83, en çok 101 bayt |
| ≤ 140 bayt (tek ikili SMS, issue'daki hedef ≤ 148) | 40/40 |
| base64 paket (en çok 136 karakter), Default kodlama | 40/40 tek SMS |
| aynı yazı düz metin, Türkçe kodlama (en çok 135 karakter) | 40/40 tek SMS |

Uzun konuşmada fark (senaryo cümleleri art arda eklenerek; 40 örnek, sağlayıcının tablolarıyla):
| Konuşma | Düz metin, Türkçe | Kadem paketi, base64, Default |
|---|---|---|
| 1 cümle (ortanca 106 karakter) | 1 SMS | 1 SMS |
| 2 cümle (ortanca 214 karakter) | 2 SMS | 2 SMS |
| 3 cümle (ortanca 322 karakter) | 3 SMS | 2 SMS |

Tonlama alanları ölçümde sabit değerle dolduruldu (3 bayt + kelime başına 1 bit vurgu); boyut değerden bağımsız.

**Sonuç, dürüst hâliyle:** bu sağlayıcının Türkçe kodlamasıyla kısa bir bildirimde SMS sayısı düz metinle aynı;
Kadem yalnız uzun konuşmada daha az SMS tutar. Kadem'in SMS'teki asıl katkısı **konumu, sayıları ve tehlikeleri
merkezin doğrudan okuyacağı biçimde** taşıması: düz metin SMS'te koordinat yok, merkez yazıyı ayrıştırmak
zorunda kalır, birleştirme ve öncelik buna dayanamaz. Sahnede "tek SMS'e sığıyor ve konumu taşıyor" denebilir;
"yarı yarıya daha az SMS" denemez.

### Kademe 4 canlı yapılabilir mi
Zor. Kademe 4'ün yönü arayan → merkez, yani telefondan çıkan (MO) SMS. Bu API'de MO yalnız kısa numaraya gelen
mesajın yoklanması; mesajı gerçek bir telefonun göndermesi gerekir. Edge bir Mac'te, API üzerinden yalnız telefona
giden (MT) SMS atılabilir. Canlı kademe 4 ya base64 metni telefondan elle göndermeyi ya da telefon uygulaması
yazmayı ister; ikisi de kapsam dışı. Ortak hesapta kısa numara ve anahtar kelime olup olmadığı da bilinmiyor.

Uygulanabilir tek kullanım ters yön: **merkezden arayana teyit SMS'i** (MT; "112: bildiriminiz alındı, olay #3").
Bu, sponsor API'sini kullanır ve ~1-2 sa sürer, ama ortak hesaptan gerçek SMS göndermek demektir: sahip kararı,
yalnız ekipten birinin numarasına.

### İş süresi ve risk
- **Sıfır iş:** yukarıdaki ölçümü Sahne 3'e / sunuma koymak.
- **Teyit SMS'i:** ~1-2 sa (merkezde gönderici, olay birleşince tek SMS, kota kontrolü). Risk: ortak hesap, kredi,
  internet; sahnede gecikme belirsiz.
- **Canlı kademe 4:** yapma (yukarıdaki nedenle).

Afette "SMS sesli aramadan önce geçer" iddiası sık anlatılır (FCC ve Ready.gov rehberleri), ancak bu sayfalar
otomatik erişime kapalı olduğu için doğrulanamadı; sahnede kullanılacaksa sahip kaynağı kendisi kontrol etmeli.

## 3. Santral API (WebRTC)

### Belgeden (yalnız okundu; Postman koleksiyonu)
- Bulut santral yönetim API'si: tüm metotlar POST, token başlıkta. Dahili hat ekle/sil, numara (DID) listesi,
  kuyruk, IVR, zaman koşulları, arama başlatma (`call/call`), aktarma, kapatma, TTS ile arama (`speech/ttscall`),
  olay webhook'u (`eventurl`), CDR, ses kaydı ve sesli posta raporları.
- Dahili hat tanımında `webrtc: yes/no` ve `codecs` (örnek `g729,alaw,ulaw`) var; `.env`'de ayrıca bir WebRTC WSS
  adresi var. Yani tarayıcıdan SIP/WebRTC ile bir dahiliye kaydolup gerçek numaradan gelen aramayı almak
  mümkün görünüyor.
- `INFO` firma bilgisinde dahili limiti, yetkiler ve **TTS ve STT bakiyeleri** var (plan.md'deki "sponsor STT/TTS"
  büyük ihtimalle bu).
- **Olay URL'si firma başına yalnız 1 adet** tanımlanabiliyor. Hesap ekipler arasında ortaksa onu değiştirmek diğer
  ekiplerin olaylarını keser: dokunulmamalı.

### Katkı
- Gerçek telefondan gelen arama "gerçek hat" izlenimi verir, ama **Kadem'in hiçbir iddiasını güçlendirmez**:
  Kadem telefonun içindeki katmandır; telefon şebekesi sesi kendi kodekiyle taşır, biz bant daraltamayız, kademe
  indiremeyiz, paket gönderemeyiz.
- **Sunuma bedava bir karşılaştırma:** santralin kodekleri telefon şebekesinin bugünkü hızlarıdır: G.711 (alaw/ulaw)
  64 kbps, G.729 8 kbps (ITU-T). Kadem: 6 kbps, 1,1 kbps, ~0,1 kbps.
- TTS ile arama, merkezin bir ekibi arayıp olay özetini okuması için kullanılabilir (sponsor TTS'i); ama bu, ortak
  hesaptan gerçek arama başlatmak ve bakiye harcamaktır.

### Maliyet, iş, risk
- Gelen aramayı tarayıcıya almak: SIP/WebRTC istemcisi, bir dahilinin WebRTC'ye açılması (ortak hesapta ayar
  değişikliği), gelen sesi merkezin 24 kHz PCM biçimine köprüleme, prova: ~5-8 sa, sözleşmeye yeni süreç.
- TTS araması: ~1-2 sa; bakiye ve gerçek arama, sahip kararı.
- Sahne riski yüksek: WebRTC UDP, STUN/TURN ister; etkinlik ağları bunu sık keser. Ortak hesapta dahili, numara,
  olay URL'si çakışabilir.

### Öneri
Telefon köprüsünü yapma. Kodek karşılaştırmasını sunuma koy (0 iş). TTS aramasını yalnız M3-M4 işleri bittiyse
ve sahip isterse düşün.

## 4. Claude API (yalnız merkezde)

### Katkı
- **Olay özeti:** birleşmiş olaydaki raporların yazılarından operatöre 1-2 cümle ("Yelkovan Sk. 14: 3 arayan,
  en az 8 kişi içeride, gaz kokusu").
- **Öncelik gerekçesi:** `kadem.center.priority` puanını değiştirmez, yalnız neden o puanı aldığını düz Türkçe
  söyler. Puanı formül verir, kararı operatör verir; model sıralamaya ya da birleştirmeye karışmaz.
- Telefonda kullanılmaz: kademe 3 internetsiz ve cihazda çalışma iddiasına dayanıyor.

### Model ve fiyat (Anthropic fiyat tablosu, 3 Kasım 2026 önbelleği; giriş / çıkış, 1M token başına)
| Model | Fiyat | Not |
|---|---|---|
| `claude-haiku-5-5` | $0,10 / $0,50 | en hızlı ve en ucuz; kısa özet için yeterli olması beklenir |
| `claude-sonnet-5-5` | $2 / $10 | daha iyi Türkçe üslup gerekirse |
| `claude-opus-5-5` | $4 / $20 | en yetenekli; düşünme kapatılamaz, gecikme en yüksek |

Kaba maliyet: olay başına ~1 500 giriş + ~150 çıkış token. Haiku 5.5 ile çağrı başına ~$0,0002, 100 güncelleme
~$0,02; Opus 5.5 ile çağrı başına ~$0,01 (düşünme token'ları hariç), 100 güncelleme ~$1. Hackathon ölçeğinde
maliyet sorun değil; seçim gecikmeye göre yapılmalı. **Model seçimi sahibin kararı.**

### Gecikme (ölçüldü, 28 Kas ~14:45, Mac'ten, sahip onaylı 10 çağrı)
Senaryonun üç olayı (`bina-1` 30 bildirim, `bina-2` ve `bina-3` 3'er bildirim); istek: sistem talimatı + olayın
bütün bildirim yazıları, cevap: en çok 2 cümle özet + 1 cümle öncelik gerekçesi. Akışla ölçüldü; ilk token = ilk
yazı parçası. `effort: low`. Çıktı token'larına düşünme dahil.

| Model, düşünme | Çağrı | İlk token (sn) | Toplam (sn) | Giriş / çıkış token |
|---|---|---|---|---|
| `claude-haiku-5-5`, adaptif | 3 | 0,61 / 3,15 / 3,34 (medyan 3,15) | 1,53 / 4,06 / 4,78 (medyan 4,06) | 354-2 090 / 200-706 |
| `claude-haiku-5-5`, kapalı (`disabled`) | 2 | 0,59 / 0,72 | 1,55 / 1,76 | 353-2 089 / 210-243 |
| `claude-sonnet-5-5`, adaptif | 3 | 0,59 / 0,71 / 1,32 (medyan 0,71) | 2,92 / 3,48 / 3,84 (medyan 3,48) | 354-2 090 / 296-368 |
| `claude-sonnet-5-5`, kapalı (`between_tools`) | 2 | 0,75 / 0,81 | 2,93 / 3,40 | 353-2 089 / 293-338 |

- Haiku adaptif düşünmede iki çağrıda uzun düşündü (çıktı 559-706 token) ve Sonnet'ten yavaş kaldı; düşünme
  kapalıyken en hızlısı (~1,6 sn toplam). Sonnet düşünme açık ya da kapalı ~3-3,5 sn.
- 30 bildirimlik olay bile ~2 100 giriş token'ı; maliyet ihmal edilebilir (Haiku ile çağrı başına < $0,001).
- Örnek küçük (model başına 5 çağrı); sayılar sıralama için, kesin değer için değil.
- Öneri: hız önemliyse `claude-haiku-5-5` düşünme kapalı; üslup önemliyse `claude-sonnet-5-5`. İkisi de arka planda
  üretilen bir özet için yeterince hızlı. **Seçim sahibin.**

Özet olay güncellenince arka planda üretilir; panel beklemez, özet gelince yerine oturur. Ekip sunucusundan
api.anthropic.com'a bağlantı 40 ms, yani özet merkezde ya da sunucuda üretilebilir.

### Ağ kesintisi yedeği
Etkinlik alanında internet var (sahip, 28 Kas): Claude API ve harita karoları için internetsiz kalma riski
**düşük**. Yine de ağ kesintisine karşı her olay için **kural tabanlı şablon özet** üretilir (rapor sayısı, sayılar,
tehlikeler, öncelik bileşenleri; hepsi merkezde zaten var). Claude cevap verirse şablonun yerine geçer, vermezse
şablon kalır; panelde hangisi olduğu küçük bir etiketle görünür. Özetler olay sürümüne göre önbelleğe alınır, aynı
olay için tekrar çağrı yapılmaz.

### Veri notu
Senaryo yazıları uydurma, kişisel veri yok. Gerçek 112'de çağrı yazıları hassas kişisel veridir (KVKK); sunumda
"gerçekte kurum içi barındırma ya da yerel model" diye söylenmeli.

### İş süresi ve risk
- İş: ~2-3 sa (şablon özet + Claude çağrısı + önbellek + panelde alan + testler). Panel alanı için sözleşmede
  `Incident`'a `summary` eklenmeli (`ortak` issue).
- Risk: düşük, çünkü yedek her zaman var. API anahtarı yalnız sahibin yerel `.env`'inde durmalı.

## Öncelik sırası
1. **Sunucu + SSH tüneli** (~1 sa, sahip onayıyla uv kurulumu): #3'ü ağdan bağımsız çözer, kod değişmez, 22 açık,
   RTT ~28 ms, saatler senkron; internet yoksa Mac'e geri dönülür.
2. **Sunuma iki ölçüm** (0 iş): "anlam paketi tek SMS'e sığıyor ve konumu taşıyor" ve kodek karşılaştırması
   (G.711 64 / G.729 8 / Kadem 6 - 1,1 - ~0,1 kbps).
3. **Claude ile olay özeti, şablon yedekli** (~2-3 sa, P2): operatör deneyimine katkı, risksiz; ölçülen toplam
   süre Haiku 5.5 (düşünme kapalı) ~1,6 sn, Sonnet 5.5 ~3-3,5 sn; model seçimi sahibin.
4. **Merkezden teyit SMS'i ya da TTS araması** (~1-2 sa): sponsor API kullanımı; ortak hesaptan gerçek SMS/arama,
   yalnız sahip isterse ve M3-M4 bittiyse.
5. **Canlı kademe 4 SMS ve telefon köprüsü:** yapma (MO SMS gerçek telefon ister; telefon şebekesi Kadem'i
   göstermez, sahne riski yüksek).

## Açık kalanlar
- Claude modeli seçimi (sahip).
- Hotspot'tan sunucu RTT'si: prova sırasında.
- Ortak SMS hesabında kısa numara / anahtar kelime ve kota (yalnız teyit SMS'i yapılacaksa).
- Afette SMS iddiasının kaynağı (sahip doğrulamalı).

## Ölçümü yeniden üretme
`uv run python` içinde: `kadem.loadgen.caller.load_scenario` ile 40 arayanı yükle; her biri için
`anlam.encode(AnlamFields(location=location_of(s), counts=counts_of(text), prosody=Prosody(55, 30, 120,
emphasis), text=text))` uzunluğunu al (`emphasis` kelime sayısı kadar bool). SMS parça sayısı sağlayıcının
tablosundan: Default 155/301/454, Türkçe 150/293/442 karakter (1/2/3 SMS); base64 uzunluğu `4 * ceil(n / 3)`.
Uzun konuşma için ardışık 2 ve 3 senaryo cümlesi boşlukla birleştirildi.
