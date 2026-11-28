#!/bin/bash
# Kadem: dial out through the PBX. Numbers come from /etc/kadem/kadem.env and are never printed.
#   call.sh echo-a | echo-b   ring that phone, beep, echo (5 min test)
#   call.sh pair              ring phone A into gateway A; when A answers, phone B rings into gateway B
#   call.sh direct            comparison call without Kadem: ring A; when A answers, ring B and bridge
#                             the two legs in Asterisk (no AudioSocket, no gateways)
set -euo pipefail
. /etc/kadem/kadem.env
need() { [ -n "$1" ] || { echo "$2 boş: /etc/kadem/kadem.env içine yazın" >&2; exit 1; }; }
orig() { asterisk -rx "channel originate PJSIP/$1@$2 extension s@$3" >/dev/null; echo "aranıyor: $4"; }
case "${1:-}" in
  echo-a) need "$KADEM_PHONE_A" KADEM_PHONE_A; orig "$KADEM_PHONE_A" gw-a kadem-echo "telefon A (yankı)" ;;
  echo-b) need "$KADEM_PHONE_B" KADEM_PHONE_B; orig "$KADEM_PHONE_B" gw-b kadem-echo "telefon B (yankı)" ;;
  pair)   need "$KADEM_PHONE_A" KADEM_PHONE_A; need "$KADEM_PHONE_B" KADEM_PHONE_B
          orig "$KADEM_PHONE_A" gw-a kadem-out-a "telefon A (çift; A açınca B aranır)"
          # Asterisk 'asterisk' kullanıcısıyla koşar ve bu dosyayı okuyamaz: B'yi root olarak buradan ararız.
          for _ in $(seq 1 90); do
            asterisk -rx "core show channels concise" | grep -q '^PJSIP/gw-a-[^!]*!kadem-out-a!.*!Up!' && break
            sleep 0.5
          done
          if asterisk -rx "core show channels concise" | grep -q '!kadem-out-a!.*!Up!'; then
            orig "$KADEM_PHONE_B" gw-b kadem-out-b "telefon B (çift)"
          else
            echo "telefon A 45 sn içinde açılmadı, B aranmadı" >&2; exit 1
          fi ;;
  direct) need "$KADEM_PHONE_A" KADEM_PHONE_A; need "$KADEM_PHONE_B" KADEM_PHONE_B
          orig "$KADEM_PHONE_A" gw-a kadem-direct-a "telefon A (doğrudan; A açınca B aranır)"
          # A kadem-direct-a'da bekler; B açınca Bridge() A'nın kanalını alır, x: biri kapatınca öteki de kapanır.
          ch=""
          for _ in $(seq 1 90); do
            ch=$(asterisk -rx "core show channels concise" \
              | awk -F'!' '$1 ~ /^PJSIP\/gw-a-[0-9a-f]+$/ && $2 == "kadem-direct-a" && $5 == "Up" {print $1; exit}')
            [ -n "$ch" ] && break
            sleep 0.5
          done
          if [ -n "$ch" ]; then
            asterisk -rx "channel originate PJSIP/$KADEM_PHONE_B@gw-b application Bridge $ch,x" >/dev/null
            echo "aranıyor: telefon B (doğrudan köprü, Kadem yok)"
          else
            echo "telefon A 45 sn içinde açılmadı, B aranmadı" >&2; exit 1
          fi ;;
  b-pair) need "$KADEM_PHONE_B" KADEM_PHONE_B; orig "$KADEM_PHONE_B" gw-b kadem-out-b "telefon B (çift)" ;;
  *) echo "kullanım: call.sh echo-a|echo-b|pair|direct" >&2; exit 2 ;;
esac
