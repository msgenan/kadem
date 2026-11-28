import json
from pathlib import Path

import pytest

from kadem.codecs.anlam import Counts, Hazard
from kadem.codecs.fields import extract_counts, extract_hazards

SCENARIO = Path(__file__).resolve().parents[1] / "data" / "scenario" / "callers.json"

N = None
F, G, W, E = Hazard.FIRE, Hazard.GAS, Hazard.WATER, Hazard.ELECTRICITY
Z = Hazard.NONE

# Hand-labelled (people, injured, trapped, hazards) for the 40 scenario texts. Counts are what the
# caller said as a number or by naming people; "mahsur kalanlar var" without a number is at least 1.
EXPECTED: dict[str, tuple[int | None, int | None, int | None, Hazard]] = {
    "c01": (8, N, 8, G),
    "c02": (3, N, 3, Z),
    "c03": (8, 2, N, G),
    "c04": (4, N, N, Z),
    "c05": (2, 1, 2, Z),
    "c06": (8, N, N, Z),
    "c07": (5, N, 5, Z),
    "c08": (1, N, 1, Z),
    "c09": (1, N, 1, Z),
    "c10": (5, N, 5, Z),
    "c11": (3, N, N, Z),
    "c12": (2, 2, N, F),
    "c13": (3, N, 3, Z),
    "c14": (2, 1, 2, Z),
    "c15": (3, N, 3, F),
    "c16": (N, N, N, Z),
    "c17": (4, N, 4, Z),
    "c18": (N, N, N, Z),
    "c19": (N, N, N, Z),
    "c20": (1, N, N, Z),
    "c21": (1, N, 1, Z),
    "c22": (2, 2, 1, Z),
    "c23": (3, N, 3, Z),
    "c24": (3, 3, N, Z),
    "c25": (1, N, 1, Z),
    "c26": (4, N, 4, Z),
    "c27": (N, N, N, Z),
    "c28": (2, N, N, Z),
    "c29": (1, N, 1, W),
    "c30": (4, 1, N, Z),
    "c31": (3, 2, 3, Z),
    "c32": (1, N, N, Z),
    "c33": (1, N, 1, Z),
    "c34": (N, N, N, E),
    "c35": (1, 1, N, G | F),
    "c36": (N, N, N, Z),
    "c37": (1, N, N, Z),
    "c38": (8, 1, N, Z),
    "c39": (2, 0, 2, E),
    "c40": (1, N, 1, Z),
}


def as_tuple(c: Counts) -> tuple[int | None, int | None, int | None, Hazard]:
    return (c.people, c.injured, c.trapped, c.hazards)


@pytest.mark.skipif(not SCENARIO.exists(), reason="data/scenario/callers.json not on this branch")
def test_scenario_at_least_35_of_40() -> None:
    callers = json.loads(SCENARIO.read_text(encoding="utf-8"))
    assert {c["id"] for c in callers} == set(EXPECTED)
    misses = [
        (c["id"], as_tuple(extract_counts(c["text"])), EXPECTED[c["id"]])
        for c in callers
        if as_tuple(extract_counts(c["text"])) != EXPECTED[c["id"]]
    ]
    assert len(misses) <= 5, misses  # issue threshold; scenario texts may still change


