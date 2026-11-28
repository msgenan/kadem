# Gateway pair over the hackathon PBX: research

Date: 28 Nov 2026, ~19:30 Istanbul. Author: research subagent. Scope: how to get bidirectional call audio
between the shared hackathon PBX and a server-side Python gateway, within ~12 hours of work.

Ground rules followed: no login, no registration, no API call, no call placed, panel not touched. Sources are
the public Postman collection, the vendor's public site and general web documentation. The only network
action against the provider was a DNS lookup of the public host names. No credential is written here.
Statements marked **(guess)** are inference, not verified fact.

This reverses the "no PBX bridge" recommendation in `.ai/research-resources.md` section 3 because the product
direction changed: Kadem becomes a network-side gateway pair, not an app inside the phone.

---

## 0. Short answer

- The PBX exposes **no media API**. The REST API (capi) only controls and reports on calls: originate, redirect,
  hang up, events, CDR, after-the-fact recordings. Live audio can only be had by **being an extension**, either
  as a classic SIP endpoint (cls.ncvav.com) or as a WebRTC endpoint (wss://cls.ncvav.com:4443/ws).
- The PBX is almost certainly **Asterisk** underneath (section 1.3).
- **Recommended path:** run **Asterisk 20.6 from Ubuntu 24.04 apt** on our server. It registers to the PBX as two
  ordinary SIP extensions (gateway A, gateway B). The dialplan answers and hands each call to Python with
  **AudioSocket**: a TCP stream of 8 kHz 16-bit PCM in 20 ms frames, with a 3-byte header. Python speaks
  AudioSocket on an asyncio TCP server. The Python gateways run where the models already run (Mac / Windows),
  reached by an `ssh -R` reverse tunnel, so no new public port is needed for Python. Both phones **dial in**
  (inbound-only pairing). Outbound to phone B is a stretch goal that needs organizer approval.
- **Fallback (zero server install):** a JsSIP page in Chrome on the Mac registers the extension over WSS.
  The remote WebRTC audio stream replaces `getUserMedia` in the existing caller page pipeline.
- **Top risks:** (1) shared-PBX coordination: extensions, credentials, how an outside phone reaches *our*
  extension, and whether outbound calls are allowed; (2) RTP actually reaching the server, which conflicts
  with the "no ports on the server" rule in `docs/server.md`; (3) quality and CPU: telephone audio is 8 kHz
  narrowband (Whisper/Mimi WER goes up), and the server CPU has no AVX2 and no GPU, so the models must stay on
  the Mac / Windows.

---

## 1. What the PBX API supports (public docs)

Source: Postman collection "NCVAV", public JSON at
https://documenter.gw.postman.com/api/collections/18875228/UVyvwaiC?segregateAuth=true&versionTag=latest
(this is the data behind https://documenter.getpostman.com/view/18875228/UVyvwaiC). Vendor site: https://ncvav.com.

### 1.1 General
- All methods are `POST https://{{URL}}/<group>/<method>` (capi.ncvav.com). A token from
  `gettoken/gettoken` (username/password headers) goes in a `token` header. The response is `-1` = error,
  `0` = nothing changed, `n` = rows affected.
- `info/compinfo`: company info: extension limit, permissions, **TTS and STT balances**.
- `did/didlist`: the company's DIDs (public numbers).

### 1.2 Endpoints relevant to us
| Area | Endpoint | What matters for Kadem |
|---|---|---|
| Extensions | `extensions/extensionadd`, `extensiondel`, `extensionlist` | Fields: `extension` (numeric), `password`, `codecs` (example `"g729,alaw,ulaw"`), `webrtc` (`yes`/`no`, "must be enabled if the extension is used as WebRTC"), `callpermission` (0 = all, 1 = local, 2 = local+fixed, 3 = local+fixed+GSM; "calls started by CALL MANAGEMENT are not affected"), `callwaiting`, `recordings`, `pickupgroup`. |
| Extensions | `extensions/extensionregstatus` | Shows `registeraddr` (`sip:101@IP...`), `expiration`, `device` (User-Agent). This is how to confirm our registration from the API side. |
| Extensions | `extensions/extensiontalk` | Live calls per extension: `talknumber`, `direction` (INBOUND/OUTBOUND), `uniqueid`. |
| Calls | `call/call` (originate) | `application` (QUEUE, IVR, ANNOUNCE, DYNAMIC, OUTBOUND, EXTENSIONS), `destination`, `callerid` (**must be one of our DIDs**), `responseurl`, `variable`, `priority`, `caller` (map of up to 10 numbers). Flow: "first the CALLER number is called, then it is connected to APPLICATION". Documented pattern: put an **extension** in `caller` and `application: OUTBOUND, destination: <external number>` to "ring the extension first, then dial out". Returns `uniqueid` per leg. |
| Calls | `call/redirect`, `call/hangup`, `call/spy` | Redirect by `uniqueid` to an extension or application; hang up; listen in (`listenexten`, `spyexten`). |
| Routing | `ivr/ivr`, `ivr/ivrdtmf` | IVR with TTS or a recording. DTMF map to `IVR, ANNOUNCE, QUEUE, EXTENSIONS, DYNAMIC, CONFERANCE, OUTBOUND, HANGUP`. "PBX extensions need no definition: **extensions can be dialled directly** from the IVR" unless `extenblock: yes`. |
| Routing | `queues/*`, `time/*`, `followme/*`, `speeddial/*`, `blacklist/*` | Queues, time conditions, day/night, forward an extension to GSM (`followmeadd`), short codes. |
| Routing | `dynamic/dynamicurladd` | "Dynamic routing": up to 9 integration URLs. The PBX exchanges messages with our URL during a call (announce, collect DTMF, route). **No audio streaming** is described (the vendor page https://ncvav.com/dinamik-cagri-yonetimi mentions keypad input only). |
| Events | `eventurl/eventurlset` | **Only one** event URL per company. JSON events: `direction`, `application`, `prevapplication`, `cli`, `cld`, `did`, `uniqueid`, `dialstatus` (Ring/Answer/Hangup), `variable`, `result` codes. Metadata only, no audio. |
| Speech | `speech/ttscall`, `speech/survey` | Call a number and read a TTS sentence (Turkish supported). |
| Reports | `reports/cdr`, `reports/getrecording`, `voicemail*`, others | `getrecording` returns a WAV download link valid for `lifetime` minutes: **after the call**, not live. |

Not present in the API: inbound DID-to-destination routing (probably set in the panel **(guess)**), SIP trunk / IP peering
to a customer server, and any live media endpoint.

### 1.3 Underlying platform: Asterisk (inference, strong)
- Queue strategies are exactly Asterisk `app_queue` names: `ringall, leastrecent, fewestcalls, random, rrmemory,
  linear, wrandom` (collection, QueueAdd description).
- `uniqueid` values like `207-1639063686.509`: an Asterisk `epoch.sequence` uniqueid with a node prefix
  **(guess for the prefix)**.
- Recording names like `OUTBOUND-101-905093456789-20211230-132206-207-1640859726.387.wav` follow the
  MixMonitor/FreePBX style, `musiconhold: default`, `pickupgroup`, `callwaiting`.
- The WebRTC endpoint path `/ws` is the Asterisk `res_http_websocket` default. The port 4443 is non-default.
  This is a weak signal on its own: Kamailio setups also use `/ws`.
- DNS (public): `capi` 188.132.180.147, `cls` 188.132.180.145 (same /24), `panel` and `www` on 212.68.41.x.
  The signalling/media host is separate from the API host **(guess: cls is the Asterisk media node)**.
- The vendor's codec list (https://ncvav.com): G729A, G711U, G711A, G722, GSM, **OPUS**, plus video codecs.

Consequence: on the PBX side, a WebRTC extension is an Asterisk endpoint with DTLS-SRTP + ICE, and a classic
extension is plain SIP/RTP. Both are standard, so stock clients (JsSIP, Asterisk, baresip) should interoperate.

---

## 2. Integration options

### (a) Browser JsSIP / SIP.js on the WSS endpoint, feeding the existing browser pipeline
- How: a page in Chrome loads **JsSIP 3.13.8** (https://www.npmjs.com/package/jssip; docs https://jssip.net/documentation/).
  Pick 3.13.8 (May 2026) over 3.13.9 (Oct 2026) only if you want a version older than a month; both are fine.
  The page registers the extension over `wss://cls.ncvav.com:4443/ws` and auto-answers. The remote
  `MediaStream` goes into the existing `kadem-capture` AudioWorklet (`web/caller/index.html` now feeds it from
  `getUserMedia`). Far-side audio goes from the `kadem-playback` worklet into a `MediaStreamAudioDestinationNode`,
  and that track replaces the SIP call's outgoing track (`RTCRtpSender.replaceTrack`).
  SIP.js 0.21.2 is the alternative, but its last release was Oct 2022 (npm). Prefer JsSIP.
- Needs: the extension created with `webrtc: yes` (an organizer / account-owner change on the shared PBX).
- Effort: **4-6 h**. The heavy lifting (PCM framing, edge encoders, relay client) already exists. New: JsSIP glue,
  auto-answer, two tabs (gateway A, gateway B), VAD instead of push-to-talk.
- Risk: medium-high. WebRTC media is UDP via ICE. Venue Wi-Fi often blocks or rate-limits UDP, and no TURN server
  is published for this PBX **(guess: none provided)**. Browser autoplay and tab throttling (background tabs
  throttle timers, though AudioWorklets keep running). A laptop is a single point of failure on stage.
- Scalability: poor, one tab per call. Fine for a 2-call demo.
- Latency: WebRTC jitter buffer ~40-80 ms + Asterisk side. Good.
- Codec: Opus 48 kHz if the extension's `codecs` includes opus, otherwise PCMA/PCMU. Either way the content is
  8 kHz narrowband because it comes from a phone.
- Variant (a'): the same page in **headless Chromium on the server** (Playwright, with flags
  `--use-fake-ui-for-media-stream --autoplay-policy=no-user-gesture-required`). This removes the venue-network
  risk and needs no inbound listener (ICE is outbound-initiated). Cost: ~300 MB RAM per instance on a 3.8 GB box,
  and harder debugging. A reasonable plan B if (b) is blocked by firewall rules.

### (b) Asterisk on our Ubuntu server registered to the PBX, media into Python  **(recommended)**
- Package: Ubuntu 24.04 ships **asterisk 1:20.6.0** in universe (https://packages.ubuntu.com/noble/asterisk).
  The noble `asterisk-modules` file list includes `app_audiosocket.so`, `chan_audiosocket.so`,
  `res_audiosocket.so`, `res_pjsip_outbound_registration.so`, `res_ari*.so`, `chan_rtp.so` and
  `codec_opus_open_source.so` (checked at https://packages.ubuntu.com/noble/amd64/asterisk-modules/filelist).
  It has no G.729 codec, so allow only alaw/ulaw.
- Registration: PJSIP outbound registration, easiest with the wizard (`type = wizard`, `sends_auth = yes`,
  `sends_registrations = yes`, `remote_hosts = cls.ncvav.com`, `outbound_auth/username|password`;
  https://docs.asterisk.org/Configuration/Channel-Drivers/SIP/Configuring-res_pjsip/PJSIP-Configuration-Wizard/,
  https://docs.asterisk.org/Configuration/Channel-Drivers/SIP/Configuring-res_pjsip/Configuring-Outbound-Registrations/).
  Use two registrations (gateway A and B extensions) with distinct `contact_user`, so the dialplan knows which
  extension was called.
- Media into Python, three sub-options:
  1. **AudioSocket (pick this).** Dialplan `Answer()` then `AudioSocket(<uuid>,127.0.0.1:9092)`. The application exists
     since Asterisk 18 and does not answer the call itself
     (https://docs.asterisk.org/Latest_API/API_Documentation/Dialplan_Applications/AudioSocket/). Wire protocol
     (https://docs.asterisk.org/Configuration/Channel-Drivers/AudioSocket/): 1 byte type + 2 bytes big-endian length +
     payload. `0x00` hangup, `0x01` 16-byte UUID (sent first), `0x03` DTMF digit, `0x10` slin 8 kHz audio,
     `0xff` error. The app sends 8 kHz 16-bit mono LE PCM; a 20 ms frame is 320 bytes (Go reference library,
     https://github.com/CyCoreSystems/audiosocket). Higher-rate kinds (`0x11`..`0x18`) are a 2025 addition, and docs
     disagree on the numbering (PR https://github.com/asterisk/asterisk/pull/1492 says 0x11 = 16 kHz, the live
     docs page says 0x12 = 16 kHz). **Do not rely on them on 20.6. Stay on 0x10 / 8 kHz**, which matches
     the telephone audio anyway. Python side: an `asyncio.start_server` that reads frames and writes frames back
     **paced at 20 ms** (writing a whole TTS buffer at once is the known pitfall: community thread
     https://community.asterisk.org/t/audiosocket-error-received-audiosocket-message-other-than-hangup-or-audio/110721).
     Effort for the Python AudioSocket server: ~1-1.5 h including a loopback test.
  2. ARI `externalMedia` (Asterisk 16.6+): RTP/UDP to a host:port; you pick the format (for example `slin16`) and
     Asterisk transcodes (https://docs.asterisk.org/Development/Reference-Information/Asterisk-Framework-and-API-Examples/External-Media-and-ARI/).
     It needs an ARI websocket client, bridges and RTP parsing in Python: more moving parts than AudioSocket, and it
     cannot go through an SSH TCP tunnel (UDP). Only worth it if you need 16 kHz delivered by Asterisk.
  3. ARI externalMedia over WebSocket (`chan_websocket`): only from Asterisk 23.0 / 22.6 / 21.11 / 20.16
     (https://docs.asterisk.org/Configuration/Channel-Drivers/WebSocket). **Not in Ubuntu's 20.6**, and a source
     build costs 1-2 h. Skip.
- NAT/firewall: see section 2.5. Use `rtp_symmetric = yes`, `force_rport = yes`, `rewrite_contact = yes`,
  `direct_media = no`, plus `external_media_address` / `external_signaling_address` if the server is behind NAT
  (https://docs.asterisk.org/Configuration/Channel-Drivers/SIP/Configuring-res_pjsip/Configuring-res_pjsip-to-work-through-NAT/).
- Effort: **5-7 h** for the full path (install and register 1 h, dialplan + echo test 0.5 h, Python AudioSocket
  bridge 1.5 h, hook into edge encoders / relay / decoders 2-3 h, pairing + VAD 1 h).
- Risk: medium. Asterisk itself is boring and reliable. The risk is the network (inbound SIP/RTP to the server) and
  getting the extension credentials and routing from the organizers.
- Scalability: good. One Asterisk handles hundreds of calls. One AudioSocket TCP connection per call, an asyncio
  task per call. The production story is a SIP trunk (IP peering) from the operator to the Kadem gateway, with no
  registration at all.
- Latency: Asterisk jitter buffer is off by default on AudioSocket paths. AudioSocket over an SSH reverse tunnel
  adds the Mac↔server RTT (~28 ms measured, `.ai/research-resources.md` §1) per hop. Fine.
- Codec: PBX↔Asterisk G.711 A-law (Turkey uses A-law) at 64 kbps. Asterisk↔Python slin 8 kHz.

### (b') FreeSWITCH + mod_audio_fork / ESL
- Not packaged in Ubuntu 24.04 (no package found on packages.ubuntu.com). The SignalWire repository "is authenticated and requires
  a SignalWire Personal Access Token" (https://developer.signalwire.com/freeswitch/FreeSWITCH-Explained/Installation/Linux/Debian_67240088/).
  `mod_audio_fork` lives outside core (https://github.com/drachtio/drachtio-freeswitch-modules) and must be compiled
  against FreeSWITCH + libwebsockets. Effort 4+ h just to install. **Reject for this timeline.**

### (c) Pure Python SIP/RTP
- **pyVoIP 1.6.8** (Jan 2024, https://github.com/tayler6000/pyVoIP): PCMU/PCMA/telephone-event only, "8000 Hz,
  one channel, 8-bit" audio, thread-based. Transport and NAT handling are not documented. 95 open issues. Fast to try
  (30 min) but fragile: no rport/NAT story, and timing jitter from threads. A hack-level plan C, not robust.
- **pjsua2** on PyPI is only a 2023 sdist (`pjsua2-2.12.tar.gz`). It needs a pjproject build with SWIG:
  1-3 h of build pain on Ubuntu. Robust once built, but the build is the risk.
- **aiortc 1.16.0** (Nov 2026; 1.17.0 is 3 days old, avoid it) does WebRTC media (Opus/PCMU/PCMA, ICE with
  half-trickle, DTLS/SRTP) **but has no SIP** (https://github.com/aiortc/aiortc). You would hand-write a SIP-over-
  WebSocket UA (REGISTER with digest auth, INVITE/200/ACK, BYE, OPTIONS keepalive, re-INVITE handling), about
  300-500 lines. All outbound and no browser, so attractive, but writing a SIP stack in a 12 h window is how
  hackathons die. **Reject unless (b) and (a) both fail.**
- **baresip 1.0.0** is in Ubuntu noble (https://packages.ubuntu.com/noble/baresip) with `ctrl_tcp` control. Getting
  PCM in and out of it means ALSA loopback or a custom module. More glue than Asterisk AudioSocket. Reject.

### (d) Other ideas checked
- **PBX REST + recordings:** `getrecording` gives a WAV after the call: useful for an offline "what the wide network
  carried vs. what Kadem carried" slide, useless for live audio.
- **PBX TTS call (`speech/ttscall`):** could replace our Piper on leg B for tier 3 (the PBX speaks the text to phone B),
  but it is one sentence per call, spends the shared TTS balance and loses our prosody. Not a gateway.
- **Dynamic routing:** DTMF/announcement control only. It could build the "type the room code" menu on the PBX,
  but our own Asterisk can do that locally without touching the shared account.

### Comparison
| Option | Effort | Risk | Scales | Latency | Codec at our edge | Inbound port on server |
|---|---|---|---|---|---|---|
| (a) JsSIP in Mac Chrome | 4-6 h | med-high (venue UDP, laptop) | no | low | Opus or G.711 → 48 kHz float | none |
| (a') JsSIP headless on server | 6-8 h | medium | weak | low | same | none (ICE outbound) |
| **(b) Asterisk + AudioSocket** | **5-7 h** | **medium (network, coordination)** | **yes** | **low** | **G.711 → slin 8 kHz** | **SIP + RTP range (restrict to PBX IP)** |
| (b') FreeSWITCH | 8+ h | high (install) | yes | low | any | SIP + RTP |
| (c) pyVoIP | 2-3 h | high (fragile) | no | med | G.711 8-bit | SIP + RTP |
| (c) aiortc + own SIP | 8-10 h | high (own SIP stack) | ok | low | Opus/G.711 | none |

### 2.5 NAT, firewall and RTP from the server
- Facts from `.ai/research-resources.md` §1: the server listens only on 22, ufw is inactive, and there may be a provider
  firewall (unknown). SSH from the Mac works directly, so the server most likely has a public IP **(guess)**.
- Classic SIP (b, c): we REGISTER outbound. The PBX then sends INVITEs to our Contact, and RTP to the address in our SDP.
  - With no host firewall and a public IP, it just works. With a stateful provider firewall, it mostly still works
    because we send first: the registration opens the SIP flow, and symmetric RTP (Asterisk sends RTP as soon as the call
    is answered) opens the RTP flow. Use **SIP over TCP** if the PBX accepts it (`transport=tcp`): then INVITEs come
    back over our own outbound connection.
  - **Conflict with `docs/server.md`:** "sunucuda ufw, güvenlik duvarı ya da port ayarına dokunulmaz", and its
    rationale is the unauthenticated relay. Asterisk will listen on a SIP port and an RTP range on the public
    interface. This needs an **owner decision**. Mitigations, with no ufw change: a non-default SIP port (e.g. 5070);
    a PJSIP `acl` that permits only the PBX's address range (188.132.180.0/24 per DNS) and denies the rest; an
    `identify` match on the PBX host so no anonymous endpoint exists; a small RTP range (`rtp.conf`
    `rtpstart=10000`, `rtpend=10099`); no ARI/HTTP on public interfaces (`http.conf` bindaddr 127.0.0.1); and
    AudioSocket to 127.0.0.1 only.
- WebRTC (a, a', aiortc): signalling is an outbound WSS on 4443. Media uses ICE, where both sides send connectivity
  checks and we start from our side, so no listener is needed. A PBX on a public IP gives host candidates. If the venue
  blocks UDP and there is no TURN, (a) fails while (a') on the server keeps working.

---

## 3. How the two phones meet

### 3.1 Inbound-only (recommended for the demo)
- Phone A dials the hackathon DID. The PBX's inbound route sends it to an IVR or straight to an extension. The docs say an IVR
  lets callers **type an extension directly** unless `extenblock` is set. Phone A types gateway A's extension;
  phone B dials the same DID and types gateway B's extension.
  How the shared DID is routed today is set by the organizers (not visible in the API): **ask them**.
- Our Asterisk answers both. The Python gateway pairs them by a static room table (`extA ↔ extB`). The first caller
  hears a short "connecting" prompt or comfort tone until the second arrives. Then the two directions run:
  A's speech → gateway A encoders → relay (narrow link) → gateway B decoders → phone B, and the reverse.
- More pairs later: one extension per gateway and a DTMF room code collected by our own dialplan
  (`Read(room,,4)`), so many pairs share two extensions. Check `callwaiting` on the extension first, because concurrent
  calls to one extension may be refused.
- Cost: no outbound minutes, no shared-balance use, no event URL needed. Uses only what the PBX already does for any
  desk phone.

### 3.2 Outbound to phone B (stretch, needs organizer approval)
- Option 1: our Asterisk dials out through the registered extension (`Dial(PJSIP/<number>@ncvav-b)` or
  `channel originate`). The PBX applies the extension's `callpermission` and outbound route, and caller ID becomes a
  company DID. This spends the shared account's minutes.
- Option 2: REST `call/call` with `caller: {"1": "<gateway B extension>"}`, `application: "OUTBOUND"`,
  `destination: "<phone B>"`, `callerid: <one of the DIDs>`. This is the documented "ring the extension first, then dial out"
  pattern. Our Asterisk auto-answers the extension leg and the PBX bridges it to phone B. It needs the API token
  (account owner only) and spends balance.
- Either way: decide with the organizers, and use it only for a scripted "Kadem calls the 112 dispatcher" moment.

### 3.3 Event URL
Only one event URL exists per company, and the account is shared, so **do not set it**. Pairing does not need it:
our Asterisk sees every call it receives.

---

## 4. Codecs and audio format on each leg

| Leg | Format | Notes |
|---|---|---|
| Phone ↔ mobile/PSTN network | AMR / G.711, narrowband 300-3400 Hz | What the network gives; Kadem cannot change it. |
| PSTN ↔ PBX | G.711 A-law (Europe/Turkey) or G.729 | The vendor lists G729A, G711A/U, G722, OPUS. |
| PBX ↔ our Asterisk (SIP extension) | **G.711 A-law, 8 kHz, 64 kbps, 20 ms** | Set `allow = !all,alaw,ulaw` (no G.729 in Ubuntu's Asterisk). Ask the organizers to put `alaw,ulaw` in the extension's `codecs`. |
| PBX ↔ browser (WebRTC option) | Opus 48 kHz or PCMA/PCMU, DTLS-SRTP | Even with Opus, the content is 8 kHz band-limited. |
| Asterisk ↔ Python (AudioSocket) | **slin 16-bit LE mono 8 kHz, 320 B / 20 ms** | Kind `0x10`. |
| Python → Whisper | float32 16 kHz | 8k → 16k, ratio 2. faster-whisper wants a 16 kHz float32 numpy array (README note). |
| Python → Mimi / Opus tier 1 | 24 kHz mono (contract) | 8k → 24k, ratio 3. |
| Decoders → phone | 24 kHz (Mimi/Opus) or Piper's rate → **8 kHz** slin | Down-sample with a low-pass (anti-alias at 3.4-4 kHz). |

Resampling: the existing `kadem.codecs.audio.resample` is FFT-based on a whole utterance, which is fine for Whisper on a
finished utterance but produces block-edge artefacts on 20 ms streaming frames. For streaming, use
**`av.AudioResampler`** from PyAV, which is already a base dependency (`av>=13`, PyPI 19.0.2) and keeps state across
frames. `scipy.signal.resample_poly` is the alternative if you prefer the integer ratios 2 and 3.

Quality expectations **(guess, measure it)**: Whisper WER rises on 8 kHz telephone audio. Mimi was trained on 24 kHz
wideband, so on narrowband input it spends bits on an empty 4-12 kHz band; quality should hold but sound "phone-like".
At 6 kbps, Opus tier 1 could be set to narrowband/mediumband bandwidth for better quality. Re-run `kadem.eval` on
telephone-band versions of the Turkish sentences (low-pass 3.4 kHz, resample to 8 kHz, μ-law/A-law round-trip) before
claiming numbers on stage.

Turn-taking: phone callers have no push-to-talk button. The gateway needs a VAD to cut utterances for tier 3 and to
gate tiers 1/2. An energy VAD with hangover in numpy is enough for a demo (no new dependency); DTMF `*` as a manual
"end of utterance" key is a cheap backup (AudioSocket delivers DTMF as kind `0x03`).

---

## 5. Recommended path

### 5.1 Architecture
```
phone A ─GSM─ PBX(cls) ─SIP/RTP G.711─ Asterisk (team server) ─AudioSocket TCP 127.0.0.1:9092─┐
                                                                         ssh -R tunnel         │
                                         Mac: kadem gateway (A and B in one process) ◄─────────┘
                                           A: VAD → STT / Mimi / Opus encoders → relay (narrow link)
                                           B: relay → decoders / Piper → 8 kHz → AudioSocket → Asterisk → PBX → phone B
                                           (and the same in the reverse direction)
```
- Asterisk runs on the server because SIP/RTP need a stable, public, wired network endpoint.
- Python with models runs on the Mac (MLX) and/or Windows (CUDA). The server is a 2013 Xeon E5-2697 v2 (AVX, **no
  AVX2**, per Intel's spec page **(guess, not re-checked)**) with 3.8 GB RAM and no GPU. Whisper + Mimi + Piper for two
  bidirectional calls there is not realistic **(guess)**.
- `ssh -N -R 127.0.0.1:9092:127.0.0.1:9092 root@<server>` from the Mac makes the server's localhost:9092 reach the
  Mac gateway. No public port for Python, and the existing `-L 8800` tunnel keeps reaching the relay.
- New code: `src/kadem/gateway/` (AudioSocket server, per-call session, pairing, VAD, resampling). Encoders and
  decoders are reused from `kadem.edge` / `kadem.codecs`. The pure logic (frame parser, pairing table, VAD) is testable in
  CI, with no heavy imports at module top level.
- Contract: this is a new process and new messages. Per AGENTS.md, open an `ortak` issue that adds the gateway
  role to `docs/contract.md` before coding.

### 5.2 Steps and estimates (~10-12 h total)
1. **Organizers (owner, 15 min, before anything else).** Ask for: two extensions for our team with credentials (kept in the
   owner's `.env`, never in git); `codecs = alaw,ulaw`; `webrtc = yes` too if the fallback is wanted; the SIP register
   port and transport (UDP 5060? TCP?); how an outside phone reaches our extension (DID + IVR direct dial?);
   whether outbound calls are allowed; whether the PBX provides STUN/TURN for WebRTC.
2. **Asterisk install (owner approval: package on the shared team server; 30 min).** `apt install asterisk` (20.6.0).
   Before first start, replace the sample configs with minimal ones: `pjsip.conf` (transport on a non-default
   port, PBX-only `acl`, two wizard registrations with `contact_user`, endpoint `allow=!all,alaw,ulaw`,
   `rtp_symmetric/force_rport/rewrite_contact=yes`, `direct_media=no`), `rtp.conf` (100-port range),
   `extensions.conf` (context per gateway), `modules.conf` (`noload` chan_sip/IAX/ARI HTTP if unused). Confirm with
   `asterisk -rx "pjsip show registrations"`, which should say Registered.
3. **Echo test (15 min).** Dialplan `Answer(); Playback(hello-world); Echo()`. Call from a mobile phone and hear yourself.
   This proves SIP, RTP both directions, codec and NAT without any Python.
4. **AudioSocket loopback (1-1.5 h).** A small asyncio server on the server itself that echoes frames back with 20 ms pacing
   and writes the inbound audio to a WAV file. Check that the WAV is 8 kHz, at a sane level, with no gaps. Then move the
   server to the Mac behind `ssh -R`.
5. **Plain passthrough pair (1 h).** Gateway pairs extA↔extB and forwards raw PCM directly (no relay, no codecs).
   Two phones should talk. This is the baseline and the stage fallback.
6. **Through the relay with tiers (2-3 h).** Plug the 8k→24k/16k resamplers and VAD into the existing edge encode path
   and relay client. On receive: decode → 8 kHz → paced writer. Tier selection stays as is.
7. **Demo polish (1-2 h).** Waiting prompt, hangup propagation (one side hangs up → send `0x00` to the other), panel
   indicator for the "phone gateway" calls, telephone-band eval numbers.
8. **Fallback ready (parallel, optional, 2-3 h).** JsSIP page in the caller UI (option a) behind a flag, tested once.

### 5.3 Libraries and versions
- Server: `asterisk 1:20.6.0~dfsg+~cs6.13.40431414-2build5` (Ubuntu noble universe) with its `asterisk-modules`.
- Python (3.12): stdlib `asyncio` for AudioSocket; `numpy>=2.0` and `av>=13` (already deps) for PCM and resampling.
  No new dependency is needed for the recommended path.
- Fallback browser: `jssip@3.13.8` (vendored file under `web/`, no build step).
- Not recommended now: `aiortc` (1.16.0 if ever), `pyVoIP 1.6.8`, `pjsua2 2.12` (sdist), FreeSWITCH.

### 5.4 30-minute smoke test (owner runs it; check in this order)
| Min | Check | Pass condition | If it fails |
|---|---|---|---|
| 0-5 | Organizer data in hand: 2 extensions, register host/port/transport, how to dial them from outside | written in the local `.env` | stop; nothing else matters |
| 5-10 | On the server: `getent hosts cls.ncvav.com`; `nc -vz cls.ncvav.com 5060` (TCP) and a UDP REGISTER via Asterisk after install | resolves; TCP/UDP reachable | try TCP or TLS transport; ask the organizers for the port |
| 10-15 | `apt install asterisk`, minimal config, `pjsip show registrations` | `Registered`; the API's `extensionregstatus` would show our User-Agent (only the account owner can check that) | check auth user vs extension number, realm, `outbound_proxy`, NAT `external_signaling_address` |
| 15-20 | Mobile → DID → type extension A → `Echo()` | you hear yourself with <0.5 s delay, both ways | one-way audio: RTP blocked or wrong SDP address. Set `external_media_address`, `rtp_symmetric`, check the provider firewall. No ring: inbound route/IVR; ask the organizers |
| 20-25 | Switch the dialplan to `AudioSocket(${UUID()},127.0.0.1:9092)` with the echo/WAV-dump Python server | WAV is 8 kHz mono, speech audible, frames every 20 ms | no connection: Python server not listening, or tunnel down. Garbled: byte order (LE) or pacing |
| 25-30 | Two phones, extA and extB, passthrough pairing | both people hear each other | check pairing logic; fall back to option (a) for one side |

Do the echo test (min 15-20) first if time is short. It answers the two biggest unknowns, reachability and NAT, in
five minutes.

---

## 6. Risks (ranked)
1. **Shared PBX coordination.** Extensions, credentials, inbound route to our extension, outbound permission and
   WebRTC flag all belong to the organizers' shared account. Any change we would need (extension add, `webrtc: yes`, event URL)
   could collide with other teams. Mitigation: ask on day one for two dedicated extensions; use inbound-only;
   never set the event URL.
2. **RTP / SIP reaching the server and the "no port" rule.** Unknown provider firewall; Asterisk must listen on a SIP port
   and an RTP range, which `docs/server.md` currently forbids. Mitigation: owner decision, PBX-only ACL, small RTP
   range, TCP signalling, no ufw change; the echo test detects it in minutes; plan B is option (a') on the server or (a)
   on the Mac.
3. **Audio quality and compute.** 8 kHz narrowband input degrades Whisper and Mimi. Without push-to-talk, VAD errors cut
   utterances badly. The server cannot run the models. Mitigation: models stay on the Mac/Windows via the SSH reverse tunnel;
   re-measure WER on telephone-band audio; DTMF backup for utterance end.
4. Smaller: duplex echo (phones have AEC; our TTS feeding back is unlikely but possible); tunnel drop mid-demo (use
   `ServerAliveInterval`, autossh); AudioSocket pacing bugs (test with the WAV dump first).

## 7. Open questions for the owner
- May we install Asterisk and let it listen on one SIP port and a small RTP range on the team server (changes the
  `docs/server.md` rule)?
- Who asks the organizers for the two extensions and routing, and is outbound calling wanted at all?
- Do gateways run on the Mac only, or gateway B on the Windows (CUDA) machine? That needs a second `ssh -R` from Windows,
  and the current Windows key is restricted to `-L 8800` only.
