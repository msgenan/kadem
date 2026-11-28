# Kadem as a server-side gateway pair: architecture, capacity, latency, scale

Research note, 28 Nov 2026 ~18:30 Istanbul, for the app-less, bidirectional direction:
phone A -> PBX -> gateway A -> narrow link -> gateway B -> PBX -> phone B (and back).
The PBX/SIP side is researched separately; this note assumes each call leg arrives in and leaves from Python
as 8 kHz G.711-like PCM in 20 ms frames. Nothing was installed, run or SSH'd for this note.

Labels: **[measured]** = measured in this repo (PR/issue cited), **[source]** = from a cited external source,
**[estimate]** = my reasoning, to be confirmed by the measurements in section 2.4.

---

## 0. Findings that change the plan

1. **The team server is already characterised, and it is weak for models.** `.ai/research-resources.md`
   section 1 (read-only inspection, 28 Nov ~14:30): Ubuntu 24.04.4, **4 vCPU Xeon E5-2697 v2** (Ivy Bridge, 2013:
   AVX but **no AVX2, no FMA, no AVX-512/VNNI**), **3.8 GB RAM (3.2 GB free)**, **no GPU**, 29 GB disk.
   Whisper large-v3-turbo will not run in real time there and barely fits in RAM next to torch + Mimi; int8
   CTranslate2 kernels are tuned for AVX2/AVX-512. Treat the server as a relay + tier-1 + light tier-3 host,
   not as the model host, unless the measurements in 2.4 say otherwise.
2. **Mimi stream state lives inside the model object.** `codecs/neural.py:load_mimi` calls
   `model.streaming_forever(1)` (batch size 1) and `center/live.py:new_mimi_decoder` calls
   `model.reset_streaming()` on the shared model. `edge/app.py:_mimi_model` is `@cache`d and the comment says
   "each call gets its own streaming encoder", but `MimiEncoder(model=shared)` shares the model's streaming
   buffers. That is fine for one call per process (today), **wrong for a gateway with two or more concurrent
   tier-2 streams**: frames of different calls would be convolved through the same causal state.
   A gateway needs either one Mimi instance per stream or one batched instance with a slot per stream.
   Also verify whether encode and decode on the same instance interfere (moshi keeps separate encoder and
   decoder streaming modules, so it is probably fine, but check before relying on it).
3. **Compute, not bandwidth, is the bottleneck of the cheap tiers.** Tier 3 is ~50x cheaper on the wire than
   Opus but needs Whisper per speaker and Piper per listener; tier 2 needs a neural codec per direction.
   Scaling Kadem means scaling STT/TTS/Mimi, and admission has to consider compute slots, not only `link_kbps`.