@pytest.mark.parametrize(
    ("text", "people", "injured", "trapped"),
    [
        ("Enkaz altında üç kişi var.", 3, None, 3),
        ("3 kişi enkaz altında.", 3, None, 3),
        ("İki kişi yaralı.", 2, 2, None),
        ("Bina çöktü, içeride on dört kişi var.", 14, None, None),
        ("İçeride yedi sekiz kişi var.", 8, None, None),
        ("Annem ve babam enkaz altında.", 2, None, 2),
        ("Anne baba ve iki çocuk içeride.", 4, None, None),
        ("Babam nefes alamıyor.", 1, 1, None),
        ("Mahsur kalan bir aile var, üç kişi.", 3, None, 3),
        ("Üç kişi enkaz altında, ikisi yaralı.", 3, 2, 3),
        ("Asansörde iki kişi kaldı, yaralı yok.", 2, 0, 2),
        ("Yaralı var, enkaz altında mahsur kalanlar var.", 1, 1, 1),
        ("Kaç kişi bilmiyorum.", None, None, None),
        ("Üç yaralı var, biri ağır, bilinci kapalı.", 3, 3, None),
        ("Komşumuz sıkıştı, bacağı kırık.", 1, 1, 1),
        ("Yaralılar var.", 1, 1, None),
        ("İçeride mahsur kalanlar var.", 1, None, 1),
        ("İnsanlar altında kaldı.", 1, None, 1),
        ("Yaralı yok, herkes dışarıda.", None, 0, None),
        ("Yüz kişi enkaz altında.", 100, None, 100),
        ("İki yüz on kişi içeride.", 210, None, None),
        ("Üç yüz kişi var.", 254, None, None),
        ("Beş kişi var, 3'ü yaralı.", 5, 3, None),
        ("Altı kişi var, dördü yaralı.", 6, 4, None),
        ("Üç kişi dışarıda kaldı.", 3, None, None),
        ("Sokakta kaldık, iki kişiyiz.", 2, None, None),
        ("Kardeşim beşinci katta kaldı.", 1, None, 1),
        ("Asansörde iki kişi kaldı.", 2, None, 2),
        ("Yukarıda komşularım kaldı, en az beş kişi.", 5, None, 5),
        ("Mahsur kalan yok.", None, None, 0),
        ("Enkaz altında kimse yok.", None, None, 0),
        ("Yaralılar var ama mahsur yok.", 1, 1, 0),
        ("Enkaz altında kalanlardan haber yok.", 1, None, 1),
        ("Beş kişi var, ikisi mahsur.", 5, None, 2),
        ("5 kişi, 2'si enkaz altında.", 5, None, 2),
        ("İki kişi göçükte kaldı.", 2, None, 2),
        ("Annem evde kaldı.", 1, None, 1),
        ("Kızım odasında kaldı.", 1, None, 1),
    ],
)
def test_counts(text: str, people: int | None, injured: int | None, trapped: int | None) -> None:
    c = extract_counts(text)
    assert (c.people, c.injured, c.trapped) == (people, injured, trapped)


@pytest.mark.parametrize(
    "text",
    [
        "Yelkovan Sokak on dört numara çöktü.",
        "On katlı bina yıkıldı.",
        "Üçüncü kattaydık, dördüncü kattan çıktım.",
        "Kumru Sokak 7, bina hasarlı.",
    ],
)
def test_addresses_and_floors_are_not_counts(text: str) -> None:
    c = extract_counts(text)
    assert (c.people, c.injured, c.trapped) == (None, None, None)


@pytest.mark.parametrize(
    ("text", "hazards"),
    [
        ("Gaz kokusu var.", Hazard.GAS),
        ("Alt katta yangın çıktı.", Hazard.FIRE),
        ("Bodrumu su bastı, borular patladı.", Hazard.WATER),
        ("Elektrik telleri yere düştü.", Hazard.ELECTRICITY),
        ("Kıvılcım çıkıyor.", Hazard.ELECTRICITY),
        ("Bina çökmek üzere.", Hazard.COLLAPSE),
        ("Gaz kokusu ve yangın var.", Hazard.GAS | Hazard.FIRE),
        ("Toz duman her yer.", Hazard.NONE),
        ("Elektrik kesildi.", Hazard.NONE),
        ("Bina çöktü.", Hazard.NONE),
        ("Işıklar yanıyor, bina çöktü.", Hazard.NONE),
        ("Bina yanıyor.", Hazard.FIRE),
        ("Telefon kablosu koptu, ulaşamıyorum.", Hazard.NONE),
        ("Kablolar yerde.", Hazard.ELECTRICITY),
        ("Kablo kopmuş, sarkıyor.", Hazard.ELECTRICITY),
        ("Telefon yerde kaldı.", Hazard.NONE),
        ("Elektrik telleri yere düştü.", Hazard.ELECTRICITY),
        ("Arabalar yanıyor.", Hazard.FIRE),
        ("Kablo yanıyor.", Hazard.FIRE),
    ],
)
def test_hazards(text: str, hazards: Hazard) -> None:
    assert extract_hazards(text) == hazards


@pytest.mark.parametrize("text", ["", "   ", "...,,", "Alo, alo."])
def test_empty_or_contentless_text_gives_unknown(text: str) -> None:
    assert extract_counts(text) == Counts()


def test_uppercase_turkish_letters() -> None:
    c = extract_counts("İKİ KİŞİ YARALI, GAZ KOKUSU VAR")
    assert as_tuple(c) == (2, 2, None, Hazard.GAS)


def test_counts_are_capped_below_unknown() -> None:
    # 255 means unknown on the wire, so a large count must stop at 254.
    c = extract_counts("300 kişi enkaz altında")
    assert (c.people, c.trapped) == (254, 254)


def test_city_name_is_not_gas() -> None:
    assert extract_hazards("Gaziantep'te bina çöktü") == Hazard.NONE
