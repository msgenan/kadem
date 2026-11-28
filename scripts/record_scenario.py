# pyright: reportMissingImports=false
"""Record the 40 scenario callers with a microphone and pre-compute their transcripts (issue #18).

    uv run python scripts/record_scenario.py devices [--all]
    uv run python scripts/record_scenario.py record --from c01 --to c20 [--device N] [--force]
    uv run python scripts/record_scenario.py transcribe [--ids c01 c02]
    uv run python scripts/record_scenario.py record --eval <voice> [--from s01 --to s10]

`record --eval <voice>` records the 20 measurement sentences of data/eval/sentences.json instead
(issue #17) into recordings/eval/<voice>/<id>.wav, which `python -m kadem.eval` reads; its manifest
is recordings/eval/<voice>/recorded.json.

`record` shows each sentence of data/scenario/callers.json, records it from the microphone and
writes 24 kHz mono 16-bit WAV (contract section 2) to the caller's `audio` path (recordings/, not
in git). recordings/scenario/ also holds Piper placeholders, so "recorded" is decided by the
manifest recordings/scenario/recorded.json (ids taken with a microphone), never by a WAV existing.
`transcribe` runs Whisper (kadem.codecs.stt) over the microphone WAVs and writes
data/scenario/transcripts.json, which the load generator uses as the tier-3 text.

Microphone and Whisper are imported lazily; the selection and file logic is in
kadem.loadgen.recording.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
from pathlib import Path
from typing import Any

import numpy as np

from kadem.codecs.audio import SAMPLE_RATE, resample, to_int16
from kadem.loadgen.recording import (
    SUSPICIOUS_RATIO,
    clean_transcript,
    load_recorded,
    load_transcripts,
    match_devices,
    missing_ids,
    save_recorded,
    save_transcripts,
    select_ids,
    similarity,
    split_recorded,
    voice_folder,
)

ROOT = Path(__file__).resolve().parents[1]
SCENARIO = ROOT / "data" / "scenario" / "callers.json"
TRANSCRIPTS = ROOT / "data" / "scenario" / "transcripts.json"
RECORDED = ROOT / "recordings" / "scenario" / "recorded.json"
EVAL_SENTENCES = ROOT / "data" / "eval" / "sentences.json"
EVAL_RECORDINGS = ROOT / "recordings" / "eval"
MIN_SPEECH_S = 1.0
QUIET_PEAK = 0.05
CLIP_PEAK = 0.99
PHONE_QUALITY_HZ = 16_000  # a device whose default rate is below this is a headset phone profile

DESCRIPTION = """40 arayanın seslerini mikrofonla kaydeder ve Whisper ile önceden çevirir.

  devices      mikrofonları listeler
  record       cümleleri ekranda gösterip kaydeder (recordings/scenario/<id>.wav)
               --eval <ad>: 20 ölçüm cümlesini kaydeder (recordings/eval/<ad>/<id>.wav)
  transcribe   gerçek kayıtları çevirir (data/scenario/transcripts.json)

Piper geçici sesleri kayıt sayılmaz; kayıtlı olanlar recordings/scenario/recorded.json'dadır."""


def load_callers(path: Path) -> dict[str, dict[str, Any]]:
    rows = json.loads(path.read_text(encoding="utf-8"))
    return {str(r["id"]): r for r in rows}


def wav_path(caller: dict[str, Any]) -> Path:
    return ROOT / str(caller["audio"])


def record_targets(args: argparse.Namespace) -> tuple[dict[str, dict[str, Any]], dict[str, Path]]:
    """What `record` reads out and where each WAV goes: the scenario callers, or with `--eval`
    the measurement sentences in that speaker's folder (manifest set next to them)."""
    if not args.eval:
        callers = load_callers(args.scenario)
        args.manifest = args.manifest or RECORDED
        return callers, {i: wav_path(c) for i, c in callers.items()}
    try:
        folder = voice_folder(EVAL_RECORDINGS, args.eval)
    except ValueError as e:
        sys.exit(f"hata: {e}")
    rows = json.loads(EVAL_SENTENCES.read_text(encoding="utf-8"))
    sentences = {
        str(r["id"]): {"label": f"ölçüm cümlesi, ses {args.eval}", "text": r["text"]} for r in rows
    }
    args.manifest = args.manifest or folder / "recorded.json"
    return sentences, {i: folder / f"{i}.wav" for i in sentences}


