from dataclasses import dataclass, field

from kadem.center.priority import COUNT_CAP, W_TRAPPED, hazard_count, priority
from kadem.codecs.anlam import Hazard


@dataclass
class Inc:
    trapped: int | None = None
    injured: int | None = None
    hazards: int = 0
    report_ids: list[str] = field(default_factory=lambda: ["r1"])


def score(**kwargs: object) -> float:
    return priority(Inc(**kwargs)).total  # type: ignore[arg-type]


def test_order_trapped_injured_hazard_reports() -> None:
    # incidents that differ by one unit of each factor
    assert score(trapped=1) > score(injured=1)
    assert score(injured=1) > score(hazards=Hazard.GAS)
    assert score(hazards=Hazard.GAS) > score(report_ids=["r1", "r2", "r3"])
    assert score(report_ids=["r1", "r2"]) > score()


def test_unknown_counts_add_nothing() -> None:
    assert score(trapped=None, injured=None) == score(trapped=0, injured=0)


def test_counts_are_capped() -> None:
    capped = priority(Inc(trapped=500))
    assert capped.trapped == W_TRAPPED * COUNT_CAP


def test_hazard_types_counted_once_each() -> None:
    assert hazard_count(Hazard.FIRE | Hazard.GAS | Hazard.ELECTRICITY) == 3
    assert hazard_count(Hazard.NONE) == 0


def test_breakdown_sums_to_total() -> None:
    p = priority(Inc(trapped=2, injured=1, hazards=Hazard.FIRE, report_ids=["a", "b", "c"]))
    assert p.total == round(p.trapped + p.injured + p.hazards + p.reports, 1)
    assert p.total == 60 + 12 + 8 + 12
