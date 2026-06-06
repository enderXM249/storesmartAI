"""Real-time store metrics (recomputed per request, never cached from yesterday)."""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import pos
from .models import EventRow

ENTRY_EVENTS = ("ENTRY", "REENTRY")


def latest_day(db: Session, store_id: str) -> date | None:
    mx = db.scalar(select(func.max(EventRow.ts)).where(EventRow.store_id == store_id))
    return mx.date() if mx else None


def _day_filter(q, day: date):
    start = datetime(day.year, day.month, day.day)
    end = datetime(day.year, day.month, day.day, 23, 59, 59, 999999)
    return q.where(EventRow.ts >= start).where(EventRow.ts <= end)


def unique_visitors(db: Session, store_id: str, day: date) -> set[str]:
    """Distinct non-staff visitors who entered (re-entries collapse to one id)."""
    q = (
        select(EventRow.visitor_id)
        .where(EventRow.store_id == store_id)
        .where(EventRow.is_staff.is_(False))
        .where(EventRow.event_type.in_(ENTRY_EVENTS))
    )
    return set(db.scalars(_day_filter(q, day)).all())


def compute_metrics(db: Session, store_id: str, day: date | None = None) -> dict:
    day = day or latest_day(db, store_id)
    if day is None:
        return {
            "store_id": store_id, "date": None, "unique_visitors": 0,
            "conversion_rate": 0.0, "converted_visitors": 0, "purchases": 0,
            "avg_dwell_per_zone_ms": {}, "queue_depth": 0, "abandonment_rate": 0.0,
            "zero_traffic": True, "staff_excluded": True,
        }

    from . import linkage
    visitors = unique_visitors(db, store_id, day)
    vmap = linkage.visitor_map(db, store_id, day)
    converted = linkage.resolve(pos.converted_visitors(db, store_id, day), vmap) & visitors
    conv_rate = (len(converted) / len(visitors)) if visitors else 0.0

    # avg dwell per zone (non-staff, from dwell-bearing events)
    rows = db.execute(
        _day_filter(
            select(EventRow.zone_id, func.avg(EventRow.dwell_ms))
            .where(EventRow.store_id == store_id)
            .where(EventRow.is_staff.is_(False))
            .where(EventRow.event_type.in_(("ZONE_EXIT", "ZONE_DWELL")))
            .where(EventRow.zone_id.isnot(None)),
            day,
        ).group_by(EventRow.zone_id)
    ).all()
    avg_dwell = {z: round(float(v), 1) for z, v in rows}

    # current queue depth = most recent billing event's depth
    qd = db.scalar(
        _day_filter(
            select(EventRow.queue_depth)
            .where(EventRow.store_id == store_id)
            .where(EventRow.queue_depth.isnot(None)),
            day,
        ).order_by(EventRow.ts.desc()).limit(1)
    )

    joins = db.scalar(
        _day_filter(
            select(func.count()).where(EventRow.store_id == store_id)
            .where(EventRow.event_type == "BILLING_QUEUE_JOIN"), day,
        )
    ) or 0
    abandons = db.scalar(
        _day_filter(
            select(func.count()).where(EventRow.store_id == store_id)
            .where(EventRow.event_type == "BILLING_QUEUE_ABANDON"), day,
        )
    ) or 0
    abandon_rate = (abandons / joins) if joins else 0.0

    return {
        "store_id": store_id,
        "date": day.isoformat(),
        "unique_visitors": len(visitors),
        "conversion_rate": round(conv_rate, 4),
        "converted_visitors": len(converted),
        "purchases": pos.purchase_count(db, store_id, day),
        "avg_dwell_per_zone_ms": avg_dwell,
        "queue_depth": int(qd or 0),
        "abandonment_rate": round(abandon_rate, 4),
        "zero_traffic": len(visitors) == 0,
        "staff_excluded": True,
    }
