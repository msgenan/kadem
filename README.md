<p>
<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/hero-phone.jpg">
  <img src="docs/assets/hero.jpg" width="100%" alt="Kadem, a pair of gateways. The headline says, in Turkish: when the link narrows, the call should not drop. A hand holds a phone with signal bars on its screen, on an Istanbul street at night.">
</picture>
</p>

# Kadem

A phone call that does not drop when the link narrows. Kadem sits on the narrow link between two ordinary phones: it
measures the link all the time, shrinks the call to a size the link can carry, and grows it back when the link recovers.
Nothing is installed on the phones; people just make a call.

After a disaster a base station can stay up while the link behind it narrows. An ordinary call no longer fits: it drops,
or the sound does not get through.

**What was shown**

- **The call did not drop.** In two full rounds with two real phones the link was narrowed and opened again, and the
  relay dropped 0 frames.
- **All 40 of 40 synthetic callers got through,** against 4 without Kadem. One 32 kbps link, dry run.
- **From 64 kbps to 0.12 kbps.** Telephone audio is 64 kbps; the meaning packet of the narrowest tier was measured at
  0.12 kbps. That tier carries no sound, only the text of what was said, which is read aloud on the other side.

[Slides](docs/presentation/sunum.pdf) · [Measurements](#measurements) · [Run it](#run-it) · [Q&A](docs/qa.md)

Built by **Muhammed Sabit Genan** ([@msgenan](https://github.com/msgenan)) and **Salih Adıgüzel**
([@salihagz](https://github.com/salihagz)) for the IZUVERSE Hackathon (İZÜ IEEE, 28-29 November 2026), with Python 3.12+,
FastAPI, Asterisk AudioSocket, Opus, Mimi, Whisper and Piper. The slides, the figures and the documents under `docs/` are
in Turkish.

## Three tiers

<p>
<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/tier-ladder-phone.svg">
  <img src="docs/assets/tier-ladder.svg" width="100%" alt="A narrowing band: today's telephone audio 64 kbps, tier 1 Opus 6.21, tier 2 Mimi 1.15, tier 3 meaning packet 0.12 kbps. Below it the stage schedule: link 64, 10, 4, 0.6, 4, 64 kbps; tiers 1, 1, 2, 3, 2, 1.">
</picture>
</p>

| Tier | What is sent | Data rate (codec) | What the other side hears |
|---|---|---|---|
| 1 · Normal voice | Opus, telephone band | 16 kbps, down to 6 kbps as the link narrows | Normal telephone audio |
| 2 · Neural codec | Mimi codes (16 codebooks on stage) | 2.2 kbps (16), floor 1.1 kbps (8) | The same person's voice, less clear |
| 3 · Meaning | No sound: text, speaking rate and key fields | ~0.1-0.15 kbps | Each sentence read aloud by Piper when it ends |

Each direction of the call has its own tier, so one can step down while the other stays. Tier 3 works like push-to-talk:
a sentence is turned into text when the speaker pauses, and read on the other side. The rates in the table come from
section 3 of [docs/contract.md](docs/contract.md) and are codec rates, without packet headers.

<details>
<summary>Why three tiers</summary>

Each tier works on a link the one before it does not fit, and gives up something the one before it carried:

- **Tier 1** is telephone quality, with a floor of 6 kbps. Below that, Opus arrives in pieces.
- **Tier 2** compresses the voice to 1.1-2.2 kbps with a neural codec (Mimi). Words get blurry, but the voice, its tone
  and who is speaking remain. It fits a link ~3-5 times narrower than tier 1.
- **Tier 3** sends no sound at all, only what was said (as text) and how fast. It fits a link ~10-20 times narrower than
  tier 2. The voice is lost, the words are not.

Two tiers are not enough: going straight from 1 to 3 would lose the voice and the person while the link could still carry
1-2 kbps. More are not needed: each step narrows the call by roughly 3-20 times, and the rates in between are handled
inside a tier (16 → 6 kbps in tier 1, 16 → 8 codebooks in tier 2).

</details>

Where it could be used: the backhaul of base stations after an earthquake or a flood, rural and weak coverage, satellite
links where every byte is expensive, and crowded places such as stadiums and rallies.

## Architecture

<p>
<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture-phone.svg">
  <img src="docs/assets/architecture.svg" width="100%" alt="The architecture of Kadem: two phones reach Asterisk on the server through a telephone exchange; Asterisk gives each phone leg to its own gateway over AudioSocket; the narrow link between the two gateways is the relay on the server, with a-b and b-a as two separate directions.">
</picture>
</p>

- **The exchange** calls both phones and hands their legs to Asterisk on the server, which passes the audio to the
  gateways over AudioSocket.
- **A gateway** sends its own phone's voice over the narrow link and plays what arrives to its phone. The sending gateway
  measures the link from acknowledgements, picks its tier, turns the speech into text locally (Whisper), and sends that
  text next to the voice in every tier. In tier 3 only the text is sent, and the receiving gateway reads it with Piper.
- **The relay** is the narrow link itself. Its bandwidth, delay and loss are set live, and on stage it is narrowed on a
  schedule. A call steps up only when the relay sets aside room for the higher tier (contract 4.2, 8.4).

In a real network the near gateway would run on the edge server of the base station (MEC) and the far one in the
operator's voice core (IMS). In the demo, laptops take their place. Components, messages and the packet format:
[docs/contract.md](docs/contract.md).

## Measurements

**Not dropping.** Two full rounds with two real phones (28 Nov 22:39 and 29 Nov 04:48): 1 → 2 → 3 → 2 → 1 in both
directions, the call did not drop, 0 frames dropped at the relay (0 of 7,510 in the first round). Source:
`.ai/progress.md`, 22:45 and 05:15.

**How many calls fit on the same link.** A 32 kbps link, 40 synthetic callers, dry run. Source:
[docs/demo.md](docs/demo.md), scene 2.

| | Without Kadem | With Kadem |
|---|---|---|
| Got through | 4 / 40 | 40 / 40 |
| Attempts that heard busy | 216 | 0 |

**Bytes and word error rate (WER) per tier.** Real voices, telephone band.

| Tier | Bytes / 10 s | kbps | WER | Delay |
|---|---|---|---|---|
| source: G.711 8 kHz | 80,000 | 64.00 | 13.8% | 0 (direct bridge) |
| 1 Opus 6 kbps | 7,768 | 6.21 | 25.8% | ~380 ms one way (#190) |
| 2 Mimi 8 codebooks | 1,442 | 1.15 | 46.3% | streamed; not measured |
| 2 Mimi 16 codebooks | 2,852 | 2.28 | 25.8% | streamed; not measured |
| 3 Meaning packet | 149 | 0.12 | 13.8% | 3.34 s from the end of speech to hearing it (median, taking turns, one machine; #130, measurement 2) |

The WER of tier 3 equals the source because the packet carries the text itself. In tier 2, 16 codebooks take twice the
bytes of 8 (~40% of Opus) and give the same WER as Opus at 6 kbps, so 16 is the default (#204). Tier 1 at 16 kbps was not
measured for this table.

<details>
<summary>How it was measured</summary>

- Source: #17, Salih's run of 29 Nov 08:50, `python -m kadem.eval --telephone --voices sahip,salih`. Two human voices,
  11 + 12 sentences; telephone band means an 8 kHz recording and G.711 mu-law.
- WER with Whisper large-v3-turbo, with numbers and punctuation normalized.
- Delay: the one-way delay Kadem adds from Asterisk to Asterisk in the A → B direction (#190).

</details>

## Run it

You need [uv](https://docs.astral.sh/uv/) and Python 3.12, which uv installs. ffmpeg is not needed; PyAV brings its own.

```sh
uv sync --extra models --extra mac     # macOS (Apple Silicon)
uv sync --extra models --extra cuda    # Windows / Linux, NVIDIA GPU
uv run python scripts/fetch_models.py  # downloads the models to the local cache (~3 GB)
```

- **Without a telephone exchange** (one machine, two fake phones): [docs/demo.md](docs/demo.md), "Yedek: santralsiz iki
  sahte telefon".
- **The stage demo** (exchange, server, two gateways): the order of steps is in [docs/demo.md](docs/demo.md), the
  exchange and tunnels in [docs/gateway.md](docs/gateway.md), the relay server in [docs/server.md](docs/server.md).
- **On Windows,** known problems and their fixes are in [docs/windows.md](docs/windows.md).

<details>
<summary>Short commands of the stage demo</summary>

```sh
uv run python -m kadem.gateway --name b --peer-to a     # Windows
uv run python -m kadem.gateway --name a --peer-to b     # Mac
uv run python scripts/stage_link.py --steps 20:64:0:20,20:10:0:20,20:4:0:20,40:0.6:0:20,20:4:0:20,60:64:0:20
```

The dashboard is at `http://127.0.0.1:8800/dashboard`. Addresses, extension numbers and passwords are not in the
repository.

The first version, an app demo with a caller page in the browser, a 112 emergency center and a load generator with 40
callers, still works: [docs/demo.md](docs/demo.md), "Yedek uygulama demosu".

</details>

## Slides and documents

The IZUVERSE presentation (16 slides) is [docs/presentation/sunum.pdf](docs/presentation/sunum.pdf). For the animated
version, download the repository and open [docs/presentation/index.html](docs/presentation/index.html): the arrow keys
move, `K` opens the speaker view, `?static` shows every slide.

Data protection, joining a base station, delay and limits: [docs/qa.md](docs/qa.md).

## Development

`uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest`; CI runs the same. Rules for
working with coding agents are in [AGENTS.md](AGENTS.md), decisions and their reasons in `.ai/decisions.md`.

## License

The code is under the [MIT](LICENSE) license. The models and voices it uses (Opus, Mimi, Whisper, Piper and the Piper
voices) have their own licenses and are not part of this repository; check each one before using it. Fonts and images of
the presentation and of this page: [docs/presentation/THIRD_PARTY.md](docs/presentation/THIRD_PARTY.md).
