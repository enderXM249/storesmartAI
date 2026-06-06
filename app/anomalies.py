"""Operational anomaly detection: queue spike, conversion drop, dead zone.

Each anomaly carries a severity (INFO / WARN / CRITICAL) and a concrete
suggested_action so an operator can act without reading the code.
"""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import pos
from .metrics import _day_filter, latest_day, unique_visitors
from .models import EventRow

QUEUE_WARN = 4
QUEUE_CRITICAL = 7
DEAD_ZONE_MINUTES = 30
CONV_DROP_RATIO = 0.7  # today < 70% of 7-day avg -> drop


def _current_queue_depth(db: Session, store_id: str, day: date) -> tuple[int, object]:
    row = db.execute(
        _day_filter(
            select(EventRow.queue_depth, EventRow.ts)
            .where(EventRow.store_id == store_id)
            .where(EventRow.queue_depth.isnot(None)),
            day,
        ).order_by(EventRow.ts.desc()).limit(1)
    ).first()
    if not row:
        return 0, None
    return int(row[0] or 0), row[1]


def _conversion_for(db: Session, store_id: str, day: date) -> float:
    visitors = unique_visitors(db, store_id, day)
    if not visitors:
        return 0.0
    conv = pos.converted_visitors(db, store_id, day) & visitors
    return len(conv) / len(visitors)


def compute_anomalies(db: Session, store_id: str, day: date | None = None) -> dict:
    day = day or latest_day(db, store_id)
    out: list[dict] = []
    if day is None:
        return {"store_id": store_id, "date": None, "anomalies": []}

    # 1. Queue spike (current depth)
    depth, _ = _current_queue_depth(db, store_id, day)
    if depth >= QUEUE_CRITICAL:
        out.append(_a("BILLING_QUEUE_SPIKE", "CRITICAL",
                      f"Billing queue depth is {depth}.",
                      "Open an additional billing counter immediately."))
    elif depth >= QUEUE_WARN:
        out.append(_a("BILLING_QUEUE_SPIKE", "WARN",
                      f"Billing queue depth is {depth}.",
                      "Alert floor staff; prepare to open a second counter."))

    # 2. Conversion drop vs trailing 7-day average
    today_conv = _conversion_for(db, store_id, day)
    hist = []
    for i in range(1, 8):
        d = day - timedelta(days=i)
        # only consider days that actually have traffic
        if unique_visitors(db, store_id, d):
            hist.append(_conversion_for(db, store_id, d))
    if hist:
        avg = sum(hist) / len(hist)
        if avg > 0 and today_conv < avg * CONV_DROP_RATIO:
            out.append(_a("CONVERSION_DROP", "WARN",
                          f"Conversion {today_conv:.1%} vs 7-day avg {avg:.1%}.",
                          "Check staffing, stock, and billing wait times."))

    # 3. Dead zones (no visits in last DEAD_ZONE_MINUTES of the data window)
    last_ts = db.scalar(_day_filter(select(func.max(EventRow.ts)).where(EventRow.store_id == store_id), day))
    if last_ts is not None:
        cutoff = last_ts - timedelta(minutes=DEAD_ZONE_MINUTES)
        all_zones = set(db.scalars(
            _day_filter(select(EventRow.zone_id).where(EventRow.store_id == store_id)
                        .where(EventRow.zone_id.isnot(None)), day)
        ).all())
        recent_zones = set(db.scalars(
            select(EventRow.zone_id).where(EventRow.store_id == store_id)
            .where(EventRow.zone_id.isnot(None)).where(EventRow.ts >= cutoff)
        ).all())
        for z in sorted(all_zones - recent_zones):
            out.append(_a("DEAD_ZONE", "INFO",
                          f"Zone {z} had no visits in the last {DEAD_ZONE_MINUTES} min.",
                          f"Consider a promotion or staff prompt near {z}."))

    return {"store_id": store_id, "date": day.isoformat(), "anomalies": out}


def _a(atype: str, severity: str, message: str, action: str) -> dict:
    return {"type": atype, "severity": severity, "message": message, "suggested_action": action}
