"""Key fields of an AnlamPacket from Turkish utterance text (contract section 5: counts).

Rule based, no model: the phone fills `people`, `injured`, `trapped` and `hazards` from its local
transcript before the text itself. Location is not read from text; it comes from the phone's GPS.

Counts are lower bounds of what the caller said ("en az beş kişi" is 5). A trapped or injury cue
without a number is at least one ("mahsur kalanlar var" gives trapped 1, "yaralılar var" injured 1).
`None` means nothing was said about it ("kaç kişi bilmiyorum"); 0 only comes from an explicit
"yaralı yok". `people` is never smaller than `injured` or `trapped`.

The text is cut into clauses at punctuation and "ama". In each clause a count is a number followed
by a person noun ("üç kişi", "8 kişi", "iki çocuk"), or failing that the sum of family words and
such nouns ("anne baba ve iki çocuk" is 4). A clause with a trapped cue ("enkaz altında", "mahsur",
"sıkıştı", "içeride kaldı") gives its count to `trapped`; an injury cue ("yaralı", "kanıyor",
"kırık", "nefes alamıyor") to `injured`. A clause that is only a count ("..., üç kişi") inherits
the cues of the clause before it.
"""

from __future__ import annotations

import re

from kadem.codecs.anlam import Counts, Hazard

UNITS = {
    "sıfır": 0,
    "bir": 1,
    "iki": 2,
    "üç": 3,
    "dört": 4,
    "beş": 5,
    "altı": 6,
    "yedi": 7,
    "sekiz": 8,
    "dokuz": 9,
}
TENS = {
    "on": 10,
    "yirmi": 20,
    "otuz": 30,
    "kırk": 40,
    "elli": 50,
    "altmış": 60,
    "yetmiş": 70,
    "seksen": 80,
    "doksan": 90,
}
HUNDRED = "yüz"
# "biri yaralı", "ikisi yaralı": a subset of people already counted.
PARTITIVES = {
    "biri": 1,
    "birisi": 1,
    "ikisi": 2,
    "üçü": 3,
    "dördü": 4,
    "beşi": 5,
    "altısı": 6,
    "yedisi": 7,
    "sekizi": 8,
    "dokuzu": 9,
}
# "3'ü yaralı" is tokenized as "3", "ü".
DIGIT_PARTITIVE_SUFFIXES = {"i", "ı", "u", "ü", "si", "sı", "su", "sü"}

PERSON_NOUNS = (
    "kişi",
    "insan",
    "çocuk",
    "çocuğ",
    "yaralı",
    "yaşlı",
    "teyze",
    "amca",
    "kadın",
    "erkek",
    "bebek",
    "adam",
    "hasta",
)
# Each one is a single person; prefixes cover "annem", "babamın", "kardeşim", "anneleri".
FAMILY_PREFIXES = ("anne", "baba", "kardeş", "oğl", "dede", "nine")
FAMILY_WORDS = {
    "eşim",
    "eşi",
    "kızım",
    "kızı",
    "abim",
    "ablam",
    "abla",
    "abi",
    "komşum",
    "komşumuz",
}
# Words a count-only clause may carry besides the count ("en az üç kişi var").
FILLER = {"en", "az", "fazla", "falan", "kadar", "var", "yaklaşık", "tahminen", "belki", "da", "de"}

TRAPPED_WORDS = {"enkazda", "enkazdayız", "mahsur", "çıkamıyor"}
# "kaldı" alone is not trapped ("dışarıda kaldı"); it is when the clause says where inside.
STAYED_WORDS = {"kaldı", "kaldılar", "kalmış", "kalmışlar"}
INSIDE_PREFIXES = (
    "içeri",
    "içer",
    "yukarı",
    "asansör",
    "enkaz",
    "bodrum",
    "merdiven",
    "banyo",
    "oda",
    "göçük",
    "binada",
    "dairede",
    "evde",
    "evinde",
    "evimizde",
    "içinde",
)
TRAPPED_PREFIXES = ("sıkış", "kımıldayamıyor")
INJURY_PREFIXES = ("yaralı", "kanıyor", "kanama", "kırık", "baygın", "bayıldı")
INJURY_PHRASES = ("nefes alamıyor", "kan kaybı", "bilinci kapalı", "yanıt vermiyor")

