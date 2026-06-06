"""Read-time cross-camera visitor linkage.

In live streaming each camera emits its own camera-local visitor ids
(VISZ_/VISB_). To make the funnel and conversion meaningful without mutating
stored data, we compute a {local_id -> entry_id} map at query time using the
same temporal-overlap heuristic as the batch relink: a floor/billing session is
attributed to the ENTRY session whose [enter, exit] window it overlaps most.
"""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .metrics import _day_filter
from .models import EventRow

DEFAULT_SESSION_S = 600


def visitor_map(db: Session, store_id: str, day: date) -> dict[str, str]:
    # entry spans
    rows = db.execute(
        _day_filter(
            select(EventRow.visitor_id, EventRow.event_type, EventRow.ts)
            .where(EventRow.store_id == store_id)
            .where(EventRow.event_type.in_(("ENTRY", "REENTRY", "EXIT"))),
            day,
        )
    ).all()
    spans: dict[str, list] = {}
    for vid, et, ts in rows:
        if et in ("ENTRY", "REENTRY"):
            s = spans.setdefault(vid, [ts, ts + timedelta(seconds=DEFAULT_SESSION_S)])
            s[0] = min(s[0], ts)
        elif vid in spans:
            spans[vid][1] = ts
    if not spans:
        return {}

    # local sessions (floor / billing cams)
    locs = db.execute(
        _day_filter(
            select(EventRow.visitor_id, func.min(EventRow.ts), func.max(EventRow.ts))
            .where(EventRow.store_id == store_id),
            day,
        ).group_by(EventRow.visitor_id)
    ).all()

    mapping: dict[str, str] = {}
    for lvid, ls, le in locs:
        if not lvid.startswith(("VISZ_", "VISB_")):
            continue
        best, best_ov = None, None
        for evid, (es, ee) in spans.items():
            if le < es or ls > ee:
                continue
            ov = (min(le, ee) - max(ls, es)).total_seconds()
            if best is None or ov > best_ov:
                best, best_ov = evid, ov
        if best is not None:
            mapping[lvid] = best
    return mapping


def resolve(vids, mapping: dict[str, str]) -> set[str]:
    """Map a set of (possibly camera-local) visitor ids to canonical ids."""
    return {mapping.get(v, v) for v in vids}
