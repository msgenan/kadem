# pyright: reportMissingImports=false
"""Incident summaries for the panel: 1-2 sentences plus one sentence on the priority.

Every incident always gets a rule-based template summary built from the fields the center already
has (report count, people, injured, trapped, hazards, first text, priority parts). When a Claude
client is configured (`ANTHROPIC_API_KEY`, see `client_from_env`), a Claude summary of the same
data replaces the template once it arrives. Requests run on a small thread pool, so a snapshot
never waits; the result shows up on a later snapshot (`take_fresh` tells the center to push).

Summaries are cached per incident by a hash of the request, so an unchanged incident is never sent
twice. While a refresh for a changed incident is in flight the previous Claude summary stays; if the
refresh fails (network down, timeout, refusal) the incident falls back to the template and the same
request is not retried. The model only words the summary: priority comes from
`kadem.center.priority`, merging from `kadem.center.merge`.

`anthropic` is an optional extra (`uv sync --extra summary`) and is imported lazily. The API key is
read by the SDK from the environment and is never logged or stored.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
from collections.abc import Iterable, Mapping
from concurrent.futures import Executor, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Protocol

from kadem.codecs.anlam import Hazard

log = logging.getLogger("kadem.center.summary")

MODEL = (
    "claude-haiku-5-5"  # fastest measured with thinking off (~1.6 s), .ai/research-resources.md 4
)
MAX_TOKENS = 400
TIMEOUT_S = 8.0
WORKERS = 4
SUMMARY_MAX_CHARS = 400
TEXT_SNIPPET_CHARS = 100

HAZARD_NAMES = (
    (Hazard.FIRE, "yangın"),
    (Hazard.GAS, "gaz kaçağı"),
    (Hazard.WATER, "su baskını"),
    (Hazard.ELECTRICITY, "elektrik tehlikesi"),
    (Hazard.COLLAPSE, "süren çökme"),
)
PART_NAMES = (
    ("trapped", "enkaz altı"),
    ("injured", "yaralı"),
    ("hazards", "tehlike"),
    ("reports", "bildirim sayısı"),
)

SYSTEM_PROMPT = """\
Bir 112 acil çağrı merkezinde operatöre olay özeti yazıyorsun. Kullanıcı mesajında bir olayın \
verisi JSON olarak var: birleşmiş bildirim sayısı, kişi, yaralı ve enkaz altındaki kişi sayıları \
(bilinmiyorsa null), tehlikeler, öncelik puanı ve bileşenleri, arayanların söyledikleri (zaman \
sırasıyla).

Şunu yaz, toplam en çok 50 kelime:
1. En çok iki kısa cümle özet: adres ya da yer, enkaz altında kalan, yaralı, tehlikeler, kaç \
bildirim geldiği. Bilinmeyen ya da sıfır olan sayıyı yazma.
2. "Öncelik:" ile başlayan tek kısa cümle: puanı en çok artıran bir ya da iki bileşeni söyle. \
Puanı değiştirme, sıralama ya da müdahale önerme.

