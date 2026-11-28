"""Incident priority (contract 6.1). Pure logic; the panel sorts by it, the operator decides.

    puan = 30 × enkaz altındaki kişi
         + 12 × yaralı
         +  8 × tehlike türü   (yangın, gaz, su, elektrik, süren çökme)
         +  6 × log2(1 + bildirim sayısı)

Person counts are capped at 10 so one exaggerated report cannot bury every other incident; an
unknown count (None) adds nothing. The weights give the order the plan asks for when incidents
differ by one unit: one person under debris outweighs one injured, one injured outweighs one hazard,
and one hazard outweighs a few extra reports. Live trapped victims first follows the INSARAG
worksite triage idea (confirmed live victims before everything else).

`priority()` returns the parts as well as the total so the panel can show why an incident ranks
where it does.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Protocol

from kadem.codecs.anlam import Hazard

W_TRAPPED = 30.0
W_INJURED = 12.0
W_HAZARD = 8.0
W_REPORTS = 6.0
COUNT_CAP = 10
HAZARD_TYPES = (Hazard.FIRE, Hazard.GAS, Hazard.WATER, Hazard.ELECTRICITY, Hazard.COLLAPSE)


class IncidentLike(Protocol):
    @property
    def trapped(self) -> int | None: ...
    @property
    def injured(self) -> int | None: ...
    @property
    def hazards(self) -> int: ...
    @property
    def report_ids(self) -> list[str]: ...


@dataclass(frozen=True)
class Priority:
    trapped: float
    injured: float
    hazards: float
    reports: float

    @property
    def total(self) -> float:
        return round(self.trapped + self.injured + self.hazards + self.reports, 1)


def _capped(value: int | None) -> int:
    return 0 if value is None else max(0, min(value, COUNT_CAP))


def hazard_count(hazards: int) -> int:
    return sum(1 for h in HAZARD_TYPES if hazards & h)


def priority(incident: IncidentLike) -> Priority:
    return Priority(
        trapped=W_TRAPPED * _capped(incident.trapped),
        injured=W_INJURED * _capped(incident.injured),
        hazards=W_HAZARD * hazard_count(incident.hazards),
        reports=round(W_REPORTS * math.log2(1 + len(incident.report_ids)), 1),
    )
