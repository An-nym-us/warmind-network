"""Find daily habits in a list of state changes. Pure maths, no Home Assistant.

A "habit" is: this thing changed to this state at about the same time of day
on most of the days we looked at.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from statistics import median

SLOT_MINUTES = 30


def find_habits(
    changes: list[tuple[str, str, datetime]],
    days: int,
    *,
    min_support: float = 0.6,
    min_days: int = 4,
) -> list[dict]:
    """``changes`` is a list of (entity_id, new_state, local time).

    Returns habits sorted by how consistent they are. ``support`` is the share
    of days on which the change happened within the same half-hour slot.
    """
    if days <= 0:
        return []
    # (entity, state, slot) -> {date: minutes after midnight}
    slots: dict[tuple[str, str, int], dict] = defaultdict(dict)
    for entity_id, state, when in changes:
        minutes = when.hour * 60 + when.minute
        slots[(entity_id, state, minutes // SLOT_MINUTES)].setdefault(
            when.date(), minutes
        )

    candidates = []
    for (entity_id, state, _slot), by_date in slots.items():
        support = len(by_date) / days
        if len(by_date) >= min_days and support >= min_support:
            typical = int(median(by_date.values()))
            candidates.append((support, entity_id, state, typical, len(by_date)))

    # Strongest first; skip a weaker candidate within an hour of one we kept.
    candidates.sort(key=lambda c: (-c[0], c[1], c[3]))
    kept: list[tuple] = []
    for cand in candidates:
        if any(
            k[1] == cand[1] and k[2] == cand[2] and abs(k[3] - cand[3]) < 60
            for k in kept
        ):
            continue
        kept.append(cand)

    return [
        {
            "entity_id": entity_id,
            "state": state,
            "typical_time": f"{typical // 60:02d}:{typical % 60:02d}",
            "days_seen": seen,
            "support": round(min(support, 1.0), 2),
        }
        for support, entity_id, state, typical, seen in kept
    ]
