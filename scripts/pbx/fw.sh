#!/bin/bash
# Kadem: SIP 5070/udp and RTP 10000-10099/udp only from the PBX network. ufw untouched, 22 untouched.
#   fw.sh up | down | show
set -euo pipefail
. /etc/kadem/kadem.env
NET=$(getent ahostsv4 "$PBX_REGISTER_HOST" | awk '{print $1}' | sort -u | head -1 | sed -E 's/\.[0-9]+$/.0\/24/')
rule() { iptables "$1" INPUT -p udp --dport "$2" "${@:3}"; }
case "${1:-show}" in
  up)
    for p in 5070 10000:10099; do
      rule -C "$p" -j DROP 2>/dev/null || rule -I "$p" -j DROP
      rule -C "$p" -s "$NET" -j ACCEPT 2>/dev/null || rule -I "$p" -s "$NET" -j ACCEPT
    done ;;
  down)
    for p in 5070 10000:10099; do
      while rule -C "$p" -s "$NET" -j ACCEPT 2>/dev/null; do rule -D "$p" -s "$NET" -j ACCEPT; done
      while rule -C "$p" -j DROP 2>/dev/null; do rule -D "$p" -j DROP; done
    done ;;
esac
iptables -S INPUT | grep -E '5070|10000' | sed -E 's/([0-9]+\.[0-9]+\.[0-9]+)\.0\/24/\1.x\/24/' || echo "kural yok"
