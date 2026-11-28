"""Calls that fit in a link (contract 4.4, `links.<name>.fits`).

Tiers 1 and 2 follow admission exactly (`Link.try_reserve`). Tier 3 reserves nothing, so its
figure is an estimate from a per-call rate. Legacy codecs are plain codec rates. Payload only.
"""

from __future__ import annotations

import math
from collections.abc import Iterable

from kadem.relay.link import _EPS, ADMISSION_SHARE, TIER_KBPS

# Eval table: 138 payload bytes per 10 s tier-3 utterance.
TIER3_KBPS_DEFAULT = 0.11
# Pooled tier-3 call time needed before the measured rate replaces the default.
TIER3_MIN_MS = 10_000
LEGACY_KBPS: dict[str, float] = {"g711": 64.0, "amr": 12.2, "g729": 8.0}


def tier3_rate_kbps(samples: Iterable[tuple[int, int]]) -> float:
    """Pooled rate of the current tier-3 calls from `(payload_bytes, ms_in_tier_3)` per call.

    Falls back to the default until the calls together have `TIER3_MIN_MS` of tier-3 time and
    sent something, so one fresh call (or one intro packet) does not swing the estimate.
    """
    total_bytes = total_ms = 0
    for payload_bytes, ms in samples:
        total_bytes += payload_bytes
        total_ms += ms
    if total_ms < TIER3_MIN_MS or total_bytes <= 0:
        return TIER3_KBPS_DEFAULT
    return total_bytes * 8 / total_ms


def _count(kbps: float, per_call_kbps: float) -> int:
    return max(0, math.floor((kbps + _EPS) / per_call_kbps))


def calls_that_fit(link_kbps: float, tier3_kbps: float = TIER3_KBPS_DEFAULT) -> dict[str, float]:
    share = ADMISSION_SHARE * link_kbps
    fits: dict[str, float] = {
        "1": _count(share, TIER_KBPS[1]),
        "2": _count(share, TIER_KBPS[2]),
        "3": _count(link_kbps, tier3_kbps),
    }
    for name, kbps in LEGACY_KBPS.items():
        fits[name] = _count(link_kbps, kbps)
    fits["tier3_kbps"] = round(tier3_kbps, 4)
    return fits
