# Gateway direction: change map (28 Nov 2026, from `snapshot-app-1800`)

Read-only survey of `main` at tag `snapshot-app-1800` (8796bca). Line numbers refer to that commit.
Goal: no caller app. Phone 1 -> PBX -> **gateway A** (8 kHz call audio, tiers 1-2-3) -> relay (narrow link)
-> **gateway B** (decode, play into a second PBX call) -> phone 2, and the same at the same time in the other
direction. The 112 center becomes one optional endpoint type. The live dashboard shows, per direction: link
bandwidth, tier, kbps, packet sizes, latency, loss and "calls that would fit in this link".

## 0. Key design finding (read first)

**A bidirectional call can be two one-way relay calls ("legs") with no change to the relay's call model.**

- A peer's link is fixed by its `hello` (`Peer.link`, `relay/server.py:36-39`), and every call it places goes over
  that link (`_call_request` reserves on `self.link(peer.link)`, `server.py:174`; frames use `call.link`,
  `server.py:209`).
- So gateway A says `hello {"peer":"gw-a","link":"a-b"}` and gateway B says `hello {"peer":"gw-b","link":"b-a"}`.
  The A->B leg is a call placed by gw-a (on link `a-b`), the B->A leg is a call placed by gw-b (on link `b-a`).
- Each direction then gets its own bottleneck, its own admission, its own tier, its own `tier_change` (the
  relay only lets the *caller* change tier, `server.py:186`, which is exactly the encoding side), and the acks go
  to the encoding side (`_settle`, `server.py:225-234`), which is where `LinkMeter` + `TierSelector` live.
- The relay already forwards every extra field of `call_request` into `call_incoming` (`{**msg, ...}`,
  `server.py:178-180`), so new fields such as `pair` and `dir` pass through untouched.
- What the relay does **not** have: measured per-link window metrics, "calls that fit", and a way for gateways
  to publish their own state (tier, verdict, codec) to the dashboard. Those are additive (section 2, issue 8).

The alternative (one relay call carrying both directions) would need per-direction buckets, tiers and stats inside
`Call` and `Link` and would break the existing relay tests; not recommended for tonight.

Limitation of the two-leg design: one outbound link per peer. A gateway talking to two different far gateways
over different links would need a per-call `link` override in `call_request` (one-line relay change,
`server.py:174` and `:176`: `msg.get("link", peer.link)`). Not needed for an A<->B demo.

## 1. Component by component

Legend: **as-is** = import and use unchanged; **adapt** = small backward-compatible change; **new** = new code.

### 1.1 Relay (`src/kadem/relay/`)

| What | Status | Where | Notes |
|---|---|---|---|
| Link model: admission, token bucket, queue drop, loss, latency | as-is | `link.py:40-110` (`Link.try_reserve` 61, `send` 99) | One `Link` per direction via the two-leg design. |
| `TIER_KBPS`, `ADMISSION_SHARE` | as-is | `link.py:14-15` | Also the basis of "calls that fit". |
| Peer/session, unique names, `peer_in_use` | as-is | `server.py:114-121`, `:295-298` | Gateways use `gw-a`, `gw-b`; the center keeps `112`. |
| Call routing, busy, tier change, hangup | as-is | `server.py:142-197` | Per-leg. `call_busy_notice` only goes to the callee (`:164-166`), fine. |
| Frames + acks | as-is | `server.py:199-234` | Already routes frames from either side (`call.other`, `:222`). |
| Unknown message types are warned | adapt | `server.py:154-155` | Add a `metrics` branch: store the last metrics per peer, drop on disconnect (`:123-128`). |
| `/api/stats`, `/ws/monitor` | adapt | `server.py:89-110`, `:266-278` | New keys only: per-link `window` (measured), `fits`, top-level `peers` (gateway metrics). |
| Window metrics (kbps, pps, payload sizes, delay p50, loss) | new | new pure module `relay/metrics.py`, hooked in `_frame` (`:209-215`) and `_settle` (`:217-224`) | Relay clock only, so delay needs no clock-offset trick (unlike `edge/measure.py:7-10`). |
| "Calls that fit" | new | new pure function, e.g. `relay/capacity.py` | Must agree with `Link.try_reserve` (test it against it). |
| Control page | as-is (adapt optional) | `web/relay/index.html` (`render` ~288, `renderCalls` 231, `drawChart` 259) | Keep for the fallback. The new dashboard is a separate page (1.7). |
| `/dashboard` route | new | `server.py:253-255` pattern | Serve `web/relay/dashboard.html`. |

### 1.2 Edge (`src/kadem/edge/`) -> mostly reused by a new `src/kadem/gateway/` package