def pick(args: argparse.Namespace, callers: dict[str, dict[str, Any]]) -> list[str]:
    try:
        return select_ids(list(callers), start=args.start, stop=args.stop, only=args.ids)
    except ValueError as e:
        sys.exit(f"hata: {e}")


def confirm(question: str) -> bool:
    """Yes only on an explicit e/evet; anything else (Enter included) is no."""
    return input(f"{question} [e/H] ").strip().lower() in ("e", "evet")


# --- microphone -----------------------------------------------------------------------------


def sounddevice() -> Any:
    """The sounddevice module (optional extra `record`), imported on first use."""
    try:
        import sounddevice as sd
    except (ImportError, OSError) as e:  # OSError: PortAudio library missing
        sys.exit(
            f"hata: sounddevice yüklenemedi ({e}).\n"
            "Mikrofon için `record` ekstrası gerekir; kullandığınız diğer ekstralarla birlikte:\n"
            "  uv sync --extra models --extra cuda --extra record   (Mac'te --extra mac)"
        )
    return sd


def input_devices(sd: Any) -> dict[int, Any]:
    return {i: d for i, d in enumerate(sd.query_devices()) if d["max_input_channels"] > 0}


def list_devices(show_all: bool) -> None:
    sd = sounddevice()
    default_in = sd.default.device[0]
    default_api = sd.default.hostapi
    shown = 0
    for i, d in input_devices(sd).items():
        if not show_all and d["hostapi"] != default_api:
            continue
        shown += 1
        host = sd.query_hostapis(d["hostapi"])["name"]
        name = " ".join(d["name"].split())
        note = (
            "  <-- telefon kalitesi, seçmeyin" if d["default_samplerate"] < PHONE_QUALITY_HZ else ""
        )
        mark = "*" if i == default_in else " "
        print(f"{mark} {i:3d}  {name}  [{host}, {d['default_samplerate']:.0f} Hz]{note}")
    print("\n* = varsayılan mikrofon. Seçmek için: record --device <numara>")
    if not show_all:
        print("Yalnız varsayılan ses sistemindeki cihazlar gösterildi; hepsi için: devices --all")
    if not shown:
        print("(giriş cihazı bulunamadı)")


def resolve_device(spec: str | None) -> int | None:
    """`--device` as a device number; None means the system default microphone."""
    if spec is None:
        return None
    sd = sounddevice()
    devices = input_devices(sd)
    if spec.isdigit():
        if int(spec) not in devices:
            sys.exit(f"hata: {spec} numaralı giriş cihazı yok. `devices` listesine bakın.")
        return int(spec)
    found = match_devices([(i, d["name"]) for i, d in devices.items()], spec)
    if not found:
        sys.exit(f"hata: '{spec}' adında mikrofon bulunamadı. `devices` listesine bakın.")
    if len(found) > 1:
        nums = ", ".join(str(i) for i in found)
        sys.exit(
            f"hata: '{spec}' birden çok cihaza uyuyor ({nums}). "
            "`devices` listesindeki numarayı verin."
        )
    return found[0]


def check_device(device: int | None) -> bool:
    """False when the user declines a phone-quality (8 kHz headset) microphone."""
    info = sounddevice().query_devices(device, "input")
    if info["default_samplerate"] >= PHONE_QUALITY_HZ:
        return True
    print(
        f"UYARI: '{info['name']}' {info['default_samplerate']:.0f} Hz çalışıyor (telefon kalitesi "
        "kulaklık profili); kayıtlar kötü çıkar. Dizüstü/USB mikrofonu seçmeniz önerilir."
    )
    return confirm("Yine de bu cihazla devam edilsin mi?")


def open_stream(
    device: int | None, chunks: list[np.ndarray], overflow: list[bool]
) -> tuple[Any, int]:
    """An input stream appending mono int16 chunks to `chunks`; 24 kHz when the device allows it."""
    sd = sounddevice()

    def callback(indata: np.ndarray, frames: int, time: Any, status: Any) -> None:
        if getattr(status, "input_overflow", False):
            overflow.append(True)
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


