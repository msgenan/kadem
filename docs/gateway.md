# Santral (Asterisk) kurulumu ve çalışma kılavuzu

Geçit çiftinin telefon bacağı: hackathon santrali (PBX) aramayı ekip sunucusundaki Asterisk'e verir, Asterisk
sesi AudioSocket ile dizüstüdeki geçide iletir. Karar: `.ai/plan-gateway.md` K1. Gerekçe ve seçenekler:
`.ai/research/gateway-pbx.md` (bölüm 2b, 2.5, 5, 6). Sözleşme: `docs/contract.md` bölüm 1 ve 8.2.

```
telefon ─ santral ─SIP/RTP G.711─ Asterisk (ekip sunucusu) ─AudioSocket 127.0.0.1:9092/9093─┐
                                                                      ssh -R tüneli          │
                                        dizüstü: geçit (A Mac'te 9092, B Windows'ta 9092) ◄──┘
```

**Bu belgede adres, dahili numarası ve parola yoktur.** Yer tutucular:

| Yer tutucu | Ne | Nereden |
|---|---|---|
| `<sunucu>` | ekip sunucusunun adresi | ekipte paylaşılır (`docs/server.md`) |
| `<santral-host>`, `<santral-port>` | santralin SIP adresi ve kayıt portu | görevliler |
| `<santral-ağı>` | santralin SIP ve RTP gönderdiği adres aralığı (CIDR, ör. `/24`) | görevliler ya da `getent hosts` |
| `PBX_EXT_A`, `PBX_PASS_A` | geçit A dahilisinin (201) SIP kullanıcı adı ve parolası | görevliler; sahip `kadem.env`'e girer |
| `PBX_EXT_B`, `PBX_PASS_B` | geçit B dahilisi (202) için aynısı | görevliler; sahip `kadem.env`'e girer |
| `KADEM_PHONE_A`, `KADEM_PHONE_B` | dışarı aranacak iki telefon (sahip, Salih), santralin beklediği biçimde | sahip girer, Salih'inki onun onayıyla |

Dahili, parola ve numara yalnız sunucudaki `/etc/kadem/kadem.env` dosyasında (yalnız `root`, `600`) ve ondan
üretilen iki Asterisk parçasında durur (1. bölüm, "Değerler"); adresler sunucudaki `/etc/asterisk/` dosyalarında.
Hiçbiri repoya, issue'ya, PR'a ya da sohbete yazılmaz.

