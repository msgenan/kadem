# Shared helpers for the card scripts (sourced, not run).
REPO=/Users/msgenan/projects/kadem
SURFACES=$REPO/.ai/cards/surfaces.env   # local only, gitignored

# open_card <direction> <target-surface> <dir> <name> <model> <effort|-> <prompt>  -> prints the new surface ref
open_card() {
  local dir=$1 target=$2 cwd=$3 name=$4 model=$5 effort=$6 prompt=$7 eff="" out surface
  [ "$effort" != "-" ] && eff="--effort $effort"
  out=$(cmux new-split "$dir" --surface "$target" --focus false \
    --command "cd $cwd && claude --model $model $eff --permission-mode auto -n kadem-$name \"$prompt\"")
  surface=$(grep -o 'surface:[0-9]*' <<<"$out" | head -1)
  cmux rename-tab --surface "$surface" "$name" >/dev/null
  echo "$surface"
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
