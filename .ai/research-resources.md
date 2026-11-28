# Ekip kaynakları araştırması (issue #48)

Ekibe verilen dört kaynağın Kadem'e katkısı: ekip sunucusu, SMS API, santral API ve Claude API. Kod ve sözleşme
değişikliği yok. Erişim bilgileri (sunucu adı/adresi dahil) bu dosyada yok, olmayacak.

Durum (28 Kas, yazar-48): erişim bilgileri sahipten henüz gelmedi. Sunucu ölçümü ve sağlayıcı belgeleri boş başlık
olarak duruyor; geri kalan her şey koddan ölçüldü ya da kaynağa dayanıyor. Solveline (plan.md'deki sponsor) için
herkese açık API belgesi bulunamadı; web'de yalnız "Solveline Telekom" adında bir firma kaydı var. **SMS ve santral
belge adresi sahipten gelecek.**

## 1. Ekip sunucusu (Ubuntu)

### Katkı
- **#3 riskini çözer (beklenti, ölçülmedi).** Bugün Mac ve Windows birbirine doğrudan bağlanmak zorunda; etkinlik
  wifi'ı istemcileri birbirinden ayırırsa (client isolation) bağlantı kopar. Relay sunucuda koşarsa edge (Mac),
  merkez ve yük üretici (Windows) yalnız **dışarı doğru** bağlanır (`KADEM_RELAY_URL`); iki dizüstünün birbirini
  görmesi gerekmez.
- **Kod değişikliği gerekmez.** Relay'in bağımlılıkları yalnız `fastapi`, `uvicorn`, `pydantic` (modül başlarına
  bakıldı); `uv sync` ekstrasız yeter, model ya da GPU gerekmez. Merkez de bugün ağır içe aktarma yapmıyor
  (`kadem.center` yalnız fastapi + `kadem.codecs.anlam`); Mimi çözme merkeze gelirse bu değişir.
- **Sahne 2 için de geçerli:** yük üretici 40 arayanı aynı relay'den geçirir; tek ortak darboğaz sunucuda olur.

