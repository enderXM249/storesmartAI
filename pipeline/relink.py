"""Temporal cross-camera Re-ID.

Full appearance-based Re-ID across non-overlapping CCTV angles is unreliable on
blurred-face retail footage, so we use a deliberately simple, explainable
heuristic: a floor/billing camera-local session is attributed to the ENTRY
session whose [enter, exit] interval it overlaps most in time. Sessions with no
temporal overlap stay unattributed (they still count as raw events but not as a
linked visitor in the funnel). Trade-offs are documented in docs/DESIGN.md.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from . import schema

DEFAULT_SESSION_S = 600  # assumed dwell when an ENTRY has no matching EXIT


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def relink(events: list[dict]) -> list[dict]:
    """Reassign camera-local visitor_ids to entry visitor_ids in place."""
    by_store: dict[str, list[dict]] = {}
    for e in events:
        by_store.setdefault(e["store_id"], []).append(e)

    for store_id, evs in by_store.items():
        entry_spans: dict[str, list[datetime]] = {}  # vid -> [start, end]
        for e in evs:
            if e["event_type"] in (schema.ENTRY, schema.REENTRY):
                t = _parse(e["timestamp"])
                span = entry_spans.setdefault(e["visitor_id"], [t, t + timedelta(seconds=DEFAULT_SESSION_S)])
                span[0] = min(span[0], t)
            elif e["event_type"] == schema.EXIT:
                t = _parse(e["timestamp"])
                if e["visitor_id"] in entry_spans:
                    entry_spans[e["visitor_id"]][1] = t

        # collect local (floor/billing) sessions
        local_spans: dict[str, list[datetime]] = {}
        for e in evs:
            vid = e["visitor_id"]
            if vid.startswith(("VISZ_", "VISB_")):
                t = _parse(e["timestamp"])
                if vid not in local_spans:
                    local_spans[vid] = [t, t]
                else:
                    local_spans[vid][0] = min(local_spans[vid][0], t)
                    local_spans[vid][1] = max(local_spans[vid][1], t)

        mapping: dict[str, str] = {}
        for lvid, (ls, le) in local_spans.items():
            best_vid, best_overlap = None, None
            for evid, (es, ee) in entry_spans.items():
                if le < es or ls > ee:
                    continue  # no temporal relationship at all
                overlap = (min(le, ee) - max(ls, es)).total_seconds()
                if best_vid is None or overlap > best_overlap:
                    best_vid, best_overlap = evid, overlap
            if best_vid is not None:
                mapping[lvid] = best_vid

        for e in evs:
            if e["visitor_id"] in mapping:
                e["visitor_id"] = mapping[e["visitor_id"]]

    return events
