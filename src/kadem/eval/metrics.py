"""Pure measurement logic for the tier table (issue #17): text normalisation, WER, bytes per 10 s.

Whisper writes numbers as digits ("beşteyiz" comes back as "5'teyiz", "üç" as "3"), so both the
reference and the hypothesis are normalised before counting errors: Turkish lower case, digits
spelled out as words, the suffix after an apostrophe joined to the word, punctuation dropped.
WER is the word-level edit distance summed over all clips, divided by the reference words
(corpus WER, the same figure `jiwer.wer` gives for a list of sentences).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

ONES = ("", "bir", "iki", "üç", "dört", "beş", "altı", "yedi", "sekiz", "dokuz")
TENS = ("", "on", "yirmi", "otuz", "kırk", "elli", "altmış", "yetmiş", "seksen", "doksan")
CIRCUMFLEX = str.maketrans({"â": "a", "î": "i", "û": "u"})
# A number with an optional suffix ("14", "5'teyiz", "3te"); thousands dots are dropped first.
NUMBER = re.compile(r"(\d+)'?([^\W\d_]*)")
# "4. katta": a full stop before a lower-case word makes an ordinal (Whisper's "dördüncü").
ORDINAL = re.compile(r"(\d+)\.(?=\s+[a-zçğıöşü])")
HARMONY = {"a": "ı", "ı": "ı", "e": "i", "i": "i", "o": "u", "u": "u", "ö": "ü", "ü": "ü"}


def number_to_words(n: int) -> str:
    """Turkish cardinal in words, 0 to 999 999 999 ("bin", not "bir bin")."""
    if n < 0 or n >= 1_000_000_000:
        raise ValueError(f"number out of range: {n}")
    if n == 0:
        return "sıfır"
    words: list[str] = []
    for scale, name in ((1_000_000, "milyon"), (1_000, "bin")):
        count, n = divmod(n, scale)
        if count:
            if not (count == 1 and name == "bin"):
                words.append(number_to_words(count))
            words.append(name)
    hundreds, n = divmod(n, 100)
    if hundreds:
        if hundreds > 1:
            words.append(ONES[hundreds])
        words.append("yüz")
    tens, ones = divmod(n, 10)
    words += [w for w in (TENS[tens], ONES[ones]) if w]
    return " ".join(words)


def ordinal_words(n: int) -> str:
    """Turkish ordinal in words: 4 -> "dördüncü", 2 -> "ikinci", 40 -> "kırkıncı"."""
    words = number_to_words(n)
    if words.endswith("dört"):
        words = words[:-1] + "d"
    vowel = HARMONY[next(c for c in reversed(words) if c in HARMONY)]
    return words + ("nc" + vowel if words[-1] in HARMONY else vowel + "nc" + vowel)


def spell_number(digits: str) -> str:
    """A digit run in words; one too long for a cardinal (a phone number) is read digit by digit."""
    if len(digits) > 9:
        return " ".join(number_to_words(int(d)) for d in digits)
    return number_to_words(int(digits))


def turkish_lower(text: str) -> str:
    return text.replace("I", "ı").replace("İ", "i").lower()


def normalize(text: str) -> list[str]:
    """Words to compare: lower case, numbers in words, no punctuation or apostrophes."""
    text = re.sub(r"(?<=\d)\.(?=\d{3}\b)", "", text)  # 10.000 -> 10000
    text = ORDINAL.sub(
        lambda m: ordinal_words(int(m.group(1))) if len(m.group(1)) <= 9 else m[0], text
    )
    text = turkish_lower(text).translate(CIRCUMFLEX)
    text = text.replace("’", "'")
    text = NUMBER.sub(lambda m: spell_number(m.group(1)) + m.group(2), text)
    text = re.sub(r"(?<=\w)'(?=\w)", "", text)  # Şirinevler'deyiz -> şirinevlerdeyiz
    return re.findall(r"[^\W_]+", text)


def word_errors(reference: list[str], hypothesis: list[str]) -> int:
    """Substitutions + deletions + insertions (Levenshtein distance over words)."""
    prev = list(range(len(hypothesis) + 1))
    for i, ref in enumerate(reference, 1):
        cur = [i]
        for j, hyp in enumerate(hypothesis, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ref != hyp)))
        prev = cur
    return prev[-1]


def corpus_wer(pairs: list[tuple[str, str]]) -> float:
    """WER over (reference, hypothesis) text pairs, after `normalize`."""
    errors = words = 0
    for ref, hyp in pairs:
        ref_words = normalize(ref)
        errors += word_errors(ref_words, normalize(hyp))
        words += len(ref_words)
    if words == 0:
        raise ValueError("no reference words")
    return errors / words


def bytes_per_10s(total_bytes: int, total_seconds: float) -> float:
    if total_seconds <= 0:
        raise ValueError("no audio")
    return total_bytes * 10 / total_seconds


@dataclass(frozen=True)
class Clip:
    """One recording through one tier."""

    voice: str
    sentence_id: str
    reference: str
    hypothesis: str  # what Whisper heard (tiers 0-2) or the decoded packet text (tier 3)
    payload_bytes: int  # sum of `len(payload)` of every frame the tier sent
    seconds: float  # duration of the speech that was encoded
    wire_bytes: int = 0  # the same frames as relay `frame` JSON messages; 0 = not sent to the relay
    wire_bin_bytes: int = 0  # the same frames as binary frames (4.3, gateways); 0 = not measured


@dataclass(frozen=True)
class TierRow:
    tier: int  # 0 is the uncompressed source, the baseline
    name: str
    bytes_10s: float
    kbps: float
    wer: float
    wer_by_voice: dict[str, float]
    wire_bytes_10s: float = 0.0  # 0 = the tier does not go through the relay
    wire_bin_bytes_10s: float = 0.0  # binary frames; 0 = not measured


def tier_row(tier: int, name: str, clips: list[Clip]) -> TierRow:
    total_bytes = sum(c.payload_bytes for c in clips)
    seconds = sum(c.seconds for c in clips)
    b10 = bytes_per_10s(total_bytes, seconds)
    wire_10s = bytes_per_10s(sum(c.wire_bytes for c in clips), seconds)
    voices = sorted({c.voice for c in clips})
    return TierRow(
        tier=tier,
        name=name,
        bytes_10s=b10,
        kbps=b10 * 8 / 10 / 1000,
        wer=corpus_wer([(c.reference, c.hypothesis) for c in clips]),
        wer_by_voice={
            v: corpus_wer([(c.reference, c.hypothesis) for c in clips if c.voice == v])
            for v in voices
        },
        wire_bytes_10s=wire_10s,
        wire_bin_bytes_10s=bytes_per_10s(sum(c.wire_bin_bytes for c in clips), seconds),
    )


def _pct(x: float) -> str:
    return f"%{x * 100:.1f}".replace(".", ",")


def _num(x: float, digits: int = 0) -> str:
    return f"{x:,.{digits}f}".replace(",", " ").replace(".", ",")


def render_markdown(
    rows: list[TierRow], clips: dict[int, list[Clip]], note: str, telephone: bool = False
) -> str:
    """The table for `out/eval.md`: one row per tier, the deck numbers, then every sentence.

    With wire bytes measured, a column shows the relay `frame` messages as sent (JSON, base64);
    with binary frames measured too (the gateways, 4.3), their column sits next to it.
    `telephone`: the source is 8 kHz G.711 phone audio instead of the clean 24 kHz recording.
    """
    voices = sorted({v for r in rows for v in r.wer_by_voice})
    wire = any(r.wire_bytes_10s for r in rows)
    wire_bin = wire and any(r.wire_bin_bytes_10s for r in rows)
    head = ["Kademe", "Ne gider", "Bayt / 10 sn", "kbps", "WER", *[f"WER {v}" for v in voices]]
    if wire_bin:
        head[3:3] = ["Hat üstü JSON bayt / 10 sn", "Hat üstü ikili bayt / 10 sn"]
    elif wire:
        head[3:3] = ["Hat üstü bayt / 10 sn"]
    lines = [
        "# Kademe başına bayt ve kelime hata oranı",
        "",
        note,
        "",
        "| " + " | ".join(head) + " |",
        "|" + "---|" * len(head),
    ]
    for r in rows:
        tier = {0: "kaynak", 4: "2 (16)"}.get(r.tier, str(r.tier))
        cells = [tier, r.name, _num(r.bytes_10s), _num(r.kbps, 2), _pct(r.wer)]
        if wire:
            cells[3:3] = [_num(r.wire_bytes_10s) if r.wire_bytes_10s else "-"]
        if wire_bin:
            cells[4:4] = [_num(r.wire_bin_bytes_10s) if r.wire_bin_bytes_10s else "-"]
        cells += [_pct(r.wer_by_voice[v]) for v in voices]
        lines.append("| " + " | ".join(cells) + " |")

    by_tier = {r.tier: r for r in rows}
    if {0, 1, 2, 3} <= by_tier.keys():
        t0, t1, t2, t3 = by_tier[0], by_tier[1], by_tier[2], by_tier[3]

        def added(t: TierRow) -> str:  # what the codec adds on top of Whisper's own errors
            return f"{(t.wer - t0.wer) * 100:+.1f}".replace(".", ",")

        source = "Telefon sesinde (G.711, 8 kHz)" if telephone else "Sıkıştırmasız seste"
        lines += [
            "",
            "## Sunuma girecek sayılar",
            "",
            f"- {source} WER {_pct(t0.wer)}: Whisper'ın kendi hatası, kademeler buna göre.",
            f"- Kademe 1 (Opus): 10 saniyede {_num(t1.bytes_10s)} bayt, WER {_pct(t1.wer)} "
            f"(kaynağa göre {added(t1)} puan).",
            f"- Kademe 2 (Mimi): 10 saniyede {_num(t2.bytes_10s)} bayt "
            f"(Opus'tan {_num(t1.bytes_10s / t2.bytes_10s, 1)} kat az), WER {_pct(t2.wer)} "
            f"(kaynağa göre {added(t2)} puan).",
        ]
        if 4 in by_tier:  # tier 2 at 16 codebooks, the gateway's wide step (#174)
            t2w = by_tier[4]
            lines.append(
                f"- Kademe 2 geniş (Mimi 16): 10 saniyede {_num(t2w.bytes_10s)} bayt, "
                f"WER {_pct(t2w.wer)} (kaynağa göre {added(t2w)} puan)."
            )
        lines += [
            f"- Kademe 3 (anlam paketi): 10 saniyede {_num(t3.bytes_10s)} bayt "
            f"(Opus'tan {_num(t1.bytes_10s / t3.bytes_10s)} kat az), metin WER {_pct(t3.wer)} "
            f"({'telefon sesinden' if telephone else 'temiz sesten'} yazılan metin, "
            "kaynakla aynı).",
        ]
        if wire:
            lines.append(
                "- Hat üstü (röleye giden JSON mesajı, base64 dahil): 10 saniyede kademe 1 "
                f"{_num(t1.wire_bytes_10s)}, kademe 2 {_num(t2.wire_bytes_10s)}, kademe 3 "
                f"{_num(t3.wire_bytes_10s)} bayt; düşük kademede başlık yükten pahalı."
            )
        if wire_bin:
            lines.append(
                "- Hat üstü ikili çerçeve (geçitler, 9 bayt başlık + yük): 10 saniyede kademe 1 "
                f"{_num(t1.wire_bin_bytes_10s)}, kademe 2 {_num(t2.wire_bin_bytes_10s)}, kademe 3 "
                f"{_num(t3.wire_bin_bytes_10s)} bayt (kademe 1'de JSON'dan "
                f"{_num(t1.wire_bytes_10s / t1.wire_bin_bytes_10s, 1)} kat az)."
            )

    lines += ["", "## Cümle cümle", ""]
    for tier, tier_clips in sorted(clips.items()):
        name = by_tier[tier].name if tier in by_tier else str(tier)
        lines += [f"### {name}", "", "| Ses | Cümle | WER | Duyulan |", "|---|---|---|---|"]
        for c in tier_clips:
            wer = corpus_wer([(c.reference, c.hypothesis)])
            hyp = c.hypothesis.replace("|", "/")
            lines.append(f"| {c.voice} | {c.sentence_id} | {_pct(wer)} | {hyp} |")
        lines.append("")
    return "\n".join(lines)
