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
| `<kullanici-a>`, `<parola-a>` | geçit A dahilisinin SIP kullanıcı adı ve parolası | görevliler |
| `<kullanici-b>`, `<parola-b>` | geçit B dahilisi için aynısı | görevliler |

Gerçek değerler yalnız sunucudaki `/etc/asterisk/` dosyalarında ve sahibin yerel `.env`'inde durur; repoya,
issue'ya, PR'a ya da sohbete yazılmaz.

Kural: **sunucudaki her kurulum ve port adımı uygulanmadan önce sahibe gösterilir** (issue #85). `docs/server.md`
"port açılmaz" der; K1 bunun tek istisnasıdır: SIP ve küçük bir RTP aralığı, yalnız santralin adresine. `ufw`
yine açılmaz (SSH'yi kesme riski); süzme Asterisk'in kendi erişim listesi ve aşağıdaki iki `iptables` kuralıyla
yapılır. Dışarı arama yapılandırmada hiç yoktur.

## 0. Görevlilerden istenecekler (Asterisk'ten önce, 15 dk)

1. Ekibe ayrılmış iki dahili (geçit A, geçit B), SIP kullanıcı adı ve güçlü parola.
2. Dahililerde kodek: `alaw,ulaw` (Ubuntu'nun Asterisk'inde G.729 yok).
3. Kayıt adresi, portu ve taşıma (UDP 5060 mı, TCP mi?).
4. Santralin SIP ve ses (RTP) için kullandığı adres aralığı.
5. Dışarıdan bir cep telefonu bu dahililere nasıl ulaşır (ortak numara + IVR'da dahili tuşlama?).
6. Dahililerde aynı anda ikinci arama (`callwaiting`) açık mı (yük denemesi için, şart değil).

Dışarı arama istemiyoruz (K2: iki telefon da arar). Santral hesabının olay adresine (event URL) dokunulmaz;
hesap ortaktır.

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
outbound_auth/username=<kullanici-a>
outbound_auth/password=<parola-a>
registration/contact_user=gw-a      ; santral bu dahiliyi INVITE ederken bu adı çağırır
registration/retry_interval=20
endpoint/from_user=<kullanici-a>
endpoint/context=kadem-in
endpoint/allow=!all,alaw,ulaw
endpoint/direct_media=no
endpoint/rtp_symmetric=yes
endpoint/force_rport=yes
endpoint/rewrite_contact=yes
endpoint/dtmf_mode=rfc4733
identify/match=<santral-ağı>
aor/qualify_frequency=30

[gw-b](gw-a)                        ; aynısı, yalnız kimlik farklı
outbound_auth/username=<kullanici-b>
outbound_auth/password=<parola-b>
registration/contact_user=gw-b
endpoint/from_user=<kullanici-b>
```

Santral TCP isterse: `[transport-tcp]` (`protocol=tcp`, `bind=0.0.0.0:5070`) ekleyin, sihirbazlarda
`transport=transport-tcp` yapın ve `remote_hosts`'a `;transport=tcp` eklemeyin (taşıma `transport` ile seçilir).
TCP'de santralin INVITE'ı bizim açtığımız bağlantıdan gelir; aşağıdaki SIP kuralı yine zararsızdır. Bu TCP ayarı
denenmedi: `pjsip set logger on` REGISTER'ın hâlâ UDP'den çıktığını gösterirse `remote_hosts`'u
`<santral-host>:<santral-port>;transport=tcp` yapın.

### `/etc/asterisk/extensions.conf`

Önce **yankı testi** sürümü (2. bölüm), sonra **AudioSocket** sürümü (3. bölüm). Bağlamda `Dial` yoktur: bu
sunucudan dışarı arama çıkamaz.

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
chown root:asterisk /etc/asterisk/pjsip.conf && chmod 640 /etc/asterisk/pjsip.conf   # parolalar burada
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

Bir cep telefonundan santrale arayın ve geçit A'nın dahilisine ulaşın (0. bölüm, madde 5). Bip sesinden sonra
söylediğinizi yarım saniyeden kısa gecikmeyle duymalısınız. Aynısını geçit B için yapın. Bu tek test kaydı, SIP,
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

Telefondan dahiliyi arayın; kendi sesinizi duymalısınız. Log her saniye `call <uuid>: ~50.0 frames/s` yazmalı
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

## 6. Kapatma (hackathon sonu)

```sh
systemctl disable --now asterisk
iptables -D INPUT -p udp --dport 5070 -s <santral-ağı> -j ACCEPT
iptables -D INPUT -p udp --dport 5070 -j DROP
iptables -D INPUT -p udp --dport 10000:10099 -s <santral-ağı> -j ACCEPT
iptables -D INPUT -p udp --dport 10000:10099 -j DROP
```

Görevlilere dahililerin bırakıldığını söyleyin. Windows anahtarındaki `permitlisten` eklentisini geri alın.
