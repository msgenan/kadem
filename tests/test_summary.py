import base64
import json
import sys
from collections.abc import Callable
from concurrent.futures import Executor, Future
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest

from kadem.center.state import CenterState
from kadem.center.summary import (
    MODEL,
    SUMMARY_MAX_CHARS,
    AnthropicSummaryClient,
    Summarizer,
    build_prompt,
    clean_answer,
    client_from_env,
    template_summary,
)
from kadem.codecs import anlam


def incident(**overrides: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": "on-lg-acik-c04-1",
        "side": "on",
        "report_ids": ["lg-acik-c04-1", "lg-acik-c17-3", "lg-acik-c26-3"],
        "reports": 3,
        "people": 4,
        "injured": 1,
        "trapped": 4,
        "hazards": int(anlam.Hazard.GAS | anlam.Hazard.FIRE),
        "priority": 148.0,
        "priority_parts": {"trapped": 120.0, "injured": 12.0, "hazards": 16.0, "reports": 12.0},
        "text": "Denizköşkler Ilgaz Çıkmazı, üç numaralı bina yıkıldı",
    }
    item.update(overrides)
    return item


@dataclass
class Rep:
    text: str
    t_call_ms: int


REPORTS = {
    "lg-acik-c17-3": Rep("gaz kokusu var", 3_000),
    "lg-acik-c04-1": Rep("Denizköşkler Ilgaz Çıkmazı, üç numaralı bina yıkıldı", 1_000),
    "lg-acik-c26-3": Rep("", 5_000),
}


class Deferred(Executor):
    """Runs submitted work only when the test says so."""

    def __init__(self) -> None:
        self.jobs: list[tuple[Callable[..., Any], tuple[Any, ...]]] = []

    def submit(self, fn: Callable[..., Any], /, *args: Any, **_: Any) -> Future[Any]:
        self.jobs.append((fn, args))
        return Future()

    def run_all(self) -> None:
        jobs, self.jobs = self.jobs, []
        for fn, args in jobs:
            fn(*args)


class FakeClient:
    def __init__(self, answers: list[str | Exception]) -> None:
        self.answers = answers
        self.prompts: list[str] = []

    def complete(self, system: str, prompt: str) -> str:
        assert "Öncelik:" in system
        self.prompts.append(prompt)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def summarise(s: Summarizer, item: dict[str, Any]) -> dict[str, Any]:
    s.apply([item], REPORTS)
    return item


# --- template -----------------------------------------------------------------------------------


def test_template_names_counts_hazards_text_and_priority_parts() -> None:
    text = template_summary(incident())
    assert text.startswith("3 bildirim: 4 kişi enkaz altında, 1 yaralı, yangın, gaz kaçağı.")
    assert 'İlk bildirim: "Denizköşkler Ilgaz Çıkmazı, üç numaralı bina yıkıldı"' in text
    assert text.endswith(
        "Öncelik 148 puan: enkaz altı 120, tehlike 16, yaralı 12, bildirim sayısı 12."
    )


def test_template_names_people_only_when_more_than_trapped() -> None:
    assert template_summary(incident(people=6)).startswith(
        "3 bildirim: 6 kişi, 4 kişi enkaz altında,"
    )
    assert template_summary(incident(trapped=0)).startswith("3 bildirim: 4 kişi, 1 yaralı,")


def test_template_without_counts_or_text() -> None:
    item = incident(
        reports=1,
        people=None,
        injured=None,
        trapped=0,
        hazards=0,
        text="",
        priority=6.0,
        priority_parts={"trapped": 0.0, "injured": 0.0, "hazards": 0.0, "reports": 6.0},
    )
    assert (
        template_summary(item) == "1 bildirim, sayı bilgisi yok. Öncelik 6 puan: bildirim sayısı 6."
    )


def test_template_cuts_long_text_at_a_word_and_uses_decimal_comma() -> None:
    item = incident(text="kelime " * 40, priority=9.5, priority_parts={"reports": 9.5})
    text = template_summary(item)
    quoted = text.split('"')[1]
    assert quoted.endswith("kelime…") and len(quoted) <= 101
    assert text.endswith("Öncelik 9,5 puan: bildirim sayısı 9,5.")


def test_prompt_has_fields_and_every_text_oldest_first() -> None:
    texts = ["Denizköşkler Ilgaz Çıkmazı, üç numaralı bina yıkıldı", "gaz kokusu var"]
    data = json.loads(build_prompt(incident(priority=148.4), texts))
    assert data["arayanlarin_sozleri"] == texts
    assert data["enkaz_altinda"] == 4 and data["yarali"] == 1 and data["kisi"] == 4
    assert data["tehlikeler"] == ["yangın", "gaz kaçağı"]
    assert data["oncelik_puani"] == 148
    # largest first, whole numbers, zero parts left out
    assert data["oncelik_bilesenleri"] == [
        {"bilesen": "enkaz altı", "puan": 120},
        {"bilesen": "tehlike", "puan": 16},
        {"bilesen": "yaralı", "puan": 12},
        {"bilesen": "bildirim sayısı", "puan": 12},
    ]


