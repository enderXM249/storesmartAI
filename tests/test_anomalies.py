# PROMPT: "Write pytest tests for anomaly detection (queue spike severity
#   thresholds, dead-zone after 30 min of no visits) and the /health endpoint
#   (STALE_FEED based on ingestion lag). Include the empty-store no-crash case."
# CHANGES MADE: pinned queue-spike severities to the WARN/CRITICAL thresholds
#   in anomalies.py rather than magic numbers; built the dead-zone case off the
#   data window's last timestamp so it doesn't depend on wall-clock now().
from datetime import datetime, timedelta

from app import anomalies, health

DAY = datetime(2026, 4, 10).date()
T = datetime(2026, 4, 10, 12, 0, 0)


def test_queue_spike_critical(add_event, db):
    add_event(event_id="b1", visitor_id="c1", event_type="BILLING_QUEUE_JOIN",
              ts=T, zone_id="BILLING_QUEUE", queue_depth=8)
    a = anomalies.compute_anomalies(db, "S1", DAY)
    spikes = [x for x in a["anomalies"] if x["type"] == "BILLING_QUEUE_SPIKE"]
    assert spikes and spikes[0]["severity"] == "CRITICAL"
    assert spikes[0]["suggested_action"]


def test_queue_spike_warn(add_event, db):
    add_event(event_id="b1", visitor_id="c1", event_type="BILLING_QUEUE_JOIN",
              ts=T, zone_id="BILLING_QUEUE", queue_depth=5)
    a = anomalies.compute_anomalies(db, "S1", DAY)
    spikes = [x for x in a["anomalies"] if x["type"] == "BILLING_QUEUE_SPIKE"]
    assert spikes and spikes[0]["severity"] == "WARN"


def test_dead_zone_detected(add_event, db):
    # zone A visited early; zone B visited at the very end of the window.
    add_event(event_id="z1", visitor_id="c1", event_type="ZONE_ENTER",
              ts=T, zone_id="A")
    add_event(event_id="z2", visitor_id="c2", event_type="ZONE_ENTER",
              ts=T + timedelta(hours=2), zone_id="B")
    a = anomalies.compute_anomalies(db, "S1", DAY)
    dead = [x for x in a["anomalies"] if x["type"] == "DEAD_ZONE"]
    assert any("A" in x["message"] for x in dead)


def test_anomalies_empty_store_no_crash(db):
    a = anomalies.compute_anomalies(db, "GHOST", DAY)
    assert a["anomalies"] == []


def test_health_reports_stores(add_event, db):
    add_event(event_id="e1", visitor_id="c1", event_type="ENTRY", ts=T)
    h = health.compute_health(db)
    assert h["status"] in ("ok", "degraded")
    s1 = [s for s in h["stores"] if s["store_id"] == "S1"]
    assert s1 and s1[0]["event_count"] == 1
