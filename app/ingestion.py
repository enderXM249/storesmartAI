"""Event ingestion: validate, deduplicate, store. Idempotent by event_id."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import EventRow, IngestRequest, IngestResponse


def ingest(db: Session, req: IngestRequest) -> IngestResponse:
    received = len(req.events)
    if received == 0:
        return IngestResponse(received=0, inserted=0, duplicates=0, rejected=0)

    # Existing ids (idempotency) + in-batch de-dup.
    incoming_ids = [e.event_id for e in req.events]
    existing = set(
        db.scalars(select(EventRow.event_id).where(EventRow.event_id.in_(incoming_ids))).all()
    )

    inserted = duplicates = 0
    seen_in_batch: set[str] = set()
    for e in req.events:
        if e.event_id in existing or e.event_id in seen_in_batch:
            duplicates += 1
            continue
        seen_in_batch.add(e.event_id)
        db.add(e.to_row())
        inserted += 1

    db.commit()
    return IngestResponse(
        received=received, inserted=inserted, duplicates=duplicates, rejected=0
    )
