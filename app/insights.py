"""Auxiliary read endpoints powering the richer dashboard visualisations."""
from __future__ import annotations

from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .metrics import _day_filter, latest_day
from .models import EventRow


def recent_events(db: Session, store_id: str, limit: int = 25) -> dict:
    rows = db.execute(
        select(
            EventRow.ts, EventRow.event_type, EventRow.visitor_id,
            EventRow.zone_id, EventRow.is_staff, EventRow.camera_id,
        )
        .where(EventRow.store_id == store_id)
        .order_by(EventRow.ts.desc())
        .limit(limit)
    ).all()
    return {
        "store_id": store_id,
        "events": [
            {
                "ts": ts.isoformat(), "event_type": et, "visitor_id": vid,
                "zone_id": z, "is_staff": bool(staff), "camera_id": cam,
            }
            for ts, et, vid, z, staff, cam in rows
        ],
    }


def timeline(db: Session, store_id: str, day: date | None = None) -> dict:
    """Per-minute counts of entries vs zone visits (for the live sparkline)."""
    day = day or latest_day(db, store_id)
    if day is None:
        return {"store_id": store_id, "date": None, "buckets": []}

    minute = func.strftime("%H:%M", EventRow.ts)
    rows = db.execute(
        _day_filter(
            select(minute, EventRow.event_type, func.count())
            .where(EventRow.store_id == store_id)
            .where(EventRow.is_staff.is_(False)),
            day,
        ).group_by(minute, EventRow.event_type)
    ).all()

    buckets: dict[str, dict[str, int]] = {}
    for m, et, n in rows:
        b = buckets.setdefault(m, {"entries": 0, "zone_visits": 0})
        if et in ("ENTRY", "REENTRY"):
            b["entries"] += int(n)
        elif et == "ZONE_ENTER":
            b["zone_visits"] += int(n)

    series = [{"t": k, **v} for k, v in sorted(buckets.items())]
    return {"store_id": store_id, "date": day.isoformat(), "buckets": series}