The edge stays as the fallback caller app. Do **not** refactor `EdgeSession` tonight (24 tests in
`tests/test_edge_relay.py` pin it); the gateway imports the pure parts and re-implements the small orchestration.

| What | Status | Where | Gateway use |
|---|---|---|---|
| Relay message builders | adapt | `relay_client.py:42-83`; `call_request` 46-57 has `to="112"` default | Add optional `extra: dict` (or `pair`, `dir`, `endpoint`, `dial` kwargs) merged into the message; defaults keep today's output. |
| `RelayClient` (connect, hello/welcome, messages) | as-is | `relay_client.py:86-127` | One client per gateway. |
| `LinkMeter` (goodput, loss, one-way delay from acks) | as-is | `measure.py:76-140` | One per outbound leg. |
| `TierSelector`, `verdict`, `SelectConfig` | as-is | `tier_select.py:34-123` | One per outbound leg; continuous telephone audio keeps it fed (today it only measures while PTT is held, `docs/demo.md` Sahne 1). |
| Step-down orchestration (`_ask_tier`, `_tier_refused`, `_redial_lower`, `_tick_once`) | copy/adapt | `app.py:360-416` | Same logic per leg; it is bound to `EdgeSession` + browser status, so lift it into a gateway leg class. |
| Encoder factory + shared Mimi model | adapt | `app.py:71-78` | **Mimi streaming state lives in the model** (`neural.py:98` `streaming_forever(1)`), so one model cannot serve two concurrent streams. The gateway needs one model per concurrent encoder and per concurrent decoder (eval already does this: `eval/__main__.py:101-102`, `:122-123`). Demo = 1 live call per gateway -> 2 Mimi models per gateway. |
| `CallState` | partial | `app.py:81-166` | Browser-facing (ptt, pick, note). Gateway needs a per-leg state with direction; reuse the counters idea, not the class. |
| `TextChannel` (Whisper off-loop, FIFO lock) | adapt | `meaning.py:63-101` | `_build` and `utterance_fields` hard-code 24 kHz (`meaning.py:51`, `:82`). Add `sample_rate` (Transcriber already takes one, `stt.py:119`). One lock per process serialises all calls (`meaning.py:68`): fine for 1-2 live calls, a backlog at N. |
| `caller_location()` / `intro_packet()` | adapt | `meaning.py:33-42` | Location now comes from gateway config / PBX metadata (per extension), not `KADEM_CALLER_*`. Intro only for the 112 endpoint. |
| Reverse-direction playback | replace | `app.py:261-272` `_play_incoming` | Decodes tier 1 only. Gateway receiver needs tier 1, 2 and 3 (TTS) -> reuse the listener (next row). |
| Listener decode logic | as-is (move or import) | `listener.py:45-60` `concealment`, `:175-216` `_frame` / `_say`, `:127-142` Piper + Mimi loading | This is the receiving half of a gateway already: Opus, Mimi with silence concealment, Piper for tier 3. It writes WAV files and plays with `afplay`; the gateway instead pushes PCM into a playout buffer. |
| Browser bridge `/ws/caller`, PTT, page | as-is (fallback only) | `app.py:527-592`, `web/caller/*` | Not used by the gateway. |

### 1.3 Codecs (`src/kadem/codecs/`)

