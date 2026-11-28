"""Pure logic of the scenario recording tools (scripts/record_scenario.py)."""

import json
from pathlib import Path

import pytest

from kadem.loadgen import __main__ as loadgen_main
from kadem.loadgen.caller import load_scenario
from kadem.loadgen.recording import (
    clean_transcript,
    load_recorded,
    load_transcripts,
    match_devices,
    missing_ids,
    normalize_id,
    save_recorded,
    save_transcripts,
    select_ids,
    similarity,
    split_recorded,
    text_for,
    voice_folder,
)

IDS = [f"c{i:02d}" for i in range(1, 11)]
SCENARIO = Path(__file__).resolve().parents[1] / "data" / "scenario" / "callers.json"


def test_normalize_id():
    assert [normalize_id(x) for x in ("c05", "C5", "5", " 05 ", "c005")] == ["c05"] * 5
    assert normalize_id("xyz") == "xyz"


def test_select_all_and_ranges():
    assert select_ids(IDS) == IDS
    assert select_ids(IDS, start="c03", stop="c05") == ["c03", "c04", "c05"]
    assert select_ids(IDS, start="8") == ["c08", "c09", "c10"]
    assert select_ids(IDS, stop="2") == ["c01", "c02"]


def test_select_only_keeps_scenario_order():
    assert select_ids(IDS, only=["c07", "2", "c04"]) == ["c02", "c04", "c07"]
    assert select_ids(IDS, start="c03", stop="c08", only=["c01", "c05"]) == ["c05"]


def test_select_rejects_unknown_and_reversed():
    with pytest.raises(ValueError, match="c99"):
        select_ids(IDS, only=["c99"])
    with pytest.raises(ValueError, match="--from"):
        select_ids(IDS, start="c42")
    with pytest.raises(ValueError, match="comes after"):
        select_ids(IDS, start="c05", stop="c02")


@pytest.fixture
def wavs(tmp_path: Path) -> dict[str, Path]:
    """c01..c04 all have a WAV on disk (Piper placeholders), none recorded yet."""
    out = {i: tmp_path / f"{i}.wav" for i in IDS[:4]}
    for p in out.values():
        p.write_bytes(b"piper")
    return out


def test_placeholder_wavs_do_not_count_as_recorded(wavs: dict[str, Path]):
    ids = list(wavs)
    assert missing_ids(ids, wavs, set()) == ids


def test_missing_ids_resume_and_force(wavs: dict[str, Path]):
    ids = list(wavs)
    assert missing_ids(ids, wavs, {"c01", "c03"}) == ["c02", "c04"]
    assert missing_ids(ids, wavs, {"c01", "c03"}, force=True) == ids


def test_manifest_entry_without_wav_is_missing(wavs: dict[str, Path]):
    wavs["c02"].unlink()
    assert missing_ids(list(wavs), wavs, {"c01", "c02"}) == ["c02", "c03", "c04"]


def test_split_recorded(wavs: dict[str, Path]):
    wavs["c04"].unlink()
    assert split_recorded(list(wavs), wavs, {"c01", "c04"}) == (["c01"], ["c02", "c03", "c04"])


