# Relay'i ekip sunucusunda koşturmak

Relay (`kadem.relay`) ekip sunucusunda (Ubuntu 24.04) servis olarak koşar ve yalnız `127.0.0.1:8800`'ü dinler.
Mac (edge) ve Windows (merkez, yük üretici) ona SSH tüneliyle bağlanır; sunucuda port açılmaz, yalnız 22 gerekir.
Böylece etkinlik wifi'ı istemcileri birbirinden ayırsa bile iki dizüstünün birbirini görmesi gerekmez.
Gerekçe ve ölçümler: `.ai/research-resources.md` bölüm 1, karar: issue #3.

Bu belgede erişim bilgisi yoktur. Yer tutucular:

| Yer tutucu | Anlamı |
|---|---|
| `<sunucu>` | sunucunun adresi |
| `<kullanici>` | sunucudaki kullanıcı |

Kural: sunucuda `ufw`, güvenlik duvarı ya da port ayarına dokunulmaz; relay `0.0.0.0`'ı dinlemez (relay'in
`PUT /api/links/{name}` ucu korumasızdır, internete açılmamalı).

## 1. Sunucuda ilk kurulum (bir kez)

```sh
ssh <kullanici>@<sunucu>

# uv (kullanıcının ~/.local/bin dizinine kurar, sudo gerekmez)
curl -LsSf https://astral.sh/uv/install.sh | sh
source ~/.local/bin/env

# repo: main dalı. Repo özel olduğundan salt okunur bir deploy key gerekir (aşağıda).
git clone git@github.com:msgenan/kadem.git ~/kadem
cd ~/kadem
uv sync --no-dev        # yalnız temel bağımlılıklar; model ekstraları sunucuya kurulmaz
```

Deploy key: sunucuda `ssh-keygen -t ed25519 -f ~/.ssh/kadem_deploy -N ""`, açık anahtarı
(`~/.ssh/kadem_deploy.pub`) GitHub'da repo ayarları > Deploy keys'e salt okunur ekleyin, sonra sunucuda
`~/.ssh/config` içine:

```
Host github.com
  IdentityFile ~/.ssh/kadem_deploy
  IdentitiesOnly yes
```

### Servis (systemd kullanıcı birimi)

`~/.config/systemd/user/kadem-relay.service`:

```ini
[Unit]
Description=Kadem relay (127.0.0.1:8800)
After=network-online.target

[Service]
WorkingDirectory=%h/kadem
Environment=KADEM_RELAY_HOST=127.0.0.1
Environment=KADEM_RELAY_PORT=8800
ExecStart=%h/kadem/.venv/bin/python -m kadem.relay
Restart=always
RestartSec=2

[Install]
WantedBy=default.target
```

```sh
systemctl --user daemon-reload
systemctl --user enable --now kadem-relay
sudo loginctl enable-linger <kullanici>   # oturum kapalıyken ve yeniden başlatmada da ayağa kalksın
```

`KADEM_RELAY_HOST=127.0.0.1` şarttır: relay'in varsayılanı `0.0.0.0`'dır.

### Sunucuda doğrulama

```sh
systemctl --user status kadem-relay
ss -ltn | grep 8800                        # yalnız 127.0.0.1:8800 görünmeli, 0.0.0.0:8800 değil
curl -s http://127.0.0.1:8800/api/links    # bağlantı ayarları JSON olarak döner
journalctl --user -u kadem-relay -f        # canlı log
```

## 2. Tünel (her makinede, prova ve demo boyunca açık kalır)

Mac (Terminal) ve Windows (PowerShell; OpenSSH istemcisi Windows 10/11'de yerleşik) için aynı komut:

```sh
ssh -N -L 8800:127.0.0.1:8800 -o ServerAliveInterval=15 -o ExitOnForwardFailure=yes <kullanici>@<sunucu>
```

- Komut çıktı vermeden bekler; pencere açık kaldıkça tünel açıktır. Kapatmak: Ctrl+C.
- O makinede yerel bir relay 8800'de koşuyorsa önce onu durdurun; yoksa tünel "Address already in use" ile çıkar.
- Tünel açıkken relay'in denetim sayfası her iki makinede de `http://127.0.0.1:8800` adresindedir.

## 3. `KADEM_RELAY_URL`

Tünel relay'i yerel `127.0.0.1:8800`'e getirdiği için `KADEM_RELAY_URL` varsayılanında kalır:
`ws://127.0.0.1:8800`. Ayarlamak gerekmez; açıkça vermek isterseniz:

```sh
export KADEM_RELAY_URL=ws://127.0.0.1:8800          # macOS
$env:KADEM_RELAY_URL = "ws://127.0.0.1:8800"        # Windows PowerShell
```

Sonra her zamanki gibi: Mac'te `uv run python -m kadem.edge` (arayan, `http://127.0.0.1:8700`), Windows'ta
`uv run python -m kadem.center` (merkez, `http://127.0.0.1:8900`) ve gerekirse `uv run python -m kadem.loadgen`.

## 4. Servisi yeniden başlatmak

```sh
ssh <kullanici>@<sunucu> 'systemctl --user restart kadem-relay'
```

Relay durumu (bağlantı ayarları, kuyruk) bellekte tutulur; yeniden başlatma onu varsayılana döndürür ve bağlı
uçları düşürür. Edge ve merkezi yeniden bağlanmaları için yeniden başlatın.

## 5. Sunucuda main'i güncellemek

```sh
ssh <kullanici>@<sunucu> 'cd ~/kadem && git pull --ff-only && ~/.local/bin/uv sync --no-dev && systemctl --user restart kadem-relay'
```

Sunucudaki kopya yalnız `main`'i izler; orada dal açılmaz, dosya düzenlenmez.

## 6. Saat kontrolü (her prova öncesi)

Edge tek yön gecikmeyi edge saati ile relay saatinin farkından ölçer; saat farkı doğrudan gecikmeye eklenir.

```sh
sntp time.apple.com                                   # Mac
ssh <kullanici>@<sunucu> timedatectl                  # "System clock synchronized: yes" olmalı
```

## 7. Geri dönüş: relay Mac'te

Ağ 22'yi keserse ya da sunucuya ulaşılamazsa: tünelleri kapatın, Mac'te `uv run python -m kadem.relay` başlatın,
Windows'ta `KADEM_RELAY_URL=ws://<mac-ip>:8800` verin (iki makine aynı ağda ve birbirini görüyor olmalı; yoksa
telefon hotspot'u).