_TOKEN = re.compile(r"[^\W_]+")
_CLAUSE = re.compile(r"[,.;:!?]+|\bama\b")


def _lower(text: str) -> str:
    return text.replace("I", "ı").replace("İ", "i").lower()


def _is_person(tok: str) -> bool:
    return tok.startswith(PERSON_NOUNS)


def _is_family(tok: str) -> bool:
    return tok in FAMILY_WORDS or tok.startswith(FAMILY_PREFIXES)


def _number_at(toks: list[str], i: int) -> tuple[int, int] | None:
    """Parse a number starting at toks[i]; return (value, tokens used).

    "on dört" is 14, "iki yüz on" is 210; two units in a row ("yedi sekiz kişi") are a range and
    give the larger.
    """
    tok = toks[i]
    if tok.isdigit():
        return int(tok), 1
    if tok == HUNDRED or (tok in UNITS and i + 1 < len(toks) and toks[i + 1] == HUNDRED):
        mult, used = (1, 1) if tok == HUNDRED else (UNITS[tok], 2)
        rest = _number_at(toks, i + used) if i + used < len(toks) else None
        if rest is not None and rest[0] < 100:
            return mult * 100 + rest[0], used + rest[1]
        return mult * 100, used
    if tok in TENS:
        value, used = TENS[tok], 1
        if i + 1 < len(toks) and toks[i + 1] in UNITS:
            value, used = value + UNITS[toks[i + 1]], 2
        return value, used
    if tok in UNITS:
        value, used = UNITS[tok], 1
        if i + 1 < len(toks) and toks[i + 1] in UNITS:
            value, used = max(value, UNITS[toks[i + 1]]), 2
        return value, used
    return None


class _Clause:
    def __init__(self, text: str) -> None:
        self.text = text
        self.toks = _TOKEN.findall(text)
        self.kisi: list[int] = []  # "üç kişi"
        self.nouns = 0  # sum of other person mentions
        self.injured_noun: int | None = None  # "iki yaralı"
        self.partitive: int | None = None
        self.count_only = True
        self._scan()

    def _scan(self) -> None:
        toks, i = self.toks, 0
        while i < len(toks):
            tok = toks[i]
            num = _number_at(toks, i)
            if num is not None and i + num[1] < len(toks) and _is_person(toks[i + num[1]]):
                value, used = num
                noun = toks[i + used]
                if noun.startswith("kişi"):
                    self.kisi.append(value)
                else:
                    self.nouns += value
                if noun.startswith("yaralı"):
                    self.injured_noun = max(self.injured_noun or 0, value)
                i += used + 1
                continue
            if tok in PARTITIVES:
                self.partitive = PARTITIVES[tok]
            elif tok.isdigit() and i + 1 < len(toks) and toks[i + 1] in DIGIT_PARTITIVE_SUFFIXES:
                self.partitive = int(tok)
                i += 2
                continue
            elif _is_family(tok):
                self.nouns += 1
            if tok not in FILLER:
                self.count_only = False
            i += 1
        self.count_only = self.count_only and self.count is not None

    @property
    def count(self) -> int | None:
        if self.kisi:
            return max(self.kisi)
        return self.nouns or None

    @property
    def trapped_cue(self) -> bool:
        if "enkaz altında" in self.text or "enkazın altında" in self.text:
            return True
        if "göçük altında" in self.text or "altında kaldı" in self.text:
            return True
        if any(t in TRAPPED_WORDS or t.startswith(TRAPPED_PREFIXES) for t in self.toks):
            return True
        return any(t in STAYED_WORDS for t in self.toks) and any(
            t.startswith(INSIDE_PREFIXES) or t.endswith(("katta", "katında")) for t in self.toks
        )

    @property
    def no_trapped(self) -> bool:
        """ "mahsur kalan yok", "enkaz altında kimse yok", "kimse mahsur değil"."""
        return bool(re.search(r"\b(mahsur|sıkış\w*|enkaz altında)( \w+)? (yok|değil)\b", self.text))

    @property
    def injury_cue(self) -> bool:
        if any(p in self.text for p in INJURY_PHRASES):
            return True
        return any(t.startswith(INJURY_PREFIXES) for t in self.toks)

    @property
    def no_injured(self) -> bool:
        return bool(re.search(r"\byaralı(mız)? yok\b", self.text))

    def injured(self) -> int | None:
        if self.no_injured:
            return 0
        if self.injured_noun is not None:
            return self.injured_noun
        if self.partitive is not None:
            return self.partitive
        if self.count is not None:
            return self.count
        if "yaralıyım" in self.toks:
            return 1
        # A body cue ("bacağı kırık", "kolum kanıyor") is one person even without a number.
        bare = {"yaralı", "yaralılar", "yaralıyız"}
        if any(t.startswith(INJURY_PREFIXES) and t not in bare for t in self.toks):
            return 1
        if any(p in self.text for p in INJURY_PHRASES):
            return 1
        return None


