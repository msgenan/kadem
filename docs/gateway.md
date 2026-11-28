# Santral (Asterisk) kurulumu ve çalışma kılavuzu

Geçit çiftinin telefon bacağı: ekip sunucusundaki Asterisk, hackathon santrali (PBX) üzerinden iki telefonu dışarı
arar ve açılan her bacağın sesini AudioSocket ile dizüstüdeki geçide iletir. Karar: `.ai/plan-gateway.md` K1 ve K2.
Gerekçe ve seçenekler: `.ai/research/gateway-pbx.md` (bölüm 2b, 2.5, 5, 6). Sözleşme: `docs/contract.md` bölüm 1
ve 8.2.

```
telefon ─ santral ─SIP/RTP G.711─ Asterisk (ekip sunucusu) ─AudioSocket 127.0.0.1:9092/9093─┐
                                                                      ssh -R tüneli          │
                                        dizüstü: geçit (A Mac'te 9092, B Windows'ta 9092) ◄──┘
```

Sunucudaki düzen repodaki üç betikle kurulur ve yönetilir: `scripts/pbx/render.sh` (Asterisk yapılandırması),
`scripts/pbx/call.sh` (dışarı arama), `scripts/pbx/fw.sh` (güvenlik duvarı). Sunucuda `/etc/kadem/` altında
dururlar; üçü de değerleri `/etc/kadem/kadem.env`'den okur ve hiçbir değeri ekrana yazmaz.

**Bu belgede ve betiklerde adres, dahili numarası, parola ve telefon numarası yoktur.** Yer tutucular:

| Yer tutucu | Ne | Nereden |
|---|---|---|
| `<sunucu>` | ekip sunucusunun adresi | ekipte paylaşılır (`docs/server.md`) |
| `<santral-ağı>` | santral adresinin `/24` ağı; `render.sh` ve `fw.sh` `PBX_REGISTER_HOST`'tan hesaplar | sunucuda `/etc/kadem/state/net.txt` (son bayt gizli) |

`/etc/kadem/kadem.env` anahtarları (değerleri yalnız sunucuda):

| Anahtar | Ne |
|---|---|
| `PBX_REGISTER_HOST` | santralin SIP kayıt adresi (ad ya da adres, port yok: 5060) |
| `PBX_EXT_A`, `PBX_EXT_A_PASSWORD` | geçit A dahilisi (201): SIP kullanıcı adı ve parolası |
| `PBX_EXT_B`, `PBX_EXT_B_PASSWORD` | geçit B dahilisi (202) için aynısı |
| `KADEM_PHONE_A`, `KADEM_PHONE_B` | dışarı aranacak iki telefon (sahip, Salih), santralin beklediği biçimde |

Değerler yalnız sunucudaki `/etc/kadem/kadem.env` dosyasında (yalnız `root`, `600`) ve `render.sh`'nin ondan
ürettiği iki Asterisk dosyasında (`pjsip.conf`, `pjsip_wizard.conf`; `root:asterisk 640`) durur. Hiçbiri repoya,
issue'ya, PR'a ya da sohbete yazılmaz.

