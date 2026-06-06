"""Zone heatmap: visit frequency + avg dwell, normalised 0-100 for grid rendering."""
from __future__ import annotations

from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .metrics import _day_filter, latest_day
from .models import EventRow

MIN_SESSIONS_FOR_CONFIDENCE = 20


def compute_heatmap(db: Session, store_id: str, day: date | None = None) -> dict:
    day = day or latest_day(db, store_id)
    if day is None:
        return {"store_id": store_id, "date": None, "zones": [], "data_confidence": False}

    # visit frequency = distinct non-staff visitors that entered each zone
    freq_rows = db.execute(
        _day_filter(
            select(EventRow.zone_id, func.count(func.distinct(EventRow.visitor_id)))
            .where(EventRow.store_id == store_id)
            .where(EventRow.is_staff.is_(False))
            .where(EventRow.event_type == "ZONE_ENTER")
            .where(EventRow.zone_id.isnot(None)),
            day,
        ).group_by(EventRow.zone_id)
    ).all()
    freq = {z: int(c) for z, c in freq_rows}

    dwell_rows = db.execute(
        _day_filter(
            select(EventRow.zone_id, func.avg(EventRow.dwell_ms))
            .where(EventRow.store_id == store_id)
            .where(EventRow.is_staff.is_(False))
            .where(EventRow.event_type.in_(("ZONE_EXIT", "ZONE_DWELL")))
            .where(EventRow.zone_id.isnot(None)),
            day,
        ).group_by(EventRow.zone_id)
    ).all()
    dwell = {z: float(v) for z, v in dwell_rows}

    max_freq = max(freq.values()) if freq else 0
    max_dwell = max(dwell.values()) if dwell else 0.0

    zones = []
    for z in sorted(set(freq) | set(dwell)):
        zones.append({
            "zone_id": z,
            "visits": freq.get(z, 0),
            "avg_dwell_ms": round(dwell.get(z, 0.0), 1),
            "visit_score": round(100 * freq.get(z, 0) / max_freq, 1) if max_freq else 0.0,
            "dwell_score": round(100 * dwell.get(z, 0.0) / max_dwell, 1) if max_dwell else 0.0,
        })

    total_sessions = sum(freq.values())
    return {
        "store_id": store_id, "date": day.isoformat(), "zones": zones,
        "data_confidence": total_sessions >= MIN_SESSIONS_FOR_CONFIDENCE,
        "session_count": total_sessions,
    }
