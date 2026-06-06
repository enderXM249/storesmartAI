# PROMPT: "Write pytest tests for the Intelligence API analytics: ingest
#   idempotency/dedup, metrics with staff exclusion + POS conversion, funnel
#   session-dedup (re-entries not double counted), heatmap normalisation, and
#   the empty-store / zero-purchase edge cases the spec calls out."
# CHANGES MADE: added the all-staff clip case (unique_visitors must be 0, no
#   crash); switched conversion assertion to use the POS time-window correlation
#   instead of a hand-set flag; verified funnel stages are monotonically
#   non-increasing.
from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from app import funnel, heatmap, metrics
from app.main import app

DAY = datetime(2026, 4, 10).date()
T = datetime(2026, 4, 10, 12, 0, 0)


# ---------- ingestion (idempotency + dedup) ----------
def _evt(eid, etype="ENTRY", vid="v1", staff=False):
    return {
        "event_id": eid, "store_id": "S1", "camera_id": "CAM", "visitor_id": vid,
        "event_type": etype, "timestamp": "2026-04-10T12:00:00Z", "zone_id": None,
        "dwell_ms": 0, "is_staff": staff, "confidence": 0.9,
        "metadata": {"queue_depth": None, "sku_zone": None, "session_seq": 1},
    }


def test_ingest_is_idempotent_and_dedups():
    client = TestClient(app)
    payload = {"events": [_evt("a"), _evt("b"), _evt("a")]}  # 'a' duplicated in-batch
    r1 = client.post("/events/ingest", json=payload)
    assert r1.status_code == 200
    body = r1.json()
    assert body["inserted"] == 2 and body["duplicates"] == 1
    # replay the whole batch -> everything is now a duplicate
    r2 = client.post("/events/ingest", json={"events": [_evt("a"), _evt("b")]})
    assert r2.json()["inserted"] == 0 and r2.json()["duplicates"] == 2


def test_ingest_rejects_bad_event_type():
    client = TestClient(app)
    bad = _evt("z"); bad["event_type"] = "NONSENSE"
    r = client.post("/events/ingest", json={"events": [bad]})
    assert r.status_code == 422  # pydantic validation


# ---------- metrics ----------
def test_metrics_excludes_staff(add_event, db):
    add_event(event_id="e1", visitor_id="c1", event_type="ENTRY", is_staff=False)
    add_event(event_id="e2", visitor_id="c2", event_type="ENTRY", is_staff=False)
    add_event(event_id="e3", visitor_id="s1", event_type="ENTRY", is_staff=True)
    m = metrics.compute_metrics(db, "S1", DAY)
    assert m["unique_visitors"] == 2  # staff excluded
    assert m["zero_traffic"] is False


def test_metrics_all_staff_is_zero_traffic(add_event, db):
    add_event(event_id="e1", visitor_id="s1", event_type="ENTRY", is_staff=True)
    m = metrics.compute_metrics(db, "S1", DAY)
    assert m["unique_visitors"] == 0
    assert m["conversion_rate"] == 0.0
    assert m["zero_traffic"] is True


def test_metrics_empty_store(db):
    m = metrics.compute_metrics(db, "GHOST", DAY)
    assert m["unique_visitors"] == 0 and m["zero_traffic"] is True


def test_conversion_via_pos_window(add_event, add_pos, db):
    # two visitors enter; one reaches billing within 5 min before a txn
    add_event(event_id="e1", visitor_id="c1", event_type="ENTRY")
    add_event(event_id="e2", visitor_id="c2", event_type="ENTRY")
    add_event(event_id="e3", visitor_id="c1", event_type="BILLING_QUEUE_JOIN",
              ts=T + timedelta(minutes=2), zone_id="BILLING_QUEUE", queue_depth=1)
    add_pos("txn1", "S1", T + timedelta(minutes=4))  # 2 min after c1 joined queue
    m = metrics.compute_metrics(db, "S1", DAY)
    assert m["converted_visitors"] == 1
    assert m["unique_visitors"] == 2
    assert abs(m["conversion_rate"] - 0.5) < 1e-6


# ---------- funnel ----------
def test_funnel_monotonic_and_dedups_reentry(add_event, add_pos, db):
    # c1: enters twice (re-entry, same visitor_id), visits a zone, joins billing, buys
    add_event(event_id="e1", visitor_id="c1", event_type="ENTRY")
    add_event(event_id="e1b", visitor_id="c1", event_type="REENTRY", ts=T + timedelta(minutes=1))
    add_event(event_id="e2", visitor_id="c1", event_type="ZONE_ENTER",
              ts=T + timedelta(minutes=1), zone_id="LEFT_SHELF")
    add_event(event_id="e3", visitor_id="c1", event_type="BILLING_QUEUE_JOIN",
              ts=T + timedelta(minutes=2), zone_id="BILLING_QUEUE", queue_depth=1)
    add_event(event_id="e4", visitor_id="c2", event_type="ENTRY")  # bounces immediately
    add_pos("txn1", "S1", T + timedelta(minutes=3))
    f = funnel.compute_funnel(db, "S1", DAY)
    counts = [s["count"] for s in f["stages"]]
    assert counts == sorted(counts, reverse=True)  # monotonic non-increasing
    assert counts[0] == 2          # two unique visitors entered (re-entry not double-counted)
    assert counts[-1] == 1         # one purchased


# ---------- heatmap ----------
def test_heatmap_normalises_and_flags_low_confidence(add_event, db):
    add_event(event_id="z1", visitor_id="c1", event_type="ZONE_ENTER", zone_id="A")
    add_event(event_id="z2", visitor_id="c2", event_type="ZONE_ENTER", zone_id="A")
    add_event(event_id="z3", visitor_id="c3", event_type="ZONE_ENTER", zone_id="B")
    h = heatmap.compute_heatmap(db, "S1", DAY)
    scores = {z["zone_id"]: z["visit_score"] for z in h["zones"]}
    assert scores["A"] == 100.0          # busiest zone -> 100
    assert scores["B"] == 50.0           # half as busy
    assert h["data_confidence"] is False  # < 20 sessions