Kural: **sunucudaki her kurulum ve port adımı uygulanmadan önce sahibe gösterilir** (issue #85). `docs/server.md`
"port açılmaz" der; K1 bunun tek istisnasıdır: SIP ve küçük bir RTP aralığı, yalnız santralin ağına. `ufw`
yine açılmaz (SSH'yi kesme riski); süzme Asterisk'in kendi erişim listesi ve `fw.sh`'nin `iptables` kurallarıyla
yapılır. Dışarı arama yalnız `call.sh` ile, yalnız sunucuda `root` kabuğundan başlar ve yalnız `kadem.env`'deki iki
numarayı arar; santralden gelen hiçbir arama dışarı arama başlatamaz (7. bölüm).

## 0. Görevlilerden istenecekler (Asterisk'ten önce, 15 dk)

1. Ekibe ayrılmış iki dahili (201 geçit A, 202 geçit B), SIP kullanıcı adı ve güçlü parola.
2. Dahililerde kodek: `alaw,ulaw` (Ubuntu'nun Asterisk'inde G.729 yok).
3. Kayıt adresi ve taşıma (betikler UDP 5060 varsayar).
4. Santralin SIP ve ses (RTP) için kullandığı adres aralığı (betikler kayıt adresinin `/24`'ünü varsayar).
5. 201 ve 202 dışarı, cep telefonuna arayabilir mi (`callpermission` 3: yerel + sabit + GSM), numara hangi
   biçimde çevrilir (DID'ler `90` ile başlar, cep için büyük olasılıkla `905xxxxxxxxx`), arayan numara hangi DID
   olur, ortak bakiyeden harcamamıza izin var mı.
6. Dahililerde aynı anda ikinci arama (`callwaiting`) açık mı (yük denemesi için, şart değil).

Gelen arama kullanılmaz: ortak DID başka bir ekibin sesli asistanına gider ve o kurala dokunulmaz (K2, 22:10).
Santral hesabının olay adresine (event URL) dokunulmaz; hesap ortaktır.

## 1. Asterisk kurulumu (sunucu, bir kez, ~30 dk)

Durum (28 Kas): Asterisk 20.6 kuruldu, iki dahili (`gw-a`, `gw-b`) `Registered` doğrulandı.

### Paket: başlatılmadan kur, servis kapalı

Örnek ayarlar pek çok kanalı ve HTTP/AMI'yi açar; paket kurulurken Asterisk'in bu ayarlarla bir an bile
başlamaması için `policy-rc.d` ile kurulur ve servis açılışta başlamaz (`disable`):

```sh
ssh root@<sunucu>
printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d && chmod 755 /usr/sbin/policy-rc.d
apt update && apt install -y asterisk    # Ubuntu 24.04: Asterisk 20.6, AudioSocket modülleri dahil
rm -f /usr/sbin/policy-rc.d
systemctl disable asterisk               # yeniden başlatmada kendiliğinden açılmaz
```

### Betikler ve `kadem.env`

```sh
# dizüstünden, repo kökünde:
scp scripts/pbx/render.sh scripts/pbx/call.sh scripts/pbx/fw.sh root@<sunucu>:/etc/kadem/
# sunucuda:
install -d -m 700 -o root -g root /etc/kadem          # scp'den önce yoksa
chmod 700 /etc/kadem/render.sh /etc/kadem/call.sh /etc/kadem/fw.sh
# sahip /etc/kadem/kadem.env'i kendisi yazar (içerik burada yok), sonra:
chown root:root /etc/kadem/kadem.env && chmod 600 /etc/kadem/kadem.env
ls -l /etc/kadem/kadem.env                            # -rw------- root root
```

Karar (sahip, #139 yorumu): değerleri sahip kendisi girer (Salih'in numarası Salih'in onayıyla). Satırlar
tırnaksız `ANAHTAR=değer`, anahtarlar yukarıdaki tabloda. Dosya betiklerce kabukta `.` ile okunur: değerde boşluk,
`$`, tırnak ya da `;` olmamalı (Asterisk yapılandırmasında `;` yorum başlatır, parola kesilir). Kontrol yalnız
`ls -l` ile yapılır, dosya `cat` edilmez. `call.sh`'nin yeri sabittir: dialplan `/etc/kadem/call.sh`'yi çağırır.

### `render.sh`: yapılandırmayı üret

```sh
/etc/kadem/render.sh        # "render tamam"; değer yazdırmaz
```

`render.sh` `kadem.env`'i okur, santral adresini çözer, `/24` ağını hesaplar ve şu dosyaları **tamamen** yeniden
yazar (değer içerenler `root:asterisk 640`):

| Dosya | İçerik |
|---|---|
| `modules.conf` | `autoload`; `chan_sip`, IAX, MGCP, Skinny, Unistim, OOH323, DAHDI, DUNDi, WebSocket, HEP, CSV CDR, CEL, phoneprov, ARI yüklenmez |
| `http.conf`, `manager.conf` | `enabled=no` (HTTP ve AMI kapalı) |
| `rtp.conf` | RTP yalnız `10000-10099` |
| `logger.conf` | yalnız `messages => warning,error`; `full` log yok (KVKK: numara loga düşmez) |
| `pjsip.conf` | UDP `0.0.0.0:5070` (öntanımlı 5060 değil), `endpoint_identifier_order=ip`, `acl-santral` (her yer `deny`, yalnız `<santral-ağı>` `permit`); `640` |
| `pjsip_wizard.conf` | `gw-a` ve `gw-b` sihirbazları: santrale kayıt (`contact_user` `gw-a`/`gw-b`), kimlik, `alaw,ulaw`, `direct_media=no`, `rtp_symmetric`, `force_rport`, `rewrite_contact`, `identify/match=<santral-ağı>`, `aor/qualify_frequency=0`; `640` |
| `extensions.conf` | `kadem-in` (gelen her aramayı kapatır), `kadem-echo`, `kadem-out-a`, `kadem-out-b`, `kadem-direct-a` (7. bölüm) |
| `/etc/kadem/state/net.txt` | hesaplanan ağ, son bayt `x` |

Denenip öğrenilenler:

- Sihirbaz (`type=wizard`) bölümleri **`pjsip_wizard.conf`'ta** durur; `pjsip.conf`'a yazılınca Asterisk 20.6'da
  çalışmadı.
- `aor/qualify_frequency=0`: santral `OPTIONS`'a cevap vermiyor; açık bırakılınca uçlar `Unavailable` görünüyor ve
  dışarı arama kurulmuyor.
- `gw-b`, `gw-a`'dan türer (`[gw-b](gw-a)`); yalnız kimlik ve `contact_user` farklı.
- Asterisk 20.6'da `UUID()` dialplan fonksiyonu yok. AudioSocket kimliği çekirdekten okunur:
  `Set(ID=${FILTER(0-9a-f-,${SHELL(cat /proc/sys/kernel/random/uuid)})})`, sonra `AudioSocket(${ID},...)`.

`kadem.env` her değiştiğinde: `/etc/kadem/render.sh && asterisk -rx "core reload"`.

### Güvenlik duvarı: `fw.sh` (sahip onayıyla)

```sh
/etc/kadem/fw.sh up       # 5070/udp ve 10000-10099/udp: yalnız <santral-ağı> ACCEPT, gerisi DROP
/etc/kadem/fw.sh show     # dört kural, ağ son baytı gizli
/etc/kadem/fw.sh down     # kuralları geri alır
```

`ufw`'ye ve 22'ye dokunulmaz. `up` tekrar çalıştırılırsa kural çoğalmaz (`-C` ile önce bakar). Kurallar yeniden
başlatmada silinir; hackathon için bu istenen davranıştır. `fw.sh` de `kadem.env`'i okur: `down`, `kadem.env`
silinmeden önce çalıştırılır.

### Başlat ve doğrula

```sh
systemctl start asterisk                  # disable yalnız açılışta başlamayı kapatır
asterisk -rx "pjsip show registrations"   # gw-a ve gw-b: Registered
asterisk -rx "pjsip show endpoints"       # gw-a, gw-b; anonim uç yok
ss -lunpt | grep asterisk                 # yalnız :5070 (ve arama sırasında 10000-10099)
ss -ltnp  | grep asterisk                 # boş olmalı
/etc/kadem/fw.sh show                     # dört kural
```

Asterisk 5070 dışında bir port dinliyorsa (ör. `:5060` chan_sip, `:4520` DUNDi, `:4569` IAX, `:5038` AMI,
`:8088` HTTP) `render.sh` uygulanmamıştır; durdurup yeniden çalıştırın.

## 2. Yankı testi (5 dk, Python'suz)

```sh
/etc/kadem/call.sh echo-a     # telefon A'yı 201 üzerinden arar
/etc/kadem/call.sh echo-b     # telefon B'yi 202 üzerinden arar
```

Telefon açınca bip duyulur, ardından söylediğiniz yarım saniyeden kısa gecikmeyle geri gelir (`kadem-echo`:
`Playback(beep)`, `Echo()`). Bu tek test kaydı, dışarı arama iznini, SIP'i, iki yönlü RTP'yi, kodeği ve NAT'ı
birlikte doğrular. Durdurmak için telefonu kapatın. Her deneme ortak bakiyeden harcar (7. bölüm, koşullar).

## 3. Tüneller ve AudioSocket

Asterisk sesi sunucunun `127.0.0.1:9092`/`9093` portuna verir; tünel o portu dizüstüdeki geçide taşır. Python
tarafında sunucuda port açılmaz.

macOS (geçit A; relay tüneliyle aynı komutta):

```sh
ssh -N -L 8800:127.0.0.1:8800 -R 127.0.0.1:9092:127.0.0.1:9092 \
  -o ServerAliveInterval=5 -o ServerAliveCountMax=3 -o ExitOnForwardFailure=yes \
  -i ~/.ssh/kadem_server -o IdentitiesOnly=yes root@<sunucu>
```

Windows (geçit B, PowerShell, tek satır; yerelde 9092, sunucuda 9093):

```powershell
ssh -N -L 8800:127.0.0.1:8800 -R 127.0.0.1:9093:127.0.0.1:9092 -o ServerAliveInterval=5 -o ServerAliveCountMax=3 -o ExitOnForwardFailure=yes -i $env:USERPROFILE\.ssh\kadem_server -o IdentitiesOnly=yes root@<sunucu>
```

- `ServerAliveInterval=5` ve `ServerAliveCountMax=3`: takılan tünel 15 sn içinde kapanır. AudioSocket bacağında
  okuma zaman aşımı yoktur (#89), FIN göndermeden ölen tünel aramayı açık tutar; bunu tünel ayarı keser.
  Kapanınca komutu yeniden çalıştırın (ya da `autossh -M 0` ile aynı seçenekler).
- Windows'un kısıtlı anahtarı (`docs/server.md`, "Yalnız tünel anahtarı") `port-forwarding` içerir; `permitopen`
  yalnız `-L`'yi sınırlar, yani bu anahtar bugün sunucuda herhangi bir loopback portunda `-R` dinleyebilir
  (`man sshd`, `permitlisten`). `authorized_keys` satırına `permitlisten="127.0.0.1:9093"` eklenir (sahip onayıyla);
  bu `-R`'yi yalnız 9093'e daraltır:
  `restrict,port-forwarding,permitopen="127.0.0.1:8800",permitlisten="127.0.0.1:9093",command="/bin/false" ssh-ed25519 AAAA... kadem-windows`
- Sunucuda kontrol: `ss -ltn | grep -E '9092|9093'` yalnız `127.0.0.1` göstermeli.

### AudioSocket döngü testi (geçit kodu olmadan)

İki dizüstünde, tüneller açıkken geçit yerine yankı sunucusunu çalıştırın:

```sh
uv run python scripts/fake_phone.py serve          # 127.0.0.1:9092'de yankı sunucusu
```

Sonra sunucuda `/etc/kadem/call.sh pair` (7. bölüm). Her telefon açınca kendi sesini duymalı. Log her saniye
`call <uuid>: ~50.0 frames/s` yazmalı (20 ms kareler). "ignoring message type 0x.." uyarısı Asterisk'in 8 kHz dışı
ses yolladığını gösterir: sözleşme 8.2'ye bakın. Bağlantı gelmiyorsa tünel kapalı ya da sunucu tarafı port
yanlıştır. Yalnız A denenecekse B'nin dizüstünde de `serve` açık olsun ya da B çalınca açılmasın (9093'te dinleyen
yoksa B bacağı hemen kapanır).

Sonra geçit süreci (G8) aynı porta oturur; Asterisk tarafında değişiklik gerekmez.

## 4. Yedek: santralsiz sahte telefon

Santral, tünel ya da sunucu yetişmezse sahnede sahte telefonlar kullanılır (sözleşme 8.2). Asterisk'in yerini
`dial` tutar; WAV'ı gerçek zamanlı söyler ve geçidin cevabını kaydeder:

```sh
uv run python scripts/fake_phone.py serve                                     # geçit yerine yankı (ya da G8)
uv run python scripts/fake_phone.py dial recordings/ornek.wav recordings/ornek.echo.wav
uv run python scripts/fake_phone.py loop recordings/ornek.wav recordings/ornek.loop.wav   # soket olmadan
```

Port `KADEM_GATEWAY_AUDIO_PORT` (öntanımlı 9092) ya da `--port` ile verilir. Son çare: eski uygulama demosu
(`docs/demo.md`).

## 5. Arıza tablosu

| Belirti | Olası neden | Ne yapılır |
|---|---|---|
| `Rejected` / `Unregistered` | kullanıcı adı ya da parola, port, taşıma | `asterisk -rx "pjsip set logger on"`, 401/403'e bakın; `kadem.env`, `render.sh`, `core reload` |
| Uç `Unavailable`, arama kurulmuyor | `qualify` açık, santral `OPTIONS`'a cevap vermiyor | `pjsip_wizard.conf`'ta `aor/qualify_frequency=0` olmalı (`render.sh` yazar) |
| Sihirbaz uçları hiç yok | sihirbaz `pjsip.conf`'a yazılmış | `pjsip_wizard.conf`'ta olmalı; `render.sh` yeniden |
| `render.sh`: "santral adresi çözülemedi" | `PBX_REGISTER_HOST` boş ya da çözülmüyor | `getent ahostsv4` ile bakın; sahip `kadem.env`'i düzeltir |
| `call.sh`: "... boş: /etc/kadem/kadem.env içine yazın" | numara anahtarı eksik | sahip `kadem.env`'e ekler |
| Tek yönlü ses | RTP engelli ya da SDP'de yanlış adres | `fw.sh show`; sunucu NAT arkasındaysa `transport-udp`'ye `external_media_address` gerekir (`render.sh`'de yok) |
| Ses yok, `488` | kodek | dahilide `alaw,ulaw`; `pjsip show endpoint gw-a` |
| AudioSocket bağlanmıyor | tünel kapalı, port yanlış, geçit dinlemiyor | sunucuda `ss -ltn \| grep 9092`; tüneli yeniden açın |
| Tünel yeniden açılmıyor: `remote port forwarding failed` | ağ kopunca sunucudaki eski `sshd` oturumu 9092/9093'ü hâlâ tutuyor (`ServerAlive*` yalnız istemci tarafını keser) | sunucuda `ss -ltnp \| grep -E '9092\|9093'` ile eski `sshd` sürecini bulup kapatın (sahip onayıyla) |
| Ses bozuk ya da hızlı/yavaş | bayt sırası ya da kare temposu | `scripts/fake_phone.py serve` ile kare/sn'ye bakın |
| Dışarı arama `403` / `Forbidden` (INVITE'a) | dahilinin `callpermission`'ı GSM'e izin vermiyor ya da bakiye yok | görevlilere sorun (0. bölüm, madde 5) |
| Dışarı arama `404` / `484` | numara biçimi santralin beklediği gibi değil | sahip `kadem.env`'de biçimi düzeltir (`905xxxxxxxxx`); `call.sh` her çalışmada yeniden okur |
| `pair`: A açıyor, B hiç çalmıyor | `call.sh` A'nın `Up` olduğunu görmedi (45 sn) ya da B'nin aranması hata verdi | `call.sh`'nin çıktısına bakın; o an elle `call.sh b-pair` |
| B açıyor, ses yok, birkaç saniyede kapanıyor | B, A açıldıktan 30 sn sonra açtı; geçit B bacağı reddetti (`WAIT_LEG_S`) | `pair`'i yeniden çalıştırın; B hızlı açsın (7. bölüm, zamanlama) |
| `demo status`: `tunnel_a` down, "9092 dinlenmiyor" | Mac tüneli kapalı ya da `ExitOnForwardFailure` ile çıktı (8800 yerelde dolu, sunucuda eski oturum 9092'yi tutuyor) | `out/demo/tunnel.log`; yerelde `lsof -iTCP:8800`; sunucudaki eski oturum için yukarıdaki satır; `demo prepare` yeniden |
| `demo status`: `gateway_b` down | Salih'in geçidi ya da Windows tüneli kapalı | Salih geçidi ve tüneli yeniden açar (3. bölüm); `tunnel_b` de down ise tünel |
| `demo status`: `tunnel_a`, `tunnel_b`, `pbx` down, "sunucuya ulaşılamadı (ssh)" | `.env`'de `KADEM_SERVER_HOST` yok/yanlış, anahtar yok, ağ | `ssh -i ~/.ssh/kadem_server root@<sunucu> true` elle; hata metni sayfaya bilerek yazılmaz |
| Düğme `409` | arama sürüyor (call.sh çalışıyor ya da sunucuda kanal açık) | önce "Kapat" (`POST /api/demo/hangup`), sonra yeniden |
| Düğme `503` | bir denetim down | cevaptaki `error` hangisi olduğunu söyler; o satırı düzeltin |
| `call.sh hata (1): telefon A 45 sn içinde açılmadı` | A açmadı | yeniden basın; B aranmadı |

## 6. Kapatma (hackathon sonu)

Sıra önemli: `fw.sh down` `kadem.env`'i okur, o yüzden önce kurallar geri alınır, sonra değerler silinir.

```sh
/etc/kadem/fw.sh down                                     # iptables kuralları geri; "kural yok" demeli
systemctl stop asterisk && systemctl disable asterisk
rm -f /etc/asterisk/pjsip.conf /etc/asterisk/pjsip_wizard.conf   # santral adresi, ağ, dahililer, parolalar
rm -rf /etc/kadem                                         # kadem.env (numaralar), üç betik, state/
ls /etc/kadem /etc/asterisk/pjsip.conf /etc/asterisk/pjsip_wizard.conf 2>&1   # üçü de "No such file"
```

`render.sh`'nin yazdığı diğer dosyalar (`modules.conf`, `extensions.conf`, `rtp.conf`, ...) değer içermez; Asterisk
tamamen kaldırılacaksa `apt purge -y asterisk` (sahip kararı). Görevlilere dahililerin bırakıldığını söyleyin;
dahililerin dışarı arama iznini geri almalarını isteyin. Windows anahtarındaki `permitlisten` eklentisini geri alın.

## 7. Dışarı arama (K2: sistem arar)

Karar (sahip, 28 Kas 22:10, `.ai/plan-gateway.md` K2): ortak DID başka bir ekibin sesli asistanına gidiyor ve o
kurala dokunulmaz, bu yüzden telefonlar santrali aramaz; **sunucudaki Asterisk iki telefonu arar**. Önce sahibi 201
(`gw-a`) üzerinden, o açınca Salih'i 202 (`gw-b`) üzerinden. Açılan her bacak kendi geçidine gider: A sunucuda
`127.0.0.1:9092` (tünel, Mac), B `127.0.0.1:9093` (tünel, Windows).

```
root: /etc/kadem/call.sh pair
  ├─ originate PJSIP/<A>@gw-a ─► telefon A açar ─► kadem-out-a ─AudioSocket :9092─► geçit A (call)
  ├─ A'nın kanalı Up olana kadar bekler (0,5 sn aralıkla, en çok 45 sn)
  └─ originate PJSIP/<B>@gw-b ─► telefon B açar ─► kadem-out-b ─AudioSocket :9093─► geçit B (meet)
```

### Akış

1. Sunucuda `root` `/etc/kadem/call.sh pair` çalıştırır. Betik iki numaranın `kadem.env`'de olduğuna bakar ve
   `asterisk -rx "channel originate PJSIP/<A>@gw-a extension s@kadem-out-a"` ile telefon A'yı 201 üzerinden arar.
   Numara komut satırına yalnız betiğin içinde girer; kabuk geçmişine ve ekrana düşmez.
2. A açınca kanal `kadem-out-a`'ya girer ve `AudioSocket` A'nın sesini geçit A'ya verir. `call.sh` bu arada
   `asterisk -rx "core show channels concise"` ile A'nın kanalını yoklar; kanal `Up` olunca telefon B'yi arar
   (hâlâ `root` olarak, adım 4). A 45 sn içinde açmazsa B aranmaz, betik hata ile çıkar.
3. Geçit A (`call`) telefon bacağı gelir gelmez `a-b` çağrısını `dial:<B dahilisi>` ile açar (sözleşme 8.3).
   Geçit B (`meet`) gelen bacağı bekletir.
4. `call.sh`, telefon B'yi 202 üzerinden arar; B açınca `kadem-out-b` sesi geçit B'ye verir. Geçit B bekleyen
   bacakla eşleştirir ve `b-a`'yı açar. Geçit kodu ve eşleştirme değişmez: A `call`, B `meet`, ikisi de
   AudioSocket'ten gelen bacağı "telefon geldi" sayar, aramanın yönünü bilmez.
5. Kapanış aynı: bir telefon kapatınca geçitler çifti bitirir, karşı geçit kendi AudioSocket'ini kapatır,
   Asterisk o telefonu da kapatır (sözleşme 8.3, Hangup).

`call.sh` alt komutları: `echo-a`, `echo-b` (yankı testi, 2. bölüm), `pair` (çift), `direct` (Kadem'siz kıyas, aşağıda). `b-pair` yalnız B'yi arar;
`pair`'in B adımı aksarsa elle yedek olarak kullanılır. Durdurmak: telefonu kapatın ya da `asterisk -rx "channel request hangup all"`
(sunucuda başka arama yoktur).

### Kıyas araması: Kadem'siz doğrudan köprü (`call.sh direct`, #172)

Tur 1'de kademe 1 "normal telefondan çok boğuk" bulundu. Santral yolu G.711 dar bant (3,4 kHz), cep-cep VoLTE HD
(7 kHz); kaybın santral yolundan mı Kadem'den mi geldiğini ayırmak için aynı hat Kadem'siz de aranır:

```
root: /etc/kadem/call.sh direct
  ├─ originate PJSIP/<A>@gw-a ─► telefon A açar ─► kadem-direct-a: Wait(120)
  ├─ A'nın kanalı Up olana kadar bekler (0,5 sn aralıkla, en çok 45 sn), kanal adını alır
  └─ originate PJSIP/<B>@gw-b application Bridge(<A'nın kanalı>,x) ─► B açınca iki bacak köprülenir
```

AudioSocket, tünel ve geçit yoktur; iki G.711 bacağı Asterisk'te doğrudan köprülenir (`direct_media=no`, ses
sunucudan geçer ama kodlanıp çözülmez). Dışarı arama kuralları aynı: yalnız `kadem.env`'deki iki numara, yalnız
`root` `call.sh` ile; numara yalnız `channel originate` komutuna girer, yazdırılmaz. Bir telefon kapatınca öteki
de kapanır (`Bridge`'in `x` seçeneği); B açmazsa A 120 sn sonra kapanır. Durdurmak `pair` ile aynı.

Kurulum (lider, sunucuda, bir kez): güncel `render.sh` ve `call.sh`'yi `scp` ile `/etc/kadem/`'e koyun, sonra
`/etc/kadem/render.sh && asterisk -rx "dialplan reload"`. Doğrulama: `asterisk -rx "dialplan show kadem-direct-a"`
bağlamı gösterir. `pair` değişmez; bağlam yalnız `direct` ile kullanılır.

Demo kontrolünden: `POST /api/demo/call?mode=direct`. Hazırlık denetimi yalnız `pbx`'e bakar (relay, geçit ve
tüneller gerekmez); arama sürüyorsa yine `409`.

Geri alma: önceki `render.sh` ve `call.sh`'yi geri koyup `/etc/kadem/render.sh && asterisk -rx "dialplan reload"`;
`render.sh` `extensions.conf`'u tamamen yeniden yazdığı için `kadem-direct-a` kalkar. Yalnız aramayı durdurmak
için `asterisk -rx "channel request hangup all"`.

### Asterisk'in kullanıcısı (çözüldü)

İlk tasarımda B'yi dialplan'dan `System(/etc/kadem/call.sh b-pair &)` arıyordu. Asterisk `asterisk` kullanıcısıyla
çalışır ve `kadem.env`'i (`root`, `600`; `/etc/kadem` `700`) okuyamaz: A açılıyor, B hiç çalmıyordu. `System`
satırı kaldırıldı; B'yi artık `root` olarak çalışan `call.sh pair` kendisi arar (adım 2). Asterisk'in kullanıcısı
ve `kadem.env`'in izinleri değişmedi, numara Asterisk'e yalnız `channel originate` komutuyla girer.

### Doğrulandı: ilk gerçek tur (28 Kas 22:28)

Santral iki telefonu dışarı aradı; iki yön kademe 1, `a-b` 295 / `b-a` 341 kare, 0 düşen, iki yönde `utterance`,
yaklaşık 40 sn; bir telefonun kapatması iki tarafı da bitirdi.

### Zamanlama: B'nin bekleme süresi ve çalma süresi

- Geçit B, telefonsuz gelen bacağı `WAIT_LEG_S` = **30 sn** bekletir (`src/kadem/gateway/pairing.py`), sonra
  reddeder; reddedilen çift A'yı da kapatır. Sayaç, A açılıp geçit A `a-b`'yi açtığında başlar (bir saniyeden az).
- `call.sh` B'yi A `Up` olduktan en çok 0,5 sn sonra arar ve `channel originate`'in öntanımlı çalma süresi de
  **30 sn**'dir. B bu yüzden A açıldıktan sonra **30 sn içinde** açmalı: şebekenin aramayı kurması (3-8 sn) + çalma + açma. Sınırda (28-30. sn)
  açılan B, geçit B'nin reddine denk gelebilir: ses gelmez, çift kapanır, `pair` yeniden çalıştırılır.
- Tersi daha bağışlayıcıdır: önce açan B olsaydı geçit B telefonu `WAIT_PHONE_S` = 60 sn bekletirdi. Sıra
  issue'daki gibi A önce; 30 sn dar gelirse sıra değiştirilir (Salih önce) ya da `WAIT_LEG_S` ayrı bir issue'yla
  büyütülür. Açık soru 1.
- Bu sınır ilk turda sorun çıkarmadı ama açık kalıyor (açık soru 1).
- A açmazsa (30 sn) `kadem-out-a`'ya hiç girilmez ve B aranmaz.

### Koşullar: izin ve bakiye

- **`callpermission`**: santral dahilinin dışarı arama yetkisini uygular. 201 ve 202 cep telefonu arayabilmek için
  `3` (yerel + sabit + GSM) olmalı. Bunu görevliler açar; yoksa arama `403` alır (5. bölüm).
- **Bakiye**: dışarı arama ortak hesabın dakikasını harcar. Görevli izni olmadan, prova dahil, dışarı arama
  yapılmaz; prova sayısı ve süresi kısa tutulur.
- **Arayan numara**: santral arayanı şirketin DID'lerinden biri yapar; telefonda o numara görünür.
- **KVKK**: geçitler numarayı görmez (AudioSocket yalnız UUID ve ses taşır). `logger.conf` yalnız
  `warning,error` yazar, `full` log yoktur; `call.sh` numarayı yazdırmaz. Sunucu kabuğunda `asterisk -rvvv` ekranı
  çevrilen numarayı gösterir; ekran kaydında açık tutulmaz.

### Sahibe açık sorular

1. **Sıra ve zaman aşımı**: A (sahip) önce, B (Salih) A açınca; B 30 sn içinde açmalı. Uygun mu, yoksa Salih önce
   mi (60 sn pay)? Sahnede A'yı kim açar, B açana kadar A ne duyar (geçit sessizlik/hafif konfor gürültüsü verir)?
2. **Görevli izni ve bakiye**: 201/202'de `callpermission` 3 açık mı, ortak bakiyeden kaç dakika harcayabiliriz,
   numara biçimi ve görünen arayan numara ne?
3. **201 = `gw-a`, 202 = `gw-b` eşlemesi** doğru mu (`kadem.env`'deki `PBX_EXT_A` / `PBX_EXT_B`)?
4. ~~Asterisk'in kullanıcısı~~: çözüldü, B'yi `root` olarak `call.sh` arar (yukarıda).

## 8. Canlı demo: tek komutla hazırlık, tek düğmeyle arama (#150)

Sahnede kimse sunucuya `root` olarak girip `call.sh pair` yazmaz. Mac'teki demo kontrol süreci sunucudaki betiği
yine ssh ile `root` olarak çalıştırır (dışarı aramayı yine Asterisk başlatır, sözleşme değişmez); numaralar ve
parolalar sunucudan çıkmaz. Sunucu bağlantısı Mac `.env`'den okunur: `KADEM_SERVER_HOST` (gerekli),
`KADEM_SERVER_SSH_USER` (öntanımlı `root`), `KADEM_SERVER_SSH_KEY` (öntanımlı `~/.ssh/kadem_server`). Komutlar
`.env`'in olduğu repo kökünde çalıştırılır.

### Hazırlık

Sıra: sunucuda relay açık, Salih'in geçidi ve tüneli açık (3. bölüm). Sonra Mac'te tek komut:

```sh
uv run python -m kadem.gateway.demo prepare     # tünel (8800 içeri, 9092 dışarı), geçit A, kontrol süreci
uv run python -m kadem.gateway.demo status      # aynı tabloyu bir kez daha yazar
uv run python -m kadem.gateway.demo stop        # yalnız prepare'in açtıklarını kapatır
```

`prepare` çalışmayanı başlatır, çalışana dokunmaz (tünel düşerse yeniden çalıştırmak yeter). Geçit A modelleri
ısıtıp relay'e bağlanana, tünel sunucuda 9092'yi açana ve kontrol süreci `127.0.0.1:8700`'de cevap verene kadar
bekler (en çok 120 sn, `--wait`), sonra tabloyu yazar. Süreçlerin kimliği `out/demo/procs.json`'da, logları
`out/demo/*.log`'da (git dışı). `stop` kimliği komut satırıyla doğrular, başka bir sürece sinyal göndermez.
`prepare`/`stop` macOS ve Linux içindir; kontrol süreci (`serve`) her yerde çalışır.

### Uçlar (`python -m kadem.gateway.demo serve`, `prepare` bunu da açar)

Yalnız `127.0.0.1`, port `KADEM_DEMO_PORT` (öntanımlı `8700`). CORS yalnız `http(s)://127.0.0.1` ve
`localhost` kökenlerine (her port). Başka `Host` başlığı `403`; başka bir kökenden `POST` `403` (yabancı bir
sayfanın düz form gönderimi CORS'a takılmadan arama başlatamasın diye).

| Uç | Ne yapar | Cevap |
|---|---|---|
| `GET /api/demo/status` | relay ve sunucuyu yoklar (1 sn önbellek) | `200`, durum gövdesi |
| `POST /api/demo/call` | yalnız tüm denetimler `ok` ve arama `idle` iken sunucuda `call.sh pair` başlatır | `202 {"started":true,"status":...}`; arama sürüyorsa `409`, bir denetim down ise `503`, ikisinde de `{"error":"...","status":...}` |
| `POST /api/demo/call?mode=direct` | Kadem'siz kıyas araması (7. bölüm): yalnız `pbx` `ok` ve arama `idle` iken `call.sh direct` | yanıtlar aynı; geçersiz `mode` `422` |
| `POST /api/demo/hangup` | sunucuda `call.sh`'yi durdurur ve `channel request hangup all` | `200`, durum gövdesi |

Durum gövdesi (alan adları sabit; değişirse #149 ve #150'ye yazılır):

```json
{
  "t_ms": 1795898129336, "fake": false, "ready": true,
  "checks": {
    "relay":     {"state": "ok", "detail": "açık, 2 eş bağlı"},
    "gateway_a": {"state": "ok", "detail": "gw-a relay'e bağlı"},
    "gateway_b": {"state": "ok", "detail": "gw-b relay'e bağlı"},
    "tunnel_a":  {"state": "ok", "detail": "sunucuda 127.0.0.1:9092 dinleniyor"},
    "tunnel_b":  {"state": "ok", "detail": "sunucuda 127.0.0.1:9093 dinleniyor"},
    "pbx":       {"state": "ok", "detail": "asterisk çalışıyor"}
  },
  "call": {"state": "idle", "detail": "arama yok"}
}
```

- `state`: `ok` ya da `down`; `detail` kısa Türkçe neden, ekranda gösterilebilir (adres, numara, ssh hata metni
  içermez).
- `call.state`: `idle` (arama yok; `detail` son sonuç, ör. call.sh'nin son satırı), `dialing` (call.sh çalışıyor:
  A çalıyor, A açınca B), `active` (sunucuda kanal açık), `unknown` (sunucuya ulaşılamıyor).
- `ready`: tüm denetimler `ok` ve `call.state` `idle`; düğme yalnız o zaman etkin olmalı.
- Geçitler relay'in `GET /api/stats` `peers` listesinden (bağlı geçit saniyede 4 ölçüm yollar), tüneller ve
  Asterisk sunucuda `ss`, `asterisk -rx` ve `pgrep` ile bakılır; sunucudan yalnız sayılar döner.

Kilit: bir basış iki gerçek aramadır. Kontrol süreci call.sh çalışırken, sunucuda herhangi bir kanal açıkken ya da
sunucuda elle başlatılmış bir call.sh varken ikinci isteği `409` ile reddeder.

### Sahtede deneme (santralsiz, sunucusuz)

```sh
uv run python -m kadem.gateway.demo prepare --fake    # yerel relay, geçit A ve B, kontrol --fake
curl -s 127.0.0.1:8700/api/demo/status
curl -s -X POST 127.0.0.1:8700/api/demo/call          # 202; hemen ikincisi 409
curl -s -X POST 127.0.0.1:8700/api/demo/hangup
uv run python -m kadem.gateway.demo stop
```

`--fake`'te call.sh yerine iki sahte telefon geçitleri arar (A 9092, bir saniye sonra B 9093; sessizlik ya da
`--fake-wav`); tüneller ve Asterisk `ok` görünür, gövdede `"fake": true`.