4. **Our relay wire format is ~5x the codec payload.** JSON + base64 over WebSocket/TCP costs ~190 bytes per
   frame (estimate), so a 45-byte Mimi frame is ~235 bytes on the wire (5.9 kbps, more than Opus's payload).
   The contract counts payload only (`overhead_bytes` default 0), which is honest for the demo, but a real
   narrow link needs a binary UDP trunk format (section 4.3).
5. **No app means no GPS.** `edge/meaning.py:caller_location` today reads a fixed point. A gateway has no
   location for the AnlamPacket `has_location` section unless it comes from the network (for 112: AML/caller
   location from the operator) or from speech. Not in this note's scope, but it affects the 112 story.

---

## 1. Gateway architecture on the server

### 1.1 What one gateway does per call (duplex)

Each gateway is symmetric. Per call it runs two pipelines:

```
UPLINK  (local phone -> narrow link), "encode side"
  PBX RTP 20 ms G.711 -> u/A-law decode (8 kHz s16) -> [VAD] ->
     tier 1: Opus encode (8 kHz NB, 6 kbps) -> group 60 ms -> frame
     tier 2: resample 8k->24k -> Mimi encode (80 ms frames) -> group 160/320 ms -> frame
     tier 3: utterance buffer (VAD-cut) -> resample 8k->16k -> Whisper -> fields + prosody -> AnlamPacket
  -> trunk/relay -> acks -> LinkMeter -> TierSelector (this direction only)

DOWNLINK (narrow link -> local phone), "decode side"
  frames -> per-call jitter/playout buffer (seq-ordered, loss concealment) ->
     tier 1: Opus decode -> 8 kHz
     tier 2: Mimi decode (24 kHz) -> resample 24k->8k
     tier 3: AnlamPacket decode -> Piper TTS (22.05 kHz) -> resample ->8k, queued as whole utterances
  -> G.711 encode -> paced 20 ms RTP to the PBX (monotonic clock, absolute deadlines)
```

So for one call, gateway A runs **one encoder + one decoder**, and the system as a whole runs **two STT
streams and two TTS streams in tier 3** (each side transcribes its local speaker and voices the remote one).

**Tier per direction.** A->B and B->A can sit on different tiers (asymmetric or differently loaded links).
Gateway A's `TierSelector` decides A->B from the acks of its own frames; gateway B decides B->A.
Today the relay keeps one `Call.tier` and `_tier_change` only accepts the caller (`relay/server.py`), and
`Link` is "one shared bottleneck toward the callee" (`relay/link.py`), while callee frames already pass
through the same `Link` in `_frame`. Both need a contract change (section 5.3).

### 1.2 Process model

| Option | Pros | Cons | Verdict |
|---|---|---|---|
| One asyncio process per call | isolation, simple code | every process loads torch (~0.4-0.6 GB RSS) + models; 3.8 GB RAM fits 2-3 calls; no sharing, no batching | **no** |
| One asyncio process per gateway, models in-process via `asyncio.to_thread` + semaphores | reuses today's pattern (`edge/meaning.py:TextChannel`, `center/live.py`); torch, CTranslate2, onnxruntime release the GIL in kernels | one crash takes all calls; GIL contention once you have 100s of calls of cheap DSP | **tonight** |
| Call workers (cheap DSP) + shared model servers (Mimi, STT, TTS) | scales each part independently; batching on GPU; model RAM paid once; calls survive a model crash | IPC, routing, more moving parts | **production** |

**Tonight:** one `python -m kadem.gateway --side a|b` process per side. Per call a `GatewayCall` object with two
asyncio tasks (uplink loop, downlink playout loop). Heavy work goes through `asyncio.to_thread` behind
per-model limits:

- Whisper: one `WhisperModel(..., cpu_threads=2, num_workers=1..2)` shared by all calls; a FIFO queue
  (the `TextChannel` lock already does this per call; make it per process).
- Mimi: a small pool of model instances (`MAX_MIMI_STREAMS`, e.g. 2 on the team server), one per active
  encoder and one per active decoder (finding 0.2). When the pool is empty the gateway refuses tier 2 locally,
  which `TierSelector.busy()` already turns into "ask for tier 3".
- Piper: one voice instance, one synthesis at a time (onnxruntime threads = 2).
- `torch.set_num_threads(1..2)` and `OMP_NUM_THREADS` set explicitly, or 4 threads per model on a 4-vCPU box
  oversubscribe the CPU and every call's jitter suffers.

**Production:** three process kinds.

1. **Call workers**, one asyncio process per core, each holding hundreds of calls' cheap state: G.711,
   resampling (PyAV `AudioResampler`, stateful and streaming), VAD, Opus, jitter buffer, `LinkMeter`,
   `TierSelector`, trunk framing. A router pins a call to a worker by `call_id` hash.
   (Media itself ideally terminates in the PBX/media server; the worker gets 20 ms PCM over a local socket,
   which is the PBX agent's question.)
2. **Mimi server** (GPU): a tick loop every 80 ms collects the ready frames of all tier-2 streams and runs one
   batched `encode` and one batched `decode` with a slot per stream. Stateful, so streams are pinned to a slot;
   a slot is reset at stream start. Recent moshi versions carry per-batch-item exec/reset masks used by
   Kyutai's batched servers; check the installed moshi (`grep -n "exec_mask\|reset_mask" moshi/modules/streaming.py`).
   Kyutai serves 64 streams on an L40S at 3x real time and 400 streams on an H100 with a much heavier model
   (1B STT transformer plus Mimi) **[source: kyutai-labs/delayed-streams-modeling]**, so batched Mimi alone
   scales to hundreds of streams per GPU **[estimate]**.
3. **STT and TTS servers**: stateless per utterance, so any worker can take any job. CPU: N processes with
   1-2 threads each (throughput beats latency). GPU: batch the Whisper encoder over utterances from different
   calls every 50-100 ms (CTranslate2 `generate` takes a batch of feature windows; faster-whisper's own
   `BatchedInferencePipeline` batches chunks of *one* audio, not across requests) **[source: faster-whisper README]**.

IPC: Unix-domain sockets with a tiny binary or msgpack framing (or ZeroMQ); gRPC if it crosses machines.
Horizontal scale: more call workers per core, more model servers per GPU, one gateway pair per narrow link.

### 1.3 STT: utterance-level with Silero VAD, not streaming

- Phones have no push-to-talk. Today the edge cuts utterances on PTT release (`edge/app.py:_ptt`,
  `_finish_utterance`), and `codecs/audio.py:trim_silence` is clip-relative (threshold from the clip's loudest
  frame): it trims a finished clip but cannot find utterance ends in a continuous, noisy phone stream.
- Use **Silero VAD** (ONNX, ~2 MB, supports 8 kHz natively, "<1 ms per 30+ ms chunk on one CPU thread"
  **[source: snakers4/silero-vad]**) on the decoded 8 kHz uplink. onnxruntime already comes with piper-tts.
  Endpointing as a pure, tested state machine (`gateway/vad.py`), Silero only supplies probabilities:
  start after p>0.5 for 100 ms with 300 ms pre-roll; end after 600-800 ms of p<0.35; forced cut at ~10-12 s
  (matches the contract's "10 s utterance <= 200 bytes" target) at the quietest 100 ms of the last second;
  drop if shorter than `stt.MIN_SPEECH_S` (0.3 s). Keep `trim_silence` as the second guard before Whisper.
- **Streaming STT** (e.g. whisper_streaming / LocalAgreement re-transcribes a growing window; reported ~3.3 s
  latency on GPU **[source: Machacek et al. 2023, arXiv 2307.14743]**) costs several times the compute of
  utterance-level STT. Not on a CPU box. Kyutai's streaming STT has no Turkish.
- **Whisper pads every input to a 30 s window**, so the encoder costs about the same for a 2 s and a 25 s
  utterance. On CPU this makes many short utterances expensive; on GPU it makes cross-call batching very
  effective. Do not cut utterances shorter than needed.
- Policy for scale: today the text side channel runs Whisper "in every tier" (contract section 3). On a gateway
  that is the dominant cost. Recommend: STT always in tier 3; in tiers 1 and 2 only when STT slots are free
  (best effort, flagged in the packet or simply absent).

### 1.4 Echo and turn-taking in tier 3

**Echo loop risk.** Gateway B plays Piper's voice of A's text into phone B's leg. Any echo that comes back on
B's uplink (handset AEC residue, analog hybrid echo behind the PBX, speakerphone) is VAD-cut, transcribed as if
B said it, sent to A, voiced to A, echoed again: a feedback loop of synthetic speech. Mitigations, cheapest first:

1. **Half-duplex gate:** while the downlink is playing TTS (and for 300 ms after), the uplink VAD does not open,
   unless the input energy is well above the level expected from echo (simple barge-in threshold, e.g. 10 dB
   above the running echo estimate). Pure logic, testable.
2. **Text echo filter:** drop an uplink transcript whose normalised text is >0.6 similar (`difflib` ratio) to a
   text this gateway voiced in the last ~15 s. Pure logic, one test.
3. Later: a real AEC (WebRTC AEC3 or speexdsp) on the uplink with the TTS output as reference.

In tiers 1 and 2 echo is the normal telephony problem made worse by our delay: mobile handsets do acoustic
echo cancellation, but line echo from analog/PSTN segments needs a network echo canceller (ITU-T G.168) once
one-way delay passes ~25 ms; the PBX side must confirm it has one on such trunks.

**Turn-taking.** Tier 3 is message-style ("over"), with 1.5-8 s between end of speech and remote playback
(section 3). Helpers that cost almost no bandwidth:
- A 2-4 byte **"speaking" control frame** when the uplink VAD opens, so the far gateway plays a soft cue
  ("karşı taraf konuşuyor" tone) and the far user waits instead of talking over a message in flight.
- A short **earcon before every TTS message**, and an optional one-time spoken prompt at the tier-3 step-down
  ("Hat zayıf, konuşmanız yazıya çevrilip iletiliyor; sözünüz bitince bekleyin").
- **Queue, don't interrupt:** if the local user starts talking while a TTS message is queued, finish the user's
  utterance first, then play; never play over the user (that also keeps the echo gate simple).
- Piper voice choice from the packet's `pitch` field (male/female voice) keeps a little speaker identity.

### 1.5 Jitter / playout buffer

The PBX wants exactly one 20 ms frame every 20 ms; the narrow link delivers 60 ms (tier 1), 160/320 ms
(tier 2) or whole utterances (tier 3), in bursts, sometimes lost or late.

- Per call downlink buffer keyed by `seq`, output on a 20 ms monotonic tick with absolute deadlines (no
  `sleep(0.02)` drift).
- Target depth adaptive from measured inter-arrival jitter: tier 1 start ~60-120 ms; tier 2 one frame of
  jitter margin (~100 ms, the frame itself need not be buffered whole: once it arrives it plays while the next
  is in flight); reset on `tier_changed`.
- Loss: tier 1 Opus PLC (decode a missing packet as empty; Opus in-band FEC if enabled at the encoder, RFC
  6716); tier 2 silence (repeating Mimi codes smears); the silence-fill rule in `edge/listener.py:concealment`
  is pure and can move into the jitter buffer as is. Late frames (behind the playout point) are dropped.
- Clock drift (PBX RTP clock vs. our clock): when depth drifts by more than one frame, drop or insert 20 ms in
  a silent stretch.
- Tier 3 audio is not jitter-buffered: Piper output is queued whole and played under the turn-taking rules.

### 1.6 Reuse of today's code

| Module | Reuse | Change needed |
|---|---|---|
| `codecs/anlam.py`, `codecs/bitpack.py` | as is | none |
| `codecs/fields.py` | as is | none (Turkish counts from text) |
| `codecs/prosody.py` | as is | `analyze(audio, sr, ...)` already takes `sr`; pitch works on 8 kHz, energy reference changes with G.711 levels (recalibrate `ENERGY_FLOOR_DB` on phone audio) |
| `codecs/stt.py` (`Transcriber`, `FasterWhisperBackend`) | mostly | model name and `compute_type`/`cpu_threads`/`num_workers` as parameters; `Transcriber(sample_rate=8000)` path; one shared instance per process |
| `codecs/tts.py` (`Speaker`) | mostly | resample straight to 8 kHz instead of 24 kHz; sentence-by-sentence synthesis for earlier first audio |
| `codecs/opus.py` | small change | `SAMPLE_RATE = 24_000` is a module constant; make it a constructor argument and run Opus at 8 kHz (NB) for phone audio. Contract section 3 says 24 kHz: `ortak` change |
| `codecs/neural.py` (`MimiEncoder`/`MimiDecoder`) | wrapper as is | one model per stream or batch slots (finding 0.2); 8k<->24k streaming resampler in front/behind |
| `codecs/audio.py` | partly | `resample` is FFT per clip; for streams use PyAV `AudioResampler` (already a dependency) |
| `edge/measure.py` (`LinkMeter`), `edge/tier_select.py` (`TierSelector`) | as is | one instance per call-direction; add local compute admission (refuse tier 2 when no Mimi slot) via the existing `busy()` path |
| `edge/meaning.py` | builders as is | `intro_packet`/`utterance_fields` reused; `TextChannel` lock per process instead of per call; `caller_location` has no source (finding 0.5) |
| `edge/relay_client.py` | as is for tonight | the gateway is a relay peer like the edge |
| `edge/app.py` (`EdgeSession`) | logic only | tied to one browser WebSocket and one call; the gateway needs a new multi-call `GatewayCall`; copy the dial/redial/tier-change flow (`_dial`, `_redial_lower`, `_change_tier`, `_tick_once`) |
| `edge/listener.py` | `concealment` as is | the rest becomes the downlink pipeline |
| `relay/link.py` (`Link`) | as is | instantiate per direction |
| `relay/server.py` (`Relay`) | mostly | per-direction tier and link; `_tier_change` from either side; `call_request.to` = gateway peer + dialled number |
| `center/*` | as is | the 112 center becomes "phone B" behind gateway B, or stays a peer for the panel demo |
| `loadgen/caller.py` | as is | can drive gateways with synthetic legs for the scale demo |

New modules (lane ses), all pure logic tested in CI unless marked:
`src/kadem/gateway/g711.py` (u-law/A-law LUTs in numpy; `audioop` is deprecated and gone in 3.13),
`gateway/vad.py` (endpointing state machine; Silero wrapper lazy-imported), `gateway/jitter.py`,
`gateway/echo.py` (gate + text filter), `gateway/call.py` (duplex `GatewayCall`), `gateway/pbx.py`
(adapter to whatever the PBX agent picks; manual check), `gateway/__main__.py`.

---

## 2. Capacity

### 2.1 Basis

- Mimi on a Mac CPU (Apple Silicon, 4 threads): encode 10.3 ms + decode 14.1 ms per 320 ms = **0.08x real time**
  **[measured, PR #34]**. On Windows RTX with CUDA (eager + CUDA graphs): encode + decode ~11 ms per 320 ms
  **[measured, README Windows notes, #43]**.
- faster-whisper **small** on CPU (i7-12700K, 8 threads, beam 5, 13 min audio): int8 1m42s (RTF 0.13), fp32 2m37s,
  int8 batched 51 s. **large-v2** on RTX 3070 Ti, beam 5: fp16 63 s (RTF 0.08), int8 59 s, batched 16-17 s
  **[source: faster-whisper README]**. large-v3-turbo int8 uses ~1.5 GB and runs about as fast as fp16 on GPU
  **[source: faster-whisper issue #1030]**. No trustworthy CPU number for turbo exists; measure it.
- Piper: RTF ~0.15-0.2 on a modern laptop CPU **[source: arXiv 2512.08006]**.
- Silero VAD: <1 ms per 30 ms chunk on one thread **[source: silero-vad README]**.
- Opus: libopus is cheap; with PyAV the per-packet Python overhead (frame objects, 50 calls/s) dominates
  **[estimate]**.

Assumptions for "calls": a call means one duplex call at one gateway (1 encoder + 1 decoder; in tier 3 one
STT stream for the local speaker and one TTS stream for the remote speaker). Each side speaks ~50 % of the
time, so STT and TTS each see ~5 s of speech per 10 s of call. Codecs run continuously (no DTX).
"Modern x86 core" = Zen 3/4 or Ice Lake+ class with AVX2/AVX-512. "Team vCPU" = one of the server's
4 Ivy Bridge vCPUs (roughly 2-4x slower per core than a modern core for these kernels, no AVX2) **[estimate]**.
"Small GPU" = T4 / RTX 3050-3060 class, 8-16 GB.

### 2.2 Table: concurrent duplex calls (all [estimate] unless noted)

| Component (per call at one gateway) | Modern x86 core | Team vCPU (Ivy Bridge) | Team server total (4 vCPU, 3.8 GB) | Small GPU |
|---|---|---|---|---|
| G.711 + resample + Silero VAD + jitter (always) | 100-300 | 30-100 | 100+ | n/a |
| Opus 8 kHz 6 kbps enc + dec (tier 1) | 300-600 | 100-250 | 100+ (Python-bound) | n/a |
| Mimi enc + dec, fp32, batch 1 (tier 2) | 2-4 (M-series measured 0.08x with 4 threads) | 0.5-1.5 | **2-5**, RAM-bound too (~0.4 GB per Mimi instance + ~0.5 GB torch) | ~25 at batch 1 (from 11 ms/320 ms measured); **100-300 batched** |
| Whisper tiny int8, utterance-level, beam 1 | 15-25 | 4-8 | 15-25 | very many (not needed) |
| Whisper base int8 | 8-12 | 2-4 | **8-12** | 200+ |
| Whisper small int8 | 2-4 | 0.5-1.5 | **2-5** | 80-150 |
| Whisper medium int8 | ~1 | <0.5 | not advised | 30-60 |
| Whisper large-v3-turbo int8 | 0.3-0.8 | ~0.1-0.2 | **not feasible** (speed; RAM next to torch) | **20-60** (batched across calls) |
| Piper medium voice (tier 3 TTS) | 4-8 | 1.5-3 | 6-10 | not needed (CPU is fine) |

How the Whisper rows were derived: small int8 at RTF 0.13 on 8 threads is ~1 thread-second per audio-second with
beam 5 on continuous audio; greedy decoding and VAD-cut speech roughly halve that, but the 30 s window padding
makes each short utterance cost close to a full window of encoder work. That lands at ~0.25-0.5 core per tier-3
call for small. Base is ~3x cheaper, tiny ~6x; turbo's encoder is the full large-v3 encoder (~7x small's encoder
FLOPs, with a 4-layer decoder), so ~5-8x small's cost. GPU rows: batched large-v2 runs ~46x real time on a
3070 Ti; turbo is a little faster; per short utterance ~0.15-0.3 s of GPU time, one utterance per call per ~10 s.

**Tier mix matters.** A gateway's capacity is per tier: e.g. the team server could carry ~100 tier-1 calls, or
~3 tier-2 calls, or ~10 tier-3 calls with Whisper base (plus Piper), or mixes. In a disaster the link pushes
calls *down* the tiers, i.e. *into* the compute-heavy ones, so compute admission must sit next to link admission.

### 2.3 Which Whisper size for a CPU-only server

- **Team server tonight:** `base` (or `small` if the measurement in 2.4 shows <= ~1.5 s per 5 s utterance on
  2 threads). Turbo: no. Both gateways on the same 3.8 GB box with torch + Mimi + Whisper + Piper each is
  ~2.5-3 GB; tight. Keep Mimi out of the server, or run one gateway there and one elsewhere.
- **Production CPU-only box (modern, 16-32 cores):** `small` int8 (~50-100 tier-3 calls per box) is the quality
  floor for Turkish names and addresses; `base` doubles capacity but Turkish WER rises steeply with smaller
  models (Whisper paper, FLEURS per-language tables) **[source: arXiv 2212.04356]**; check with `kadem.eval`.
- **Anything serious: one GPU** with turbo (best Turkish; ~20-60 tier-3 calls per small GPU) or small/medium on
  GPU for more calls per GPU.
- Cheap CPU fallback worth a look later: Vosk Turkish (Kaldi, streaming, very cheap), lower quality [unverified].

### 2.4 8 kHz telephone audio: quality effects and what to measure

- **Whisper** expects 16 kHz. G.711 is band-limited to ~300-3400 Hz and companded. Expect higher WER than on our
  24 kHz recordings: a narrowband study reports Whisper large-v3 at ~29 % WER on 8 kHz customer-call audio vs
  12-15 % for telephony-tuned systems **[source: arXiv 2606.18659, from its abstract/table via search, not read in
  full]**; a codec study finds GSM-class narrowband hurts and wideband codecs preserve accuracy, and plain
  resampling (soxr) beats "neural restoration" before ASR **[source: arXiv 2606.09335]**. Resample 8->16 kHz
  with a normal band-limited resampler; do not "enhance".
- **Mimi** is trained on 24 kHz speech (12.5 Hz frames, 1.1 kbps, 80 ms latency) **[source: Moshi paper, arXiv
  2410.00037]**. Upsampled 8 kHz input has an empty 4-12 kHz band: out of distribution. Expect it to still work
  (semantic tokens carry content) but with artefacts; the output is downsampled to 8 kHz on the far side anyway,
  so Mimi's high band is wasted. Our single-sample Turkish WER was already 42 % for Mimi vs Opus
  **[measured, .ai/decisions.md]**; it can only get worse on phone input, and the exact-text side channel matters
  more than ever.
- **Opus at 8 kHz NB** (or MB) at 6 kbps is a well-trodden operating point (SILK); no surprise expected.

**Measure (owner or an agent with access; nothing below was run):**
1. On the server: `nproc; lscpu | grep -o 'avx2\|avx512[a-z_]*\|fma\|avx ' | sort -u; free -m`
   and `python -c "import ctranslate2; print(ctranslate2.get_supported_compute_types('cpu'))"` (does int8 exist
   without AVX2?).
2. A timing script (no network): per model {tiny, base, small, turbo} x compute type {int8, fp32} x
   `cpu_threads` {1, 2, 4}: wall time for 2 s, 5 s, 10 s Turkish utterances (from `recordings/scenario`), warm,
   10 runs, p50/p95; RSS after load. Same for Mimi enc+dec per 320 ms at `torch.set_num_threads` {1, 2, 4},
   Piper per sentence, Silero per 32 ms chunk, Opus 8 kHz enc+dec per 20 ms.
3. Concurrency: N parallel threads of the same job (N = 1, 2, 4) to get calls-per-box, not just per-call speed.
4. Quality: add a "telephone" condition to `kadem.eval` (24 k -> 8 k band-limit 300-3400 Hz -> u-law encode/
   decode -> back), and report WER per tier and per Whisper size on the Turkish sentences; listen to Mimi on it.
5. Echo: play TTS into a real phone on speaker and check whether the uplink VAD opens (gate threshold).

---

## 3. Latency budget per tier

Reference: ITU-T G.114: one-way mouth-to-ear delay <= 150 ms is transparent for most users, 150-400 ms is
acceptable with awareness of the impact, > 400 ms is unacceptable for general network planning
**[source: ITU-T G.114]**. GEO satellite calls run at ~500-600 ms and people still converse, with more
double-talk. The outside part (phone + radio access + PBX on both ends) is not ours: typically 100-200 ms
combined for mobile-to-mobile **[estimate]**.

Gateway-to-gateway part (what Kadem adds), terrestrial narrow link with ~30 ms propagation, all [estimate]:

| Step | Tier 1 Opus | Tier 2 Mimi | Tier 3 meaning |
|---|---|---|---|
| Inbound G.711 jitter buffer at gateway | 20-40 ms | 20-40 ms | 20-40 ms |
| Accumulate one frame (packetisation) | 60 ms (3 x 20 ms; 20 ms if trunked) | 320 ms today; 160 ms recommended | whole utterance + VAD end hangover 600-800 ms |
| Codec algorithmic delay | Opus 6.5 ms look-ahead (26.5 ms total at 20 ms frames) **[source: RFC 6716 / opus-codec.org]** | inside the 80 ms Mimi frame | n/a |
| Compute | <1 ms | enc 10-40 ms, dec 15-50 ms (CPU) | STT: GPU turbo 0.2-0.4 s; Mac mlx turbo ~0.5-1 s; server base ~1-2 s, small ~2-5 s; fields/prosody ms |
| Serialisation at 64 kbps (16 kbps) | 11 ms (44 ms) | 6 ms (25 ms) | 19 ms (75 ms); queued behind audio if shared |
| Propagation | 5-50 ms (GEO ~270 ms) | same | same |
| Outbound jitter margin | 40-80 ms | ~100 ms | none (whole utterance) |
| TTS | n/a | n/a | Piper 0.3-0.5 s to first sentence, RTF 0.15-0.3 |
| **Kadem added, one way** | **~150-250 ms** | **~350 ms (160 ms frames) to ~550 ms (320 ms frames)** | **~1.5-2.5 s after end of speech on good hardware; ~3-8 s on the team server** |

Reading: tier 1 stays inside G.114 "acceptable" end to end (~250-450 ms with the outside part). Tier 2 crosses
400 ms: still conversational with some discipline, like a satellite call; use 160 ms frames when trunked (the
header cost of the smaller frame is negligible in a trunk, section 4). Tier 3 is not a conversation but a
message exchange; acceptable for an emergency or a "voice-message relay" if the user is told so (section 1.4)
and utterances are capped at ~10-12 s.

---

## 4. Scale story: calls per backhaul

### 4.1 Overheads

- IPv4 20 + UDP 8 + RTP 12 = **40 bytes per packet** (IPv6: 60) **[source: RFC 3550; Cisco per-call bandwidth
  guide]**. Layer 2 (Ethernet +18 B, satellite/PPP framing) not included.
- G.711: 160 B per 20 ms. AMR-NB 12.2: 244 bits/20 ms, bandwidth-efficient RTP payload 32 B **[source: RFC 4867]**.
  Opus 6 kbps: 15 B per 20 ms (our tier-1 frame: 3 x (1 + 15) = 48 B per 60 ms). Mimi: 11 B per 80 ms
  (our tier-2 frame: 1 + 4 x 11 = 45 B per 320 ms; 2 frames = 23 B per 160 ms). Meaning: <= 148 B per ~10 s of speech.
- Header compression on the link: ROHC compresses IP/UDP/RTP to ~1-4 B **[source: RFC 3095 / RFC 5795]**
  (cRTP ~2-4 B, RFC 2508). Used on cellular and satellite links.
- Trunking: many calls' frames in one datagram per tick, each with a mini-header, as in IAX2 trunk mode
  **[source: RFC 5456]**. Here: 32 B per datagram (IPv4 + UDP + 4 B trunk header) + 4 B per call frame
  (u16 call slot, u8 seq, u8 tier/length).
- Admission share 90 % of the link, as in `relay/link.py` (`ADMISSION_SHARE`). Counts are **per direction**; a
  full-duplex link carries that many duplex calls. On a shared half-duplex medium (some radio links) halve them.

### 4.2 Table (computed: `calls = floor((0.9 x link_kbps - shared_trunk_header_kbps) / per_call_kbps)`)

| Format | Bytes per packet on wire | kbps per call-direction | 1 Mbps | 256 kbps | 64 kbps |
|---|---|---|---|---|---|
| G.711, RTP 20 ms | 200 | 80.0 | 11 | 2 | 0 |
| G.711, trunked 20 ms | 164 | 65.6 | 13 | 3 | 0 |
| AMR-NB 12.2, RTP 20 ms | 72 | 28.8 | 31 | 8 | 2 |
| AMR-NB 12.2, RTP 40 ms (2 frames) | 103 | 20.6 | 43 | 11 | 2 |
| AMR-NB 12.2, trunked 20 ms | 36 | 14.4 | 61 | 15 | 3 |
| Opus 6, RTP 20 ms | 55 | 22.0 | 40 | 10 | 2 |
| Opus 6, RTP 60 ms (our frame) | 88 | 11.7 | 76 | 19 | 4 |
| Opus 6, ROHC 20 ms (~3 B header) | 18 | 7.2 | 125 | 32 | 8 |
| Opus 6, trunked 60 ms | 52 | 6.9 | 129 | 32 | 7 |
| Mimi 1.1, RTP 80 ms (1 frame) | 51 | 5.1 | 176 | 45 | 11 |
| Mimi 1.1, RTP 320 ms (our frame) | 85 | 2.1 | 423 | 108 | 27 |
| Mimi 1.1, trunked 160 ms | 27 | 1.35 | 665 | 169 | 41 |
| Mimi 1.1, trunked 320 ms | 49 | 1.23 | 734 | 187 | 46 |
| Meaning, UDP + 8 B header, continuous speech | 184 | 0.15 | 6114 | 1565 | 391 |
| Meaning, trunked, continuous speech | 152 | 0.12 | 7401 | 1894 | 473 |
| Our relay today, JSON + base64 over WS/TCP, Mimi frame [estimate ~190 B overhead] | ~235 | ~5.9 | ~153 | ~39 | ~9 |
| Our relay today, same, Opus frame | ~243 | ~32 | ~27 | ~7 | ~1 |
| *Payload only:* G.711 / AMR 12.2 / Opus 6 / Mimi / meaning | | 64 / 12.2 / 6 / 1.125 / 0.118 | 14 / 73 / 150 / 800 / 7601 | 3 / 18 / 38 / 204 / 1945 | 0 / 4 / 9 / 51 / 486 |

What the table says:
- **Headers decide the low-rate tiers.** Mimi in one RTP packet per 80 ms frame (5.1 kbps) is *worse than Opus
  payload*; aggregating to 320 ms or trunking gets it back to ~1.2 kbps. Our 60 ms / 320 ms frame grouping
  already does part of this.
- **Headline at 64 kbps** (per direction, realistic framing): G.711 0, AMR 2-3, Opus 4-7, Mimi ~41-46, meaning
  mode ~390-470 talkers by bandwidth. Versus today's G.711 trunk that is "zero calls vs ~45 calls vs hundreds".
- **Meaning-mode counts are bandwidth ceilings only.** Compute caps them far lower (section 2): 400 tier-3 calls
  need ~400 STT and 400 TTS streams per gateway: a few GPUs, or ~4-8 modern 32-core CPU boxes with small int8
  **[estimate]**. Queueing latency also grows: a 152 B packet behind others at 64 kbps waits 19 ms per packet ahead.
- **DTX / silence suppression** (send no audio frames when VAD says silence) halves the average audio-tier rate
  in conversation (each side talks ~40-50 %); with 20+ calls, statistical multiplexing lets admission reserve
  ~55-65 % of peak instead of 100 % **[estimate]**. It also halves Mimi compute.
- **Acks:** today one JSON ack per frame flows back. In a trunk, a cumulative ack bitmap per call piggybacks on
  the reverse tick (calls are duplex, so there is always reverse traffic): near-zero extra bytes.

### 4.3 Trunk wire format (production; contract change)

One UDP datagram per tick (20 ms for tier 1 if room, 60 ms default; tier 2 frames ride every 160 ms tick;
tier 3 rides any tick): `u8 version/flags, u16 tick_seq, u8 n_entries`, then per entry
`u16 call_slot, u8 seq, u8 kind/tier (2 bits tier, 2 bits kind, 4 bits length-hi), u8 length-lo, payload`,
then optional ack blocks `u16 call_slot, u8 last_seq, u16 bitmap`. Priority when the tick is full: control and
acks, then tier-3 meaning packets of reached calls, then tier-2, then tier-1 (or the operator-defined priority).
Tier-3 packets are retransmitted until acked (they are small and carry the facts); audio is never retransmitted.

---

## 5. Recommendation

### 5.1 Tonight (freeze 29 Nov 09:00): minimal, demo-safe

Goal: two ordinary phones, one live bidirectional call through gateway A -> relay (narrow-link simulator) ->
gateway B, stepping 1 -> 2 -> 3 as the relay narrows the link, plus the existing 40-caller scale demo unchanged.

Architecture: **one asyncio gateway process per side, models in-process, relay unchanged except per-direction
tier and link.** Where the gateways run depends on the PBX answer:
- If the PBX can deliver audio to the laptops (outbound SIP registration / WebSocket audio through NAT), run
  gateway A on the Mac (mlx Whisper turbo, Mimi CPU 0.08x measured) and gateway B on the Windows RTX laptop
  (CUDA Whisper + Mimi measured), relay on the server as today. Lowest model risk.
- If RTP must terminate on the server: run both gateways there with **Whisper base int8, Piper, Opus**, and
  **tier 2 limited to 1 call** (one Mimi instance per stream, `torch.set_num_threads(1)`), or offload Mimi/STT
  to a laptop over the existing SSH tunnel (that is already the "shared model server" pattern, but it is extra
  work: only if time allows).

Steps (each a small PR, contract first):
1. `ortak` issue + contract change: per-direction tier (`tier_change` from either side, `tier_changed` names
   the direction), per-direction link (`<link>` gets `a->b` and `b->a` instances in `relay/server.py`),
   `call_request.to` = gateway peer + `dial` number, Opus sample rate 8 kHz for gateway calls. Tests in
   `test_relay_server.py`, `test_relay_link.py`.
2. `gateway/g711.py`, `gateway/jitter.py`, `gateway/vad.py` (endpointing state machine), `gateway/echo.py`:
   pure logic + pytest (CI-safe; Silero lazily imported).
3. `codecs/opus.py`: sample rate as a constructor argument (default 24 kHz keeps the edge unchanged); test.
4. `codecs/neural.py`: helper that loads a fresh Mimi per stream (or document "one model per stream");
   keep the cached model only for single-call edge/center.
5. `gateway/call.py`: `GatewayCall` with uplink and downlink tasks, reusing `LinkMeter`, `TierSelector`,
   `relay_client`, `meaning.utterance_fields`, `anlam`, `Speaker`; local compute admission (no Mimi slot ->
   `busy` -> tier 3).
6. `gateway/pbx.py` + `gateway/__main__.py`: adapter to the PBX agent's audio interface; first test with a
   fake leg that plays a WAV and records the far side (manual check described in the PR).
7. Rehearse with two real phones: tier 1 -> 2 -> 3 by narrowing the relay link; check echo gate on speakerphone.
8. If time is left: the timing script of 2.4 on the server (owner-approved), and the "telephone" condition in
   `kadem.eval` for the deck's WER numbers.

Cut list if late: keep tier 2 out of the gateway (1 <-> 3 only), skip AEC beyond the gate, keep the 320 ms frames.

### 5.2 Production scaling path

1. Media: PBX/media server (Asterisk/FreeSWITCH/rtpengine) terminates SIP/RTP; call workers receive 20 ms PCM
   over local sockets; one worker per core, hundreds of calls each (tier 1 and DSP only).
2. Model servers: Mimi batch server per GPU (80 ms tick, slots, pinned streams), STT server (GPU batched
   Whisper turbo, or CPU pools of small int8), TTS server (CPU Piper pool). Stateless STT/TTS, stateful Mimi.
3. Admission = min(link capacity, compute slots) per tier; the tier selector picks the cheapest tier that the
   link needs *and* the gateway can still serve; report both on the control page.
4. Trunk protocol over UDP with aggregation, cumulative acks, priority, tier-3 retransmission, optional ROHC.
5. DTX in audio tiers; statistical admission.
6. Observability: per-tier compute queue depth, STT latency p95, playout underruns, echo-gate triggers.
7. Capacity unit (estimate): one modern 32-core CPU box + one small GPU per gateway handles ~hundreds of tier-1,
   ~100-300 tier-2 and ~20-60 (turbo) to ~80-150 (small) tier-3 duplex calls.

### 5.3 Contract changes needed (`ortak`)

Per-direction tier and link; gateway peer addressing and dialled number; Opus 8 kHz for gateway calls;
`speaking` control frame for turn-taking; later the binary trunk format and compute-busy reason
(`no_compute`) next to `no_capacity`.

### 5.4 Risks

1. **Compute on the team server** (4 old vCPUs, no AVX2, 3.8 GB, no GPU): Mimi and Whisper beyond `base` may not
   keep real time even for one duplex call per side; mitigated by running models on the laptops or limiting
   tiers on the server. Measure first (2.4).
2. **Echo feedback in tier 3** (TTS -> phone -> uplink STT -> back): the half-duplex gate and text filter are
   must-haves, not polish.
3. **Quality on 8 kHz input**: Whisper WER rises on narrowband G.711 and Mimi gets out-of-distribution input; names
   and addresses are the 112 payload. Measure with a telephone condition in `kadem.eval` before claiming numbers.
4. Mimi shared-state bug for concurrent streams (finding 0.2): silent garbling if missed.
5. Latency of tier 2 (~0.5 s) and tier 3 (seconds): needs user cues; tier 3 is a message exchange.
6. PBX audio path to wherever the models run (NAT, venue Wi-Fi isolation, only port 22 open on the server).
7. Contract churn the night before the freeze: two lanes depend on `relay/server.py`; keep the old single-tier
   path working for `kadem.edge`, center and loadgen (default direction = caller->callee).
8. Location for 112 without an app (finding 0.5).

---

## Sources

- Repo: `.ai/research-resources.md` section 1 (server spec), PR #34 (Mimi timings), README Windows notes / #43
  (Mimi CUDA 11 ms per 320 ms), `.ai/decisions.md` (Mimi WER 42 % single sample), `src/kadem/**` as cited.
- faster-whisper benchmarks and batched pipeline: https://github.com/SYSTRAN/faster-whisper
- large-v3-turbo CTranslate2 speed/memory: https://github.com/SYSTRAN/faster-whisper/issues/1030 and
  https://huggingface.co/deepdml/faster-whisper-large-v3-turbo-ct2/discussions/3
- Silero VAD: https://github.com/snakers4/silero-vad
- Kyutai batched streaming servers (Mimi-based): https://github.com/kyutai-labs/delayed-streams-modeling
- Moshi / Mimi paper: https://arxiv.org/abs/2410.00037
- Whisper paper: https://arxiv.org/abs/2212.04356
- Narrowband ASR study: https://arxiv.org/pdf/2606.18659 ; codec effects on ASR: https://arxiv.org/pdf/2606.09335
- Piper RTF: https://arxiv.org/pdf/2512.08006
- Streaming Whisper latency: https://arxiv.org/abs/2307.14743
- ITU-T G.114 (one-way delay): https://www.itu.int/rec/T-REC-G.114 ; G.168 (echo cancellers): https://www.itu.int/rec/T-REC-G.168
- RTP RFC 3550: https://www.rfc-editor.org/rfc/rfc3550 ; AMR RTP RFC 4867: https://www.rfc-editor.org/rfc/rfc4867 ;
  Opus RFC 6716: https://www.rfc-editor.org/rfc/rfc6716 and RTP for Opus RFC 7587: https://www.rfc-editor.org/rfc/rfc7587 ;
  IAX2 (trunking) RFC 5456: https://www.rfc-editor.org/rfc/rfc5456 ; ROHC RFC 3095 / 5795:
  https://www.rfc-editor.org/rfc/rfc5795 ; cRTP RFC 2508: https://www.rfc-editor.org/rfc/rfc2508
- VoIP per-call bandwidth (Cisco): https://www.cisco.com/c/en/us/support/docs/voice/voice-quality/7934-bwidth-consume.html
- Opus delay figures: https://opus-codec.org/
