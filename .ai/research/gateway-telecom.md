# Kadem as a network-side gateway: telecom placement, codecs, evidence, metrics

Research brief for the jury demo (29 Nov 2026, 14:00). Written 28 Nov 2026. Every claim has a source URL.
Marked **[uncertain]** where the source is secondary, a news summary, a vendor claim, or where I could not
read the primary text. Numbers marked **[calc]** are my own arithmetic from cited inputs, not sourced figures.

**Framing check before anything else.** The brief describes Kadem as a *network-side gateway pair* serving
*ordinary phones with no app*. The repo README describes it as "a layer added to every voice call", with
the edge component being a caller app/browser page and "all models run on the device"
(`/Users/msgenan/projects/kadem/README.md`). The demo therefore shows the *gateway function* running in a
browser stand-in for the cell-site side. Say this out loud to the jury (see Q&A 3) rather than let them find it.

---

## 1. Where the function would sit in today's networks

### 1.1 Candidate insertion points

| Place | What exists there today | Fit for Kadem |
|---|---|---|
| **Cell-site side of the backhaul** (MEC host next to the eNB/gNB, or a box on the site router) | ETSI MEC deploys an edge host collocated with the base station and a local PSA UPF; local breakout diverts selected traffic to the local site ([ETSI WP24](https://www.etsi.org/images/files/etsiwhitepapers/etsi_wp24_mec_deployment_in_4g_5g_final.pdf); [3GPP edge computing](https://3gpp.org/technologies/edge-computing)). | Natural home of the "near" gateway: it sees the decoded voice before it enters the narrow link. No ETSI MEC document I found names voice transcoding as a use case **[uncertain: absence of evidence]**. |
| **Core side of the backhaul** (IMS media plane: IMS-AGW, TrGW, MRF, IM-MGW) | 3GPP already lets a TrGW, IMS-AGW or MRF act as the "controlled media resource" that transcodes between codecs ([TS 29.079 draft](https://3gpp.org/ftp/Email_Discussions/CT3/CT103/Rel18Promotion/29079-i00.doc)); IMS-AGW decides whether transcoding is needed and applies it between the two legs ([TS 23.334 §6.2.14 mirror](https://itecspec.com/spec/3gpp-23-334-6-2-14-access-transfer-procedures-with-media-anchored-in-ims-agw-atgw)); commercial SBCs transcode EVS/AMR-WB ([Oracle SBC EVS transcoding](https://docs.oracle.com/en/industries/communications/session-border-controller/8.4.0/configuration/evs-codectranscoding-support.html)). | The "far" gateway: re-expands Kadem tiers into AMR-WB/EVS for the rest of the network or the 112 PSAP. Architecturally this is *transcoding*, a known, specified role. |
| **Backhaul optimisation appliance** (2G Abis / 3G Iub optimisation over VSAT) | Comtech E1 RAN optimisation: lossless compression of Abis, removal of silence frames, target ~35% saving ([Comtech PDF](https://cdn.shopify.com/s/files/1/1094/0100/files/Comtech_RAN_Optimization.pdf)); iDirect SatHaul-XE claims up to 50% saving ([iDirect PDF](https://www.idirect.net/wp-content/uploads/2019/01/SatHaul-XE-Solution-Overview-2018.pdf)) **[vendor claims]**. "Local switching" keeps calls between users at the same remote site off the satellite ([ESA slides](https://connectivity.esa.int/sites/default/files/Session3e_Sundby.pdf); [Cell & Sat datasheet copy](https://www.scribd.com/document/548186646/Local-Switching-datasheet) **[secondary copy]**). | **Closest commercial precedent.** A pair of boxes on both ends of a satellite backhaul that shrinks voice. Kadem differs: those boxes are lossless or near-lossless (35-50%); Kadem is a *lossy, adaptive* step-down of 5x to 100x. |
| **Isolated / limited-backhaul operation for public safety** | 3GPP IOPS (TS 23.401 Annex K) keeps public-safety service running on eNBs that have lost backhaul or have "limited backhaul", using a local EPC ([TS 23.401 Annex K.1 mirror](https://itecspec.com/spec/3gpp-23-401-k-1-general-description-of-the-iops-concept); [TR 33.897](https://3gpp.org/FTP/tsg_sa/WG3_Security/TSGS3_82_Dubrovnik/SA_71_Input/specs/33897-d10.doc)); a 2025 Huawei CR proposes the same for 5GS ("5IOPS") ([S2-2506665](https://www.3gpp.org/ftp/Meetings_3GPP_sync/SA2/Inbox/DRAFTS/TEI20/S2-2506665r03%20was%20S2-2504753_23.501%20Implementation%20and%20deployment%20guildlines%20of%20the%20Isolated%20Operation%20for%20Public%20Safety%20in%205GS%20(5IOPS).doc)). | Kadem fills the gap IOPS leaves: IOPS keeps *local* calls alive; Kadem keeps calls *through* a thin backhaul alive (e.g. to 112). |
| **Disaster cells (COW / satellite-linked mobile sites)** | After 6 Feb 2023, 190 COWs plus 26 emergency communication vehicles (Türk Telekom backhaul and fixed voice) went to the region ([Paratic](https://paratic.com/deprem-bolgesindeki-2451-baz-istasyonu-calismiyor/) **[news]**); Vodafone TR said it sent 240+ mobile base stations ([Webtekno](https://www.webtekno.com/vodafone-neden-gunlerce-hizmet-veremediklerini-acikladi-h132182.html)). After Noto 2024, KDDI deployed 159 vehicle/portable base stations using Starlink backhaul ([Starlink KDDI case study](https://starlink.com/business/case-studies/kddi)); Docomo also adopted Starlink backhaul for base-station restoration ([Docomo](https://www.docomo.ne.jp/area/nwpr/feature_article01/)). BTK now requires, via 5G authorisations, **450 satellite-linked mobile base stations** to be ready within five years ([Teknoblog, 20 Oct 2026](https://teknoblog.com/btk-afetler-icin-450-mobil-baz-istasyonu-istiyor) **[news report of a BTK speech; official text not found]**). | **Best deployment story for Turkey:** Kadem is a software function on exactly those 450 satellite-backhauled sites, where the satellite share per site is the bottleneck. |

### 1.2 3GPP voice codecs and their floors (what an ordinary phone sends today)

| Codec | Lowest rate | Notes / source |
|---|---|---|
| AMR (NB) | **4.75 kbps** | "The lowest bitrate speech codec developed by 3GPP ... is the 4.75 kb/s mode of the AMR" ([3GPP TR 26.940 V20.1.0 §11.1.1](https://www.3gpp.org/ftp/specs/PDF/2026-09/Rel-20/26_series/26940-k10.pdf)); 8 modes 4.75-12.2 ([TS 26.071 page](https://www.3gpp.org/DynaReport/26071.htm)). |
| AMR-WB (HD Voice) | **6.6 kbps** | 9 modes 6.60-23.85; mandatory set 6.60/8.85/12.65 ([GSMA IR.36](https://www.gsma.com/newsroom/wp-content/uploads/2012/03/IR-36-v2-0.pdf); [Wikipedia AMR-WB](https://www.Wikipedia.org/wiki/AMR-WB)). |
| EVS | **5.9 kbps** (SC-VBR, NB/WB); 7.2 lowest constant rate; SWB from 9.6 | ([3GPP EVS news](https://www.3gpp.org/news-events/3gpp-news/evs-news); [TR 26.940 Table 7.1.1-1](https://www.3gpp.org/ftp/specs/PDF/2026-09/Rel-20/26_series/26940-k10.pdf)). |
| EVS channel-aware mode | 13.2 kbps (WB and SWB) | Improves frame/packet-loss resilience by sending partial redundancy; it does **not** lower the rate ([3GPP EVS news](https://www.3gpp.org/news-events/3gpp-news/evs-news)). |
| VoLTE codec mandate | AMR-NB minimum, AMR-WB recommended, EVS for SWB/FB | ([VoLTE overview](https://wikipedia.com/wiki/VoLTE) **[secondary]**). |

**How Kadem differs from the standard toolbox.** Operators can already (a) pick the lowest AMR/EVS mode,
(b) strip silence and compress headers on the backhaul (Abis/Iub optimisation), (c) switch local calls locally,
(d) run IOPS. All of these keep *waveform* voice at >= 4.75 kbps payload. Kadem adds two further steps below
that floor (neural codec at ~1.1 kbps, then a text+prosody "meaning" tier at ~0.12 kbps) and switches between
them automatically as the link narrows. 3GPP itself says around 1 kbps "novel AI-based paradigms appear to be
necessary" ([TR 26.940 §11.1.1](https://www.3gpp.org/ftp/specs/PDF/2026-09/Rel-20/26_series/26940-k10.pdf)).

---

## 2. Neural and very-low-rate speech codecs (chart data)

### 2.1 Comparison table (put this in the chart; log scale on bitrate)

| Codec | Type | Bitrate(s) kbps | Frame / delay | Source |
|---|---|---|---|---|
| AMR-WB (VoLTE HD) | 3GPP CELP | 6.6 - 23.85 (12.65 typical) | 20 ms | [GSMA IR.36](https://www.gsma.com/newsroom/wp-content/uploads/2012/03/IR-36-v2-0.pdf) |
| AMR-NB | 3GPP CELP | 4.75 - 12.2 | 20 ms | [TR 26.940](https://www.3gpp.org/ftp/specs/PDF/2026-09/Rel-20/26_series/26940-k10.pdf) |
| EVS | 3GPP | 5.9 - 128 | 20 ms | [3GPP EVS](https://www.3gpp.org/news-events/3gpp-news/evs-news) |
| Opus | IETF hybrid | 6 - 510 (narrowband at 6) | 20 ms typ. | [Google SoundStream blog](https://research.google/blog/soundstream-an-end-to-end-neural-audio-codec/); [Meta MLow](https://engineering.fb.com/2024/06/13/web/mlow-metas-low-bitrate-audio-codec/) |
| Opus 1.5 (LACE/NoLACE, DRED) | Opus + ML decoder enhancement and deep redundancy | same bitstream; DRED experimental, 1.5 and 1.6 incompatible | | [Opus 1.5 demo](https://opus-codec.org/demo/opus-1.5); [libopus 1.5 release](https://opus-codec.org/release/stable/2024/03/04/libopus-1_5.html) |
| Iridium voice | AMBE (DVSI) | **2.4** | | [sigidwiki Iridium](https://sigidwiki.com/wiki/Iridium) |
| Thuraya (GMR-1) | AMBE | **4.0** | | [DVSI satellite page](https://dvsinc.com/soft_products/satellite.shtml) **[vendor]** |
| Inmarsat BGAN demo | AMBE+2 | 2.4 | | [Satnews 2009](https://satnews.com/2009/10/06/triagnosys-in-good-voice-with-bgan/) **[demo, not commercial rate]** |
| MELP/MELPe (NATO) | vocoder | 2.4 / 1.2 / 0.6 | 22.5-90 ms | [TR 26.940 Table 7.1.1-1](https://www.3gpp.org/ftp/specs/PDF/2026-09/Rel-20/26_series/26940-k10.pdf) |
| Codec2 | open vocoder | 0.45 - 2.4 (table) | 20-40 ms | same TR table |
| Microsoft Satin | AI-assisted, Teams/Skype | 6 (SWB) - 36 | | [Microsoft Teams blog](https://techcommunity.microsoft.com/t5/microsoft-teams-blog/satin-microsoft-s-latest-ai-powered-audio-codec-for-real-time/ba-p/2141382) |
| Meta MLow | CELP-based, WhatsApp/Messenger/IG | 6 (WB) | | [Meta engineering](https://engineering.fb.com/2024/06/13/web/mlow-metas-low-bitrate-audio-codec/) |
| Google Lyra V2 (SoundStream) | neural | 3.2 / 6 / 9.2 | 20 ms | [Google OSS blog](https://opensource.googleblog.com/2022/09/lyra-v2-a-better-faster-and-more-versatile-speech-codec.html) |
| SoundStream | neural | "3 kbps beats Opus at 12" | | [Google Research blog](https://research.google/blog/soundstream-an-end-to-end-neural-audio-codec/) |
| Meta EnCodec | neural | 1.5 / 3 / 6 / 12 (24 kHz) | 13.3 ms | [EnCodec paper](https://export.arxiv.org/pdf/2210.13438) |
| **Kyutai Mimi (Kadem tier 2)** | neural, semantic+acoustic | **1.1** (8 codebooks x 2048 at 12.5 Hz); 0.55 listed too | **80 ms** frame and stride | [Moshi paper §3.3.1](https://arxiv.org/html/2410.00037v1); [HF model card](https://huggingface.co/kyutai/mimi); [TR 26.940 table](https://www.3gpp.org/ftp/specs/PDF/2026-09/Rel-20/26_series/26940-k10.pdf) |
| Research tokenizers (FocalCodec, TS3, TAAE, WavTokenizer, ...) | neural | 0.16 - 1.0 | 20-80 ms | [TR 26.940 Table 7.1.1-1](https://www.3gpp.org/ftp/specs/PDF/2026-09/Rel-20/26_series/26940-k10.pdf) |
| **Kadem tier 3 ("meaning packet")** | STT + prosody + fields, TTS at far end | **~0.12** (150 B / 10 s) **[calc]** | utterance-level (seconds) | Kadem design |

Quality claims worth quoting (all from the codec owners, not independent):
- SoundStream at 3 kbps outperforms Opus at 12 kbps and approaches EVS at 9.6 kbps ([Google Research](https://research.google/blog/soundstream-an-end-to-end-neural-audio-codec/)).
- Lyra V2 at 3.2/6/9.2 kbps is roughly on par with Opus at 10/13/14 kbps (MUSHRA) ([Google OSS blog](https://opensource.googleblog.com/2022/09/lyra-v2-a-better-faster-and-more-versatile-speech-codec.html)).
- MLow: POLQA MOS 3.9 vs 1.89 for Opus at 6 kbps WB ([Meta](https://engineering.fb.com/2024/06/13/web/mlow-metas-low-bitrate-audio-codec/); [InfoQ](https://www.infoq.com/news/2024/08/meta-mlow-audio-codec)).
- **Independent, standards-grade:** in 3GPP listening tests "some of the evaluated AI codecs starting from 0.98 kb/s match the quality of AMR-WB at 12.65 kb/s on clean speech"; at low SNR they degrade; music fails around 1 kb/s ([TR 26.940 §11.1.2](https://www.3gpp.org/ftp/specs/PDF/2026-09/Rel-20/26_series/26940-k10.pdf)). This is the single strongest citation for Kadem tier 2.

### 2.2 Standards activity on AI codecs

- **3GPP SA4 FS_ULBC -> TR 26.940 "Study on Ultra Low Bit rate Speech Codecs" (Rel-20)**, scope: IMS voice over GEO satellite ([TR 26.940 V20.1.0, 2026-09](https://www.3gpp.org/ftp/specs/PDF/2026-09/Rel-20/26_series/26940-k10.pdf)). Key conclusions (§11):
  - voice around **1 kbps is necessary** for reasonable GEO NB-IoT capacity; 3GPP has no codec there today;
  - **no evaluated technology is deployable yet**: they "often lack necessary features such as PLC", have "high complexity numbers, large models, and/or non-causality", and lack conformance definitions;
  - packetisation (bundling) of **80 ms and 160 ms** recommended; 320 ms rejected for latency; GEO adds ~270 ms one-way;
  - **transcoding remains necessary** where GEO users talk to terrestrial users on legacy codecs (§11.1.5.1) - this is literally Kadem's far-end gateway role;
  - the GEO uplink in the primary scenario is ~1-3 kbps ([S4-252108 P-doc draft](https://www.3gpp.org/ftp/Meetings_3GPP_SYNC/SA4/Inbox/Drafts/Audio/S4-252108_FS_ULBC_P-doc_v0.4.0.docx) **[draft; via search summary]**).
- **SA#112 (June 2026)** approved TR 26.940 v1.0.0 (SP-260421) and a **new WID "Ultra Low Bitrate Speech Codec for Voice over GEO"** (SP-260696); Samsung/Verizon/KT's "Principles for standardizing an AI based codec for ULBC" was only *noted* (SP-260609), with a Dolby/Nokia/Ericsson/Fraunhofer counter-paper (SP-260623) ([SA#112 TdocsByAgenda](https://www.3gpp.org/ftp/tsg_SA/TSG_SA/TSGS_112_Singapore_2026-06/TdocsByAgenda.htm)). So *whether* the new 3GPP codec will be AI-based is still contested.
- **Timing:** Rel-20 expected to complete June 2027; 6G WI approval planned at RAN#115 (March 2027) ([Qualcomm Rel-20 overview](https://www.qualcomm.com/content/dam/qcomm-martech/dm-assets/documents/3GPP-Release-20.pdf) **[via search summary]**).
- **IETF:** ML codec / speech enhancement discussions at IETF 119 ([slides](https://datatracker.ietf.org/meeting/119/materials/slides-119-mlcodec-speech-enhancement-00)) **[not read in detail]**.

### 2.3 Satellite / NTN voice reality
- Legacy satellite phones run 2.4-4 kbps vocoders (Iridium, Thuraya, above).
- Direct-to-phone LEO: T-Mobile T-Satellite (Starlink) launched texting July 2025 and app-based calling Oct 2025; **native cellular voice still not launched** per 2026 secondary guides ([TeslaNorth](https://teslanorth.com/2025/10/02/t-mobile-rolls-out-starlink-powered-satellite-data-and-calling-for-phones); [skipcall guide](https://skipcall.io/en/blog/starlink-phone-calls.md) **[secondary]**). Skylo has demoed narrowband satellite voice ([The Register](https://www.theregister.com/2025/08/28/skylo_satellite_voice_calls)).
- Implication: on thin satellite links the industry is converging on ~1-2.4 kbps voice. Kadem's tier 2 sits in that band; tier 3 is an order of magnitude below.

---

## 3. Disaster evidence

### 3.1 Türkiye, 6 February 2023 (Kahramanmaraş)
- **Scale:** of 8,900 base stations of the three operators in the region, **2,451 were out of service** after heavy damage ([Paratic](https://paratic.com/deprem-bolgesindeki-2451-baz-istasyonu-calismiyor/) **[news, citing operator association m-TOD]**).
- **Turkcell:** "1,600 of our 3,200 base stations were cut in one way or another that day", ~13% could not be repaired for a while - Turkcell network director at the TBMM Earthquake Research Commission ([BirGün, 30 Mar 2023](https://www.birgun.net/haber/kesintisiz-iletisim-olmayacak-itirafi-426693)).
- **Causes:** power outage was the primary cause; generators gave **3-4 hours** on average ([Post-Earthquake Assessment report excerpt hosted by TELKODER, p. 86-87](https://telkoder.org.tr/wp-content/uploads/2023/03/2023-KahramanmarasandHatayEarthquakesReport.pdf) **[appears to be the Presidency of Strategy and Budget report; attribution uncertain]**); rooftop sites collapsed with buildings; fuel shortage and road congestion delayed COWs; operators had no priority for power, fuel or roads ([Vodafone TR CEO via Webtekno](https://www.webtekno.com/vodafone-neden-gunlerce-hizmet-veremediklerini-acikladi-h132182.html); [BirGün](https://www.birgun.net/haber/kesintisiz-iletisim-olmayacak-itirafi-426693)).
- **Transmission / backhaul:** one tier-1 Turkish operator saw **70 fibre and 604 trail interruptions within 2 minutes** of the first shock (normal: 102 fibre and 583 trail per *day*), 16,480 alarms in 2 minutes, outages over an area covering 15.6% of the population ([TM Forum](https://inform.tmforum.org/features-and-opinion/how-network-resilience-ensures-connectivity-amid-crisis/)). Fibre routes out of Hatay were reported cut or insufficient ([Cumhuriyet](https://www.cumhuriyet.com.tr/ekonomi/turkiyede-gsm-operatorleri-depreme-ne-kadar-hazirlikli-2051721) **[expert opinion]**).
- **BTK's position:** base-station damage was only a small part of the problem ([Webtekno](https://www.webtekno.com/btk-baz-istasyonlari-sorunun-kucuk-kismi-h133349.html); [Sol](https://haber.sol.org.tr/haber/deprem-bolgesindeki-sebeke-sorununda-btk-altyapiyi-sucladi-baz-istasyonlarindan-kaynaklanmadi)) **[news summaries; contested]**.
- **Response:** 190 COWs + 26 emergency communication vehicles ([Paratic](https://paratic.com/deprem-bolgesindeki-2451-baz-istasyonu-calismiyor/)); VSAT terminals, COWs, generators sent ([assessment report](https://telkoder.org.tr/wp-content/uploads/2023/03/2023-KahramanmarasandHatayEarthquakesReport.pdf)); Huawei: 3,000+ sites damaged affecting 13 million people, 1,900 restored in 72 h, 3,000+ in a month, 94% of areas ([Huawei](https://www.huawei.com/en/sustainability/the-latest/stories/restoring-networks-after-major-earthquake-in-turkey) **[vendor]**). ITU Disaster Connectivity Maps showed mobile data at ~80% of normal right after ([ETC SitRep #1](https://etcluster.org/sites/default/files/documents/ETS%20Turkiye%20SitRep-2023-02-17-%231.pdf) **[via search summary; PDF returned 403]**). The government declined Starlink, saying Turkey had enough satellite capacity ([Fortune](https://fortune.com/2023/02/06/turkey-turns-down-musk-offer-send-starlink-broadband-gear-deadly-quake-kills-hundreds/)).
- **Rules that existed:** the Disaster and Emergency Response Services Regulation art. 28(4) puts sufficient mobile and backup communication in disaster areas on operators ([BirGün, 10 Feb 2023](https://www.birgun.net/haber/gsm-operatorleri-sinavi-gecemedi-420871)); an investigation into the operators was opened ([Hürriyet Daily News](https://hurriyetdailynews.com/disruptions-in-gsm-services-after-quake-to-be-investigated-181330)).

**What this means for Kadem (honest):** the dominant failure in 2023 was *power and physical site loss*, which
no codec fixes. Kadem addresses the *next* layer: the surviving or emergency sites (COWs, satellite-linked
sites, generators running) whose backhaul is thin, cut to a microwave/satellite fallback, or congested.

### 3.2 Other disasters
- **Noto, Japan, Jan 2024:** extensive fibre failures ([KDDI MWC 2024](https://www.kddi.com/extlib/files/english/mwc2024/pdf/Presentation_03.pdf)); KDDI used 159 vehicle/portable base stations on Starlink backhaul, emergency restoration in 15 days, full in 81 ([Starlink KDDI](https://starlink.com/business/case-studies/kddi)); 97% of base stations in six northern towns back by end of May ([MIC White Paper 2024](https://www.soumu.go.jp/johotsusintokei/whitepaper/eng/WP2024/pdf/01-chap1_sec2.pdf)).
- **Hurricane Maria, Puerto Rico, 2017:** over 95% of cell sites out (FCC, 21 Sep 2017); peak 96% (GAO) ([GAO-21-297](https://www.gao.gov/assets/gao-21-297.pdf); [FCC status report](https://docs.fcc.gov/public/attachments/DOC-347073A1.pdf)).

---

## 4. Regulation and adoption path (roadmap, not legal advice)

| Step | Why it matters | Source |
|---|---|---|
| **Pilot as a disaster-mode function on BTK's 450 satellite-linked mobile base stations** | BTK is already making operators hold satellite-backhauled deployable sites; capacity per site is the bottleneck Kadem attacks. | [Teknoblog](https://teknoblog.com/btk-afetler-icin-450-mobil-baz-istasyonu-istiyor) **[news]** |
| **Start with 112 calls only** | Emergency calls are a universal-service item and failure to meet emergency-call obligations is sanctionable, so emergency is where operators most need a fallback. Scope limits privacy exposure. | [Law 5369 Universal Service](https://www.alomaliye.com/2005/06/25/5369-sayili-kanun-evrensel-hizmet-kanunu); [BTK sanctions regulation](https://www.lexpera.com.tr/mevzuat/yonetmelikler/bilgi-teknolojileri-ve-iletisim-kurumu-idari-yaptirimlar-yonetmeligi) **[via search summary]** |
| **Privacy and confidentiality review** | Tier 3 transcribes speech inside the network. BTK's electronic-communications personal data regulation governs traffic/location data and consent; a transcript is more sensitive than traffic data. Needs explicit legal basis (likely limited to declared emergency and 112). | [BTK personal-data regulation draft (2020)](https://btk.gov.tr/uploads/boarddecisions/kamuoyu-gorusu-alinmasi-elektronik-haberlesme-sektorunde-kisisel-verilerin-islenmesi-ve-gizliligin-korunmasina-iliskin-yonetmelik/77-2020-web.pdf) **[draft text; final version not checked]** |
| **Location: carry AML-style fused location in the meaning packet** | EU AML sends a fused GNSS/Wi-Fi/cell location to the PSAP over SMS/HTTPS automatically ([EENA AML](https://eena.org/pages/aml)); EU Delegated Reg. 2023/444 requires Member States to set caller-location accuracy criteria and NG112 roadmaps ([EUR-Lex 2023/444](https://eur-lex.europa.eu/eli/reg_del/2023/444/oj/eng)). **I found no confirmation that Türkiye's 112 receives AML/ELS** **[uncertain]**; Türkiye's newer channel is the Interior Ministry's "Hayat 112 Acil" app with location, photo, video ([NTV](https://www.ntv.com.tr/turkiye/ihbarda-dijital-donem-basladi-hayat-112-acil-yarim-milyon-cebe-girdi-1726065)). | as cited |
| **Analogy the regulator already accepts: eCall** | eCall sends a Minimum Set of Data (location, VIN, direction, time) alongside the voice call, in-band over the voice channel; MSD is capped at 140 bytes ([3GPP TS 26.267 via GlobalSpec](https://standards.globalspec.com/std/10202824/ts-126-267); [EN 15722](https://knowledge.bsigroup.com/products/intelligent-transport-systems-esafety-ecall-minimum-set-of-data-msd); 140 B from [patent quoting requirements](https://image-ppubs.uspto.gov/dirsearch-public/print/downloadPdf/10856118) **[uncertain]**). BTK already has a 2018 decision on CLI for eCall calls ([BTK decision PDF](https://www.btk.gov.tr/uploads/boarddecisions/arayan-hat-bilgisi-cli-kullanimina-iliskin-usul-ve-esaslar-da-degisiklik-e-call-cagrilari/115-10-arayan-hat-bilgisi-cli-kullanimina-ilis-usul-ve-esaslar-da-deg-e-call-cagrilari-12-04-2018.pdf)). | Kadem tier 3 = "eCall MSD for people", ~150 B per 10 s. |
| **EU accessibility: text to 112** | The European Accessibility Act applies from 28 June 2025; 112 must handle real-time text, with a possible extension to 28 June 2027 ([EENA](https://eena.org/news/european-accessibility-act-begins-applying-across-the-eu/)). PSAPs that must accept RTT can already consume text from Kadem tier 3. | as cited |
| **Standards path** | IMS Data Channel (WebRTC data channel inside an IMS call, TS 26.114, GSMA NG.134) is a standard way to carry meaning packets alongside a call ([GSMA NG.134 v5.0](https://www.gsma.com/newsroom/wp-content/uploads//NG.134-v5.0.pdf); [TR 26.814 draft](https://www.3gpp.org/ftp/Meetings_3GPP_SYNC/SA4/Inbox/Drafts/RTC/S4-260369_3GPP-TR_26.814_DCE_0.1.0.docx)); the new 3GPP ULBC work (Rel-20) defines the ~1 kbps codec slot ([SA#112](https://www.3gpp.org/ftp/tsg_SA/TSG_SA/TSGS_112_Singapore_2026-06/TdocsByAgenda.htm)). Contributions to SA4 via an operator or vendor member. | as cited |
| **Energy is a precondition** | EPDK (Jan 2025) prioritises power connections for telecom infrastructure in disaster areas ([alomaliye](https://www.alomaliye.com/?p=166161) **[secondary]**). Kadem only helps sites that have power. | as cited |

Note: post-2023 calls for national roaming in disasters were made (Union of Turkish Bar Associations, cited in
[BMO report](https://www.bmo.org.tr/wp-content/uploads/2023/10/BMO-Deprem-Raporu.pdf)); I could not confirm an
enacted national-roaming rule **[uncertain]**.

---

## 5. Metrics for a convincing, honest live demo

### 5.1 Reference arithmetic **[calc]**

Payload only (codec bits):

| Tier | Payload rate | Bytes per 10 s speech | Calls per 1 Mbps (payload) |
|---|---|---|---|
| AMR-WB 12.65 (today's VoLTE HD) | 12.65 kbps | 15,813 B | 79 |
| Kadem tier 1, Opus 6 kbps | 6 kbps | 7,500 B | 167 |
| Kadem tier 2, Mimi | 1.1 kbps (12.5 frames/s x 88 bits) | 1,375 B | 909 |
| Kadem tier 3, meaning packet | ~0.12 kbps | ~150 B | ~8,300 |

On the wire it is different, and a telecom juror will know it. Minimum IPv4+UDP+RTP is 40 B per packet, and
GTP-U tunnelling on the backhaul adds about 36 B more (outer IPv4 20 + UDP 8 + GTP-U 8), so about 76 B per
packet before IPsec. Rough results:
AMR-WB 12.65 @20 ms ~44 kbps (~23 calls/Mbps); Opus 6 @20 ms ~36 kbps (~27/Mbps); Mimi in 320 ms bundles
(44 B payload) ~3.0 kbps (~330/Mbps); tier 3 one packet per 10 s ~0.18 kbps (~5,500/Mbps).
**Lesson:** below ~2 kbps, headers cost more than the voice. A gateway *pair* can multiplex many calls into
one tunnel packet and compress headers, as Abis optimisers do ([Comtech](https://cdn.shopify.com/s/files/1/1094/0100/files/Comtech_RAN_Optimization.pdf)).
Say this as a design point. Show measured wire bytes from the relay, not only the codec rate.

### 5.2 Suggested headline numbers (pick 3-4)
1. **Bytes per 10 s of the same sentence, per tier** (7,500 -> 1,375 -> ~150 B; a 50x step from tier 1 to tier 3). Live: speak one sentence, show a log-scale bar per tier with *measured* bytes from the relay counters.
2. **Calls that reach 112 on the same narrowed link, Kadem off vs on** (the existing 40-caller loadgen demo). Live: two counters side by side plus time-to-first-report at the centre. This is the outcome metric.
3. **Intelligibility kept: WER per tier on Turkish sentences** (`kadem.eval`), plus **key-field accuracy** (location, injured count) for tier 3. Show the reference sentence, the far-end transcript and the WER, including a bad case.
4. **Latency per tier, measured end to end** (speech end -> playout at the far side). Be explicit that tier 3 is utterance-level (seconds, push-to-talk), not duplex. Planning reference: ITU-T G.114 says 400 ms one-way should not be exceeded for general planning, below 150 ms is mostly unaffected ([ITU-T G.114 summary](https://www.itu.int/dms_pubrec/itu-t/rec/g/T-REC-G.114-200305-I!!SUM-HTM-E.htm)); GEO alone adds ~270 ms one-way ([TR 26.940 §11.1.4.2](https://www.3gpp.org/ftp/specs/PDF/2026-09/Rel-20/26_series/26940-k10.pdf)).

Secondary metrics worth one line each: packet-loss tolerance (play a call at 5/10/20% loss per tier), tier
switch time when the link slider moves, and an objective quality estimate (e.g. ViSQOL/UTMOS) labelled
"objective estimate, not MOS". 3GPP says subjective testing (ITU-T P.800 ACR) stays the "golden reference"
and objective metrics are not recommended for codec selection ([TR 26.940 §9.1.4.3](https://www.3gpp.org/ftp/specs/PDF/2026-09/Rel-20/26_series/26940-k10.pdf)).
If time allows, a 30-second jury mini-ACR (raise 1-5 fingers after each tier sample) is honest and memorable.

**Honesty rules for the slides:** label every number measured vs calculated; state that the network is
simulated (`kadem.relay`); state the sentence set and the voices (Piper TTS vs real recordings); do not call
WER "quality".

---

## 6. Positioning statement and likely jury questions

### 6.1 Positioning (one paragraph)
When an earthquake cuts the fibre, the cell sites that survive, or the satellite-linked mobile sites
operators bring in, are left with a backhaul too thin for normal calls, and calls to 112 fail exactly when
they matter most. Kadem is a gateway pair, one at the cell site and one at the core, that keeps an ordinary
phone call going as the link narrows. It steps the call down from Opus voice (6 kbps) to a neural codec
(1.1 kbps) and finally to "meaning packets" of text, tone and key fields (about 150 bytes per 10 seconds),
re-spoken on the far side, so one satellite link carries tens of times more callers. It needs no new phone
and no app. It fits where networks already transcode (IMS media gateways, satellite-backhaul optimisers), and
it targets the ~1 kbps band that 3GPP's own Rel-20 study says AI codecs are needed for and that BTK's 450
satellite-linked disaster sites will need. The 112 operator always decides; Kadem only makes sure the call
gets through.

### 6.2 Five likely jury questions, short honest answers
1. **"Why not just bring more satellite / Starlink capacity?"** Do that too. Kadem multiplies whatever capacity there is. Satellite backhaul on a mobile site is shared and finite, and 3GPP's GEO voice scenario budgets ~1-3 kbps per user uplink ([TR 26.940](https://www.3gpp.org/ftp/specs/PDF/2026-09/Rel-20/26_series/26940-k10.pdf)). In 2023 the bottleneck also included power and roads, which Kadem does not solve.
2. **"Tier 3 isn't a phone call any more. What is lost?"** Voice identity, background sound and nuance; ASR mistakes are possible. That is why it is the last tier, used only when the alternative is no call; prosody fields and key fields (location, injured) are kept; the operator sees the transcript and can ask back. We show WER and a failure case.
3. **"You say ordinary phones and no app, but the demo is a browser app."** Right. The demo runs the cell-site gateway's job in a browser so we can show it in a hall. In a network the near gateway sits on the site router or a MEC host and takes the phone's normal AMR/EVS stream; the far gateway re-expands to AMR/EVS at the core, the transcoding role IMS media gateways already have ([TS 29.079](https://3gpp.org/ftp/Email_Discussions/CT3/CT103/Rel18Promotion/29079-i00.doc)). We have not integrated with a real eNB/IMS.
4. **"Do neural codecs work in Turkish, in noise, on cheap hardware?"** Partly unknown. Mimi's card gives no language list ([HF](https://huggingface.co/kyutai/mimi)) and Moshi is English-focused, so we *measure* Turkish WER rather than assume it. 3GPP found ~1 kbps AI codecs match AMR-WB on clean speech but degrade at low SNR, and need more compute than today's codecs ([TR 26.940 §11.1.2-11.1.3](https://www.3gpp.org/ftp/specs/PDF/2026-09/Rel-20/26_series/26940-k10.pdf)). Running on the gateway rather than the phone is what makes the compute feasible.
5. **"Is transcribing calls inside the network legal and private?"** It would need a legal basis. We propose a narrow scope: only in declared disaster mode, starting with 112 calls, models on the operator's own hardware, no cloud, no storage beyond what the 112 record already keeps. That is a roadmap item for BTK and legal review, not something we claim is solved ([BTK personal-data regulation draft](https://btk.gov.tr/uploads/boarddecisions/kamuoyu-gorusu-alinmasi-elektronik-haberlesme-sektorunde-kisisel-verilerin-islenmesi-ve-gizliligin-korunmasina-iliskin-yonetmelik/77-2020-web.pdf)).

Backup question: **"Isn't 3GPP already doing this?"** For one piece. Rel-20 ULBC defines a ~1 kbps codec for
phones talking directly to GEO satellites; the work item was approved in June 2026 and it is still open
whether it will be AI-based ([SA#112](https://www.3gpp.org/ftp/tsg_SA/TSG_SA/TSGS_112_Singapore_2026-06/TdocsByAgenda.htm)).
It needs new phones and years. Kadem works with today's phones, on the backhaul, and adds the meaning tier,
which no standard covers.

---

## Open items / not verified
- Per-operator base-station counts and any backhaul-loss percentage for 2023: no official BTK report found.
- Whether Türkiye 112 receives AML/ELS location: not confirmed.
- Exact text of BTK's 450-site obligation: only a news report of a speech.
- eCall MSD 140-byte figure: from a patent quoting requirements; check EN 15722 / TS 26.267.
- ETC SitRep "80% of normal" figure: from a search summary; the PDF returned 403.
- Mimi training languages and quality numbers (Moshi paper Table 3) not read.
