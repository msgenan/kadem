# Shared helpers for the card scripts (sourced, not run).
REPO=/Users/msgenan/projects/kadem
SURFACES=$REPO/.ai/cards/surfaces.env   # local only, gitignored

# open_card <direction> <target-surface> <dir> <name> <model> <effort|-> <prompt> [extra claude flags]
#   -> prints the new surface ref
open_card() {
  local dir=$1 target=$2 cwd=$3 name=$4 model=$5 effort=$6 prompt=$7 extra=${8:-} eff="" out surface
  [ "$effort" != "-" ] && eff="--effort $effort"
  local cmd="cd $cwd && claude --model $model $eff $extra --permission-mode auto -n kadem-$name \"$prompt\"" pane
  out=$(cmux new-split "$dir" --surface "$target" --focus false --command "$cmd" 2>&1) || true
  if grep -q 'no_space' <<<"$out"; then
    # Column is full: open the card as a new tab in the target's pane instead of splitting it.
    pane=$(cmux list-panes --json | python3 -c 'import json,sys; t=sys.argv[1]
print(next((p["ref"] for p in json.load(sys.stdin)["panes"] if t in p.get("surface_refs", [])), ""))' "$target")
    [ -n "$pane" ] || { echo "open_card: no pane holds $target" >&2; return 1; }
    out=$(cmux new-surface --pane "$pane" --focus false --command "$cmd" 2>&1) || true
  fi
  surface=$(grep -o '^OK surface:[0-9]*' <<<"$out" | head -1 | cut -d' ' -f2)
  # Never rename-tab with an empty surface: cmux would rename some other tab.
  [ -n "$surface" ] || { echo "open_card: cmux gave no surface: $out" >&2; return 1; }
  cmux rename-tab --surface "$surface" "$name" >/dev/null
  echo "$surface"
}

# card_slot -> "<direction> <surface>": where the next temporary card goes, always in the rightmost column.
# If yazar/testci cards are open, split the tallest one in the rightmost card column downward; otherwise split the
# tallest pane touching the right edge to the right (cmux can only split a pane, not add a full-height column).
card_slot() {
  python3 - "$(cmux tree)" "$(cmux list-panes --json)" <<'PY'
import json, re, sys
titles = dict(re.findall(r'surface (surface:\d+) \[terminal\] "([^"]*)"', sys.argv[1]))
panes = [p for p in json.loads(sys.argv[2])["panes"] if p.get("pixel_frame") and p.get("selected_surface_ref")]
def f(p): return p["pixel_frame"]
cards = [p for p in panes if re.match(r"(yazar|testci)-", titles.get(p["selected_surface_ref"], ""))]
if cards:
    right = max(f(p)["x"] for p in cards)
    col = [p for p in cards if abs(f(p)["x"] - right) < 2]
    best, d = max(col, key=lambda p: (f(p)["height"], f(p)["y"])), "down"
else:
    edge = max(f(p)["x"] + f(p)["width"] for p in panes)
    col = [p for p in panes if abs(f(p)["x"] + f(p)["width"] - edge) < 2]
    best, d = max(col, key=lambda p: (f(p)["height"], -f(p)["y"])), "right"
print(d, best["selected_surface_ref"])
PY
}

# wait_started <surface>: accept the trust prompt for our own repo/worktree if shown, then confirm Claude started
wait_started() {
  local s=$1 screen
  for _ in $(seq 1 30); do
    screen=$(cmux read-screen --surface "$s" 2>/dev/null || true)
    if grep -q "Yes, I trust this folder" <<<"$screen"; then
      cmux send-key --surface "$s" down >/dev/null; sleep 0.3; cmux send-key --surface "$s" enter >/dev/null
    fi
    grep -q "auto mode on" <<<"$screen" && { echo "$s started"; return 0; }
    sleep 1
  done
  echo "$s NOT started: check it"; return 1
}
