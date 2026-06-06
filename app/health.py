"""Health endpoint: service status + per-store feed freshness.

Staleness is measured against ingestion wall-clock (when the feed last delivered
an event), not the historical event timestamp -- that is what an on-call
engineer actually cares about: "is the detection feed still sending?".
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import EventRow

STALE_LAG_SECONDS = 10 * 60


def compute_health(db: Session) -> dict:
    rows = db.execute(
        select(
            EventRow.store_id,
            func.max(EventRow.ts),
            func.max(EventRow.ingested_at),
            func.count(),
        ).group_by(EventRow.store_id)
    ).all()

    now = datetime.now(timezone.utc)
    stores = []
    any_stale = False
    for store_id, last_event_ts, last_ingest, n in rows:
        lag = None
        stale = False
        if last_ingest is not None:
            li = last_ingest if last_ingest.tzinfo else last_ingest.replace(tzinfo=timezone.utc)
            lag = (now - li).total_seconds()
            stale = lag > STALE_LAG_SECONDS
        any_stale = any_stale or stale
        stores.append({
            "store_id": store_id,
            "last_event_ts": last_event_ts.isoformat() if last_event_ts else None,
            "ingest_lag_seconds": round(lag, 1) if lag is not None else None,
            "event_count": int(n),
            "status": "STALE_FEED" if stale else "OK",
        })

    return {
        "status": "degraded" if any_stale else "ok",
        "time": now.isoformat(),
        "stores": stores,
    }
