"""Test fixtures: isolated temp SQLite DB per test, no torch/ultralytics needed."""
import os
import tempfile

# Point the app at a throwaway DB BEFORE importing any app module.
_DBFILE = os.path.join(tempfile.gettempdir(), "store_intel_test.db")
if os.path.exists(_DBFILE):
    os.remove(_DBFILE)
os.environ["STORE_DB_URL"] = f"sqlite:///{_DBFILE}"

from datetime import datetime  # noqa: E402

import pytest  # noqa: E402

from app.db import Base, SessionLocal, engine  # noqa: E402
from app.models import EventRow, PosRow  # noqa: E402


@pytest.fixture
def db():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()


@pytest.fixture
def add_event(db):
    def _add(**kw):
        defaults = dict(
            event_id=f"e{db.query(EventRow).count()}_{kw.get('event_type','X')}_{kw.get('visitor_id','v')}",
            store_id="S1", camera_id="CAM", visitor_id="v1", event_type="ENTRY",
            ts=datetime(2026, 4, 10, 12, 0, 0), zone_id=None, dwell_ms=0,
            is_staff=False, confidence=0.9, queue_depth=None, sku_zone=None, session_seq=1,
        )
        defaults.update(kw)
        db.add(EventRow(**defaults))
        db.commit()
    return _add


@pytest.fixture
def add_pos(db):
    def _add(txn_id, store_id, ts, amount=100.0):
        db.add(PosRow(transaction_id=txn_id, store_id=store_id, ts=ts, amount=amount))
        db.commit()
    return _add
