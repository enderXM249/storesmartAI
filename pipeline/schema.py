"""Canonical event schema + builder.

This is the contract between the detection pipeline (producer) and the
Intelligence API (consumer). The API re-validates everything with Pydantic in
app/models.py; this builder just guarantees the pipeline emits the right shape.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

# Event type catalogue (Part A spec)
ENTRY = "ENTRY"
EXIT = "EXIT"
ZONE_ENTER = "ZONE_ENTER"
ZONE_EXIT = "ZONE_EXIT"
ZONE_DWELL = "ZONE_DWELL"
BILLING_QUEUE_JOIN = "BILLING_QUEUE_JOIN"
BILLING_QUEUE_ABANDON = "BILLING_QUEUE_ABANDON"
REENTRY = "REENTRY"

EVENT_TYPES = {
    ENTRY, EXIT, ZONE_ENTER, ZONE_EXIT, ZONE_DWELL,
    BILLING_QUEUE_JOIN, BILLING_QUEUE_ABANDON, REENTRY,
}


def iso_utc(dt: datetime) -> str:
    """ISO-8601 in UTC with a trailing Z."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def make_event(
    *,
    store_id: str,
    camera_id: str,
    visitor_id: str,
    event_type: str,
    timestamp: datetime,
    confidence: float,
    is_staff: bool = False,
    zone_id: str | None = None,
    dwell_ms: int = 0,
    queue_depth: int | None = None,
    sku_zone: str | None = None,
    session_seq: int = 0,
) -> dict:
    """Build one schema-compliant event dict."""
    if event_type not in EVENT_TYPES:
        raise ValueError(f"unknown event_type: {event_type}")
    return {
        "event_id": str(uuid.uuid4()),
        "store_id": store_id,
        "camera_id": camera_id,
        "visitor_id": visitor_id,
        "event_type": event_type,
        "timestamp": iso_utc(timestamp),
        "zone_id": zone_id,
        "dwell_ms": int(dwell_ms),
        "is_staff": bool(is_staff),
        "confidence": round(float(confidence), 4),
        "metadata": {
            "queue_depth": queue_depth,
            "sku_zone": sku_zone,
            "session_seq": int(session_seq),
        },
    }