Kurallar: yalnız verideki bilgiyi kullan, uydurma. Sayılar için verideki alanları kullan. Düz \
metin yaz; başlık, madde işareti, emoji yok. Türkçe yaz."""


class SummaryClient(Protocol):
    """Turns a system prompt and a user prompt into a short plain-text answer."""

    def complete(self, system: str, prompt: str) -> str: ...


class TextReport(Protocol):
    @property
    def text(self) -> str: ...
    @property
    def t_call_ms(self) -> int: ...


# --- template -----------------------------------------------------------------------------------


def _number(value: float) -> str:
    """132.0 -> "132", 9.5 -> "9,5" (Turkish decimal comma)."""
    return f"{value:g}".replace(".", ",")


def hazard_names(hazards: int) -> list[str]:
    return [name for flag, name in HAZARD_NAMES if hazards & flag]


def _snippet(text: str) -> str:
    text = " ".join(text.split())
    if len(text) <= TEXT_SNIPPET_CHARS:
        return text
    cut = text[:TEXT_SNIPPET_CHARS].rsplit(" ", 1)[0]
    return f"{cut}…"


def priority_reason(incident: Mapping[str, Any]) -> str:
    """'Öncelik 132 puan: enkaz altı 120, bildirim sayısı 12.' from `priority_parts`."""
    parts: Mapping[str, float] = incident.get("priority_parts") or {}
    named = [(parts.get(key, 0.0), name) for key, name in PART_NAMES if parts.get(key, 0.0) > 0]
    named.sort(key=lambda p: -p[0])
    total = f"Öncelik {_number(float(incident.get('priority', 0.0)))} puan"
    if not named:
        return f"{total}."
    return f"{total}: " + ", ".join(f"{name} {_number(v)}" for v, name in named) + "."


def template_summary(incident: Mapping[str, Any]) -> str:
    """Rule-based summary of a `view.incidents` item; works with no network."""
    facts: list[str] = []
    if incident.get("people"):
        facts.append(f"{incident['people']} kişi")
    if incident.get("trapped"):
        facts.append(f"{incident['trapped']} kişi enkaz altında")
    if incident.get("injured"):
        facts.append(f"{incident['injured']} yaralı")
    facts += hazard_names(int(incident.get("hazards", 0)))
    reports = int(incident.get("reports", len(incident.get("report_ids", []))))
    head = f"{reports} bildirim"
    sentences = [f"{head}: {', '.join(facts)}." if facts else f"{head}, sayı bilgisi yok."]
    text = str(incident.get("text") or "")
    if text.strip():
        sentences.append(f'İlk bildirim: "{_snippet(text)}"')
    sentences.append(priority_reason(incident))
    return " ".join(sentences)


# --- Claude request -----------------------------------------------------------------------------


def build_prompt(incident: Mapping[str, Any], texts: list[str]) -> str:
    """The user message for one incident: its fields and every report text, oldest first."""
    data = {
        "bildirim_sayisi": int(incident.get("reports", len(incident.get("report_ids", [])))),
        "kisi": incident.get("people"),
        "yarali": incident.get("injured"),
        "enkaz_altinda": incident.get("trapped"),
        "tehlikeler": hazard_names(int(incident.get("hazards", 0))),
        "oncelik_puani": incident.get("priority"),
        "oncelik_bilesenleri": {
            name: (incident.get("priority_parts") or {}).get(key, 0.0) for key, name in PART_NAMES
        },
        "arayanlarin_sozleri": texts,
    }
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def incident_texts(incident: Mapping[str, Any], reports: Mapping[str, TextReport]) -> list[str]:
    members = [reports[i] for i in incident.get("report_ids", []) if i in reports]
    return [r.text for r in sorted(members, key=lambda r: r.t_call_ms) if r.text]


def clean_answer(text: str) -> str:
    """One paragraph, no stray whitespace, capped so a runaway answer cannot flood the panel.

    An answer over the cap is cut after its last full sentence that fits (or at the cap)."""
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= SUMMARY_MAX_CHARS:
        return text
    head = text[:SUMMARY_MAX_CHARS]
    end = head.rfind(". ")
    return head[: end + 1] if end > 0 else head


class AnthropicSummaryClient:
    """`SummaryClient` over an `anthropic.Anthropic` client (Haiku, thinking off, short answer)."""

    def __init__(self, client: Any, model: str = MODEL) -> None:
        self._client = client
        self.model = model

    def complete(self, system: str, prompt: str) -> str:
        response = self._client.messages.create(
            model=self.model,
            max_tokens=MAX_TOKENS,
            thinking={"type": "disabled"},
            output_config={"effort": "low"},
            system=system,
            messages=[{"role": "user", "content": prompt}],
        )
        if response.stop_reason == "refusal":
            raise RuntimeError("model refused the summary")
        return "".join(b.text for b in response.content if b.type == "text")


def client_from_env() -> SummaryClient | None:
    """A Claude client when `ANTHROPIC_API_KEY` is set and `anthropic` is installed, else None."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        log.info("ANTHROPIC_API_KEY not set; incident summaries use the template")
        return None
    try:
        import anthropic
    except ImportError:
        log.warning("anthropic is not installed (uv sync --extra summary); using the template")
        return None
    log.info("incident summaries from %s", MODEL)
    return AnthropicSummaryClient(anthropic.Anthropic(timeout=TIMEOUT_S, max_retries=1))


# --- cache and background refresh ---------------------------------------------------------------


@dataclass
class _Entry:
    key: str = ""  # hash of the newest request sent for this incident
    text: str = ""  # newest Claude summary
    text_key: str = ""  # hash of the request that produced `text`
    pending: bool = False


class Summarizer:
    """Adds `summary` and `summary_source` to `view.incidents` items (contract 6.2)."""

    def __init__(self, client: SummaryClient | None = None, executor: Executor | None = None):
        self._client = client
        self._executor = executor
        if client is not None and executor is None:
            self._executor = ThreadPoolExecutor(WORKERS, thread_name_prefix="kadem-summary")
        self._entries: dict[str, _Entry] = {}
        self._lock = threading.Lock()
        self._generation = 0
        self._fresh = False
        self._failing = False

    def apply(self, incidents: Iterable[dict[str, Any]], reports: Mapping[str, TextReport]) -> None:
        for item in incidents:
            item["summary"] = template_summary(item)
            item["summary_source"] = "template"
            if self._client is None or self._executor is None:
                continue
            prompt = build_prompt(item, incident_texts(item, reports))
            key = hashlib.sha256(prompt.encode()).hexdigest()
            with self._lock:
                entry = self._entries.setdefault(str(item["id"]), _Entry())
                if entry.key != key and not entry.pending:
                    entry.key = key
                    entry.pending = True
                    self._executor.submit(self._run, self._generation, str(item["id"]), key, prompt)
                if entry.text and (entry.text_key == key or entry.pending):
                    item["summary"] = entry.text
                    item["summary_source"] = "claude"

    def _run(self, generation: int, incident_id: str, key: str, prompt: str) -> None:
        assert self._client is not None
        text = ""
        try:
            text = clean_answer(self._client.complete(SYSTEM_PROMPT, prompt))
        except Exception as exc:  # any failure keeps the template; the panel must not care
            level = logging.DEBUG if self._failing else logging.WARNING
            log.log(level, "summary for %s failed (%s); keeping the template", incident_id, exc)
            self._failing = True
        else:
            self._failing = False
        with self._lock:
            entry = self._entries.get(incident_id)
            if generation != self._generation or entry is None:
                return
            entry.pending = False
            if text:
                entry.text, entry.text_key = text, key
            self._fresh = True  # on failure too: a stale Claude summary gives way to the template

    def take_fresh(self) -> bool:
        """True once after a background request finished, so the center bumps its version."""
        with self._lock:
            fresh, self._fresh = self._fresh, False
            return fresh

    def reset(self) -> None:
        """Forget every summary; results of requests still in flight are dropped."""
        with self._lock:
            self._generation += 1
            self._entries.clear()
            self._fresh = False

    def close(self) -> None:
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
