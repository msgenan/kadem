# AGENTS.md

Guidance for coding agents (Claude Code, Copilot, Cursor, Codex) working in this repository.

## What this is
Kadem is a 36-hour hackathon project: a call layer that steps a call down from Opus voice (tier 1) to the Mimi
neural codec (tier 2) to "meaning packets" of text, prosody and key fields (tier 3) as the link narrows.
Read `README.md` for the product and `docs/contract.md` before touching any code. The plan with hourly
milestones is `.ai/plan.md`.

## Rules
- **The contract is law.** `docs/contract.md` defines ports, messages, the AnlamPacket layout and center
  semantics. Do not change a message, field or format in code without changing the contract in an issue
  labelled `ortak` first. If the contract is unclear, stop and ask in the issue.
- **Stay in your issue.** Each issue names its files and its done criterion. Do not refactor or "improve"
  code outside it; mention problems you see in the PR description instead.
- **Small PRs into `main`.** Branch `<issue-number>-short-name`, PR body says `Closes #<n>` and how you tested.
  `main` must always run the demo.
- **Commits** in English with a `feat:` / `fix:` / `refactor:` / `docs:` / `chore:` / `test:` prefix, one sentence.
  No AI co-author trailers.
- **No secrets, personal data or large files in git.** Models are downloaded by `scripts/fetch_models.py`
  into the Hugging Face cache; recordings go in `recordings/` (ignored). The pre-commit hook runs gitleaks.
- **Cross-platform.** Code runs on macOS (Apple Silicon) and Windows. Use `pathlib`, no shell-only tricks,
  no hard-coded IPs (read `KADEM_RELAY_URL`, `KADEM_CENTER_URL`).
- **Heavy imports are lazy.** `torch`, `moshi`, `mlx_whisper`, `faster_whisper`, `piper` are optional
  extras that CI does not install. Import them inside the function that needs them, never at module top level,
  and keep pure logic (packet layout, merge, priority, tier selection) free of them so it is testable in CI.
- **Tests for logic.** Packet encode/decode, admission, tier selection, merge and priority get pytest tests.
  Model wrappers get a manual check described in the PR instead.

## Layout
```
src/kadem/edge/      caller app: browser bridge, encoders, measurement, tier selection   (lane: ses)
src/kadem/relay/     network simulator: links, admission, queue, loss, acks, control UI  (lane: ses)
src/kadem/codecs/    opus, mimi, anlam packet, stt, tts wrappers                          (lane: ses)
src/kadem/eval/      per-tier bytes and word error rate on Turkish sentences              (lane: ses)
src/kadem/center/    112 center: calls, reports, merge, priority, panels                  (lane: merkez)
src/kadem/loadgen/   40 synthetic callers, Kadem off/on                                   (lane: merkez)
web/                 static browser pages (plain HTML/JS, no build step)
data/scenario/       caller scenario JSON (audio files are not committed)
tests/               pytest
docs/                contract and human docs
.ai/                 plan and progress notes for agents
```

## Commands
```sh
uv sync --extra models --extra mac      # or --extra cuda on Windows
uv run python scripts/fetch_models.py
uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest
```
Run the full check before opening a PR; CI runs the same.