def record_once(device: int | None) -> tuple[np.ndarray, bool]:
    """Enter starts, Enter stops; returns 24 kHz mono int16 and whether audio was dropped."""
    chunks: list[np.ndarray] = []
    overflow: list[bool] = []
    stream, rate = open_stream(device, chunks, overflow)
    input("  [Enter] kaydı başlat ")
    with stream:
        input("  ● KAYIT... bitirmek için [Enter] ")
    if not chunks:
        return np.zeros(0, dtype=np.int16), bool(overflow)
    pcm = np.concatenate(chunks)
    if rate != SAMPLE_RATE:
        pcm = to_int16(resample(pcm.astype(np.float32) / 32768.0, rate, SAMPLE_RATE))
    return pcm, bool(overflow)


def describe(pcm: np.ndarray, overflow: bool = False) -> str:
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
    if overflow:
        notes.append("ses kesildi, yeniden kaydedin")
    warn = f"  UYARI: {', '.join(notes)}" if notes else ""
    return f"{secs:.1f} s, tepe {peak:.2f}{warn}"


def play(pcm: np.ndarray) -> None:
    sd = sounddevice()
    sd.play(pcm, SAMPLE_RATE)
    sd.wait()


def write_wav(path: Path, pcm: np.ndarray) -> None:
    """Write next to the target first and replace it, so an interrupted save keeps the old WAV."""
    import soundfile as sf

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.stem + ".tmp.wav")
    sf.write(tmp, pcm, SAMPLE_RATE, subtype="PCM_16")
    os.replace(tmp, path)


