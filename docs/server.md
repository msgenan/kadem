# Relay'i ekip sunucusunda koşturmak

Relay (`kadem.relay`) ekip sunucusunda (Ubuntu 24.04) systemd servisi olarak koşar ve yalnız `127.0.0.1:8800`'ü
dinler. Mac (edge) ve Windows (merkez, yük üretici) ona SSH tüneliyle bağlanır; relay için sunucuda port açılmaz,
yalnız 22 gerekir (tek istisna aşağıdaki K1 telefon geçidi). Böylece etkinlik wifi'ı istemcileri birbirinden ayırsa
bile iki dizüstünün birbirini görmesi gerekmez.
Gerekçe ve ölçümler: `.ai/research-resources.md` bölüm 1, karar: issue #3.

Bu belgede erişim bilgisi yoktur; `<sunucu>` sunucunun adresidir (ekipte ayrıca paylaşılır, repoya yazılmaz).
Girişler `root` kullanıcısıyla ve SSH anahtarıyla yapılır, parola kullanılmaz.

Kural: sunucuda `ufw`, güvenlik duvarı ya da port ayarına dokunulmaz; relay `0.0.0.0`'ı dinlemez (relay'in
`PUT /api/links/{name}` ucu korumasızdır, internete açılmamalı).

İstisna (K1, telefon geçidi): Asterisk SIP (UDP 5070) ve küçük bir RTP aralığı (UDP 10000-10099) yalnız santralin
adresine açılır. `ufw` yine açılmaz; süzme Asterisk'in erişim listesi ve santral dışını düşüren `iptables`
kurallarıyla yapılır, hackathon sonunda geri alınır. AudioSocket ve tüneller yalnız `127.0.0.1`'dedir. Ayrıntı ve
komutlar: `docs/gateway.md`. Bu kuralları sunucuya sahip uygular.

## 1. SSH anahtarı (her makinede bir kez)

Her kişi kendi anahtarını kendi makinesinde üretir; özel anahtar dosyası kimseyle paylaşılmaz, sunucuya yalnız
açık anahtar (`.pub`) eklenir.

macOS:

```sh
ssh-keygen -t ed25519 -N "" -f ~/.ssh/kadem_server
ssh-copy-id -i ~/.ssh/kadem_server.pub root@<sunucu>      # parolayı bir kez sorar
ssh -i ~/.ssh/kadem_server -o IdentitiesOnly=yes root@<sunucu> true   # parola sormadan dönmeli
```

