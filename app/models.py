"""ORM tables + Pydantic request/response schemas."""
from __future__ import annotations

from datetime import datetime, timezone

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import Boolean, DateTime, Float, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base

EVENT_TYPES = {
    "ENTRY", "EXIT", "ZONE_ENTER", "ZONE_EXIT", "ZONE_DWELL",
    "BILLING_QUEUE_JOIN", "BILLING_QUEUE_ABANDON", "REENTRY",
}


# --------------------------------------------------------------------------- #
# ORM
# --------------------------------------------------------------------------- #
class EventRow(Base):
    __tablename__ = "events"

    event_id: Mapped[str] = mapped_column(String, primary_key=True)
    store_id: Mapped[str] = mapped_column(String, index=True)
    camera_id: Mapped[str] = mapped_column(String)
    visitor_id: Mapped[str] = mapped_column(String, index=True)
    event_type: Mapped[str] = mapped_column(String, index=True)
    ts: Mapped[datetime] = mapped_column(DateTime, index=True)
    zone_id: Mapped[str | None] = mapped_column(String, nullable=True)
    dwell_ms: Mapped[int] = mapped_column(Integer, default=0)
    is_staff: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    queue_depth: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sku_zone: Mapped[str | None] = mapped_column(String, nullable=True)
    session_seq: Mapped[int] = mapped_column(Integer, default=0)
    ingested_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc))


class PosRow(Base):
    __tablename__ = "pos_transactions"

    transaction_id: Mapped[str] = mapped_column(String, primary_key=True)
    store_id: Mapped[str] = mapped_column(String, index=True)
    ts: Mapped[datetime] = mapped_column(DateTime, index=True)
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    brand_name: Mapped[str | None] = mapped_column(String, nullable=True)


# --------------------------------------------------------------------------- #
# Pydantic
# --------------------------------------------------------------------------- #
class EventMeta(BaseModel):
    queue_depth: int | None = None
    sku_zone: str | None = None
    session_seq: int = 0


class EventIn(BaseModel):
    event_id: str
    store_id: str
    camera_id: str
    visitor_id: str
    event_type: str
    timestamp: datetime
    zone_id: str | None = None
    dwell_ms: int = 0
    is_staff: bool = False
    confidence: float = 0.0
    metadata: EventMeta = Field(default_factory=EventMeta)

    @field_validator("event_type")
    @classmethod
    def _valid_type(cls, v: str) -> str:
        if v not in EVENT_TYPES:
            raise ValueError(f"invalid event_type {v!r}")
        return v

    @field_validator("confidence")
    @classmethod
    def _valid_conf(cls, v: float) -> float:
        if not 0.0 <= v <= 1.0:
            raise ValueError("confidence must be in [0, 1]")
        return v

    def to_row(self) -> EventRow:
        ts = self.timestamp
        if ts.tzinfo is not None:
            ts = ts.astimezone(timezone.utc).replace(tzinfo=None)
        return EventRow(
            event_id=self.event_id, store_id=self.store_id, camera_id=self.camera_id,
            visitor_id=self.visitor_id, event_type=self.event_type, ts=ts,
            zone_id=self.zone_id, dwell_ms=self.dwell_ms, is_staff=self.is_staff,
            confidence=self.confidence, queue_depth=self.metadata.queue_depth,
            sku_zone=self.metadata.sku_zone, session_seq=self.metadata.session_seq,
        )


class IngestRequest(BaseModel):
    events: list[EventIn] = Field(..., max_length=500)


class IngestResponse(BaseModel):
    received: int
    inserted: int
    duplicates: int
    rejected: int
    errors: list[dict] = []
