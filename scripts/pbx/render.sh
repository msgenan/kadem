#!/bin/bash
# Kadem: Asterisk config from /etc/kadem/kadem.env (root only). No values are printed.
set -euo pipefail
. /etc/kadem/kadem.env
NET=$(getent ahostsv4 "$PBX_REGISTER_HOST" | awk '{print $1}' | sort -u | head -1 | sed -E 's/\.[0-9]+$/.0\/24/')
[ -n "$NET" ] || { echo "santral adresi çözülemedi" >&2; exit 1; }
umask 027
mkdir -p /etc/kadem/state

cat > /etc/asterisk/modules.conf <<'EOF'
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
noload => cel_custom.so
noload => res_phoneprov.so
noload => res_ari.so
noload => res_http_websocket.so
EOF

printf '[general]\nenabled=no\n' > /etc/asterisk/http.conf
printf '[general]\nenabled=no\n' > /etc/asterisk/manager.conf
printf '[general]\nrtpstart=10000\nrtpend=10099\n' > /etc/asterisk/rtp.conf
printf '[general]\n[logfiles]\nmessages => warning,error\n' > /etc/asterisk/logger.conf

cat > /etc/asterisk/pjsip.conf <<EOF
[global]
type=global
user_agent=kadem-gw
endpoint_identifier_order=ip

[transport-udp]
type=transport
protocol=udp
bind=0.0.0.0:5070

[acl-santral]
type=acl
deny=0.0.0.0/0.0.0.0
permit=${NET}
EOF
chown root:asterisk /etc/asterisk/pjsip.conf && chmod 640 /etc/asterisk/pjsip.conf

cat > /etc/asterisk/pjsip_wizard.conf <<EOF
[gw-a]
type=wizard
transport=transport-udp
remote_hosts=${PBX_REGISTER_HOST}
sends_registrations=yes
sends_auth=yes
accepts_registrations=no
accepts_auth=no
outbound_auth/username=${PBX_EXT_A}
outbound_auth/password=${PBX_EXT_A_PASSWORD}
registration/contact_user=gw-a
registration/retry_interval=20
endpoint/from_user=${PBX_EXT_A}
endpoint/context=kadem-in
endpoint/allow=!all,alaw,ulaw
endpoint/direct_media=no
endpoint/rtp_symmetric=yes
endpoint/force_rport=yes
endpoint/rewrite_contact=yes
endpoint/dtmf_mode=rfc4733
identify/match=${NET}
aor/qualify_frequency=0

[gw-b](gw-a)
outbound_auth/username=${PBX_EXT_B}
outbound_auth/password=${PBX_EXT_B_PASSWORD}
registration/contact_user=gw-b
endpoint/from_user=${PBX_EXT_B}
EOF
chown root:asterisk /etc/asterisk/pjsip_wizard.conf && chmod 640 /etc/asterisk/pjsip_wizard.conf

cat > /etc/asterisk/extensions.conf <<'EOF'
[general]
static=yes
writeprotect=yes

[default]
exten => _.,1,Hangup()

[kadem-in]
; gelen arama yok (ortak numara başka ekibe gider); gelirse kapat
exten => _.,1,Hangup()

[kadem-echo]
exten => s,1,Playback(beep)
 same => n,Echo()

[kadem-out-a]
; A açınca: geçit A'ya ver, ardından B'yi ara
; Asterisk 20.6'da UUID() yok: kimlik çekirdekten okunur
exten => s,1,Set(ID=${FILTER(0-9a-f-,${SHELL(cat /proc/sys/kernel/random/uuid)})})
 same => n,AudioSocket(${ID},127.0.0.1:9092)
 same => n,Hangup()

[kadem-out-b]
exten => s,1,Set(ID=${FILTER(0-9a-f-,${SHELL(cat /proc/sys/kernel/random/uuid)})})
 same => n,AudioSocket(${ID},127.0.0.1:9093)
 same => n,Hangup()

[kadem-direct-a]
; kıyas araması (call.sh direct): A açınca burada bekler; B açınca B'nin Bridge()'i A'yı alır.
; AudioSocket ve geçit yok: iki G.711 bacağı Asterisk'te doğrudan köprülenir. B gelmezse 120 sn sonra kapanır.
exten => s,1,Wait(120)
 same => n,Hangup()
EOF

echo "$NET" | sed -E 's/([0-9]+\.[0-9]+\.[0-9]+)\.0/\1.x/' > /etc/kadem/state/net.txt
echo "render tamam"