### Bilinen etkiler (koddan)
- **Saat farkı gecikme ölçümüne girer.** Edge gecikmeyi `t_deliver_ms - t_send_ms` olarak hesaplıyor
  (`src/kadem/edge/measure.py`, PR #49): `t_send_ms` Mac'in saati, `t_deliver_ms` relay'in saati. Relay Mac'teyken
  ikisi aynı saat; sunucuya taşınınca Mac ile sunucu arasındaki saat farkı doğrudan gecikmeye eklenir (eksi ise
  `max(0, ...)` ile sıfırlanır). Kademe seçimi 300 ms (iyi) / 600 ms (kötü) eşikleriyle çalışıyor
  (`tier_select.py`); NTP'li iki makinede fark genelde birkaç ms olur, ama etkinlik ağı NTP'yi engellerse fark
  saniyeyi bulabilir ve kademe kendiliğinden düşer. **Prova öncesi iki tarafta saat kontrolü şart**
  (Mac: `sntp -d time.apple.com`, Ubuntu: `timedatectl`).
- **Gerçek ağ gecikmesi simülasyona eklenir.** Relay'in `latency_ms` değeri artık gerçek yolun üstüne biner;
  Sahne 1'deki sayılar "simüle edilen + gerçek gidiş" olur. Ölçülen gerçek tek yön gecikme kadar `latency_ms`
  düşürülebilir.
- **Kimlik doğrulama yok.** Relay `PUT /api/links/{name}` ve merkez `POST /api/reset` korumasız. Portları internete
  açmak, jürideki ya da salondaki herhangi birinin şebekeyi değiştirmesine ya da merkezi sıfırlamasına izin verir.

### Önerilen kurulum (ölçüm sonrası karar)
SSH tüneli: Mac ve Windows `ssh -N -L 8800:127.0.0.1:8800 <sunucu>` ile bağlanır, relay sunucuda yalnız
`127.0.0.1:8800`'ü dinler. Böylece `KADEM_RELAY_URL` varsayılan `ws://127.0.0.1:8800` olarak kalır, internete port
açılmaz, yalnız 22 gerekir (Windows 10/11'de OpenSSH istemcisi yerleşik). Port 22 etkinlik ağında kapalıysa
yedek: relay'i 443'te dinletip güvenlik duvarında yalnız iki IP'ye izin vermek.

### Merkez paneli jüriye açılabilir mi
Teknik olarak evet (merkez hafif, sunucuda koşabilir), ama **önerilmez**: korumasız `POST /api/reset`, jüri
telefonlarından gelen trafik ve canlı sahnede yeni bir hata kaynağı. Panel projektörde zaten görünüyor. İstenirse
salt okunur ayrı bir sayfa ya da ekran görüntüsü QR'ı daha güvenli; bu iş ayrı bir issue olur.

### Ölçülecekler (erişim gelince, salt okunur) — BOŞ
| Ölçüm | Nasıl | Sonuç |
|---|---|---|
| OS, CPU, RAM, disk | `lsb_release -a`, `nproc`, `free -h`, `df -h` | |
| Python 3.12 / uv var mı | `python3 --version`, `uv --version` | |
| Açık portlar, güvenlik duvarı | `ss -tlnp`, `sudo -n ufw status` (sudo istemezse) | |
| Saat senkronu | `timedatectl` | |
| Etkinlik wifi'ından RTT | Mac'ten `ping -c 20`, ayrıca 22/443/8800 TCP bağlantı denemesi (`nc -vz`) | |
| Hotspot'tan RTT | aynısı telefon hotspot'unda | |

### İş süresi ve risk
- İş: ~1 sa (sunucuda `uv sync`, relay'i başlatmak, iki makinede tünel, bir prova). Kurulum sahip onayıyla ayrı iş;
  bu issue'da sunucuya yalnız bakılır.
- Risk: etkinlik ağı 22'yi ya da dış bağlantıyı keserse yine hotspot; sunucuya erişim internete bağlı, internetsiz
  sahnede relay Mac'e geri döner (`KADEM_RELAY_URL` boş bırakmak yeter). Yani sunucu **yedekli bir seçenek**, tek yol
  değil.

## 2. SMS API ("kademe 4")

### Katkı
Veri tamamen kesildiğinde anlam paketi SMS ile gider: sözleşmedeki kademe 3 zaten "best-effort like SMS"
diye tanımlı (bölüm 4.2). Sahnede söylenebilecek ölçülmüş iddia:

**40 senaryo cümlesinin tamamında anlam paketi tek SMS'e sığıyor; aynı cümle düz Türkçe SMS olarak 2 SMS tutuyor.**

### Ölçüm (`data/scenario/callers.json`, 40 arayan, `kadem.codecs.anlam.encode`, main df0f4a8)
| Ne | Sonuç |
|---|---|
| intro paketi (konum + sayılar) | 14 bayt (40/40) |
| utterance paketi (konum + sayılar + tonlama + deflate yazı) | en az 66, ortanca 83, en çok 101 bayt |
| ≤ 140 bayt (tek ikili SMS) | 40/40 |
| ≤ 148 bayt (issue'daki hedef) | 40/40 |
| base64 ile metin SMS'i (GSM-7, 160 karakter) | en çok 136 karakter, 40/40 tek SMS |
| aynı cümle düz metin, UCS-2 (ş, ğ, ı yüzünden) | 39/40 cümle 2 SMS, 1 cümle 3 SMS |
| ham UTF-8 yazı | ortanca 116, en çok 147 bayt; en uzun cümle 135 karakter |

Tonlama alanları ölçümde sabit değerle dolduruldu (rate/pitch/energy 3 bayt + kelime başına 1 bit vurgu); boyut
değerden bağımsız, yalnız kelime sayısına bağlı. Senaryo cümleleri 10 sn'den kısa olabilir; 10 sn hedefi için
gerçek kayıtlarla (Sahne 3, #18) tekrar bakılmalı.

SMS sınırları (3GPP TS 23.040 ve TS 23.038): tek SMS 140 oktet kullanıcı verisi = 160 GSM-7 karakteri ya da
70 UCS-2 karakteri; birleştirilmiş SMS'te her parça 6 baytlık başlık yer, parça başı 134 bayt / 153 / 67 karakter.
Türkçe ulusal kaydırma tablosu (TS 23.038) ş, ğ, ı'yı GSM-7'de taşıyabilir ama operatör ve API desteği belirsiz;
hesapta UCS-2 kabul edildi.

### Tasarım önerisi
- **Base64 metin SMS'i kullan, ikili SMS'e güvenme.** HTTP SMS API'lerinin ikili (8 bit, UDH) gönderimi destekleyip
  desteklemediği sağlayıcıya göre değişir; base64'ün alfabesi (A-Z, a-z, 0-9, `+`, `/`, `=`) GSM-7 temel tablosunda
  olduğundan her metin SMS'i taşır ve 101 baytlık en büyük paket bile tek SMS'e sığar. Paket biçimi değişmez.
- **Merkez SMS'i nasıl alır:** sağlayıcının gelen SMS webhook'u (HTTP POST) herkese açık bir adres ister; bu,
  ekip sunucusuyla birleşir (sunucu webhook'u alır, merkeze relay frame'i gibi iletir). Webhook yoksa merkez gelen
  kutusunu yoklar (polling). **Hangisinin olduğu belgeden doğrulanmalı (sahipten).**

### Belgeden doğrulanacaklar (Solveline, belge adresi sahipten) — BOŞ
| Soru | Sonuç |
|---|---|
| Gelen SMS: webhook mı, yoklama mı, hiç yok mu | |
| İkili / UDH gönderimi var mı (base64 ile gerek kalmaz) | |
| Gönderen numara / başlık, ortak hesapta kota | |
| Belgede yazan teslim süresi | |
| Sponsor puanına etkisi | mentöre sorulacak (plan.md 13:00 maddesi) |

Teslim gecikmesi ölçülmedi: issue kuralı gereği SMS gönderilmedi. SMS teslimi tipik olarak saniyeler sürer, sesli
görüşme gibi gerçek zamanlı değildir; kademe 4 yalnız yazı ve alanlar taşır, ses taşımaz.

Afette "SMS sesli aramadan önce geçer" iddiası sık anlatılır (FCC ve Ready.gov rehberleri), ancak bu sayfalar
otomatik erişime kapalı olduğu için burada doğrulanamadı; sahnede kullanılacaksa sahip kaynağı kendisi açıp
kontrol etmeli.

### İş süresi ve risk
- **Sıfır iş seçeneği:** yukarıdaki tabloyu Sahne 3'e / sunuma koymak ("tek SMS'e sığıyor"). Ölçüm hazır.
- **Canlı kademe 4:** edge'de SMS gönderimi (~1-2 sa), merkezde webhook/yoklama ucu ve çözme (~1-2 sa), sözleşmeye
  yeni taşıma (`ortak` issue, iki hat onayı), prova. Toplam ~4 sa + sözleşme turu.
- Risk: sahnede gerçek SMS ortak hesaba, kotaya ve internete bağlı; telefon yerine Mac'ten API ile gönderildiği
  sahnede söylenmeli (bu bir benzetim). Gelen SMS desteği yoksa canlı kademe 4 olmaz.

## 3. Santral API (WebRTC)

### Katkı
Jüri gerçek bir telefondan arar, çağrı tarayıcıya WebRTC ile düşer: "gerçek hat" izlenimi. Ama **Kadem'in hiçbir
iddiasını güçlendirmez**: Kadem telefonun içindeki katmandır; gerçek telefon hattı (PSTN) sesi kendi codec'iyle
taşır, biz bant daraltamayız, kademe indiremeyiz, paket gönderemeyiz. Çağrı ancak "Kadem kapalı" tarafında bir
örnek olabilir ve o taraf simülatörde zaten var.

### Maliyet, iş, risk (belge görülmeden tahmin)
- İş: tarayıcı SIP/WebRTC istemcisi ya da sağlayıcı SDK'sı, numara/hat tanımı, gelen sesi merkezin 24 kHz PCM
  biçimine köprüleme, kayıt ve prova: ~5-8 sa. Sözleşmeye yeni süreç ve ses yolu girer.
- Maliyet: numara ve dakika ücreti sağlayıcıya bağlı; ortak hesapta ayar değiştirmeden bakılamadı (sahipten).
- Sahne riski yüksek: WebRTC UDP, STUN/TURN ister; etkinlik ağları bunu sık keser. Ortak hesabı başka ekipler de
  kullanıyorsa numara ya da kota çakışabilir.

### Öneri
Yapma. Süre M3-M4 işleriyle yarışır ve demoya kanıt eklemez. Sunumda "gerçek hatta entegrasyon" yol haritası
cümlesi olarak geçebilir.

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

### Gecikme
Ölçülmedi: ölçüm ücretli API çağrısı ister, sahip onayı gerekiyor. Önerilen ölçüm: senaryodaki 6 olayın her biri
için seçilen modelle 3 çağrı, ilk token ve toplam süre. Özet zaten olay güncellenince arka planda üretilir; panel
beklemez, özet gelince yerine oturur.

### İnternetsiz sahne yedeği
Her olay için **kural tabanlı şablon özet** her zaman üretilir (rapor sayısı, sayılar, tehlikeler, öncelik
bileşenleri; hepsi merkezde zaten var). Claude erişilebilirse şablonun yerine geçer, değilse şablon kalır; panelde
hangisi olduğu küçük bir etiketle görünür. Özetler olay sürümüne göre önbelleğe alınır, aynı olay için tekrar
çağrı yapılmaz. Böylece internet kopması paneli bozmaz.

### Veri notu
Senaryo yazıları uydurma, kişisel veri yok. Gerçek 112'de çağrı yazıları hassas kişisel veridir (KVKK); sunumda
"gerçekte kurum içi barındırma ya da yerel model" diye söylenmeli.

### İş süresi ve risk
- İş: ~2-3 sa (şablon özet + Claude çağrısı + önbellek + panelde alan + testler). Panel alanı için sözleşmede
  `Incident`'a `summary` eklenmeli (`ortak` issue).
- Risk: düşük, çünkü yedek her zaman var. API anahtarı yalnız sahibin yerel `.env`'inde durmalı.

## Öncelik sırası
1. **Sunucu + SSH tüneli** (~1 sa, ölçümden sonra): #3'ü ağdan bağımsız çözer, kod değişmez, internet yoksa Mac'e
   geri dönülür. Koşul: ölçüm tablosu dolsun, saat farkı kontrol edilsin.
2. **"Tek SMS'e sığıyor" ölçümü sunuma** (0 iş): ölçüm hazır, güçlü ve dürüst bir iddia.
3. **Claude ile olay özeti, şablon yedekli** (~2-3 sa, P2): operatör deneyimine katkı, risksiz; model ve ölçüm için
   sahip onayı.
4. **Canlı kademe 4 SMS** (~4 sa + sözleşme): yalnız belgeler gelen SMS'i ve kotayı doğrularsa ve M3 işleri
   bittiyse.
5. **Santral:** yapma.

## Açık kalanlar
- Erişim bilgileri ve Solveline belge adresi (sahipten): sunucu ölçüm tablosu, SMS ve santral belge soruları.
- Claude gecikme ölçümü (ücretli, sahip onayı).
- Afette SMS iddiasının kaynağı (sahip doğrulamalı).

## Ölçümü yeniden üretme
`uv run python` içinde: `kadem.loadgen.caller.load_scenario` ile 40 arayanı yükle; her biri için
`anlam.encode(AnlamFields(location=location_of(s), counts=counts_of(s.text), prosody=Prosody(55, 30, 120,
emphasis), text=s.text))` uzunluğunu al (`emphasis` kelime sayısı kadar bool); base64 uzunluğu
`4 * ceil(n / 3)`; UCS-2 parça sayısı `1 if len(text) <= 70 else ceil(len(text) / 67)`.