def cmd_record(args: argparse.Namespace) -> None:
    callers, wavs = record_targets(args)
    ids = pick(args, callers)
    recorded = load_recorded(args.manifest)
    todo = missing_ids(ids, wavs, recorded, force=args.force)
    have = [i for i in ids if i in recorded and wavs[i].is_file()]
    print(
        f"{len(ids)} arayan seçildi, {len(have)} tanesi mikrofonla kaydedilmiş, "
        f"{len(todo)} kaydedilecek."
    )
    if have and not args.force:
        print("(Kayıtlı olanlar atlanır; yeniden kaydetmek için --force, her biri için sorulur.)")
    if not todo:
        return
    device = resolve_device(args.device)
    if not check_device(device):
        return
    saved = 0
    for n, cid in enumerate(todo, 1):
        caller = callers[cid]
        if (
            cid in recorded
            and wavs[cid].is_file()
            and not confirm(f"\n{cid} zaten mikrofonla kaydedilmiş. Üzerine yazılsın mı?")
        ):
            print(f"  {cid} atlandı.")
            continue
        print(f"\n[{n}/{len(todo)}] {cid} · {caller['label']}")
        print(f"\n    {caller['text']}\n")
        choice = ""
        while True:
            pcm, overflow = record_once(device)
            print(f"  {describe(pcm, overflow)}")
            choice = ""
            while choice not in ("", "k", "r", "s", "q"):
                choice = (
                    input(
                        "  [Enter] kaydet  [p] dinle  [r] yeniden  [s] atla  [q] kaydetmeden çık > "
                    )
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
                write_wav(wavs[cid], pcm)  # the manifest is updated only after the WAV landed
                recorded.add(cid)
                save_recorded(recorded, args.manifest)
                saved += 1
                print(f"  kaydedildi: {wavs[cid].relative_to(ROOT)}")
            break
        if choice == "q":
            break
    left = len(missing_ids(ids, wavs, recorded))
    print(f"\n{saved} kayıt yazıldı; seçimde {left} arayan hâlâ kayıtsız.")
    if left:
        print("Kaldığınız yerden devam etmek için aynı komutu çalıştırın.")
    elif args.eval:
        print(f"Sıradaki adım: uv run python -m kadem.eval --voices {args.eval}")
    else:
        print("Sıradaki adım: uv run python scripts/record_scenario.py transcribe")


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
    picked = pick(args, callers)
    real, other = split_recorded(picked, wavs, load_recorded(args.manifest or RECORDED))
    if args.all_wavs:
        ids = [i for i in picked if wavs[i].is_file()]
        print("UYARI: --all-wavs: Piper geçici sesleri de çevriliyor; bu çıktıyı commit etmeyin.")
    else:
        ids = real
        if other:
            print(f"Mikrofonla kaydedilmemiş {len(other)} arayan atlandı: {', '.join(other)}")
    if not ids:
        sys.exit("hata: çevrilecek mikrofon kaydı yok. Önce `record` çalıştırın.")
    with contextlib.suppress(ImportError):
        import torch  # noqa: F401  # first, so the CUDA DLLs are found before faster-whisper
    from kadem.codecs.stt import Transcriber

    transcriber = Transcriber()
    out = load_transcripts(args.out)  # keep other callers' texts when only some are redone
    suspicious: list[str] = []
    try:
        for cid in ids:
            pcm = read_wav(wavs[cid])
            if pcm is None:  # wrong sample rate: the old text no longer matches this file
                out.pop(cid, None)
                suspicious.append(cid)
                continue
            result = transcriber.transcribe(pcm)  # numpy in: PyAV file decoding is avoided
            text = clean_transcript(result.text) if result else None
            if text is None:
                print(f"{cid}: KONUŞMA ALGILANMADI, kayıt yeniden yapılmalı")
                out.pop(cid, None)
                suspicious.append(cid)
                continue
            out[cid] = text
            far = similarity(str(callers[cid]["text"]), text) < SUSPICIOUS_RATIO
            if far:
                suspicious.append(cid)
            print(
                f"{cid}: {text}"
                + ("  <-- yazılı metinden çok farklı, kaydı dinleyin" if far else "")
            )
    finally:
        save_transcripts(out, args.out)  # also on Ctrl+C: finished callers are not lost
        print(f"\n{len(out)} metin yazıldı: {args.out}")
    if suspicious:
        print(f"Kontrol edilecekler: {', '.join(suspicious)}")


# --- command line ---------------------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=DESCRIPTION, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--scenario", type=Path, default=SCENARIO, help="senaryo dosyası (callers.json)")
    sub = p.add_subparsers(dest="cmd", required=True, metavar="{devices,record,transcribe}")

    dev = sub.add_parser("devices", help="mikrofonları listele")
    dev.add_argument("--all", action="store_true", help="tüm ses sistemlerindeki cihazları göster")

    def selection(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--from", dest="start", metavar="ID", help="ilk arayan, örn. c01 ya da 1")
        sp.add_argument("--to", dest="stop", metavar="ID", help="son arayan (dahil)")
        sp.add_argument("--ids", nargs="+", metavar="ID", help="yalnız bu arayanlar")
        sp.add_argument(
            "--manifest",
            type=Path,
            help="mikrofonla kaydedilenlerin listesi (varsayılan sete göre)",
        )

    rec = sub.add_parser("record", help="arayanları mikrofonla kaydet")
    selection(rec)
    rec.add_argument("--device", help="giriş cihazı numarası ya da adı (`devices` listesi)")
    rec.add_argument(
        "--eval",
        metavar="AD",
        help="arayanlar yerine 20 ölçüm cümlesini bu konuşmacı adıyla kaydet (#17)",
    )
    rec.add_argument(
        "--force",
        action="store_true",
        help="kayıtlı arayanları da yeniden kaydet (her biri sorulur)",
    )

    tr = sub.add_parser("transcribe", help="kayıtları Whisper ile çevirip transcripts.json'a yaz")
    selection(tr)
    tr.add_argument("--out", type=Path, default=TRANSCRIPTS, help="çıktı dosyası")
    tr.add_argument(
        "--all-wavs", action="store_true", help="mikrofonla kaydedilmemiş (Piper) WAV'ları da çevir"
    )
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    try:
        if args.cmd == "devices":
            list_devices(args.all)
        elif args.cmd == "record":
            cmd_record(args)
        else:
            cmd_transcribe(args)
    except (KeyboardInterrupt, EOFError):
        print("\nDurduruldu; aynı komutla kaldığınız yerden devam edin.")
        sys.exit(130)


if __name__ == "__main__":
    main()