| What | Status | Where | Notes |
|---|---|---|---|
| Opus 6 kbps, 24 kHz, 3 packets/frame | as-is | `opus.py:44-109` | Fed with 8 kHz audio upsampled to 24 kHz (keeps the contract's tier-1 format). Opus could run narrowband at 8 kHz natively, but that changes contract section 3; not tonight. |
| Mimi encoder/decoder, bitpack | as-is | `neural.py:102-154`, `bitpack.py` | 24 kHz only; same upsampling. See the model-per-stream note above. |
| AnlamPacket | as-is | `anlam.py:150-242` | Absent sections are already supported (`tests/test_anlam.py:72` `test_missing_sections_round_trip`): a phone-to-phone utterance can carry prosody + text only, no location/counts. |
| PCM helpers, VAD | adapt/new | `audio.py:28-72` | `resample` is a whole-clip FFT resampler (`:28-37`), not streaming: clicks at chunk edges. A streaming 8k<->24k resampler is **new** (integer factor 3; PyAV `AudioResampler` is already a base dependency, `opus.py:99` uses it). `voiced_mask` / `trim_silence` work at any rate and are reusable inside a streaming segmenter. |
| STT | as-is (+ sample rate) | `stt.py:116-139` | `Transcriber(sample_rate=8000)` works: VAD on 8 kHz, then `resample(speech, 8000, 16000)`. WER on telephone audio will be worse than the 24 kHz numbers in `docs/demo.md`; measure it (eval row, 1.6). |
| Fields (counts, hazards from speech) | as-is | `fields.py:267-337` | 112-specific; only used when the endpoint is the center. |
| Prosody | as-is | `prosody.py:102-143` | Pitch/energy on band-limited 8 kHz audio: `mean_pitch` should still work (F0 < 400 Hz), check by ear. |
| TTS (Piper) | as-is | `tts.py:67-110` | Output is 24 kHz; the gateway downsamples to 8 kHz for the PBX leg. |
| Telephony helpers (stream resampler, optional G.711 mu-law/A-law) | new | `codecs/telephony.py` | Pure numpy, tested in CI. G.711 only needed if the PBX adapter does not hand over linear PCM (AudioSocket gives signed linear 16-bit, so it is optional; useful for the eval's telephone simulation). |

### 1.4 Center (`src/kadem/center/`)

The center is reusable **as-is** as the "112 endpoint type": a gateway's outbound leg with `to:"112"` and
`live:true` is exactly what the edge sends today, and `/live` plays it.

| What | Status | Where | Notes |
|---|---|---|---|
| Peer name `112`, link `main` | adapt (optional) | `relay_client.py:18` `PEER = "112"`, `:31` `link="main"` | Make both configurable from env (`KADEM_CENTER_PEER`, `KADEM_CENTER_LINK`) only if a second center or a different link is needed. Not required tonight. |
| State, reports, first info, busy | as-is | `state.py:88-291` | `Report.caller_id`/`label` come from `call_request.caller` (`state.py:156-161`); the gateway fills them (mask phone numbers, see 3.7). |
| Merge, priority, summary | as-is | `merge.py`, `priority.py`, `summary.py` | Need location; the gateway's intro must carry a configured location. |
| Panel sides | as-is | `view.py:32` `LINK_SIDE`, `:88-96` | A gateway leg on link `a-b` goes by its `kadem` flag, like the live call on `main`. |
| Live hub | as-is | `live.py:57-189` | One live call at a time (`new_mimi_decoder` resets the one model, `live.py:49-54`). |
| Reverse leg (operator voice back to the phone) | missing | — | The center never sends frames. Out of scope tonight; say so on stage if the 112 endpoint is shown. |

### 1.5 Load generator (`src/kadem/loadgen/`)

| What | Status | Where | Notes |
|---|---|---|---|
| Scenario, `DialPlan`, tier order, packets | as-is | `caller.py:58-170` | — |
| Synthetic caller I/O | adapt (optional) | `caller.py:322-418`; `call_request(..., spec.id, spec.label)` at `:350` uses the default `to="112"` | Add `--to` (default `112`) so N synthetic calls can load the `a-b` link toward `gw-b` and show "calls that fit" filling up. Gateway B must then **sink** `live:false` calls (count them, do not ring a phone). |
| Peer naming | as-is | `caller.py:79-81` | `lg-<link>-<id>`; with `--link a-b` they share the live call's bottleneck. |

### 1.6 Eval (`src/kadem/eval/`)

| What | Status | Where | Notes |
|---|---|---|---|
| Metrics (WER, bytes per 10 s, table) | as-is | `metrics.py` | — |
| Tier pipeline | adapt | `__main__.py:84-161` (`load_speech` 84, `Tiers` 94, `measure` 132) | Add a `--telephone` source: downsample to 8 kHz (+ optional mu-law round trip), then upsample to 24 kHz before Opus/Mimi, and transcribe at 8 kHz. Gives honest WER for the gateway pitch and a "G.711 64 kbps / G.729 8 kbps" reference row (`.ai/research-resources.md` section 3). |

### 1.7 Web pages (`web/`)

| Page | Status | Notes |
|---|---|---|
| `web/caller/*` | as-is | Fallback demo only. |
| `web/center/*` | as-is | `live.js:7` 24 kHz playback stays valid (the center gets 24 kHz codecs). |
| `web/relay/index.html` | as-is | Fallback control page; per-link sliders already work for `a-b` and `b-a` (tabs from `stats.links`). |
| `web/relay/dashboard.html` | new | Two columns, A->B and B->A: link kbps slider per direction (`PUT /api/links/{name}`), tier lane, tx kbps vs link, last/avg payload bytes, delay p50, loss %, "calls that fit" per tier vs G.711. Fed by `/ws/monitor` only. Visual work: Opus (owner rule). The existing log-scale graph code in `web/caller/index.html:480-586` (`sampleGraph`, `drawGraph`) is a good starting point. |

### 1.8 Contract (`docs/contract.md`)

See section 2. All changes can be additive (new process, new optional fields, new keys); nothing existing changes
meaning, so the old app demo keeps working.

### 1.9 New: gateway package (`src/kadem/gateway/`)

| Module | Kind | Responsibility |
|---|---|---|
| `leg.py` (phone side) | new | `PhoneLeg` protocol: `async frames()` -> 20 ms of 8 kHz s16le (320 B), `async play(pcm)`, `async hangup()`, metadata (`leg_id`, extension, masked caller id). |
| `audiosocket.py` | new | Asterisk AudioSocket server (TCP; message = 1 byte type, 2 byte big-endian length, payload; types: 0x01 UUID, 0x10 signed-linear 8 kHz audio, 0x00 hangup, 0xff error). Framing is pure and testable. **Verify against the PBX we actually get.** |
| `fakephone.py` (+ CLI script) | new | WAV in / WAV out leg for tests and as a PBX-less fallback demo. |
| `segmenter.py` | new, pure | Streaming VAD: utterance start/end with hangover, minimum speech, maximum length cut (replaces PTT release, also covers issue #57). Plus an echo gate: suppress capture while TTS is being played into the same leg (+ tail). |
| `playout.py` | new, pure | Receive-side jitter buffer by `seq`, silence concealment (reuse `listener.concealment`), real-time 20 ms pacing to the leg, underrun = silence, bounded depth. |
| `sender.py` | new | Outbound leg: 8k PCM -> resample to 24k -> Opus/Mimi frames; segmenter -> `TextChannel(sample_rate=8000)` -> utterance packets; `LinkMeter` + `TierSelector`; Kadem off = tier 1 only. |
| `receiver.py` | new | Inbound leg: frames -> decode (Opus, Mimi, or Piper for tier 3) -> 24k -> 8k -> playout. |
| `pairing.py` | new, pure | Route table (extension -> far gateway + endpoint type + dial target) and the pair state machine (section 2.3). |
| `app.py` / `__main__.py` | new | Process: relay client, AudioSocket listener, sessions, `metrics` message 4x/s, small HTTP status page optional. |

## 2. Contract delta (draft, do not apply without an `ortak` issue)

### 2.1 Section 1, processes and ports
- Add **Gateway** `kadem.gateway`: runs next to the PBX (Mac/Windows with models; the team server has no model
  extras, `docs/server.md` "uv sync --no-dev"). Relay peer `gw-<name>`, hello `link` = its outbound direction
  (`a-b`, `b-a`). Ports: AudioSocket TCP `KADEM_GATEWAY_AUDIO_PORT` (e.g. 9092 for A, 9093 for B),
  optional status HTTP `KADEM_GATEWAY_PORT` (e.g. 8600).
- If the PBX runs on the team server and the gateway on a laptop: reverse tunnel `ssh -R 9092:127.0.0.1:9092`
  so the PBX reaches the gateway at the server's `127.0.0.1`. Same pattern as the relay tunnel; nothing listens
  on `0.0.0.0`.
- Edge row becomes "Edge (browser caller app, fallback demo)".
- Add **PBX** row (external): which PBX (Asterisk with AudioSocket, or the hackathon cloud santral via SIP) is an
  open decision (2.8).

### 2.2 Section 2, audio format
- New: **phone leg**: PCM s16le, mono, **8 000 Hz**, 20 ms = 160 samples = 320 bytes (AudioSocket signed linear).
  Telephone band, about 300-3400 Hz, G.711 upstream of the gateway.
- The gateway upsamples to 24 kHz before the tier-1/2 encoders and downsamples decoder/TTS output to 8 kHz.
  Section 3 frame payloads stay 24 kHz codecs (no change to tier 1 or 2 formats).
- Whisper input is resampled 8 kHz -> 16 kHz inside the gateway.
- The browser <-> edge format (24 kHz) stays for the fallback app.

### 2.3 Section 4.2, calls: gateway role, bidirectional pairing
- A **bidirectional call** (`pair`) is two one-way relay calls (legs), each placed by the gateway that encodes it:
  - `call_request` gains optional fields: `pair` (str, the bidirectional session id, e.g. `a-1534-01`),
    `dir` (`"a-b"` | `"b-a"`, equal to the sender's link), `endpoint` (`"phone"` | `"center"`), `dial`
    (str, target extension at the far gateway, only on the first leg). Relay forwards them unchanged in
    `call_incoming`.
  - Leg ids: `<pair>-<dir>` (e.g. `a-1534-01-a-b`). A step-down re-request keeps the id (as the edge does today).
  - Order: phone 1 reaches gateway A -> A sends `call_request` (`to:"gw-b"`, `pair`, `dir:"a-b"`, `dial`) ->
    on `call_incoming`, B connects its phone leg (meet-me or originate, 2.8) and sends the reverse
    `call_request` (`to:"gw-a"`, same `pair`, `dir:"b-a"`, no `dial`).
  - **Hangup**: a phone hanging up, or either leg's `hangup`, makes each gateway hang up its own outbound leg and
    its phone leg. A gateway never keeps one direction of a pair alive alone.
  - **Busy**: Kadem on -> step down (1 -> 2 -> 3, tier 3 always fits); Kadem off -> the gateway plays a busy tone
    into its phone leg and hangs up.
  - `live:true` for the stage pair; `live:false` legs (load generator) are counted and sunk by the receiving
    gateway, never rung through to a phone.
- `endpoint:"center"`: `to:"112"`, one leg only (A->112), intro + utterances as today. The center does not open
  a reverse leg.
- Admission (4.2) is unchanged and per direction, because each leg reserves on its sender's link.

### 2.4 Section 3 and 5, text side channel
- "the caller's edge transcribes the clean microphone signal locally" -> "the **sending gateway** transcribes its
  phone leg (8 kHz) before the narrow link". Same rule: every tier while Kadem is on; tier 3 = no audio frames.
- Utterances are cut by a **streaming VAD** (min speech, hangover, max length, e.g. 0.3 s / 0.7 s / 8 s), not by
  push-to-talk. Audio frames in tiers 1 and 2 are sent **continuously** (silence included) so the measurement
  never starves; VAD-gated audio is a later option.
- Receiving gateway, tier 3: Piper reads each utterance (paced by prosody) into its phone leg.
- AnlamPacket layout unchanged. For `endpoint:"phone"` utterance packets carry prosody + text only
  (`has_location` and `has_counts` clear); `intro` is sent only to the center, with the location configured for
  the calling extension (not GPS, not from speech).

### 2.5 Section 4.4, link stats: measured window and capacity (new keys only)
- `links.<name>.window` (last `window_ms`, e.g. 2000, relay clock):
  `{"window_ms", "tx_kbps" (wire bytes delivered x 8 / window), "frames", "delivered", "dropped", "loss_pct",
  "delay_ms_p50" (deliver time - arrival at relay, queue + latency), "payload_bytes_avg",
  "payload_bytes_last", "by_tier": {"1": {...same...}, "2": {...}, "3": {...}}}`.
- `links.<name>.fits`: calls of each kind that fit in `link_kbps`, consistent with admission:
  `{"1": floor((0.9 x link_kbps) / 6), "2": floor((0.9 x link_kbps) / 1.1), "3": floor(link_kbps / tier3_kbps),
  "g711": floor(link_kbps / 64), "g729": floor(link_kbps / 8), "tier3_kbps": 0.11}`.
  Tier 3 reserves nothing, so its figure is an **estimate** from the measured average of tier-3 legs (default
  0.11 kbps, the eval table's 138 B / 10 s); payload only, `overhead_bytes` excluded, same honesty note as today.
  Optionally `fits_now` = same minus current reservations.

### 2.6 New section 4.5, metrics message (gateway -> relay -> dashboard)
- peer -> relay, 4 times a second: `{"type":"metrics","t_ms":...,"legs":[{"call_id","pair","dir","role":"tx"|"rx",
  "tier","auto":bool,"kadem":bool,"verdict":"good"|"ok"|"bad"|"unknown","codec_ready":{"2":bool,"tts":bool},
  "tx_kbps","tx_frames","tx_bytes","payload_bytes_last","delay_ms","loss_pct" (from LinkMeter),
  "rx_frames","rx_lost","concealed_ms","playout_ms","stt_queue"}]}`.
- Relay keeps the last message per peer (dropped on disconnect) and adds `"peers": {"gw-a": {...}, "gw-b": {...}}`
  to `/api/stats` and `/ws/monitor`. The relay never interprets it. Unknown keys ignored.
- The dashboard pairs `peers.gw-a.legs[dir=a-b]` with `links.a-b` for the A->B column, and the reverse for B->A.

### 2.7 Sections 6 and 7
- 6: "Center (112)" becomes "112 endpoint (optional)"; peer name `112` unchanged; it receives only the leg sent to
  it. `caller.id` / `label` from the gateway is a masked caller id, never a full phone number.
- 7: load generator gains `--to` (default `112`); with `--to gw-b --link a-b` it loads the A->B bottleneck.

### 2.8 Open decisions to put in the `ortak` issue
1. PBX: Asterisk (AudioSocket) on the team server with two SIP extensions on softphones, versus routing real
   numbers from the hackathon cloud santral (SIP trunk / WebRTC; research says risky and shared account,
   `.ai/research-resources.md` section 3).
2. How phone 2 joins: **meet-me** (phone 2 dials gateway B's extension and waits; B pairs it with the next
   incoming `pair`) is the safe demo choice; **originate** (B asks the PBX to call phone 2) needs AMI/ARI and is
   a stretch.
3. Continuous vs VAD-gated audio in tiers 1-2 (2.4).

## 3. Current assumptions that break

### 3.1 Single-direction media
- One bucket per call: frames of both sides go through `self.link(call.link)` (`relay/server.py:209`), the
  caller's link. Resolved by the two-leg design.
- One tier per call (`Call.tier`, `server.py:60`); only the caller may change it (`server.py:186`; pinned by
  `tests/test_relay_server.py:232-233`). Resolved by two legs.
- Stats per call, not per direction (`server.py:97-108`). With two legs on two links they become per direction.
- Edge reverse playback is tier 1 only (`edge/app.py:261-272`); the center never sends back. Gateway receiver
  is new (reusing the listener).
- Tier selection, metering and text channel exist only on the sending side of one caller
  (`app.py:205-207`, `:398-416`); the gateway needs one sender and one receiver per phone leg at the same time,
  i.e. two Mimi models (enc + dec) and Opus enc + dec per gateway per live call.

### 3.2 Peer "112" is a singleton
- Center connects as the fixed `PEER = "112"` on link `main` (`center/relay_client.py:18`, `:31`, hello at `:39`).
- Relay rejects a second peer with the same name (`server.py:115-116`, close 1008 `peer_in_use` at `:296-298`);
  `docs/demo.md` checklist item 5 depends on it.
- Callers always dial `112` (`edge/relay_client.py:47` default `to="112"`; loadgen `caller.py:350`);
  listener defaults to `--peer 112` (`listener.py:230`).
- Fix: destinations become peer names (`gw-a`, `gw-b`, `112`); uniqueness is still correct (one peer per
  gateway, many calls multiplexed by `call_id`). Only make the center's peer/link configurable if a second
  center is ever needed.

### 3.3 Browser microphone is the only audio source
- Contract section 2: browser <-> edge 24 kHz, 20 ms chunks; the only input path is `/ws/caller` binary frames
  (`edge/app.py:562-588`), produced by `web/caller/audio-worklet.js:5` (`PCM_RATE = 24000`).
- 24 kHz hard-coded: `codecs/audio.py:10`, `opus.py:12`, `neural.py:25`, `loadgen/caller.py:33`,
  `edge/meaning.py:51` and `:82` (via `audio.SAMPLE_RATE`), `stt.py:119` default.
- No streaming resampler exists (`audio.resample` is whole-clip FFT, `audio.py:28-37`).

### 3.4 Push-to-talk
- PCM is ignored unless PTT is held (`edge/app.py:290`); utterances end on PTT release (`:440-447`,
  `_finish_utterance` `:458-467`); `_flush` pads the last partial frame on release (`:316-323`).
- Measurement only exists while talking (demo note "Kaydırıcıyı konuşurken çekin", `docs/demo.md` Sahne 1),
  so the tier can only move while someone holds the button.
- Open issue #57 (long PTT) is the same problem; a streaming segmenter fixes both.
- Gateway: telephone audio is continuous full duplex; there is no button.

### 3.5 Location and key fields
- Correction to the brief: location is **not** taken from speech. It is a fixed point from
  `KADEM_CALLER_LAT/LON` (`edge/meaning.py:30-37`), sent in the intro on `call_accepted` (`app.py:251-252`)
  and in every utterance. Only **counts and hazards** come from speech (`meaning.py:50`,
  `codecs/fields.py:297`).
- For phone <-> phone these fields mean nothing and cost bytes (location 8 B, counts 4 B per packet). For the 112
  endpoint they are still needed; location must come from gateway config per extension (or PBX metadata), and
  merge (60 m, `merge.py:24`) only works with it.

### 3.6 Whisper runs "on the phone"
- Stated in contract 3 ("the caller's edge transcribes ... locally"), contract 7 ("each phone transcribes locally
  in parallel"), `.ai/decisions.md` "Yerel yazı her kademede", `.ai/plan.md` honesty note.
- New story: gateway A transcribes before the narrow link, on 8 kHz G.711 audio. Consequences: lower accuracy
  than the 24 kHz microphone (measure with the eval `--telephone` row); one Whisper per gateway serves every call
  through one lock (`meaning.py:68`), so concurrency is limited (fine for the live pair; the load generator keeps
  sending pre-computed transcripts).

### 3.7 Other assumptions worth noting
- **Echo / loop in tier 3:** gateway B plays Piper into phone 2; if phone 2 is on speaker, B's VAD transcribes
  the TTS and sends it back to A. Needs the echo gate (1.9 `segmenter.py`).
- **Real-time pacing:** the PBX leg needs a steady 20 ms output; today playback is either the browser worklet
  (`audio-worklet.js` playback buffer) or blocking `afplay`/`winsound` (`listener.py:96-103`). New playout
  buffer.
- **Mimi model sharing:** see 1.2; `edge/app.py:71-73` caches one model per process "each call gets its own
  streaming encoder", but the streaming state is in the model (`neural.py:98`), so concurrent streams on one
  model would corrupt each other. The center avoids it by one live call + `reset_streaming` (`live.py:49-54`).
- **Callee auto-accept:** the relay accepts on the callee's behalf (`server.py:176-181`); gateway B learns of
  the call only via `call_incoming` and must hang up the leg itself if its phone leg cannot be connected.
- **Personal data:** real caller numbers reach the gateway. Mask them in `caller.id`/`label`, logs and
  recordings; never commit them (AGENTS "No secrets, personal data").
- **Clocks:** `LinkMeter` subtracts the lowest delay to cancel clock offset (`measure.py:7-10`); the new relay
  window delay uses the relay clock only, so the dashboard's latency is absolute (queue + `latency_ms`).

## 4. Tests

### 4.1 Existing tests that need updating
If the plan keeps everything additive, **no existing test has to change**. Touch points:
- `tests/test_smoke.py:6` add `"gateway"` to the parametrized module list.
- `tests/test_relay_server.py`: `test_links_api_and_monitor` (`:160`) compares `GET /api/links` as an
  **exact dict** (`:162-168`), so `window`/`fits` must go only into `/api/stats` and `/ws/monitor` (it only
  checks single keys there, `:176-177`), never into `/api/links` or `LinkConfig.as_dict`. The
  `metrics` branch replaces the "unknown type" warning (`server.py:154-155`); `test_bad_messages_keep_the_call_up`
  (`:186`) should stay green.
- `tests/test_edge_relay.py:118` `test_builders_follow_contract` (and `:155`): if `call_request` gains optional
  fields, the default output must stay byte-identical; extend the test with the new kwargs.
- `tests/test_edge_relay.py:331` `test_utterance_fields_fill_every_section`: still valid if `sample_rate` defaults
  to 24 kHz; add an 8 kHz case.
- `tests/test_loadgen.py`: add `--to` parse/default test if the flag lands.
- `tests/test_center_relay.py:16`: unchanged unless the center's peer/link become configurable.

### 4.2 New pure-logic tests worth adding (all CI-safe, no models)
1. **Streaming resampler 8k <-> 24k** (`codecs/telephony.py`): exact output length over many chunk sizes; chunked
   output equals whole-signal output within tolerance (no seams); a 1 kHz tone keeps its frequency; 8k->24k->8k
   round trip SNR above a bound.
2. **G.711 mu-law / A-law** (if added): round trip error bound, known code points, silence maps to the right byte.
3. **Streaming segmenter**: silence -> no utterance; one utterance with hangover yields one segment; result
   independent of chunk size; max-length cut at a pause; short clicks under `MIN_SPEECH_S` dropped.
4. **Echo gate**: capture suppressed while playing and for the tail after; resumes after.
5. **Playout buffer**: in-order delivery by `seq`; reordering fixed; gap -> silence of the right length (reuse
   `listener.concealment` cases, `tests/test_listener.py:70-90`); underrun -> silence; depth bounded, late frames
   dropped; steady 20 ms output.
6. **AudioSocket framing**: build/parse of UUID, audio, hangup, error; partial reads across TCP chunks; oversized
   length rejected.
7. **Pairing state machine**: route lookup; A leg up -> A->B request with `pair`/`dir`/`dial`; B incoming -> phone
   leg + reverse request; either hangup tears down both; busy on Kadem off -> busy tone + hangup; Kadem on ->
   step-down; `live:false` sink; duplicate `pair` rejected.
8. **Capacity `fits`**: for a grid of `link_kbps`, `fits[t]` reservations succeed on a real `Link` and one more
   fails (property test against `Link.try_reserve`, `link.py:61`); tier-3 estimate uses measured rate when present.
9. **Relay window metrics** (injected clock, like `test_relay_link.py`): kbps over the window, loss %, delay p50,
   payload sizes, by-tier split, old frames age out.
10. **Relay metrics message**: stored per peer, present in `/api/stats` and monitor, removed on disconnect, bad
    shapes ignored.
11. **Gateway leg end-to-end with fakes** (`fakephone` + FakeRelay pattern from `tests/test_edge_relay.py:30-84`):
    a tone into fake phone A comes out of fake phone B in tier 1 (Opus is a base dependency, so CI can run it);
    tier 3 with a fake transcriber and a fake speaker produces an utterance packet and played PCM; both directions
    at once.

## 5. Work breakdown for tonight (9 issues)

Rules for all: new code under `src/kadem/gateway/` and new modules only; edge, center, loadgen behaviour unchanged;
relay and contract changes additive (new keys/fields only); `main` keeps running the old demo
(`snapshot-app-1800`, `docs/demo.md` Sahne 1-3). Full check (`ruff`, `pyright`, `pytest`) per PR.

| # | Title | Files | Done criterion | Depends on |
|---|---|---|---|---|
| G1 | `ortak` Contract v2: gateway, two-leg pairs, 8 kHz leg, window/fits, metrics message | `docs/contract.md` | Section 2 of this map applied (new sections 4.5 and 8 "Gateway"), open decisions 2.8 answered by owner/Salih, merged. | — |
| G2 | Telephony audio utilities and 8 kHz text channel | `src/kadem/codecs/telephony.py` (new), `src/kadem/edge/meaning.py` (`sample_rate` param, default 24 kHz), `tests/test_telephony.py` | Streaming resampler (and optional mu-law) with tests 4.2-1/2; `utterance_fields`/`TextChannel` accept 8 kHz; existing tests green. | — (G1 for names only) |
| G3 | Streaming segmenter and echo gate | `src/kadem/gateway/__init__.py`, `src/kadem/gateway/segmenter.py`, `tests/test_segmenter.py`, `tests/test_smoke.py` | Tests 4.2-3/4 pass; 8 kHz and 24 kHz both work. | — |
| G4 | Phone legs: AudioSocket server and fake WAV phone | `src/kadem/gateway/leg.py`, `audiosocket.py`, `fakephone.py`, `scripts/fake_phone.py`, `tests/test_audiosocket.py` | Framing tests 4.2-6; fake phone loops a WAV through a `PhoneLeg`; manual: one PBX call logs its UUID and ~50 audio frames/s. | G1 (ports) |
| G5 | PBX setup and runbook | `docs/gateway.md` (new), `docs/demo.md` (new "Sahne G" section, old scenes untouched) | Two extensions on the PBX; dialling ext A reaches gateway A's AudioSocket (via `ssh -R` if needed), ext B reaches B; steps and fallback (fake phone) written down; no addresses or secrets in the repo. Ops, owner decides PBX choice first. | G1 decision 2.8-1 |
| G6 | Gateway sender leg (encode direction) | `src/kadem/gateway/sender.py`, `src/kadem/edge/relay_client.py` (optional `call_request` fields), `tests/test_gateway_sender.py` | 8 kHz PCM -> 24 kHz -> Opus/Mimi frames, segmenter -> utterance packets, `LinkMeter` + `TierSelector` auto step-down/up, Kadem off = tier 1; FakeRelay test steps 1 -> 2 -> 3 on dropped acks (Mimi mocked like `test_edge_relay.py:442`). | G2, G3 |
| G7 | Gateway receiver leg (decode direction) | `src/kadem/gateway/playout.py`, `receiver.py`, `tests/test_playout.py`, `tests/test_gateway_receiver.py` | Playout tests 4.2-5; tier 1 frames decode to 8 kHz at steady 20 ms pacing; tier 2 via Mimi (manual check), tier 3 via Piper (fake speaker in test); echo gate fed while playing. Reuses `edge/listener.py` decode logic. | G2, G3 |
| G8 | Gateway process, pairing and relay metrics | `src/kadem/gateway/pairing.py`, `app.py`, `__main__.py`; `src/kadem/relay/metrics.py`, `capacity.py`, `server.py` (metrics branch + new stats keys); tests 4.2-7/8/9/10/11 | `python -m kadem.gateway --name a --peer-to b` with two fake phones on one machine: both directions audible in tier 1, tier 3 text both ways; hangup on either side ends both legs; `/api/stats` shows `window`, `fits`, `peers`; old relay tests green. May split into G8a (pairing + process) and G8b (relay metrics) if two agents are free. | G4, G6, G7 |
| G9 | Live dashboard (Opus, visual) | `web/relay/dashboard.html` (new), `src/kadem/relay/server.py` (`/dashboard` route), `tests/test_relay_server.py` (page served) | Two direction columns update 4x/s from `/ws/monitor`: link kbps slider per direction, tier lane, tx kbps vs link, payload bytes, delay p50, loss, calls that fit (tiers 1-3 vs G.711/G.729); readable on the projector; owner approves the look. Can start on mocked monitor JSON before G8 lands. | G8b (keys), G1 |

Optional if time is left: eval `--telephone` row (`src/kadem/eval/__main__.py`, `tests/test_eval.py`; depends on
G2) for honest 8 kHz WER numbers, and loadgen `--to` (`src/kadem/loadgen/__main__.py`, `caller.py`) to fill the
`a-b` link during the dashboard demo.

Critical path: G1 -> (G2, G3 in parallel) -> (G6, G7 in parallel) -> G8 -> demo. G4/G5 run alongside on the PBX
side; G9 runs alongside on mocked data. If the PBX is not ready by the rehearsal, the gateway demo runs with two
fake phones (G4) and the dashboard; if the gateway is not ready, the old app demo is still on `main`.