def _max(a: int | None, b: int | None) -> int | None:
    if a is None:
        return b
    if b is None:
        return a
    return max(a, b)


def extract_hazards(text: str) -> Hazard:
    t = _lower(text)
    hazards = Hazard.NONE
    # "yanıyor" alone is not fire ("ışıklar yanıyor"); a burning place is.
    burning = (
        r"\b(bina|ev|daire|kat|çatı|apartman|mutfak|oda|her yer|her taraf|araba|dükkan|kablo"
        r"|trafo)\w* yanıyor"
    )
    if re.search(r"\b(yangın|alev)|\bateş\b|" + burning, t):
        hazards |= Hazard.FIRE
    if re.search(r"\b(gaz|gazı|doğalgaz\w*)\b", t):
        hazards |= Hazard.GAS
    if re.search(r"\bsu bas|\bsu doluyor|\bsel\b|\bboru\w* patla", t):
        hazards |= Hazard.WATER
    if re.search(r"kıvılcım|\belektrik (tel|kablo|çarp)|\btrafo", t):
        hazards |= Hazard.ELECTRICITY
    # A loose cable is a hazard; "telefon kablosu" or a cable merely mentioned is not.
    if re.search(
        r"(?<!telefon )(?<!internet )\b(kablo\w*|tel|tell\w*|teli\w*)"
        r" (kop|düş|yer|açık|sark|kıvılcım)",
        t,
    ):
        hazards |= Hazard.ELECTRICITY
    if re.search(r"\b(çökmek üzere|çökecek|çöküyor|yıkılmak üzere|yıkılacak|yıkılıyor)", t):
        hazards |= Hazard.COLLAPSE
    if re.search(r"\bartçı", t):
        hazards |= Hazard.COLLAPSE
    return hazards


def extract_counts(text: str) -> Counts:
    """People, injured, trapped and hazards from one utterance's text."""
    t = _lower(text)
    people = injured = trapped = None
    any_trapped = any_injury = False
    prev: _Clause | None = None
    for part in _CLAUSE.split(t):
        clause = _Clause(part.strip())
        if not clause.toks:
            continue
        cue_from = prev if clause.count_only and prev is not None else clause
        count = clause.count
        people = _max(people, count)
        if clause.no_trapped:
            trapped = _max(trapped, 0)
        elif clause.trapped_cue or (cue_from is not clause and cue_from.trapped_cue):
            # "beş kişi var, ikisi mahsur": the partitive is the trapped share.
            trapped = _max(trapped, clause.partitive if clause.partitive is not None else count)
            any_trapped = True
        if clause.injury_cue:
            any_injury = True
            injured = _max(injured, clause.injured())
        elif cue_from is not clause and cue_from.injury_cue:
            injured = _max(injured, count)
        prev = clause
    # A cue with no number is still at least one person.
    if any_trapped and trapped is None:
        trapped = 1
    if any_injury and injured is None:
        injured = 1
    people = _max(people, _max(injured, trapped))
    if people == 0:
        people = None  # "yaralı yok" says nothing about how many people there are
    return Counts(
        people=_cap(people),
        injured=_cap(injured),
        trapped=_cap(trapped),
        hazards=extract_hazards(text),
    )


def _cap(value: int | None) -> int | None:
    return None if value is None else min(value, 254)