Windows (PowerShell; OpenSSH istemcisi Windows 10/11'de yerleşik, `ssh-copy-id` yok):

```powershell
New-Item -ItemType Directory -Force $env:USERPROFILE\.ssh | Out-Null   # klasör yoksa ssh-keygen kaydedemez
ssh-keygen -t ed25519 -f $env:USERPROFILE\.ssh\kadem_server     # parola sorusunu boş geçin
type $env:USERPROFILE\.ssh\kadem_server.pub | ssh root@<sunucu> "cat >> ~/.ssh/authorized_keys"
ssh -i $env:USERPROFILE\.ssh\kadem_server -o IdentitiesOnly=yes root@<sunucu> true
```

Sunucu parolası sizde yoksa `kadem_server.pub` dosyasını (yalnız `.pub`) parolası olan ekip arkadaşına verin; o
kendi makinesinden ekler:
`ssh -i ~/.ssh/kadem_server -o IdentitiesOnly=yes root@<sunucu> "cat >> ~/.ssh/authorized_keys" < kadem_server.pub`.

Aşağıdaki komutlarda `ssh root@<sunucu>` yazan yerde anahtarı verin:
`ssh -i ~/.ssh/kadem_server -o IdentitiesOnly=yes root@<sunucu>` (Windows'ta `$env:USERPROFILE\.ssh\kadem_server`).

### Yalnız tünel anahtarı (Windows)

Windows makinesinin yalnız tünel açması yeterlidir; kabuk gerekmez. Onun açık anahtarını yukarıdaki `cat >>`
komutuyla değil, sunucuda `~/.ssh/authorized_keys` dosyasına başına kısıt koyarak ekleyin (tek satır):

```
restrict,port-forwarding,permitopen="127.0.0.1:8800",command="/bin/false" ssh-ed25519 AAAA... kadem-windows
```

`restrict` her şeyi kapatır, `port-forwarding` yönlendirmeyi iki yönde de geri açar: `permitopen` yalnız `-L`'yi
`127.0.0.1:8800`'e sınırlar, `-R` ise sınırsız kalır (bu anahtarla sunucunun herhangi bir loopback portunda `-R`
dinlenebilir; `man sshd`, `permitlisten`). Terminal ve ajan yönlendirmesi kapalıdır, `command="/bin/false"` kabuk
ve komutu keser (`-N` komut çalıştırmadığı için tünel etkilenmez).

Telefon geçidi B (Windows) sunucuda `-R 127.0.0.1:9093` ister (`docs/gateway.md`). `-R`'yi yalnız bu porta daraltmak
için satıra `permitlisten` eklenir (sahip onayıyla, sunucuda sahip yapar; hackathon sonunda geri alınır):

```
restrict,port-forwarding,permitopen="127.0.0.1:8800",permitlisten="127.0.0.1:9093",command="/bin/false" ssh-ed25519 AAAA... kadem-windows
```

Doğrulama (1. bölümdeki `... true` komutu bu anahtarla çalışmaz, beklenen budur): 3. bölümdeki tünel komutu açık
kalmalı. Bu anahtarla 2., 5. ve 6. bölümler yapılamaz; onları kabuk erişimi olan Mac yapar.

## 2. Sunucuda ilk kurulum (bir kez)

```sh
ssh root@<sunucu>
curl -LsSf https://astral.sh/uv/install.sh | sh     # uv, ~/.local/bin altına
mkdir -p ~/kadem
```

Kod sunucuya GitHub'dan değil, Mac'ten gider: sunucuda GitHub kimliği yoktur. `main`'in temiz kopyasını 6. bölümdeki
komutla gönderin (ilk kurulumda servis henüz olmadığından sondaki `restart` "not found" der, sorun değil). Komut
`uv sync --no-dev` ile yalnız temel bağımlılıkları kurar; model ekstraları sunucuya kurulmaz.

Sonra sunucuda servis birimi, `/etc/systemd/system/kadem-relay.service`:

```ini
[Unit]
Description=Kadem relay (127.0.0.1:8800)
After=network-online.target
Wants=network-online.target

[Service]
WorkingDirectory=/root/kadem
Environment=KADEM_RELAY_HOST=127.0.0.1
Environment=KADEM_RELAY_PORT=8800
ExecStart=/root/kadem/.venv/bin/python -m kadem.relay
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
```

```sh
systemctl daemon-reload
systemctl enable --now kadem-relay     # açılışta da kalkar; çökerse 2 sn sonra yeniden başlar
```

Relay'in varsayılanı zaten `127.0.0.1`'dir; `KADEM_RELAY_HOST=127.0.0.1` satırı bunu açıkça sabitler, kaldırmayın.

### Sunucuda doğrulama

```sh
systemctl status kadem-relay
ss -ltn | grep 8800                        # yalnız 127.0.0.1:8800 görünmeli, 0.0.0.0:8800 değil
curl -s http://127.0.0.1:8800/api/links    # bağlantı ayarları JSON olarak döner
journalctl -u kadem-relay -f               # canlı log
cat ~/kadem/REVISION                       # koşan main commit'i
```

## 3. Tünel (her makinede, prova ve demo boyunca açık kalır)

macOS:

```sh
ssh -N -L 8800:127.0.0.1:8800 -o ServerAliveInterval=15 -o ExitOnForwardFailure=yes \
  -i ~/.ssh/kadem_server -o IdentitiesOnly=yes root@<sunucu>
```

Windows (PowerShell, tek satır):

```powershell
ssh -N -L 8800:127.0.0.1:8800 -o ServerAliveInterval=15 -o ExitOnForwardFailure=yes -i $env:USERPROFILE\.ssh\kadem_server -o IdentitiesOnly=yes root@<sunucu>
```

- Komut çıktı vermeden bekler; pencere açık kaldıkça tünel açıktır. Kapatmak: Ctrl+C.
- O makinede yerel bir relay 8800'de koşuyorsa önce onu durdurun; yoksa tünel "Address already in use" ile çıkar.
- Tünel açıkken relay'in denetim sayfası her iki makinede de `http://127.0.0.1:8800` adresindedir.

## 4. `KADEM_RELAY_URL`

Tünel relay'i yerel `127.0.0.1:8800`'e getirdiği için `KADEM_RELAY_URL` varsayılanında kalır:
`ws://127.0.0.1:8800`. Ayarlamak gerekmez; açıkça vermek isterseniz:

```sh
export KADEM_RELAY_URL=ws://127.0.0.1:8800          # macOS
$env:KADEM_RELAY_URL = "ws://127.0.0.1:8800"        # Windows PowerShell
```

Sonra her zamanki gibi: Mac'te `uv run python -m kadem.edge` (arayan, `http://127.0.0.1:8700`), Windows'ta
`uv run python -m kadem.center` (merkez, `http://127.0.0.1:8900`) ve gerekirse `uv run python -m kadem.loadgen`.

## 5. Servisi yeniden başlatmak

```sh
ssh root@<sunucu> 'systemctl restart kadem-relay'
```

Relay durumu (bağlantı ayarları, kuyruk) bellekte tutulur; yeniden başlatma onu varsayılana döndürür ve bağlı
uçları düşürür. Edge ve merkezi yeniden bağlanmaları için yeniden başlatın.

## 6. Sunucuda main'i güncellemek

Mac'te, repo kökünde (tek komut):

```sh
git fetch origin && REV=$(git rev-parse origin/main) && git archive "$REV" \
  | ssh -i ~/.ssh/kadem_server -o IdentitiesOnly=yes root@<sunucu> \
  "cd ~/kadem && find . -mindepth 1 -maxdepth 1 ! -name .venv -exec rm -rf {} + && tar -x && echo $REV > REVISION \
   && ~/.local/bin/uv sync --no-dev --frozen && systemctl restart kadem-relay"
```

- `git archive` yalnız git'teki dosyaları gönderir: `.env`, `recordings/`, `.venv` gibi yerel dosyalar gitmez.
- Sunucuda `.venv` dışındaki her şey silinip yeniden açılır; `main`'den kaldırılan dosya sunucuda kalmaz.
- Koşan sürüm: `ssh root@<sunucu> cat ~/kadem/REVISION` (gönderilen `origin/main` commit kimliği).
- Sunucudaki kopya yalnız `main`'dir; orada dosya düzenlenmez.
- Relay'in kademe inişinde eski kademe seslerini attığı sürüm (#163) koşuyor mu: tünel açıkken
  `curl -s http://127.0.0.1:8800/api/stats | grep -c dropped_stale` 1 ya da daha fazla yazmalı (eski sürümde 0).

## 7. Saat kontrolü (her prova öncesi)

Edge tek yön gecikmeyi edge saati ile relay saatinin farkından ölçer; saat farkı doğrudan gecikmeye eklenir.

```sh
sntp time.apple.com                       # Mac
ssh root@<sunucu> timedatectl             # "System clock synchronized: yes" olmalı
```

## 8. Geri dönüş: relay Mac'te

Ağ 22'yi keserse ya da sunucuya ulaşılamazsa: tünelleri kapatın, Mac'te
`KADEM_RELAY_HOST=0.0.0.0 uv run python -m kadem.relay` başlatın (varsayılan yalnız `127.0.0.1`; Windows'un bağlanması
için ağa açık olmalı, demodan sonra kapatın), Windows'ta `KADEM_RELAY_URL=ws://<mac-ip>:8800` verin (iki makine aynı ağda ve birbirini görüyor olmalı; yoksa
telefon hotspot'u).

## 9. Titreme tamponu (AudioSocket ara tamponu, öntanımlı kapalı)

Geçitten telefona giden ses, geçit onu 20 ms'de bir yolladıktan sonra Wi-Fi/SSH yolunu bir kez daha geçer; karelerin
~%4'ü 40-120 ms geç gelir ve Asterisk'te tampon olmadığı için telefona giden RTP'de boşluk olur (provada ~%6).
`kadem.gateway.asbuf` sunucuda Asterisk ile tünel portu arasına girer: geçitten gelen sesi ilk kareden 120 ms geride
tutar ve Asterisk'e 20 ms'lik mutlak saat adımıyla yazar (ek gecikme ~120 ms). Telefon -> geçit yönüne dokunmaz.
Kare yetişmezse o adımda sessizlik yazar; birikim 240 ms'yi aşarsa en eski kareleri atıp 120 ms'ye döner. Yalnız
stdlib; sunucudaki temel kurulum (`~/kadem/.venv`) yeter, model gerekmez. Portlar: A `9094 -> 9092`, B `9095 -> 9093`.

Açma (sunucuda, sahip ya da lider; önce 6. bölümle `asbuf`'u içeren `main` gönderilmiş olmalı). Arama yokken yapın. Sahnede
`--delay-ms 200` kullanılır (prova 2, Mac Wi-Fi titremesi); kodun öntanımlısı 120 ms olarak kalır.

```sh
cat ~/kadem/REVISION                       # asbuf'u içeren main commit'i olmalı
systemd-run --unit kadem-asbuf-a -p Restart=always --working-directory=/root/kadem \
  /root/kadem/.venv/bin/python -m kadem.gateway.asbuf --listen 9094 --upstream 9092 --delay-ms 200
systemctl is-active kadem-asbuf-a          # active
ss -ltn | grep 9094                        # yalnız 127.0.0.1:9094
cp /etc/asterisk/extensions.conf /root/extensions.conf.pre-asbuf   # geri alma için yedek
grep -c '127.0.0.1:9092)' /etc/asterisk/extensions.conf            # 1 olmalı; değilse durun
sed -i 's/127.0.0.1:9092)/127.0.0.1:9094)/' /etc/asterisk/extensions.conf
asterisk -rx "dialplan reload"
asterisk -rx "dialplan show kadem-out-a" | grep AudioSocket   # 127.0.0.1:9094 görünmeli
journalctl -u kadem-asbuf-a -f             # arama başına "call N: up" ve "call N: down, ... underruns ..."
```

B için aynısı `kadem-asbuf-b`, `--listen 9095 --upstream 9093` ve `9093)` -> `9095)` ile (`kadem-out-b`).

- Kapanış satırındaki `underruns` sessizlikle doldurulan adım, `trimmed` atılan kare sayısıdır; ikisi de 0'a yakın
  olmalı. `underruns` sürekli artıyorsa yol 120 ms'den çok titriyordur: `systemctl stop kadem-asbuf-a`, sonra
  `systemd-run` satırını `--delay-ms 160` ekleyerek yeniden koşturun (`systemctl restart` eski argümanlarla başlatır).
- Geçit tüneli kapalıyken Asterisk bağlanırsa ara tampon bağlantıyı hemen kapatır, arama tamponsuz hâliyle aynı
  biçimde düşer.
- 6. bölümle yeni `main` gönderildikten sonra koşan süreç eski kodla kalır: `systemctl restart kadem-asbuf-a`.

Geri alma (arama yokken; dialplan değişikliği yalnız yeni aramalara uygulanır, süreci durdurmak açık aramayı keser):

```sh
sed -i 's/127.0.0.1:9094)/127.0.0.1:9092)/' /etc/asterisk/extensions.conf
asterisk -rx "dialplan reload"
asterisk -rx "dialplan show kadem-out-a" | grep AudioSocket   # yine 127.0.0.1:9092
systemctl stop kadem-asbuf-a
systemctl reset-failed kadem-asbuf-a 2>/dev/null   # birim çökmüşse adını serbest bırakır
```

`sed` beklenmedik bir satırı değiştirdiyse yedekten dönün: `cp /root/extensions.conf.pre-asbuf
/etc/asterisk/extensions.conf && asterisk -rx "dialplan reload"`.

`/etc/kadem/render.sh` yeniden koşturulursa `extensions.conf` yine 9092/9093 ile yazılır, yani tampon devreden çıkar
(süreç boşta kalır, zararsızdır; `systemctl stop` ile kapatın).