Kural: **sunucudaki her kurulum ve port adımı uygulanmadan önce sahibe gösterilir** (issue #85). `docs/server.md`
"port açılmaz" der; K1 bunun tek istisnasıdır: SIP ve küçük bir RTP aralığı, yalnız santralin adresine. `ufw`
yine açılmaz (SSH'yi kesme riski); süzme Asterisk'in kendi erişim listesi ve aşağıdaki iki `iptables` kuralıyla
yapılır. Dışarı arama yalnız `[kadem-out]` bağlamındadır: iki sabit numara, yalnız sunucuda `root`'un komutuyla
başlar; santralden gelen hiçbir arama ona ulaşamaz (7. bölüm).

## 0. Görevlilerden istenecekler (Asterisk'ten önce, 15 dk)

1. Ekibe ayrılmış iki dahili (201 geçit A, 202 geçit B), SIP kullanıcı adı ve güçlü parola.
2. Dahililerde kodek: `alaw,ulaw` (Ubuntu'nun Asterisk'inde G.729 yok).
3. Kayıt adresi, portu ve taşıma (UDP 5060 mı, TCP mi?).
4. Santralin SIP ve ses (RTP) için kullandığı adres aralığı.
5. 201 ve 202 dışarı, cep telefonuna arayabilir mi (`callpermission` 3: yerel + sabit + GSM), numara hangi
   biçimde çevrilir (DID'ler `90` ile başlar, cep için büyük olasılıkla `905xxxxxxxxx`), arayan numara hangi DID
   olur, ortak bakiyeden harcamamıza izin var mı.
6. Dahililerde aynı anda ikinci arama (`callwaiting`) açık mı (yük denemesi için, şart değil).

Gelen arama kullanılmaz: ortak DID başka bir ekibin sesli asistanına gider ve o kurala dokunulmaz (K2, 22:10).
Santral hesabının olay adresine (event URL) dokunulmaz; hesap ortaktır.

## 1. Asterisk kurulumu (sunucu, bir kez, ~30 dk)

```sh
ssh root@<sunucu>
getent hosts <santral-host>              # çözülmeli; adres <santral-ağı> içinde olmalı
apt update && apt install -y asterisk    # Ubuntu 24.04: Asterisk 20.6, AudioSocket modülleri dahil
systemctl stop asterisk                  # örnek ayarlarla ağa açık kalmasın
cd /etc/asterisk && mkdir -p /root/asterisk-sample && cp -a . /root/asterisk-sample/
```

Örnek ayarlar pek çok kanalı (IAX, MGCP, Skinny, Unistim) ve HTTP/AMI'yi açar. Aşağıdaki dosyalar **tamamen**
değiştirilir; diğerleri yerinde kalır, gereksiz modüller `modules.conf` ile yüklenmez.

### `/etc/asterisk/modules.conf`

```ini
[modules]
autoload=yes
noload => chan_sip.so
noload => chan_iax2.so
noload => chan_mgcp.so
noload => chan_skinny.so
noload => chan_unistim.so
noload => chan_ooh323.so
noload => chan_dahdi.so
noload => pbx_dundi.so
noload => res_pjsip_transport_websocket.so
noload => res_hep.so
noload => cdr_csv.so
```

### `/etc/asterisk/http.conf` ve `/etc/asterisk/manager.conf`

```ini
; http.conf
[general]
enabled=no
```

```ini
; manager.conf
[general]
enabled=no
```

### `/etc/asterisk/rtp.conf`

```ini
[general]
rtpstart=10000
rtpend=10099
```

### Değerler: `/etc/kadem/kadem.env` ve üretilen iki parça

Karar (sahip, #139 yorumu): dahili kullanıcı adları, parolalar ve iki telefon numarası sunucuda **tek dosyada**
durur, `/etc/kadem/kadem.env`, yalnız `root` okur (`chmod 600`). Değerleri sahip kendisi girer (Salih'in numarası
Salih'in onayıyla). Satırlar tırnaksız `ANAHTAR=değer`; anahtarlar `PBX_EXT_A`, `PBX_EXT_B` (201, 202 dahilileri),
`PBX_PASS_A`, `PBX_PASS_B` (parolalar), `KADEM_PHONE_A`, `KADEM_PHONE_B` (sahip, Salih). Dosyanın içeriği repoda,
issue'da, PR'da, sohbette yoktur; kontrol yalnız `ls -l` ile yapılır, `cat` edilmez.

```sh
install -d -m 700 -o root -g root /etc/kadem
# sahip /etc/kadem/kadem.env'i kendisi yazar (içerik burada yok), sonra:
chown root:root /etc/kadem/kadem.env && chmod 600 /etc/kadem/kadem.env
ls -l /etc/kadem/kadem.env                # -rw------- root root
```

Asterisk `asterisk` kullanıcısıyla çalışır ve `600` dosyayı okuyamaz; ayrıca `pjsip.conf` ortam değişkeni
açmaz. Bu yüzden `root` bir betikle iki parça üretir, Asterisk yalnız onları `#include` eder:
`/etc/asterisk/kadem_pjsip.conf` (iki dahilinin kimliği) ve `/etc/asterisk/kadem_globals.conf` (iki numara,
`[globals]`), ikisi de `root:asterisk 640`. Betik değer yazdırmaz.

```sh
cat > /usr/local/sbin/kadem-asterisk-conf <<'SH'
#!/bin/sh
# /etc/kadem/kadem.env -> /etc/asterisk/kadem_pjsip.conf, kadem_globals.conf (değer yazdırmaz)
set -eu
env=/etc/kadem/kadem.env
get() {
  v=$(sed -n "s/^$1=//p" "$env" | tail -n 1)
  [ -n "$v" ] || { echo "kadem.env: $1 eksik" >&2; exit 1; }
  printf '%s' "$v"
}
ext_a=$(get PBX_EXT_A); pass_a=$(get PBX_PASS_A)
ext_b=$(get PBX_EXT_B); pass_b=$(get PBX_PASS_B)
phone_a=$(get KADEM_PHONE_A); phone_b=$(get KADEM_PHONE_B)
umask 027
cd /etc/asterisk
cat > kadem_pjsip.conf.new <<EOF
[gw-a](+)
outbound_auth/username=$ext_a
outbound_auth/password=$pass_a
endpoint/from_user=$ext_a

[gw-b](+)
outbound_auth/username=$ext_b
outbound_auth/password=$pass_b
endpoint/from_user=$ext_b
EOF
cat > kadem_globals.conf.new <<EOF
[globals]
KADEM_PHONE_A=$phone_a
KADEM_PHONE_B=$phone_b
EOF
chown root:asterisk kadem_pjsip.conf.new kadem_globals.conf.new
mv -f kadem_pjsip.conf.new kadem_pjsip.conf
mv -f kadem_globals.conf.new kadem_globals.conf
echo "kadem-asterisk-conf: iki parça üretildi"
SH
chmod 700 /usr/local/sbin/kadem-asterisk-conf
kadem-asterisk-conf
```

- `pjsip.conf`'un **sonuna** `#include kadem_pjsip.conf`, `extensions.conf`'un sonuna `#include kadem_globals.conf`
  eklenir. `[gw-a](+)` önceden tanımlı `gw-a` bölümüne satır ekler; bu yüzden include, sihirbazlardan sonra gelir.
  Bu yapı Asterisk 20.6'da denenmedi; `(+)` sihirbazda tutmazsa betik `[gw-a]` ve `[gw-b]` bölümlerinin
  tamamını üretir ve `pjsip.conf`'tan çıkarılır.
- Asterisk yapılandırmasında `;` yorum başlatır: parolada `;` varsa üretilen satır kesilir. Görevlilerden `;`
  içermeyen parola isteyin (ya da betik yerine elle `\;` yazın).
- `kadem.env` her değiştiğinde: `kadem-asterisk-conf && asterisk -rx "module reload res_pjsip.so" &&
  asterisk -rx "dialplan reload"`.
- Numara biçimi santralin beklediği gibi: DID'ler `90` ile başlar, cep için büyük olasılıkla `905xxxxxxxxx`;
  ilk denemede teyit edilir (5. bölüm, `404`/`484`).

### `/etc/asterisk/pjsip.conf`

```ini
[global]
type=global
user_agent=kadem-gw
endpoint_identifier_order=ip

[transport-udp]
type=transport
protocol=udp
bind=0.0.0.0:5070            ; öntanımlı 5060 değil
; Sunucu NAT arkasındaysa (genel adresi kendi arayüzünde değilse) ikisini de açın:
; external_media_address=<sunucu>
; external_signaling_address=<sunucu>

[acl-santral]
type=acl
deny=0.0.0.0/0.0.0.0
permit=<santral-ağı>

[gw-a]
type=wizard
transport=transport-udp
remote_hosts=<santral-host>:<santral-port>
sends_registrations=yes
sends_auth=yes
accepts_registrations=no
accepts_auth=no
; outbound_auth/username, outbound_auth/password, endpoint/from_user: kadem_pjsip.conf (üretilir, yukarıda)
registration/contact_user=gw-a      ; santral bu dahiliyi INVITE ederken bu adı çağırır
registration/retry_interval=20
endpoint/context=kadem-in
endpoint/allow=!all,alaw,ulaw
endpoint/direct_media=no
endpoint/rtp_symmetric=yes
endpoint/force_rport=yes
endpoint/rewrite_contact=yes
endpoint/dtmf_mode=rfc4733
identify/match=<santral-ağı>
aor/qualify_frequency=30

[gw-b](gw-a)                        ; aynısı, yalnız kimlik farklı (kimlik kadem_pjsip.conf'ta)
registration/contact_user=gw-b

#include kadem_pjsip.conf           ; en sonda: gw-a ve gw-b'ye kimlik ekler
```

Santral TCP isterse: `[transport-tcp]` (`protocol=tcp`, `bind=0.0.0.0:5070`) ekleyin, sihirbazlarda
`transport=transport-tcp` yapın ve `remote_hosts`'a `;transport=tcp` eklemeyin (taşıma `transport` ile seçilir).
TCP'de santralin INVITE'ı bizim açtığımız bağlantıdan gelir; aşağıdaki SIP kuralı yine zararsızdır. Bu TCP ayarı
denenmedi: `pjsip set logger on` REGISTER'ın hâlâ UDP'den çıktığını gösterirse `remote_hosts`'u
`<santral-host>:<santral-port>;transport=tcp` yapın.

### `/etc/asterisk/extensions.conf`

Önce **yankı testi** sürümü (2. bölüm), sonra **AudioSocket** sürümü (3. bölüm). `kadem-in` bağlamında `Dial` yoktur:
santralden gelen bir arama dışarı arama başlatamaz. Dışarı arama bağlamı (`kadem-out`) 7. bölümdedir.

```ini
[general]
static=yes
writeprotect=yes

[default]
exten => _.,1,Hangup()

[kadem-in]
; --- yankı testi (2. bölüm) ---
exten => gw-a,1,Answer()
 same => n,Playback(beep)
 same => n,Echo()
exten => gw-b,1,Answer()
 same => n,Playback(beep)
 same => n,Echo()
exten => _.,1,NoOp(eslesmeyen hedef)
 same => n,Hangup()
```

AudioSocket sürümünde `gw-a` ve `gw-b` satırları şöyle olur (geçit A sunucuda 9092'ye, geçit B 9093'e gelir;
`docs/contract.md` bölüm 1):

```ini
exten => gw-a,1,Answer()
 same => n,AudioSocket(${UUID()},127.0.0.1:9092)
 same => n,Hangup()
exten => gw-b,1,Answer()
 same => n,AudioSocket(${UUID()},127.0.0.1:9093)
 same => n,Hangup()
```

### İzinler ve log

```sh
chown root:asterisk /etc/asterisk/pjsip.conf && chmod 640 /etc/asterisk/pjsip.conf
ls -l /etc/asterisk/kadem_*.conf      # -rw-r----- root asterisk (parolalar ve numaralar burada)
```

KVKK: Asterisk logu arayan numarasını yazar. `/etc/asterisk/logger.conf` içinde `[logfiles]` altında yalnız
`messages => notice,warning,error` bırakın; `full` satırını kapatın. `/var/log/asterisk` hiçbir yere kopyalanmaz.

### Güvenlik duvarı: yalnız santral (sahip onayıyla)

`ufw` açılmaz. Yalnız şu iki port grubuna kural eklenir, 22'ye dokunulmaz:

```sh
iptables -I INPUT -p udp --dport 5070 -j DROP
iptables -I INPUT -p udp --dport 5070 -s <santral-ağı> -j ACCEPT
iptables -I INPUT -p udp --dport 10000:10099 -j DROP
iptables -I INPUT -p udp --dport 10000:10099 -s <santral-ağı> -j ACCEPT
```

(`-I` başa ekler, bu yüzden `ACCEPT` ikinci yazılır ve `DROP`'un önüne geçer.) TCP taşıma seçildiyse aynı ikiliyi
`-p tcp --dport 5070` için de ekleyin. Kurallar yeniden başlatmada silinir; hackathon için bu istenen davranıştır.

### Başlat ve doğrula

```sh
kadem-asterisk-conf                       # kadem.env -> iki parça
systemctl start asterisk
asterisk -rx "pjsip show registrations"   # gw-a ve gw-b: Registered
asterisk -rx "pjsip show endpoints"       # gw-a, gw-b; anonim uç yok
ss -lunpt | grep asterisk                 # yalnız :5070 (ve arama sırasında 10000-10099)
ss -ltnp  | grep asterisk                 # boş olmalı (TCP taşıma seçildiyse yalnız :5070)
iptables -S INPUT | grep -E '5070|10000'  # dört kural
```

Asterisk 5070 dışında bir port dinliyorsa (ör. `:5060` chan_sip, `:4520` DUNDi, `:4569` IAX, `:5038` AMI,
`:8088` HTTP) yukarıdaki dosyalardan biri uygulanmamıştır; durdurup düzeltin.

## 2. Yankı testi (5 dk, Python'suz)

7. bölümdeki `kadem-out` bağlamı ve numara dosyası yüklüyken telefonu sunucudan aratın ve `Echo`'ya bağlayın:

```sh
asterisk -rx "channel originate Local/a@kadem-out application Echo"   # sahibin telefonu, 201 üzerinden
asterisk -rx "channel originate Local/b@kadem-out application Echo"   # Salih'in telefonu, 202 üzerinden
```

Açınca söylediğinizi yarım saniyeden kısa gecikmeyle duymalısınız. Bu tek test kaydı, SIP,
iki yönlü RTP, kodeği ve NAT'ı birlikte doğrular.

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

`extensions.conf`'u AudioSocket sürümüne çevirin, `asterisk -rx "dialplan reload"`. Dizüstünde, tünel açıkken:

```sh
uv run python scripts/fake_phone.py serve          # 127.0.0.1:9092'de yankı sunucusu
```

A bacağını aratın (`asterisk -rx "channel originate Local/a@kadem-out extension a-ses@kadem-out"`,
7. bölüm); açınca kendi sesinizi duymalısınız. Log her saniye `call <uuid>: ~50.0 frames/s` yazmalı
(20 ms kareler). "ignoring message type 0x.." uyarısı Asterisk'in 8 kHz dışı ses yolladığını gösterir: sözleşme 8.2'ye
bakın. Bağlantı gelmiyorsa tünel kapalı ya da sunucu tarafı port yanlıştır.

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
| `Rejected` / `Unregistered` | kullanıcı adı ya da parola, port, taşıma | `asterisk -rx "pjsip set logger on"`, 401/403'e bakın; `from_user`, UDP/TCP |
| Kayıt var, arama çalmıyor | santralin gelen yönlendirmesi, IVR | görevlilere sorun; `pjsip set logger on` ile INVITE geliyor mu |
| `No such extension` / `eslesmeyen hedef` | santral INVITE'ı `gw-a` değil dahili numarasıyla yapıyor | logdaki hedefe göre `exten` adını değiştirin |
| Tek yönlü ses | RTP engelli ya da SDP'de yanlış adres | `external_media_address`, RTP kuralı, sağlayıcı güvenlik duvarı |
| Ses yok, `488` | kodek | dahilide `alaw,ulaw`; `pjsip show endpoint gw-a` |
| AudioSocket bağlanmıyor | tünel kapalı, port yanlış, geçit dinlemiyor | sunucuda `ss -ltn \| grep 9092`; tüneli yeniden açın |
| Tünel yeniden açılmıyor: `remote port forwarding failed` | ağ kopunca sunucudaki eski `sshd` oturumu 9092/9093'ü hâlâ tutuyor (`ServerAlive*` yalnız istemci tarafını keser) | sunucuda `ss -ltnp \| grep -E '9092\|9093'` ile eski `sshd` sürecini bulup kapatın (sahip onayıyla) |
| Ses bozuk ya da hızlı/yavaş | bayt sırası ya da kare temposu | `scripts/fake_phone.py serve` ile kare/sn'ye bakın |
| Dışarı arama `403` / `Forbidden` (INVITE'a) | dahilinin `callpermission`'ı GSM'e izin vermiyor ya da bakiye yok | görevlilere sorun (0. bölüm, madde 5) |
| Dışarı arama `404` / `484` | numara biçimi santralin beklediği gibi değil | sahip `kadem.env`'de biçimi düzeltir (`905xxxxxxxxx`), `kadem-asterisk-conf`, `dialplan reload` |
| B açıyor, ses yok, birkaç saniyede kapanıyor | B, A açıldıktan 30 sn sonra açtı; geçit B bacağı reddetti (`WAIT_LEG_S`) | tetikleyiciyi yeniden çalıştırın; B hızlı açsın (7. bölüm, zamanlama) |

## 6. Kapatma (hackathon sonu)

```sh
systemctl disable --now asterisk
iptables -D INPUT -p udp --dport 5070 -s <santral-ağı> -j ACCEPT
iptables -D INPUT -p udp --dport 5070 -j DROP
iptables -D INPUT -p udp --dport 10000:10099 -s <santral-ağı> -j ACCEPT
iptables -D INPUT -p udp --dport 10000:10099 -j DROP
rm -f /etc/kadem/kadem.env /etc/asterisk/kadem_pjsip.conf /etc/asterisk/kadem_globals.conf   # değerler
rmdir /etc/kadem && rm -f /usr/local/sbin/kadem-asterisk-conf
ls /etc/kadem /etc/asterisk/kadem_* 2>&1     # ikisi de "No such file" demeli
```

Görevlilere dahililerin bırakıldığını söyleyin; dahililerin dışarı arama iznini geri almalarını isteyin. Windows
anahtarındaki `permitlisten` eklentisini geri alın.

## 7. Dışarı arama (K2: sistem arar)

Karar (sahip, 28 Kas 22:10, `.ai/plan-gateway.md` K2): ortak DID başka bir ekibin sesli asistanına gidiyor ve o
kurala dokunulmaz, bu yüzden telefonlar santrali aramaz; **sunucudaki Asterisk iki telefonu arar**. Önce sahibi 201
(`gw-a`) üzerinden, o açınca Salih'i 202 (`gw-b`) üzerinden. Açılan her bacak kendi geçidine gider: A sunucuda
`127.0.0.1:9092` (tünel, Mac), B `127.0.0.1:9093` (tünel, Windows). Bu bölüm tasarım notudur; Asterisk 20.6'da
henüz denenmedi.

```
root: channel originate
  └─ Local/a ─Dial 201─► telefon A açar ─► a-up ─AudioSocket :9092─► geçit A (call)
                                            └─ Originate (asenkron)
                                                 └─ Local/b ─Dial 202─► telefon B açar ─► b-up ─AudioSocket :9093─► geçit B (meet)
```

### Akış

1. Sunucuda tek komut (tetikleyici) A bacağını başlatır. `Local/a@kadem-out` telefonu A'yı 201 üzerinden arar
   (`Dial`); numara komutta değil, dialplan değişkenindedir.
2. A açınca kanal `a-up`'a geçer: önce `Originate` B bacağını **asenkron** başlatır (`a` seçeneği; beklemeden
   devam eder), sonra `AudioSocket` sesi geçit A'ya verir.
3. Geçit A (`call`) telefon bacağı gelir gelmez `a-b` çağrısını `dial:<B dahilisi>` ile açar (sözleşme 8.3).
   Geçit B (`meet`) gelen bacağı bekletir.
4. Telefon B açınca `b-up` sesi geçit B'ye verir. Geçit B bekleyen bacakla eşleştirir ve `b-a`'yı açar.
   Geçit kodu ve eşleştirme değişmez: A `call`, B `meet`, ikisi de AudioSocket'ten gelen bacağı "telefon geldi"
   sayar, aramanın yönünü bilmez.
5. Kapanış aynı: bir telefon kapatınca geçitler çifti bitirir, karşı geçit kendi AudioSocket'ini kapatır,
   Asterisk o telefonu da kapatır (sözleşme 8.3, Hangup).

### Zamanlama: B'nin bekleme süresi ve çalma süresi

- Geçit B, telefonsuz gelen bacağı `WAIT_LEG_S` = **30 sn** bekletir (`src/kadem/gateway/pairing.py`), sonra
  reddeder; reddedilen çift A'yı da kapatır. Sayaç, A açılıp geçit A `a-b`'yi açtığında başlar (bir saniyeden az).
- B bu yüzden A açıldıktan sonra **30 sn içinde** açmalı: şebekenin aramayı kurması (3-8 sn) + çalma + açma.
  `Dial` zaman aşımı B için **25 sn**; geç açılan bir B bacağı hiç oluşmaz, yarım çift kalmaz.
- Tersi daha bağışlayıcıdır: önce açan B olsaydı geçit B telefonu `WAIT_PHONE_S` = 60 sn bekletirdi. Sıra
  issue'daki gibi A önce; 30 sn dar gelirse sıra değiştirilir (Salih önce) ya da `WAIT_LEG_S` ayrı bir issue'yla
  büyütülür. Açık soru 2.
- A'nın `Dial` zaman aşımı 40 sn; A açmazsa B hiç aranmaz.

### Numaralar (yalnız sunucuda)

Numaralar repoda, issue'da, PR'da, sohbette yoktur. Sahip onları `/etc/kadem/kadem.env`'e (`KADEM_PHONE_A`,
`KADEM_PHONE_B`) girer; `kadem-asterisk-conf` onları `kadem_globals.conf`'a `[globals]` olarak yazar (1. bölüm,
"Değerler"). `extensions.conf`'un sonuna `#include kadem_globals.conf` ve aşağıdaki bağlam eklenir, sonra
`asterisk -rx "dialplan reload"`.

### `extensions.conf`: `kadem-out`

```ini
[kadem-out]
; Yalnız root'un "channel originate" komutuyla girilir. Santralden gelen aramalar kadem-in'e düşer
; ve oradan buraya yol (Goto, Dial) yoktur; numaralar sabittir, dışarıdan numara alınmaz.
exten => a,1,Dial(PJSIP/${KADEM_PHONE_A}@gw-a,40)       ; 201 üzerinden sahibi arar
 same => n,Hangup()
exten => b,1,Dial(PJSIP/${KADEM_PHONE_B}@gw-b,25)       ; 202 üzerinden Salih'i arar
 same => n,Hangup()

exten => a-up,1,Originate(Local/b@kadem-out,exten,kadem-out,b-up,1,30,a)   ; B'yi beklemeden başlat
 same => n,AudioSocket(${UUID()},127.0.0.1:9092)                          ; geçit A
 same => n,Hangup()
exten => b-up,1,AudioSocket(${UUID()},127.0.0.1:9093)                     ; geçit B
 same => n,Hangup()

exten => a-ses,1,AudioSocket(${UUID()},127.0.0.1:9092)   ; yalnız A, B'siz (3. bölüm döngü testi)
 same => n,Hangup()
```

- `Local/a` açılınca (yani telefon A açınca) `originate` komutunun öbür ucu `a-up`'a bağlanır; ses telefon A ile
  AudioSocket arasında `Local` kanalı üzerinden akar.
- `Dial(PJSIP/<numara>@gw-a)` aramayı 201'in kaydıyla santrale verir; santralin 401 sorusuna `gw-a`
  sihirbazının `outbound_auth`'u (`sends_auth=yes`, `kadem_pjsip.conf`) cevap verir. Bu bölüm için `pjsip.conf`
  değişmez.
- `Originate`'in `a` seçeneği Asterisk 20'de vardır diye biliyoruz; yoksa `a-up` B'yi başlatamaz (AudioSocket
  bitene kadar bekler). O durumda B'yi ikinci bir `channel originate` komutuyla elle, A açılır açılmaz başlatın.

### Tetikleyici

- **Sunucuda tek komut** (öntanımlı): sahne başında sahip ya da sunucuya `root` ile bağlı kişi çalıştırır:

  ```sh
  asterisk -rx "channel originate Local/a@kadem-out extension a-up@kadem-out"
  ```

  Komutta numara yoktur (kabuk geçmişine düşmez). Durdurmak: `asterisk -rx "channel request hangup all"`
  (sunucuda başka arama yoktur).
- **Dialplan içinden `Originate`**: B zaten böyle başlar (`a-up`). A'yı da dialplan'dan başlatmak için bir
  gelen arama gerekir (ör. bir dahiliye arayınca `Originate(Local/a@kadem-out,exten,kadem-out,a-up,1,,a)`);
  ortak DID bize gelmediği için bu yol bugün yoktur.
- AMI/HTTP (`manager.conf`, `http.conf`) kapalı kalır; tetikleyici yalnız sunucu kabuğundadır.

### Koşullar: izin ve bakiye

- **`callpermission`**: santral dahilinin dışarı arama yetkisini uygular. 201 ve 202 cep telefonu arayabilmek için
  `3` (yerel + sabit + GSM) olmalı. Bunu görevliler açar; yoksa `Dial` `403` alır (5. bölüm).
- **Bakiye**: dışarı arama ortak hesabın dakikasını harcar. Görevli izni olmadan, prova dahil, dışarı arama
  yapılmaz; prova sayısı ve süresi kısa tutulur.
- **Arayan numara**: santral arayanı şirketin DID'lerinden biri yapar; telefonda o numara görünür.
- **KVKK**: geçitler numarayı görmez (AudioSocket yalnız UUID ve ses taşır). Asterisk `verbose` logu çevrilen
  numarayı yazar; 1. bölümdeki `logger.conf` ayarı (`messages => notice,warning,error`, `full` kapalı) bunu
  dosyaya düşürmez. Sunucu kabuğunda `asterisk -rvvv` ekranı numarayı gösterir; ekran kaydında açık tutulmaz.

### Sahibe açık sorular

1. **Parola anahtarlarının adı**: karar `PBX_EXT_A/B`, parolalar ve `KADEM_PHONE_A/B` diyor; parola anahtarları
   burada `PBX_PASS_A`, `PBX_PASS_B` varsayıldı. `kadem.env`'de başka adsa betikteki iki `get` değişir.
   (Salih'in numarasını sahip, Salih'in onayıyla girer: karar verildi.)
2. **Sıra ve zaman aşımı**: A (sahip) önce, B (Salih) A açınca; B 30 sn içinde açmalı (`Dial` 25 sn). Uygun mu,
   yoksa Salih önce mi (60 sn pay)? Sahnede A'yı kim açar, B açana kadar A ne duyar (geçit sessizlik/hafif
   konfor gürültüsü verir)?
3. **Görevli izni ve bakiye**: 201/202'de `callpermission` 3 açılıyor mu, ortak bakiyeden kaç dakika
   harcayabiliriz, numara biçimi ve görünen arayan numara ne?
4. **201 = `gw-a`, 202 = `gw-b` eşlemesi** doğru mu (`kadem.env`'deki `PBX_EXT_A` / `PBX_EXT_B`)?
