# pyright: reportMissingImports=false
"""Record the 40 scenario callers with a microphone and pre-compute their transcripts (issue #18).

    uv run python scripts/record_scenario.py devices
    uv run python scripts/record_scenario.py record --from c01 --to c20 [--device N] [--force]
    uv run python scripts/record_scenario.py transcribe [--ids c01 c02]

`record` shows each sentence of data/scenario/callers.json, records it from the microphone and
writes 24 kHz mono 16-bit WAV (contract section 2) to the caller's `audio` path (recordings/, not
in git). Callers whose WAV already exists are skipped, so a session can be resumed; `--force`
re-records. `transcribe` runs Whisper (kadem.codecs.stt) over the WAVs and writes
data/scenario/transcripts.json, which the load generator uses as the tier-3 text.

Microphone and Whisper are imported lazily; the selection and file logic is in
kadem.loadgen.recording.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np

from kadem.codecs.audio import SAMPLE_RATE, resample, to_int16
from kadem.loadgen.recording import (
    SUSPICIOUS_RATIO,
    clean_transcript,
    load_transcripts,
    missing_ids,
    save_transcripts,
    select_ids,
    similarity,
)

ROOT = Path(__file__).resolve().parents[1]
SCENARIO = ROOT / "data" / "scenario" / "callers.json"
TRANSCRIPTS = ROOT / "data" / "scenario" / "transcripts.json"
MIN_SPEECH_S = 1.0
QUIET_PEAK = 0.05
CLIP_PEAK = 0.99


def load_callers(path: Path) -> dict[str, dict[str, Any]]:
    rows = json.loads(path.read_text(encoding="utf-8"))
    return {str(r["id"]): r for r in rows}


def wav_path(caller: dict[str, Any]) -> Path:
    return ROOT / str(caller["audio"])


def pick(args: argparse.Namespace, callers: dict[str, dict[str, Any]]) -> list[str]:
    try:
        return select_ids(list(callers), start=args.start, stop=args.stop, only=args.ids)
    except ValueError as e:
        sys.exit(f"hata: {e}")


# --- microphone -----------------------------------------------------------------------------


def sounddevice() -> Any:
    """The sounddevice module (optional extra `record`), imported on first use."""
    import sounddevice as sd

    return sd


def list_devices() -> None:
    sd = sounddevice()

    default_in = sd.default.device[0]
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0:
            host = sd.query_hostapis(d["hostapi"])["name"]
            mark = "*" if i == default_in else " "
            name = " ".join(d["name"].split())
            print(f"{mark} {i:3d}  {name}  [{host}, {d['default_samplerate']:.0f} Hz]")
    print("\n* = varsayılan. Seçmek için: record --device <numara>")


def open_stream(device: int | str | None, chunks: list[np.ndarray]) -> tuple[Any, int]:
    """An input stream appending mono int16 chunks to `chunks`; 24 kHz when the device allows it."""
    sd = sounddevice()

    def callback(indata: np.ndarray, frames: int, time: Any, status: Any) -> None:
        chunks.append(indata[:, 0].copy())

    try:
        rate = SAMPLE_RATE
        stream = sd.InputStream(
            samplerate=rate, channels=1, dtype="int16", device=device, callback=callback
        )
    except sd.PortAudioError:
        # Some devices only run at their native rate (44.1/48 kHz); resample after recording.
        rate = int(sd.query_devices(device, "input")["default_samplerate"])
        stream = sd.InputStream(
            samplerate=rate, channels=1, dtype="int16", device=device, callback=callback
        )
    return stream, rate


def record_once(device: int | str | None) -> np.ndarray:
    """Enter starts, Enter stops; returns 24 kHz mono int16."""
    chunks: list[np.ndarray] = []
    stream, rate = open_stream(device, chunks)
    input("  [Enter] kaydı başlat ")
    with stream:
        input("  ● KAYIT... bitirmek için [Enter] ")
    if not chunks:
        return np.zeros(0, dtype=np.int16)
    pcm = np.concatenate(chunks)
    if rate != SAMPLE_RATE:
        pcm = to_int16(resample(pcm.astype(np.float32) / 32768.0, rate, SAMPLE_RATE))
    return pcm


def describe(pcm: np.ndarray) -> str:
    """One-line report on a take, with a warning when it looks unusable."""
    secs = pcm.size / SAMPLE_RATE
    peak = float(np.abs(pcm.astype(np.float32)).max() / 32768.0) if pcm.size else 0.0
    notes = []
    if secs < MIN_SPEECH_S:
        notes.append("çok kısa")
    if peak < QUIET_PEAK:
        notes.append("çok sessiz (mikrofon doğru mu?)")
    if peak > CLIP_PEAK:
        notes.append("patlama var (sesi kıs)")
    warn = f"  UYARI: {', '.join(notes)}" if notes else ""
    return f"{secs:.1f} s, tepe {peak:.2f}{warn}"


def play(pcm: np.ndarray) -> None:
    sd = sounddevice()

    sd.play(pcm, SAMPLE_RATE)
    sd.wait()


def write_wav(path: Path, pcm: np.ndarray) -> None:
    import soundfile as sf

    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(path, pcm, SAMPLE_RATE, subtype="PCM_16")


def cmd_record(args: argparse.Namespace) -> None:
    callers = load_callers(args.scenario)
    wavs = {i: wav_path(c) for i, c in callers.items()}
    ids = pick(args, callers)
    todo = missing_ids(ids, wavs, force=args.force)
    done = len(ids) - len(todo)
    print(f"{len(ids)} arayan seçildi, {done} tanesi zaten kayıtlı, {len(todo)} kaydedilecek.")
    if done and not args.force:
        print("(Var olanları yeniden kaydetmek için --force.)")
    device: int | str | None = args.device
    if isinstance(device, str) and device.isdigit():
        device = int(device)
    saved = 0
    for n, cid in enumerate(todo, 1):
        caller = callers[cid]
        print(f"\n[{n}/{len(todo)}] {cid} · {caller['label']}")
        print(f"\n    {caller['text']}\n")
        while True:
            pcm = record_once(device)
            print(f"  {describe(pcm)}")
            choice = ""
            while choice not in ("", "k", "p", "r", "s", "q"):
                choice = (
                    input("  [Enter] kaydet  [p] dinle  [r] yeniden  [s] atla  [q] çık > ")
                    .strip()
                    .lower()
                )
                if choice == "p":
                    play(pcm)
                    choice = "?"
            if choice == "r":
                continue
            if choice in ("", "k"):
                if pcm.size == 0:
                    print("  boş kayıt, yeniden deneyin.")
                    continue
                write_wav(wavs[cid], pcm)
                saved += 1
                print(f"  kaydedildi: {wavs[cid].relative_to(ROOT)}")
            break
        if choice == "q":
            break
    left = len(missing_ids(ids, wavs))
    print(f"\n{saved} kayıt yazıldı; seçimde {left} arayan hâlâ kayıtsız.")
    if not left:
        print("Sıradaki adım: python scripts/record_scenario.py transcribe")


# --- transcripts ----------------------------------------------------------------------------


def read_wav(path: Path) -> np.ndarray | None:
    """Mono int16 at 24 kHz, or None with a warning when the file is not in contract format."""
    import soundfile as sf

    audio, sr = sf.read(path, dtype="int16", always_2d=True)
    if sr != SAMPLE_RATE:
        print(f"  uyarı: {path.name} {sr} Hz, {SAMPLE_RATE} Hz bekleniyordu; atlandı")
        return None
    return np.ascontiguousarray(audio[:, 0])


def cmd_transcribe(args: argparse.Namespace) -> None:
    callers = load_callers(args.scenario)
    wavs = {i: wav_path(c) for i, c in callers.items()}
    ids = [i for i in pick(args, callers) if wavs[i].is_file()]
    if not ids:
        sys.exit("hata: seçimde kayıtlı WAV yok (recordings/scenario/).")
    with contextlib.suppress(ImportError):
        import torch  # noqa: F401  # first, so the CUDA DLLs are found before faster-whisper
    from kadem.codecs.stt import Transcriber

    transcriber = Transcriber()
    out = load_transcripts(args.out)  # keep other callers' texts when only some are redone
    suspicious: list[str] = []
    for cid in ids:
        pcm = read_wav(wavs[cid])
        if pcm is None:
            continue
        result = transcriber.transcribe(pcm)  # numpy in: PyAV file decoding is avoided
        text = clean_transcript(result.text) if result else None
        if text is None:
            print(f"{cid}: KONUŞMA ALGILANMADI, kayıt yeniden yapılmalı")
            out.pop(cid, None)
            suspicious.append(cid)
            continue
        out[cid] = text
        ratio = similarity(str(callers[cid]["text"]), text)
        flag = (
            "  <-- yazılı metinden çok farklı, kaydı dinleyin" if ratio < SUSPICIOUS_RATIO else ""
        )
        if flag:
            suspicious.append(cid)
        print(f"{cid}: {text}{flag}")
    save_transcripts(out, args.out)
    print(f"\n{len(out)} metin yazıldı: {args.out}")
    if suspicious:
        print(f"Kontrol edilecekler: {', '.join(suspicious)}")


# --- command line ---------------------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--scenario", type=Path, default=SCENARIO)
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("devices", help="list microphones")

    def selection(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--from", dest="start", metavar="ID", help="first caller, e.g. c01 or 1")
        sp.add_argument("--to", dest="stop", metavar="ID", help="last caller (inclusive)")
        sp.add_argument("--ids", nargs="+", metavar="ID", help="only these callers")

    rec = sub.add_parser("record", help="record callers from the microphone")
    selection(rec)
    rec.add_argument("--device", help="input device number or name (see `devices`)")
    rec.add_argument(
        "--force", action="store_true", help="re-record callers that already have a WAV"
    )

    tr = sub.add_parser("transcribe", help="Whisper the WAVs into transcripts.json")
    selection(tr)
    tr.add_argument("--out", type=Path, default=TRANSCRIPTS)
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    if args.cmd == "devices":
        list_devices()
    elif args.cmd == "record":
        cmd_record(args)
    else:
        cmd_transcribe(args)


if __name__ == "__main__":
    main()
