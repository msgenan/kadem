#!/usr/bin/env bash
# Open the three standing Kadem cards to the right of the calling cmux pane:
#   Süreç (top-left), Kod lideri (below it), Oturum yöneticisi (right column; temporary cards open below it).
# Run inside cmux. Writes the surface refs to .ai/cards/surfaces.env (gitignored).
set -euo pipefail
source "$(dirname "$0")/lib.sh"
caller=${CMUX_SURFACE_ID:?run this inside cmux}

ask() { echo "Sen Kadem kartı '$1'sin. Önce .ai/cards/ortak.md, sonra .ai/cards/$2.md oku ve başla. Kart kimlikleri: $REPO/.ai/cards/surfaces.env (source et)."; }

surec=$(open_card right "$caller" "$REPO" surec opus high "$(ask Süreç surec)")
lider=$(open_card down "$surec" "$REPO" lider opus high "$(ask 'Kod lideri' lider)")
yonetici=$(open_card right "$surec" "$REPO" yonetici opus - "$(ask 'Oturum yöneticisi' yonetici)")
printf 'SUREC=%s\nLIDER=%s\nYONETICI=%s\n' "$surec" "$lider" "$yonetici" > "$SURFACES"
cat "$SURFACES"
for s in "$surec" "$lider" "$yonetici"; do wait_started "$s" || true; done
