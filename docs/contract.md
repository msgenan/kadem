# Kadem — interface contract (v1)

This file is the contract between the voice lane (caller side, relay) and the center lane (112 center, load generator).
Change it only through an issue labelled `ortak`; both lanes must agree before the change is merged.

## 1. Processes and ports

| Process | Module | Runs on | Port | Role |
|---|---|---|---|---|
| Edge (caller app) | `kadem.edge` | Mac | 8700 | Browser UI, mic capture, tier encoders, measurement, tier selection |
| Relay (network simulator) | `kadem.relay` | Team server (Ubuntu), reached over an SSH tunnel; Mac as fallback | 8800 | Shared bottleneck link, admission, delay, loss, acks, control UI |
| Center (112) | `kadem.center` | Windows | 8900 | Peer `112`: receives calls, decodes, merges reports, panels |
| Load generator | `kadem.loadgen` | Windows | — | 40 synthetic callers, Kadem off and on |

Addresses come from environment variables: `KADEM_RELAY_URL` (default `ws://127.0.0.1:8800`),
`KADEM_CENTER_URL` (default `http://127.0.0.1:8900`). Nothing is hard-coded to an IP.
The relay listens on `127.0.0.1:8800` on the server; each laptop reaches it through `ssh -L 8800:127.0.0.1:8800`, so
`KADEM_RELAY_URL` keeps its default. Setup and fallback: `docs/server.md`.

## 2. Audio format

- Browser ↔ edge: PCM signed 16-bit little-endian, mono, **24 000 Hz**, 20 ms chunks (480 samples), WebSocket binary.
- Mimi works at 24 kHz natively. Whisper input is resampled to 16 kHz inside the edge.

## 3. Tiers

| Tier | Name | Codec | Target rate | Payload of one `frame` |
|---|---|---|---|---|
| 1 | Normal ses | Opus, 24 kHz mono, 6 kbps, 20 ms packets | 6 kbps | 3 Opus packets (60 ms), each prefixed by its length (u8) |
| 2 | Yapay zekâ codec'i | Mimi, 8 codebooks × 11 bit per 80 ms | 1.1 kbps | `u8 n_frames` + bit-packed codes of `n_frames` Mimi frames (default 4 = 320 ms) |
| 3 | Anlam modu | No audio: text + prosody + key fields only (section 5) | ~0.1-0.15 kbps | One `AnlamPacket` |

Tier-2 bit packing (`kadem.codecs.bitpack`): codes are written MSB first, frame by frame, and within a frame
codebook by codebook (8 × 11 bit, 4 frames = 45 bytes with the header). `n_frames` 0 is invalid.

**Text side channel.** With Kadem on, the caller's edge transcribes the clean microphone signal locally in
**every** tier and sends `intro`/`utterance` AnlamPackets (section 5) alongside the audio frames. The listener
hears the audio and reads the exact text, so names and addresses survive even when tier-2 audio blurs them.
Tier 3 simply stops the audio frames; the text packets continue. With Kadem off only tier-1 audio is sent.

Bandwidth accounting everywhere counts **payload bytes only** (`len(payload)`), plus the relay's configurable
`overhead_bytes` per frame (default 0). The deck numbers are codec data rates; we say so on stage.

## 4. Relay protocol

WebSocket `ws://<relay>/ws/peer`. All messages are JSON objects with a `type` field. Binary payloads are base64 in
`payload_b64`. Times are milliseconds since the Unix epoch (`int`).

### 4.1 Session
- peer → relay `{"type":"hello","peer":"mac","link":"main"}` — `peer` is unique; the center uses `"112"`.
  `link` selects a named link (section 4.4); the load generator uses `"kapali"` and `"acik"`.
- relay → peer `{"type":"welcome","peer":"mac","link":"main"}`
- A second `hello` with a peer name that is still connected is closed with WebSocket code 1008 `peer_in_use`;
  the peer reconnects after a short back-off (the relay may not have noticed the old socket yet).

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
- either side → relay `{"type":"hangup","call_id":"mac-1"}` → the other side receives `hangup`.

**Admission.** Tier 1 reserves 6 kbps, tier 2 reserves 1.1 kbps of the link. A call or tier change is accepted only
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
  (`delivered:false` when dropped by loss or queue overflow; `t_deliver_ms` is then the drop time).
  The edge computes goodput, loss and delay from acks; this is the only measurement input.
  Acks are one-way: there is no simulated return path, so the delay is `t_deliver_ms - t_send_ms`
  (queue wait included), not a round trip. A frame with no ack after a timeout counts as lost.
  Receivers order frames by `seq`.

### 4.4 Link model and control
Each named link is one shared bottleneck toward the callee: token bucket of `link_kbps`, FIFO queue,
frames that would wait longer than `queue_ms_max` are dropped, then random loss `loss_pct`, then fixed `latency_ms`.

- `GET /api/links` → `{"main":{"link_kbps":64,"latency_ms":80,"loss_pct":0,"queue_ms_max":1500,"overhead_bytes":0}, ...}`
- `PUT /api/links/{name}` with any subset of those fields → updated link. Unknown links are created with defaults.
- `GET /api/stats` → `{"t_ms", "links": {name: {...link config, "reserved_kbps", "queued_bytes",
  "calls": {call_id: {"tier", "caller", "callee", "bytes_sent", "delivered", "dropped"}}}}}`.
  `bytes_sent` is payload + `overhead_bytes`; `delivered` and `dropped` are frame counts.
- `WS /ws/monitor` → the same stats pushed 4 times per second (relay control page and edge graph use it).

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
