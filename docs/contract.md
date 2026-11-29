# Kadem — interface contract (v2)

This file is the contract between the voice lane (caller side, relay) and the center lane (center, load generator).
Change it only through an issue labelled `ortak`; both lanes must agree before the change is merged.

v2 (#73) adds the **gateway** (section 8): two ordinary phones talk through a PBX, and a pair of Kadem gateways
carries the narrow link between them. v2 is additive only: every v1 process, message, field and format keeps its
name and meaning, and the v1 browser demo (edge, center, load generator) runs unchanged.

## 1. Processes and ports

| Process | Module | Runs on | Port | Role |
|---|---|---|---|---|
| Edge (caller app) | `kadem.edge` | Mac | 8700 | Browser UI, mic capture, tier encoders, measurement, tier selection |
| Relay (network simulator) | `kadem.relay` | Team server (Ubuntu), reached over an SSH tunnel; Mac as fallback | 8800 | Shared bottleneck link, admission, delay, loss, acks, control UI |
| Center | `kadem.center` | Windows | 8900 | v1 app demo only. Peer `112`: receives calls, decodes, merges reports, panels |
| Load generator | `kadem.loadgen` | Windows | — | 40 synthetic callers, Kadem off and on |
| Gateway | `kadem.gateway` | Mac / Windows (needs the model extras) | AudioSocket 9092, status 8600 (optional) | Phone leg ↔ tiers 1-3 over the relay, one per side (section 8) |
| PBX (external) | Asterisk with AudioSocket | Team server | SIP, small RTP range | Two extensions; hands each call's audio to its gateway |

Addresses come from environment variables: `KADEM_RELAY_URL` (default `ws://127.0.0.1:8800`),
`KADEM_CENTER_URL` (default `http://127.0.0.1:8900`). Nothing is hard-coded to an IP.
The relay listens on `127.0.0.1:8800` on the server; each laptop reaches it through `ssh -L 8800:127.0.0.1:8800`, so
`KADEM_RELAY_URL` keeps its default. Setup and fallback: `docs/server.md`.

The gateway reads `KADEM_GATEWAY_AUDIO_PORT` (AudioSocket TCP, default `9092`) and `KADEM_GATEWAY_PORT` (status
HTTP, default `8600`); a second gateway on the same machine uses `9093` / `8601`. Both listen on `127.0.0.1` only.
The PBX runs on the team server and the gateways on the laptops, so each laptop opens a reverse tunnel
(`ssh -R 9092:127.0.0.1:9092`) and the PBX reaches its gateway at the server's `127.0.0.1`. SIP and RTP on the
server are open to the PBX peer's address only (firewall allow list) and the extension passwords are strong.
Outbound calls start only from the server's Asterisk (`call.sh`, run by `root`), on extensions 201 (`gw-a`) and 202
(`gw-b`), and only to the two numbers in `/etc/kadem/kadem.env`; inbound calls are disabled and no call from the
PBX can start an outbound one. None of these addresses, numbers or passwords go into the repo.

## 2. Audio format

- Browser ↔ edge: PCM signed 16-bit little-endian, mono, **24 000 Hz**, 20 ms chunks (480 samples), WebSocket binary.
- Mimi works at 24 kHz natively. Whisper input is resampled to 16 kHz inside the edge.
- PBX ↔ gateway (**phone leg**, section 8): PCM signed 16-bit little-endian, mono, **8 000 Hz**, 20 ms chunks
  (160 samples = 320 bytes), Asterisk AudioSocket signed linear. Telephone band (about 300-3400 Hz), G.711 on the
  PBX side. The gateway resamples 8 kHz → 24 kHz before the tier-1/2 encoders, 8 kHz → 16 kHz for Whisper, and
  decoder or TTS output 24 kHz (or the TTS rate) → 8 kHz for the phone. Tier-1/2 frame payloads (section 3) stay
  24 kHz codecs; nothing on the relay changes.

## 3. Tiers

| Tier | Name | Codec | Target rate | Payload of one `frame` |
|---|---|---|---|---|
| 1 | Normal ses | Opus, 24 kHz mono, narrowband (0-4 kHz), 16 kbps while the link is wide (gateway, 8.4) / 6 kbps floor, 20 ms packets | 6 kbps (floor) | 3 Opus packets (60 ms), each prefixed by its length (u8) |
| 2 | Yapay zekâ codec'i | Mimi, 8 codebooks × 11 bit per 80 ms (16 optional in the gateway, off by default, 8.4) | 1.1 kbps (floor; 16 codebooks 2.2 kbps) | `u8 n_frames` + bit-packed codes of `n_frames` Mimi frames (default 4 = 320 ms), K codebooks each |
| 3 | Anlam modu | No audio: text + prosody + key fields only (section 5) | ~0.1-0.15 kbps | One `AnlamPacket` |

Tier-2 bit packing (`kadem.codecs.bitpack`): codes are written MSB first, frame by frame, and within a frame
codebook by codebook (8 × 11 bit, 4 frames = 45 bytes with the header; 16 × 11 bit, 89 bytes). `n_frames` 0 is
invalid. The codebook count K (8 to 32) is not signalled: the receiver reads it from the payload length,
`K = (len - 1) * 8 // (n_frames * 11)`, and a length that fits no K is invalid (#174). Each K has its own
lengths, so payloads of different K may follow each other in one stream, and a receiver that reads K this way
plays a sender of any K. Tier 2's **floor** is 8 codebooks, what admission reserves (4.2); the edge and the load
generator always send it.

Tier 1's **floor** is 6 kbps, what admission reserves (4.2). The gateway sends tier 1 at a **wide** rate,
16 kbps by default (8.4, #170), while the link carries it, and at the floor otherwise. Opus is locked to
narrowband at every rate (libopus max bandwidth NB, the phone band): unlocked, 12 kbps codes wideband and
16 kbps SWB/CELT, a band the phone leg does not have. The rate is not signalled: the Opus decoder reads it from
each packet, and the frame layout is the same. The edge and the load generator always send the floor.

**Text side channel.** With Kadem on, the caller's edge transcribes the clean microphone signal locally in
**every** tier and sends `intro`/`utterance` AnlamPackets (section 5) alongside the audio frames. The listener
hears the audio and reads the exact text, so names and addresses survive even when tier-2 audio blurs them.
Tier 3 simply stops the audio frames; the text packets continue. With Kadem off only tier-1 audio is sent.
In the gateway (section 8.4) the **sending gateway** plays the edge's role: it transcribes its phone leg before
the narrow link, with the same rules.

Bandwidth accounting everywhere counts **payload bytes only** (`len(payload)`), plus the relay's configurable
`overhead_bytes` per frame (default 0). The deck numbers are codec data rates; we say so on stage.
A gateway frame sealed under 8.4 counts its 16-byte tag as payload: `len(payload)` is the sealed length on the
wire, in the relay's accounting and in the gateways' own metrics alike.

## 4. Relay protocol

WebSocket `ws://<relay>/ws/peer`. All messages are JSON objects with a `type` field. Binary payloads are base64 in
`payload_b64`. Times are milliseconds since the Unix epoch (`int`).
The one exception (v2, #105) is the optional **binary frame** of 4.3: a peer that asks for it in `hello` may send
and receive `frame` messages as binary WebSocket messages. Every other message stays JSON.

### 4.1 Session
- peer → relay `{"type":"hello","peer":"mac","link":"main"}` — `peer` is unique; the center uses `"112"`.
  `link` selects a named link (section 4.4); the load generator uses `"kapali"` and `"acik"`.
- relay → peer `{"type":"welcome","peer":"mac","link":"main"}`
- A second `hello` with a peer name that is still connected is closed with WebSocket code 1008 `peer_in_use`;
  the peer reconnects after a short back-off (the relay may not have noticed the old socket yet).
- Optional `"binary":true` in `hello` (v2, used by the gateways) asks for binary frames (4.3); a relay that supports
  them answers with `"binary":true` in `welcome`. Without it in `welcome` the peer sends JSON frames only.

### 4.2 Calls
- caller → relay `{"type":"call_request","call_id":"mac-1","to":"112","tier":1,"kadem":true,"live":true,"caller":{"id":"mac","label":"Canlı arayan"}}`
  - `live:true` marks the stage call; the center plays it. Synthetic calls send `live:false`.
- relay → caller `{"type":"call_accepted","call_id":"mac-1","tier":1}` or `{"type":"call_busy","call_id":"mac-1","tier":1,"reason":"no_capacity"}`
- relay → callee `{"type":"call_incoming", ...same fields as call_request..., "link":"main", "t_ms":...}` (only after
  acceptance); `link` is the caller's link from its `hello`.
- relay → callee `{"type":"call_busy_notice","call_id":"mac-1","link":"kapali","reason":"no_capacity","t_ms":...}` when a
  call to a connected callee is not accepted (same `reason` as the caller's `call_busy`), so the center can count busy
  calls per link.
- `reason` in `call_busy` / `tier_busy` / `call_busy_notice` is one of `no_capacity` (admission said no), `callee_offline`,
  `call_id_in_use`, `bad_tier`, `no_call`. Only `no_capacity` means "line busy"; the others are hard failures.
- caller → relay `{"type":"tier_change","call_id":"mac-1","tier":2}` → relay answers `tier_accepted` or `tier_busy` (same shape as above); callee receives `tier_changed`.
- **Step down drops the old tier's queued audio** (#163). When the relay accepts a `tier_change` to a higher tier
  number (1 → 2, 2 → 3, 1 → 3), it takes out of the link queue every `audio` frame of that call with a lower `tier`
  than the new one that has not started on the wire yet, so the new tier's first frames do not wait behind audio the
  sender has already left. Text frames (`intro`, `utterance`) are never dropped, whatever their `tier`. Frames behind
  the dropped ones (any call on the link) leave earlier; FIFO order is kept. Each dropped frame is acked at once with
  `delivered:false` (`t_deliver_ms` = the drop time) and counted in `dropped_stale`, not `dropped` (4.4); the callee
  sees a `seq` gap and fills it like a loss. Frames that reach the relay after the acceptance are queued as usual.
  A step up (to a lower tier number) leaves the queue as it is.
- either side → relay `{"type":"hangup","call_id":"mac-1"}` → the other side receives `hangup`.
- Optional `call_request` fields used by the gateway (section 8.3): `pair`, `dir`, `dial`. The relay
  forwards them unchanged in `call_incoming` and never interprets them; peers that do not know them ignore them.
- `leg` (v2, binary frames, 4.3): when the caller said `"binary":true` in `hello`, the relay gives the accepted call a
  short id `leg` (int 1-255, unique among the relay's current calls) in `call_accepted`, and in `call_incoming` when
  the callee said `"binary":true` too. The id is freed when the call ends. With all 255 in use the call gets no
  `leg` and its frames stay JSON.

**Admission.** Tier 1 reserves 6 kbps (its floor rate, section 3, also while a gateway sends it at its wide
rate, 16 kbps by default: the extra is unreserved, and the sender's measurement steps back to the floor when the link cannot carry
it), tier 2 reserves 1.1 kbps of the link (its 8-codebook floor, also while a gateway sends 16, 8.4). A call
or tier change is accepted only
if the sum of reservations stays ≤ 90 % of `link_kbps`; otherwise `busy`. Tier 3 reserves nothing: its packets are
queued best-effort like SMS. With `kadem:false` a caller only ever asks for tier 1 (today's behaviour).
When `link_kbps` is lowered under existing reservations, calls stay up but frames queue and drop — that is
what the edge's measurement must detect.

### 4.3 Frames and acks
- caller → relay `{"type":"frame","call_id":"mac-1","seq":17,"tier":3,"kind":"utterance","t_send_ms":...,"payload_b64":"..."}`
  - `kind`: `"audio"` (tier 1/2), `"intro"` or `"utterance"` (any tier with Kadem on, section 5).
  - Text frames (`intro`, `utterance`) never reserve capacity in any tier; they are queued best-effort.
- relay → callee the same object plus `"t_recv_ms"`.
- relay → caller `{"type":"ack","call_id":"mac-1","seq":17,"delivered":true,"t_deliver_ms":...}`
  (`delivered:false` when dropped by loss, queue overflow or a step down (4.2); `t_deliver_ms` is then the drop time).
  The edge computes goodput, loss and delay from acks; this is the only measurement input.
  Acks are one-way: there is no simulated return path, so the delay is `t_deliver_ms - t_send_ms`
  (queue wait included), not a round trip. A frame with no ack after a timeout counts as lost.
  Receivers order frames by `seq`.

**Binary frame** (v2, #105; `kadem.gateway.frames` owns `encode()`/`decode()`). The same `frame` as one binary
WebSocket message, big-endian, 9 bytes of header then the raw payload (no base64):

| Offset | Size | Field | Notes |
|---|---|---|---|
| 0 | 1 | `version` | 1 (anything else is dropped) |
| 1 | 1 | `leg` | the call's short id from `call_accepted` / `call_incoming` (4.2) |
| 2 | 2 | `seq` | u16, the low 16 bits of `seq` |
| 4 | 1 | `tier`, `kind` | low nibble `tier` (1-3), high nibble `kind`: 0 `audio`, 1 `intro`, 2 `utterance` |
| 5 | 4 | `t_send_ms` | u32, the low 32 bits of `t_send_ms` |
| 9 | rest | `payload` | the payload bytes of section 3 / 5 |

- A peer sends binary frames only for a call that has a `leg`, and only after its `welcome` said `"binary":true`.
  JSON frames stay valid on every call, so a peer may mix them.
- Truncated fields are restored to the value nearest a reference: `seq` to the last `seq` of that call (the relay
  per sender, the receiver per leg), `t_send_ms` to the reader's own clock. `seq` therefore wraps safely as long
  as reordering stays under 32 768 frames, and `t_send_ms` as long as the clocks differ by less than 24 days.
- The relay handles a binary frame exactly like the JSON one: same link, admission, queue, loss, `window`, `calls`
  and per-call figures. Bandwidth accounting (section 3) is unchanged: payload bytes (`len(payload)`, header not
  counted) plus `overhead_bytes`.
- The ack stays JSON, with the full `seq`. Delivery: a callee that said `"binary":true` gets the binary message
  unchanged (no `t_recv_ms`); any other callee gets the JSON `frame` the relay rebuilds from it (with `t_recv_ms`).
  A JSON frame is forwarded as JSON to every callee.

### 4.4 Link model and control
Each named link is one shared bottleneck toward the callee: token bucket of `link_kbps`, FIFO queue,
frames that would wait longer than `queue_ms_max` are dropped, then random loss `loss_pct`, then fixed `latency_ms`.
The one exception to plain FIFO is the step-down drop of 4.2, which takes waiting frames out but never reorders.
Defaults for a link nobody configured: `link_kbps` 64, `latency_ms` 20 (the stage value, #155; was 80),
`loss_pct` 0, `queue_ms_max` 1500, `overhead_bytes` 0.

- `GET /api/links` → `{"main":{"link_kbps":64,"latency_ms":20,"loss_pct":0,"queue_ms_max":1500,"overhead_bytes":0}, ...}`
- `PUT /api/links/{name}` with any subset of those fields → updated link. Unknown links are created with defaults.
- `GET /api/stats` → `{"t_ms", "links": {name: {...link config, "reserved_kbps", "queued_bytes",
  "calls": {call_id: {"tier", "caller", "callee", "bytes_sent", "delivered", "dropped", "dropped_stale"}}}}}`.
  `bytes_sent` is payload + `overhead_bytes`; `delivered` and `dropped` are frame counts; `dropped_stale` (#163)
  counts the old-tier audio frames dropped on a step down (4.2), kept apart because it is not link loss.
- `WS /ws/monitor` → the same stats pushed 4 times per second (relay control page and edge graph use it).

**v2 additions to `/api/stats` and `/ws/monitor`** (new keys only; every v1 key unchanged):
- `links.<name>.window`: what the link actually carried over the last `window_ms` (default 2000, relay clock):
  `{"window_ms", "tx_kbps", "frames", "delivered", "dropped", "dropped_stale", "loss_pct", "delay_ms_p50", "payload_bytes_avg",
  "payload_bytes_last", "by_tier": {"1": {...same keys...}, "2": {...}, "3": {...}}}`.
  - `tx_kbps` = wire bytes (payload + `overhead_bytes`) of the frames delivered in the window × 8 / `window_ms`.
  - `frames` = frames that arrived at the relay in the window; `delivered` and `dropped` are their outcomes;
    `loss_pct` = dropped / (delivered + dropped) × 100 (0 when both are 0). Frames still queued at the end of the
    window have no outcome yet, so `delivered + dropped` can be less than `frames`. `dropped_stale` (#163) counts
    the step-down drops of 4.2 in the window; they are outcomes too, but neither `dropped` nor part of `loss_pct`.
  - `delay_ms_p50` = median of (deliver time − arrival at the relay) over delivered frames: queue wait plus
    `latency_ms`; `null` when nothing was delivered.
  - `payload_bytes_avg` / `payload_bytes_last`: `len(payload)` of the frames in the window (no overhead).
  - `by_tier` splits the same figures by the frame's `tier`; a tier with no frames in the window is absent.
    Text frames (`intro`, `utterance`) count under the tier their frame carries.
- `links.<name>.fits`: how many calls of each kind fit in this link's `link_kbps`:
  `{"1": ⌊0.9 × link_kbps / 6⌋, "2": ⌊0.9 × link_kbps / 1.1⌋, "3": ⌊link_kbps / tier3_kbps⌋,
  "g711": ⌊link_kbps / 64⌋, "amr": ⌊link_kbps / 12.2⌋, "g729": ⌊link_kbps / 8⌋, "tier3_kbps": 0.11}`.
  - Tiers 1 and 2 follow admission (4.2): `fits["1"]` tier-1 calls are accepted on an empty link and one more is
    refused. The legacy codecs (G.711 64 kbps, AMR-NB 12.2 kbps, G.729 8 kbps) are plain codec rates.
  - Tier 3 reserves nothing, so `fits["3"]` is an **estimate**: `tier3_kbps` is the measured average rate of the
    tier-3 calls on this link once at least 10 s of tier-3 call time in total has accumulated on it, before that
    the default 0.11 kbps (the eval table's 138 bytes per 10 s utterance). Payload only, like every number here.
  - Optional `fits_now`: the same keys for the capacity left after current reservations.
- `peers`: `{"<peer>": <last metrics message of that peer, section 4.5>}`, only for peers that sent one.

### 4.5 Metrics (peer → relay → monitor)
A peer may publish its own view of its calls so the dashboard can show what the relay cannot see (tier choice,
verdict, codec readiness, playout). The gateway sends it 4 times a second:
```
{"type":"metrics","t_ms":...,"legs":[{"call_id","pair","dir","role":"tx"|"rx","tier","auto":bool,"kadem":bool,
  "verdict":"good"|"ok"|"bad"|"unknown","codec_ready":{"2":bool,"tts":bool},
  "tx_kbps","tx_frames","tx_bytes","payload_bytes_last","delay_ms","loss_pct",
  "rx_frames","rx_lost","concealed_ms","playout_ms","stt_queue"}]}
```
- `role:"tx"` is a leg this peer encodes (its outbound call): `tx_*`, `payload_bytes_last`, `delay_ms` and
  `loss_pct` come from its ack measurement (4.3), `verdict` from its tier selection. `role:"rx"` is a leg it
  decodes: `rx_frames`, `rx_lost` (gaps in `seq`), `concealed_ms` (silence inserted for gaps), `playout_ms`
  (current playout buffer depth). A field that does not apply to the role may be absent or `null`.
- The relay keeps only the last `metrics` message per peer, drops it when the peer disconnects, and shows it under
  `peers` (4.4). It does not interpret, validate beyond "JSON object with a `legs` list", or forward it to other
  peers. Metrics travel outside the simulated link: they use no capacity and never appear in `links`.
- Unknown keys are ignored by every reader, so either side can add keys without a contract change.
- The dashboard pairs `peers.gw-a.legs[dir="a-b"]` with `links.a-b` for the A→B column, and
  `peers.gw-b.legs[dir="b-a"]` with `links.b-a` for B→A.

## 5. AnlamPacket (tier 3 payload)

Binary, big-endian. Key fields come first so that location, people and injuries travel before text.

| Offset | Size | Field | Notes |
|---|---|---|---|
| 0 | 1 | `version` | 1 |
| 1 | 1 | `flags` | bit0 has_location, bit1 has_counts, bit2 has_prosody, bit3 has_text |
| 2 | 4 | `lat_e5` | int32, degrees × 100 000 (if has_location) |
| 6 | 4 | `lon_e5` | int32 (if has_location) |
| +0 | 1 | `people` | 0-254, 255 = unknown (if has_counts) |
| +1 | 1 | `injured` | same |
| +2 | 1 | `trapped` | under debris, same |
| +3 | 1 | `hazards` | bitmask: 1 fire, 2 gas, 4 water, 8 electricity, 16 ongoing collapse |
| +0 | 1 | `rate` | syllables per second × 10 (if has_prosody) |
| +1 | 1 | `pitch` | mean pitch, semitones above 40 Hz |
| +2 | 1 | `energy` | 0-255 |
| +3 | 1 | `n_words` | words in text = number of emphasis bits |
| +4 | ⌈n_words/8⌉ | `emphasis` | one bit per word, 1 = stressed, MSB first (word 0 = bit 7 of the first byte) |
| +0 | 1 | `text_codec` | 0 = UTF-8, 1 = raw deflate with the v1 Turkish preset dictionary (if has_text) |
| +1 | rest | `text` | |

Absent sections are skipped (offsets shift). `kadem.codecs.anlam` owns `encode()`/`decode()` and the round-trip tests;
everyone else imports it, nobody re-implements the layout.

- **Counts are lower bounds.** A count with no number ("mahsur kalanlar var") is at least 1; a field the caller
  never mentions is 255; "yaralı yok" is 0. `people` is the largest count the caller gave (not a sum, so nobody is
  counted twice) and at least `injured` and `trapped`.
- The `text_codec` 1 preset dictionary is frozen as v1; a new dictionary gets a new codec number.

- **intro** packet: sent the moment a Kadem call is accepted (any tier), location + counts only (no text).
  This is the "ilk bilgi" the center measures.
- **utterance** packet: one per spoken utterance (VAD-cut), all sections, in every tier while Kadem is on.
- Whisper only ever sees VAD-cut speech: on leading silence it invents text ("Altyazı M.K."); outputs that
  start with "Altyazı" are dropped.
- Target: a 10 s utterance ≤ 200 bytes.

## 6. Center

### 6.1 Report and incident
```
Report:   call_id, caller_id, link, kadem, live, tier, t_call_ms, t_first_info_ms,
          lat, lon, people, injured, trapped, hazards, text, received_ms
Incident: id, lat, lon, report_ids, people, injured, trapped, hazards, priority, updated_ms
```
- **First info** (`t_first_info_ms`): Kadem on → delivery time of the intro packet. Kadem off → delivery time of the
  last audio frame of the caller's first utterance (the operator only knows the address once it was heard).
- **Reached**: Kadem on → intro packet delivered. Kadem off → call accepted and ≥ 3 s of audio delivered.
- If the intro packet is lost, the first delivered utterance counts as first info.
- **Merge**: reports within 60 m and 10 min of each other join one incident (text similarity as tie-breaker).
- **Priority**: derived from trapped, injured, hazards and report count; the formula lives in `kadem.center.priority`
  with tests. The operator decides; the panel only sorts.
- **Panel sides** (`kadem.center.view`): link `kapali` is the Kadem off side, `acik` the Kadem on side; a call on any
  other link (the live stage call on `main`) goes by its `kadem` flag. Incidents are merged per side, from reached
  reports only.
- **Callers** are counted by `call_id` without its trailing `-<n>` (`lg-kapali-c01-3` → `lg-kapali-c01`), because a
  redial or a tier step-down uses a new `call_id`.
- **Busy vs. step-down.** The relay sends `call_busy_notice` for every refused attempt (4.2), including a Kadem-on
  caller's tier 1 → 2 → 3 step-downs. Only `no_capacity` counts. On the Kadem on side, notices of a caller who is then
  accepted count as `fallbacks` (the caller never heard "busy"), not as `busy_signals`. On the Kadem off side every
  notice is a `busy_signal` (the caller heard busy and redialled). `busy` = callers with no accepted call yet.
- **The live call** is left out of the side counters (it is not one of the synthetic callers) and only shows as
  `live`; it still joins the incidents.
- Side `first_info_ms` is measured from the caller's **first dial** (busy notices included); `links.*.first_info_*`
  keeps measuring from the accepted call (`t_call_ms`).

### 6.2 HTTP / WebSocket
- `GET /panel` comparison panel (Kadem off | Kadem on, counters, map); `GET /live` live call view (text + audio).
- `GET /api/state` → `{"links":{"kapali":{...counters...},"acik":{...}},"sides":{"off":{...},"on":{...}},`
  `"incidents":[...],"reports":[...],"relay":{"connected":true},"version":17}`
  - `links.<name>` (unchanged): `calls`, `reached`, `busy` (count of `no_capacity` notices on that link),
    `first_info_ms` (sorted list), `first_info_median_ms`.
  - `sides.off` / `sides.on` (panel halves, rules in 6.1):

    | Field | Type | Meaning |
    |---|---|---|
    | `callers` | int | distinct callers seen (accepted calls and busy notices), live call excluded |
    | `calls` | int | accepted calls (reports), live call excluded |
    | `reached` | int | distinct callers whose call counts as reached |
    | `busy` | int | callers with busy notices and no accepted call (redialling or gave up) |
    | `busy_signals` | int | busy notices the callers heard |
    | `fallbacks` | int | Kadem on only: notices of callers who were then accepted on a lower tier |
    | `first_info_ms` | int[] | first info minus the caller's first dial, sorted |
    | `first_info_median_ms` | float \| null | median of `first_info_ms` |
    | `live` | int | live calls on this side |

  - `incidents[]`: the 6.1 `Incident` fields (`id`, `lat`, `lon`, `report_ids`, `people`, `injured`, `trapped`,
    `hazards`, `priority`, `updated_ms`) unchanged in meaning, plus `reports` (int, report count) and `first_ms`
    (earliest `t_call_ms`) from `kadem.center.merge`, plus:

    | Field | Type | Meaning |
    |---|---|---|
    | `id` | str | `<side>-<call_id of the first report>`, e.g. `on-lg-acik-c04-1`; stays put when the order changes |
    | `side` | `"off"` \| `"on"` | panel half |
    | `priority_parts` | object | `trapped`, `injured`, `hazards`, `reports`: the points that sum to `priority` |
    | `live` | bool | a `live:true` report is in this incident |
    | `labels` | str[] | caller labels of the reports |
    | `tiers` | int[] | tiers the reports were on, sorted |
    | `text` | str | text of the earliest report that has text, cut at 160 characters |
    | `summary` | str | 1-2 sentences on the incident plus one sentence (`Öncelik ...`) on why it has its priority |
    | `summary_source` | `"template"` \| `"claude"` | who wrote `summary` |

    `summary` (`kadem.center.summary`) is always present: a rule-based template from the fields above, replaced
    by a Claude summary of the same data and the report texts once one has arrived (`ANTHROPIC_API_KEY` set).
    Claude runs in the background, never delays the state, and does not change priority, merging or order; on
    any failure the template stays.

    Sorted by side (`off`, then `on`), then `priority` descending, then `first_ms`.
  - `reports[]`, `relay`, `version` unchanged. All existing fields keep their name, type and meaning; the
    additions above are new keys only.

  Example (one Kadem on incident, counters shortened):
  ```json
  {"sides": {"on": {"callers": 40, "calls": 40, "reached": 40, "busy": 0, "busy_signals": 0,
                    "fallbacks": 64, "first_info_median_ms": 228.0, "live": 0}},
   "incidents": [{"id": "on-lg-acik-c04-1", "side": "on", "lat": 40.97653, "lon": 28.72371,
                  "report_ids": ["lg-acik-c04-1", "lg-acik-c17-3", "lg-acik-c26-3"], "reports": 3,
                  "people": 4, "injured": null, "trapped": 4, "hazards": 0, "priority": 132.0,
                  "priority_parts": {"trapped": 120.0, "injured": 0.0, "hazards": 0.0, "reports": 12.0},
                  "live": false, "labels": ["Arayan 04", "Arayan 17", "Arayan 26"], "tiers": [1, 3],
                  "text": "Denizköşkler Ilgaz Çıkmazı, üç numaralı bina yıkıldı, ..."}]}
  ```
- `WS /ws/panel` pushes state changes; `WS /ws/live` pushes the live call's decoded PCM (same format as section 2) and text.
- `POST /api/reset` clears runs (used between rehearsals).

## 7. Load generator

Scenario file `data/scenario/callers.json`:
```
[{"id":"c01","label":"...","lat":40.99,"lon":28.72,"text":"...","audio":"recordings/scenario/c01.wav","incident":"bina-3"}]
```
- 40 callers, about 6 true incidents, real coordinates in one Istanbul neighbourhood, Turkish text, 24 kHz mono WAV.
- `uv run python -m kadem.loadgen --link kapali --kadem off` and `--link acik --kadem on`, both runnable at once.
- Kadem off: request tier 1; on `busy` redial every 5 s (max 6 tries), counting each busy.
- Kadem on: try tier 1, then 2, then 3. In whichever tier is accepted, send intro, then the utterance packet
  built from the pre-computed transcript (we say on stage that each phone transcribes locally in parallel);
  in tiers 1 and 2 the audio is streamed as well.
- `expected incident` is ground truth for checking the merge, never sent over the wire.
- v2, optional: `--to <peer>` (default `112`). With `--to gw-b --link a-b` the synthetic callers load the gateway's
  A→B link; they send `live:false`, so gateway B counts and sinks them (8.3).

## 8. Gateway

A gateway sits between a PBX and the relay. It takes a phone call's 8 kHz audio (the **phone leg**), runs the
tiers of section 3 on it toward the far gateway, and plays what the far gateway sends back into the same phone
leg. Two gateways (A and B) form a pair; the relay between them is the narrow link. No app runs on the phones.

### 8.1 Peers and links
- Relay peer name `gw-<name>` (`gw-a`, `gw-b`). The `hello` `link` is the gateway's **outbound direction**:
  `gw-a` says `"link":"a-b"`, `gw-b` says `"link":"b-a"`. Links are created with defaults on first use (4.4) and
  set per direction from the relay control page.
- Each direction is therefore its own bottleneck with its own admission, tier, `tier_change` and acks: the
  relay's v1 call model is unchanged.
- Gateways say `"binary":true` in `hello` and send their frames as binary frames (4.3) once the call has a `leg`.

### 8.2 Phone leg (Asterisk AudioSocket)
- Asterisk's dialplan sends each call on a gateway extension to `AudioSocket(<uuid>,127.0.0.1:<port>)`; the
  gateway is the TCP server. A message is `type` (u8), `length` (u16 big-endian), `payload`:
  `0x01` call UUID (16 bytes, first message), `0x10` audio (signed linear 8 kHz, section 2), `0x00` hangup,
  `0xff` error. Other types are ignored. Audio flows both ways in 20 ms messages; when the gateway has nothing to
  play it writes silence (or soft comfort noise, 8.4) so the PBX timing stays steady.
- A fake phone (WAV in, WAV out) implements the same leg for tests and as the PBX-less fallback demo.
- To be checked against the Asterisk version we run; differences are fixed in this section first.

### 8.3 Pairs: a bidirectional call is two legs
- A **pair** is one phone conversation. It is two one-way relay calls (**legs**), each placed by the gateway that
  encodes it: `gw-a` places the `a-b` leg, `gw-b` places the `b-a` leg.
- `call_request` optional fields (4.2): `pair` (str, the pair id, e.g. `a-153402-7f3c9a1e`: gateway name, local time, random suffix), `dir` (`"a-b"` | `"b-a"`,
  equal to the sender's link), `dial` (str, the target extension at the far
  gateway; first leg only). Leg `call_id` = `<pair>-<dir>` (e.g. `a-153402-7f3c9a1e-a-b`). A step-down re-request after
  `call_busy` keeps the `call_id`, like the edge.
- **Dial-out** (the server's Asterisk calls both phones, the gateways pair them; `docs/gateway.md` section 7).
  Asterisk calls phone A first; when A answers, its leg goes to gateway A (`call`). Then Asterisk calls phone B;
  when B answers, its leg goes to gateway B (`meet`). Each gateway has a route per local extension:
  - `call` (gateway A, extension A): when phone 1's leg reaches it, A sends `call_request`
    (`to:"gw-b"`, `pair`, `dir:"a-b"`, `dial:<extension B>`).
  - `meet` (gateway B, extension B): phone 2's leg arrives and waits (B plays a soft ringback). On `call_incoming` with
    `dial` = that extension, B joins the waiting phone leg to the pair and sends the reverse `call_request`
    (`to:"gw-a"`, same `pair`, `dir:"b-a"`, same `kadem` and `live`, no `dial`).
  - Either order works: B keeps a waiting phone leg for up to 60 s and an incoming leg with no phone for up to
    30 s, then hangs that side up. Audio on an incoming leg with no phone yet is dropped.
  - A second incoming leg for a `pair` that is already up, or for an extension that is already paired, gets
    `hangup`.
- **Hangup.** A phone hanging up, or a `hangup` on either leg, makes each gateway hang up its own outbound leg and
  its phone leg. A gateway never keeps one direction of a pair alive alone.
- **Busy.** Kadem on: step down 1 → 2 → 3 (tier 3 always fits). Kadem off: the gateway plays a busy tone into its
  phone leg, hangs it up and sends `hangup` on the pair's other leg if there is one.
- `live:true` marks the stage pair. A leg with `live:false` or without `pair` (load generator) is counted and
  sunk by the receiving gateway, never rung through to a phone.
- Admission (4.2) is unchanged and per direction, because each leg reserves on its sender's link.
- A gateway never sends a phone number to the relay or to its logs; where an id is needed it uses only a masked id
  (for example the last two digits).

### 8.4 Media and text in a pair
- **Tier 1 sends audio all the time, tier 2 only while the caller speaks** (owner decision K3, changed for tier 1
  in #176): in tier 1 every 20 ms of the phone leg leaves as audio, silence included, like a plain call, so the far
  side never hears the line switch on and off. In tier 2 a streaming VAD on the phone leg (minimum speech,
  hangover, maximum length; for example 0.3 s / 0.7 s / 8 s, with a short pre-roll so the first syllable is kept)
  gates the `audio` frames: in silence no frames are sent and the receiving gateway plays soft comfort noise so
  the line does not sound dead. Gating starts on a step down from tier 1 to 2 and ends on a step up from 2 to 1.
  The same VAD cuts the text utterances in every tier, so the `utterance` packets do not change.
- Measurement and tier selection (4.3) only use acks of frames that were sent: a tier step down only follows
  the ack measurement of sent frames. Tier 1 is measured on its steady acks. In tier 2 silence (no acks) the
  selector tries the next tier up with `tier_change` after `up_hold_ms`, and climbs only if the relay accepts it
  (admission, 4.2); on `tier_busy` it stays where it is.
- **Tier-1 rate** (#155, #170): with Kadem on, the sending gateway starts a call's tier 1 at its wide rate,
  16 kbps by default (`--opus-wide-kbps` or `KADEM_OPUS_WIDE_KBPS`: 12 for a comparison, 6 or less turns it
  off and tier 1 stays at the floor; owner decision, #170). The ladder is
  tier 1 wide → tier 1 floor (6 kbps) → tier 2 → tier 3: the first bad measurement in tier 1 narrows to the floor,
  only the next one asks for tier 2. A sharp drop skips the floor: once a queue has started and the link delivers
  less than 55 % of the wide rate (send span over delivery span of the newest 8 acked frames, relay clock for
  delivery; the newest delivery 100 ms late), the floor would not fit either, so the sender asks for tier 2 at
  once. While the floor drains the queue a narrowing left (it delivers at least 90 % of what is sent), it does not
  step down. Up from the floor it widens after its own hold (20 s, ×4 after each widening that failed, reset only
  by one that held), and an unproven widening ends as soon as a queue starts under it (the newest deliveries
  100 ms late), without waiting to settle. Silence is no proof (#184): tier 1's silent frames (~3 kbps) cross a
  link narrower than the floor without a queue, so the floor widens only on a good measurement while it carries
  speech (goodput ≥ 5 kbps) and once the calm since the last change has held 4 s of such measurements, and a
  widening counts as held only after 4 s of them at the wide rate too. A call that climbs back from tier 2 lands on the floor first. Rate
  steps send no relay message (the floor is what admission reserved). The sender keeps a floor encoder warm next
  to the wide one in tier 1 (both fed the same audio), so a **narrowing takes effect at the next frame, also
  inside speech**: the far decoder goes on from the floor stream without a seam, and a widening that queues does
  not fill the relay's queue while it waits for a pause (owner decision A, #170). A **widening** still takes
  effect only between two utterances (VAD silence; tier 1 keeps sending there, #176). The measurement starts over when the new rate starts. Kadem
  off stays at the floor with one encoder. The gateway's `tx` metrics (4.5) add `opus_kbps` (the current tier-1 rate, `null` outside tier 1).
- **Tier-2 codebooks** (#174, #187, owner decision 29 Nov; default 16, 8 optional): by default the step is on:
  with Kadem on, the sending gateway sends tier 2 at 16 Mimi codebooks (2.2 kbps; 2.6 sealed) while the link
  carries them and at the 8-codebook floor (1.1 kbps) otherwise. `--mimi-wide-k 8` or `KADEM_MIMI_WIDE_K=8`
  turns it off: tier 2 then goes at 8 codebooks only, and tier selection is as without this step; messages and
  fields are the same either way. With the step on, the following holds. The gateway's Mimi models compute 16
  codebooks; the first 8 of them are the 8-codebook codes, so a step is only how many go in a payload: a
  **narrowing takes effect at the next payload, also inside speech**, and a widening at the next pause between
  utterances. The ladder in tier 2 is the tier-1 one (8.4 above): a bad measurement at 16 narrows to 8, only
  the next one asks for tier 3; a sharp drop (a queue under which the link delivers less than 55 % of the
  16-codebook rate, by `carry` or by the delivery rate of the newest 2-4 deliveries, or, before any delivery
  shows the queue, by the acks it holds back: the oldest frame in flight and the frames acked ahead of it, over
  its age less the call's fastest ack) asks for tier 3 at once; the floor widens after its own hold (20 s, ×4
  after each failed widening, reset by one that held; a refused up-step to tier 1 does not reset it), and a
  widening still on probation goes back to 8 as soon as a queue starts under it and the link delivers less than
  95 % of the 16-codebook rate, or two 16-codebook payloads that queued behind each other show the link under
  that rate. While the floor drains the queue a narrowing left it does not step down for 6 s at most, and only
  while nothing is lost. A step down from tier 1 starts at 16 only if tier 1's last measurement showed the link
  delivering at least 1.15 times the 16-codebook rate, measured on the newest 2-4 deliveries that each queued
  behind the one before (right after a sharp drop, deliveries still spaced by the send rate from before it
  would overstate the link), else at 8; a climb from tier 3 and a dial redone in tier 2 start at 8. A queue is measured from the
  lowest delay of the frames since the last step, so a big frame's own time on a narrow link (89 bytes take
  240 ms at 3 kbps) is not one. Steps send no relay message, and the step down to tier 3 is measured at the
  floor like any other. The gateway's `tx` metrics add `mimi_k` (the current codebook count, `null` outside
  tier 2).
- **Text side channel** (section 3): with Kadem on, the sending gateway transcribes its phone leg (8 kHz,
  resampled to 16 kHz) and sends one `utterance` AnlamPacket per VAD-cut utterance in every tier, alongside the
  audio. The same VAD cuts both. Tier 3 sends no audio frames, only the utterance packets.
- The utterance packet carries prosody and text only (`has_location` and `has_counts`
  clear) and no `intro` is sent. The AnlamPacket layout (section 5) is unchanged.
- An `utterance` frame's `tier` is the tier that utterance's audio went in (#151): 1 or 2 when all of its audio
  left as `audio` frames, 3 when any part of it did not (spoken in tier 3, or cut by a step down to 3). It may
  therefore differ from the call's tier at the moment the text is sent (Whisper finishes after the change).
  A tier change to or from tier 3 while someone speaks also cuts the utterance there, so each part carries one
  tier: no part is both heard and read, none is lost (a part too short to transcribe stays with the rest).
- **Receiving gateway**: tier 1 → Opus decode, tier 2 → Mimi decode, both resampled to 8 kHz into a playout
  buffer ordered by `seq` (gaps filled with silence, depth bounded, 20 ms pacing). Tier 3 → Piper reads each
  utterance into the phone leg, paced by its prosody.
- **Echo gate**: while a gateway plays TTS into a phone leg (and for a short tail after), it does not cut or
  transcribe utterances from that leg, so the far side's text is not sent back. **Turn-taking** (#201): a tier-3
  utterance that has not started playing waits while the near phone is inside an utterance (at most 8 s), so the
  echo gate does not silence the near speaker; TTS that has started is not stopped.
- **Seal** (G11, #113): with `KADEM_GATEWAY_KEY` (32 bytes as 64 hex characters, never in the repo or a log) set
  on both gateways, every frame payload of a pair is sealed with ChaCha20-Poly1305 by the sending gateway and
  opened by the receiving one (`kadem.gateway.seal`). The pair key is HKDF-SHA256 of the master key with info
  `kadem-gateway-seal-v1|<pair>`; the 12-byte nonce is the direction byte (`a-b` = 1, `b-a` = 2), three zero
  bytes and the full `seq` as u64 big-endian, and is not sent; the associated data is `<call_id>|<tier>|<kind>`.
  A sealed payload is the plaintext plus a 16-byte tag (section 3). A frame that does not open is dropped and
  played like a lost one. Without the key a gateway sends and expects plain payloads and warns once at start;
  both gateways must agree. The relay, the frame message and the binary frame (4.3) are unchanged: only the
  payload bytes differ. No replay protection beyond the receiver's `seq` order.