def test_prompt_leaves_out_unknown_and_zero_fields() -> None:
    item = incident(
        people=None,
        injured=0,
        hazards=0,
        priority_parts={"trapped": 120.0, "injured": 0.0, "hazards": 0.0, "reports": 12.0},
    )
    data = json.loads(build_prompt(item, ["bina yıkıldı"]))
    assert not {"kisi", "yarali", "tehlikeler"} & data.keys()
    assert [p["bilesen"] for p in data["oncelik_bilesenleri"]] == ["enkaz altı", "bildirim sayısı"]


# --- Summarizer ---------------------------------------------------------------------------------


def test_no_client_gives_template() -> None:
    item = summarise(Summarizer(), incident())
    assert item["summary_source"] == "template"
    assert item["summary"] == template_summary(incident())


def test_claude_summary_replaces_template_once_it_arrives() -> None:
    pool, client = (
        Deferred(),
        FakeClient(["Ilgaz Çıkmazı 3:  4 kişi enkaz altında.\nÖncelik: enkaz."]),
    )
    s = Summarizer(client, pool)
    assert summarise(s, incident())["summary_source"] == "template"  # never waits
    assert not s.take_fresh()
    pool.run_all()
    assert s.take_fresh() and not s.take_fresh()
    item = summarise(s, incident())
    assert item["summary_source"] == "claude"
    assert item["summary"] == "Ilgaz Çıkmazı 3: 4 kişi enkaz altında. Öncelik: enkaz."
    data = json.loads(client.prompts[0])
    assert data["arayanlarin_sozleri"] == [
        "Denizköşkler Ilgaz Çıkmazı, üç numaralı bina yıkıldı",
        "gaz kokusu var",
    ]


def test_unchanged_incident_is_not_sent_twice() -> None:
    pool, client = Deferred(), FakeClient(["özet"])
    s = Summarizer(client, pool)
    summarise(s, incident())
    summarise(s, incident())  # still in flight: no second request
    pool.run_all()
    for _ in range(3):
        summarise(s, incident())
    assert pool.jobs == [] and len(client.prompts) == 1


def test_changed_incident_keeps_old_claude_summary_while_refreshing() -> None:
    pool, client = Deferred(), FakeClient(["eski özet", "yeni özet"])
    s = Summarizer(client, pool)
    summarise(s, incident())
    pool.run_all()
    changed = incident(trapped=6)
    item = summarise(s, changed)
    assert (item["summary"], item["summary_source"]) == ("eski özet", "claude")
    assert len(pool.jobs) == 1
    pool.run_all()
    assert summarise(s, incident(trapped=6))["summary"] == "yeni özet"


def test_failure_falls_back_to_template_without_retrying() -> None:
    pool, client = Deferred(), FakeClient(["eski özet", TimeoutError("network down")])
    s = Summarizer(client, pool)
    summarise(s, incident())
    pool.run_all()
    s.take_fresh()
    summarise(s, incident(trapped=6))
    pool.run_all()
    assert s.take_fresh()  # the panel must drop the stale Claude summary
    item = summarise(s, incident(trapped=6))
    assert item["summary_source"] == "template"
    assert item["summary"] == template_summary(incident(trapped=6))
    assert pool.jobs == []


def test_empty_or_long_answers() -> None:
    pool = Deferred()
    s = Summarizer(FakeClient(["   ", "x" * 1000]), pool)
    summarise(s, incident())
    pool.run_all()
    assert summarise(s, incident())["summary_source"] == "template"
    summarise(s, incident(trapped=6))
    pool.run_all()
    assert len(summarise(s, incident(trapped=6))["summary"]) == SUMMARY_MAX_CHARS


def test_long_answer_is_cut_after_a_full_sentence() -> None:
    long = "Birinci cümle. " + "uzun " * 100
    assert clean_answer(long) == "Birinci cümle."
    assert clean_answer("  iki\n satır  ") == "iki satır"