def test_recorded_manifest_roundtrip_and_resilience(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    path = tmp_path / "rec" / "recorded.json"
    assert load_recorded(path) == set()  # no manifest yet is normal and silent
    assert not caplog.records
    save_recorded({"c03", "c01"}, path)
    assert json.loads(path.read_text(encoding="utf-8")) == {"recorded": ["c01", "c03"]}
    assert not list(path.parent.glob("*.tmp"))
    assert load_recorded(path) == {"c01", "c03"}
    path.write_text("{broken", encoding="utf-8")
    assert load_recorded(path) == set()
    path.write_text('{"nope": 1}', encoding="utf-8")
    assert load_recorded(path) == set()
    assert len(caplog.records) == 2


def test_match_devices_exact_beats_substring_and_ignores_case():
    devs = [(1, "Mikrofon Dizisi (Realtek)"), (2, "Mikrofon"), (3, "Kulaklık\n(AirPods)")]
    assert match_devices(devs, "mikrofon") == [2]
    assert match_devices(devs, "dizisi") == [1]
    assert match_devices(devs, "Mik") == [1, 2]
    assert match_devices(devs, "kulaklık (airpods)") == [3]
    assert match_devices(devs, "yok") == []


def test_transcripts_roundtrip_utf8_sorted(tmp_path: Path):
    path = tmp_path / "sub" / "transcripts.json"
    data = {"c02": "Şişli, ağır yaralı var.", "c01": "İki kişi enkaz altında."}
    save_transcripts(data, path)
    raw = path.read_text(encoding="utf-8")
    assert "Şişli" in raw
    assert "\\u" not in raw
    assert list(json.loads(raw)) == ["c01", "c02"]
    assert load_transcripts(path) == data


def test_load_transcripts_tolerates_missing_and_junk(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    assert load_transcripts(tmp_path / "none.json") == {}
    assert not caplog.records  # a missing file is the normal "no recordings yet" case
    bad = tmp_path / "bad.json"
    bad.write_text("not json", encoding="utf-8")
    assert load_transcripts(bad) == {}
    assert "unreadable" in caplog.text
    bad.write_text('["list"]', encoding="utf-8")
    assert load_transcripts(bad) == {}
    assert len(caplog.records) == 2
    bad.write_text('{"c01": "  ok  ", "c02": "", "c03": 7, "c04": "   "}', encoding="utf-8")
    assert load_transcripts(bad) == {"c01": "ok"}


def test_text_for_falls_back_to_script():
    assert text_for("c01", "yazılı", {"c01": "duyulan"}) == "duyulan"
    assert text_for("c02", "yazılı", {"c01": "duyulan"}) == "yazılı"


@pytest.mark.parametrize(
    "junk",
    ["", "  ", "Altyazı M.K.", "...Altyazı M.K.", "ALTYAZI M.K.", "İzlediğiniz için teşekkürler"],
)
def test_clean_transcript_drops_hallucinations(junk: str):
    assert clean_transcript(junk) is None


def test_clean_transcript_normalises_whitespace():
    assert clean_transcript("  Yelkovan   Sokak\n14  ") == "Yelkovan Sokak 14"


def test_similarity():
    scripted = "Avcılar Denizköşkler, Yelkovan Sokak 14, 8 kişi içeride."
    assert similarity(scripted, "avcılar denizköşkler yelkovan sokak 14 8 kişi içeride") == 1.0
    assert similarity(scripted, "Bugün hava çok güzel, parka gidelim.") < 0.6


def test_loadgen_uses_transcripts_when_given(tmp_path: Path):
    base = load_scenario(SCENARIO)
    tr = tmp_path / "t.json"
    save_transcripts({base[0].id: "duyulan metin"}, tr)
    got = load_scenario(SCENARIO, transcripts=tr)
    assert got[0].text == "duyulan metin"
    assert [c.text for c in got[1:]] == [c.text for c in base[1:]]
    assert load_scenario(SCENARIO, transcripts=tmp_path / "missing.json") == base


async def test_loadgen_cli_passes_default_transcripts_path(monkeypatch: pytest.MonkeyPatch):
    class Stop(Exception):
        pass

    seen: list[tuple[Path, Path | None]] = []

    def fake_load_scenario(path: Path, transcripts: Path | None = None):
        seen.append((path, transcripts))
        raise Stop

    monkeypatch.setattr(loadgen_main, "load_scenario", fake_load_scenario)
    args = loadgen_main.parse_args(["--link", "acik", "--kadem", "on"])
    assert (
        args.transcripts
        == loadgen_main.DEFAULT_TRANSCRIPTS
        == Path("data/scenario/transcripts.json")
    )
    with pytest.raises(Stop):
        await loadgen_main.run(args)
    assert seen == [(loadgen_main.DEFAULT_SCENARIO, loadgen_main.DEFAULT_TRANSCRIPTS)]


def test_voice_folder():
    root = Path("recordings/eval")
    assert voice_folder(root, "sahip") == root / "sahip"
    assert voice_folder(root, "salih_2") == root / "salih_2"
    for bad in ("", "../x", "a b", "a/b", "piper-dfki", "-x"):
        with pytest.raises(ValueError):
            voice_folder(root, bad)
