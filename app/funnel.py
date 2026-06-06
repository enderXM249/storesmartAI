"""Conversion funnel: Entry -> Zone Visit -> Billing Queue -> Purchase.

The unit is the visitor *session* (distinct visitor_id), not the raw event, so
re-entries never double-count. Stages are progressive (each is a subset of the
prior) which guarantees monotonic, interpretable drop-off percentages.
"""
from __future__ import annotations

from datetime import date

from sqlalchemy.orm import Session

from sqlalchemy import select

from . import linkage, pos
from .metrics import _day_filter, latest_day, unique_visitors
from .models import EventRow


def _visitors_with(db: Session, store_id: str, day: date, event_types: tuple[str, ...]) -> set[str]:
    q = (
        select(EventRow.visitor_id)
        .where(EventRow.store_id == store_id)
        .where(EventRow.is_staff.is_(False))
        .where(EventRow.event_type.in_(event_types))
    )
    return set(db.scalars(_day_filter(q, day)).all())


def compute_funnel(db: Session, store_id: str, day: date | None = None) -> dict:
    day = day or latest_day(db, store_id)
    if day is None:
        return {"store_id": store_id, "date": None, "stages": [], "zero_traffic": True}

    vmap = linkage.visitor_map(db, store_id, day)
    entered = unique_visitors(db, store_id, day)

    # Cameras are independent, so a visitor seen at billing may have no detected
    # zone pass. Build stages from the deepest outward so reaching a later stage
    # implies the earlier ones -> counts stay monotonic without dropping a real
    # buyer who slipped past the zone camera.
    zone_seen = entered & linkage.resolve(_visitors_with(db, store_id, day, ("ZONE_ENTER",)), vmap)
    bill_seen = entered & linkage.resolve(
        _visitors_with(db, store_id, day, ("BILLING_QUEUE_JOIN", "BILLING_QUEUE_ABANDON")), vmap)
    purchase = entered & linkage.resolve(pos.converted_visitors(db, store_id, day), vmap)
    billing = bill_seen | purchase
    zone = zone_seen | billing

    counts = [
        ("Entry", len(entered)),
        ("Zone Visit", len(zone)),
        ("Billing Queue", len(billing)),
        ("Purchase", len(purchase)),
    ]
    stages = []
    for i, (name, n) in enumerate(counts):
        prev = counts[i - 1][1] if i > 0 else n
        dropoff = round((1 - n / prev) * 100, 1) if prev else 0.0
        overall = round((n / counts[0][1]) * 100, 1) if counts[0][1] else 0.0
        stages.append({
            "stage": name, "count": n,
            "dropoff_pct_from_prev": dropoff if i > 0 else 0.0,
            "pct_of_entry": overall,
        })

    return {
        "store_id": store_id, "date": day.isoformat(),
        "stages": stages, "zero_traffic": len(entered) == 0,
    }