def test_answer_keeps_two_summary_sentences_and_the_priority_one() -> None:
    answer = (
        "Yelkovan Sk. No. 14, Avcılar Mah. çöktü. Enkaz altında 8 kişi var. Gaz kaçağı var. "
        "Öncelik: enkaz altı 240, yaralı 36."
    )
    assert clean_answer(answer) == (
        "Yelkovan Sk. No. 14, Avcılar Mah. çöktü. Enkaz altında 8 kişi var. "
        "Öncelik: enkaz altı 240, yaralı 36."
    )
    two = "Ilgaz Çıkmazı 3 çöktü, 4 kişi enkaz altında. Öncelik: enkaz altı 120."
    assert clean_answer(two) == two


def test_ordinal_in_an_address_does_not_cut_the_sentence() -> None:
    # "2. Sokak" ends no sentence; splitting there dropped "Sokak 14, gaz var" mid-sentence
    answer = (
        "Bina çöktü, 3 kişi enkaz altında. Adres Avcılar 2. Sokak 14, gaz var. "
        "Öncelik: enkaz altı 90."
    )
    assert clean_answer(answer) == answer


def test_incident_without_caller_words_is_not_sent() -> None:
    pool = Deferred()
    s = Summarizer(FakeClient([]), pool)
    item = summarise(s, incident(report_ids=["lg-kapali-c01-1"], reports=1))
    assert item["summary_source"] == "template"
    assert pool.jobs == []


def test_reset_drops_results_in_flight() -> None:
    pool = Deferred()
    s = Summarizer(FakeClient(["eski çalışmadan"]), pool)
    summarise(s, incident())
    s.reset()
    pool.run_all()
    assert not s.take_fresh()
    assert summarise(s, incident())["summary_source"] == "template"


def test_anthropic_client_request_and_answer() -> None:
    calls: list[dict[str, Any]] = []

    def create(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return SimpleNamespace(
            stop_reason="end_turn",
            content=[
                SimpleNamespace(type="thinking", thinking=""),
                SimpleNamespace(type="text", text="Özet. Öncelik: enkaz."),
            ],
        )

    client = AnthropicSummaryClient(SimpleNamespace(messages=SimpleNamespace(create=create)))
    assert client.complete("sistem", "{}") == "Özet. Öncelik: enkaz."
    (call,) = calls
    assert call["model"] == MODEL == "claude-haiku-5-5"
    assert call["thinking"] == {"type": "disabled"}
    assert call["system"] == "sistem"
    assert call["messages"] == [{"role": "user", "content": "{}"}]


def test_anthropic_refusal_raises() -> None:
    def create(**_: Any) -> Any:
        return SimpleNamespace(stop_reason="refusal", content=[])

    client = AnthropicSummaryClient(SimpleNamespace(messages=SimpleNamespace(create=create)))
    try:
        client.complete("s", "p")
    except RuntimeError:
        pass
    else:
        raise AssertionError("refusal must raise so the template stays")


# --- center state -------------------------------------------------------------------------------


def test_state_snapshot_carries_summary_and_bumps_version_when_claude_lands() -> None:
    pool = Deferred()
    state = CenterState(Summarizer(FakeClient(["Ilgaz Çıkmazı: 3 kişi enkaz altında."]), pool))
    state.handle(
        {
            "type": "call_incoming",
            "call_id": "lg-acik-c04-1",
            "tier": 3,
            "kadem": True,
            "live": False,
            "caller": {"id": "c04", "label": "Arayan 04"},
            "link": "acik",
            "t_ms": 1_000,
        },
        now_ms=0,
    )
    packet = anlam.encode(
        anlam.AnlamFields(
            location=anlam.Location(lat_e5=4_097_653, lon_e5=2_872_371),
            counts=anlam.Counts(people=3, trapped=3),
            text="Ilgaz Çıkmazı üç numara",
        )
    )
    state.handle(
        {
            "type": "frame",
            "call_id": "lg-acik-c04-1",
            "seq": 0,
            "tier": 3,
            "kind": "intro",
            "t_send_ms": 1_100,
            "t_recv_ms": 1_200,
            "payload_b64": base64.b64encode(packet).decode(),
        },
        now_ms=0,
    )
    (inc,) = state.snapshot()["incidents"]
    assert inc["summary_source"] == "template"
    assert inc["summary"].startswith("1 bildirim: 3 kişi enkaz altında.")
    version = state.version
    pool.run_all()
    state.tick(now_ms=10)
    assert state.version == version + 1
    (inc,) = state.snapshot()["incidents"]
    assert (inc["summary"], inc["summary_source"]) == (
        "Ilgaz Çıkmazı: 3 kişi enkaz altında.",
        "claude",
    )


# --- client from the environment ----------------------------------------------------------------


def test_client_from_env_without_key_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert client_from_env() is None


def test_client_from_env_without_anthropic_installed_is_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-key")
    monkeypatch.setitem(sys.modules, "anthropic", None)  # import anthropic -> ImportError
    assert client_from_env() is None
