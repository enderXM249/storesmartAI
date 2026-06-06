# PROMPT: "Generate pytest tests for the detection pipeline's pure logic:
#   geometry (point-in-polygon, line crossing), the Entry/Zone/Billing
#   sessionizers driven by synthetic Detection streams, and the temporal
#   relink. Cover edge cases: re-entry reuse, group = N entries, staff vote,
#   zone dwell emission at 30s, queue abandonment threshold."
# CHANGES MADE: tightened re-entry fixture coordinates so the exit/entry feet
#   points fall within REENTRY_DIST; added the group-entry (3 tracks) case the
#   spec explicitly grades; asserted is_staff majority vote rather than any-frame.
from datetime import datetime, timedelta

from pipeline import schema
from pipeline.detect import Detection
from pipeline.geometry import crossed_line, point_in_polygon, side_of_line
from pipeline.relink import relink
from pipeline.sessionizer import (
    BillingSessionizer, EntrySessionizer, ZoneSessionizer,
)
from pipeline.zones import Tripwire, Zone

T0 = datetime(2026, 4, 10, 12, 0, 0)
SQUARE = [(0.2, 0.2), (0.6, 0.2), (0.6, 0.6), (0.2, 0.6)]


def det(track_id, feet_y, t, cls="customer", feet_x=0.5):
    # bbox feet (bottom-centre) = (feet_x, feet_y)
    return Detection(frame_idx=0, t=t, track_id=track_id, cls_name=cls,
                     conf=0.9, bbox=(feet_x - 0.05, feet_y - 0.2, feet_x + 0.05, feet_y))


# ----- geometry -----
def test_point_in_polygon():
    assert point_in_polygon((0.4, 0.4), SQUARE)
    assert not point_in_polygon((0.05, 0.05), SQUARE)


def test_line_crossing_direction():
    a, b = (0.0, 0.5), (1.0, 0.5)
    assert crossed_line((0.5, 0.7), (0.5, 0.3), a, b) != 0      # crosses
    assert crossed_line((0.5, 0.7), (0.5, 0.6), a, b) == 0      # same side
    assert side_of_line((0.5, 0.3), a, b) < 0                   # above the line


# ----- entry / exit / re-entry -----
def _entry_sess():
    tw = Tripwire(a=(0.0, 0.5), b=(1.0, 0.5), inside_side="above")
    return EntrySessionizer("S1", "CAM_ENTRY", tw)


def _drive(sess, dets):
    out = []
    for d in dets:
        out.extend(sess.feed(d))
    out.extend(sess.flush())
    return out


def test_entry_then_exit():
    s = _entry_sess()
    dets = [det(1, y, T0 + timedelta(seconds=i)) for i, y in
            enumerate([0.70, 0.60, 0.45, 0.35,   # inbound -> ENTRY
                       0.45, 0.55, 0.70])]        # outbound -> EXIT
    evs = _drive(s, dets)
    types = [e["event_type"] for e in evs]
    assert types == [schema.ENTRY, schema.EXIT]
    assert evs[0]["visitor_id"] == evs[1]["visitor_id"]


def test_group_entry_counts_individuals():
    s = _entry_sess()
    dets = []
    for tid in (1, 2, 3):  # three people crossing together
        dets += [det(tid, y, T0 + timedelta(seconds=i), feet_x=0.3 + 0.2 * tid)
                 for i, y in enumerate([0.70, 0.45, 0.30])]
    evs = _drive(s, dets)
    entries = [e for e in evs if e["event_type"] == schema.ENTRY]
    assert len(entries) == 3
    assert len({e["visitor_id"] for e in entries}) == 3


def test_reentry_reuses_visitor_id():
    s = _entry_sess()
    # visitor enters, exits near the line
    first = [det(1, y, T0 + timedelta(seconds=i)) for i, y in
             enumerate([0.70, 0.45, 0.35, 0.45, 0.55])]
    # same spot, new track id, shortly after -> REENTRY
    second = [det(2, y, T0 + timedelta(seconds=20 + i)) for i, y in
              enumerate([0.60, 0.48, 0.40])]
    evs = _drive(s, first + second)
    types = [e["event_type"] for e in evs]
    assert schema.REENTRY in types
    entry_vid = next(e["visitor_id"] for e in evs if e["event_type"] == schema.ENTRY)
    reentry_vid = next(e["visitor_id"] for e in evs if e["event_type"] == schema.REENTRY)
    assert entry_vid == reentry_vid


def test_staff_majority_vote():
    s = _entry_sess()
    # mostly staff frames -> is_staff True despite one customer frame
    dets = [det(1, y, T0 + timedelta(seconds=i), cls=c) for i, (y, c) in
            enumerate([(0.70, "staff"), (0.45, "staff"), (0.35, "customer")])]
    evs = _drive(s, dets)
    assert evs[0]["is_staff"] is True


# ----- zones -----
def test_zone_enter_dwell_exit():
    z = Zone("Z1", "Test Zone", "SHELF", True, SQUARE)
    s = ZoneSessionizer("S1", "CAM_FLOOR", [z])
    dets = [det(1, 0.4, T0, feet_x=0.4),                       # enter
            det(1, 0.4, T0 + timedelta(seconds=31), feet_x=0.4),  # dwell @30s
            det(1, 0.9, T0 + timedelta(seconds=40), feet_x=0.9)]  # exit
    evs = _drive(s, dets)
    types = [e["event_type"] for e in evs]
    assert types == [schema.ZONE_ENTER, schema.ZONE_DWELL, schema.ZONE_EXIT]
    assert evs[-1]["dwell_ms"] == 40000


# ----- billing -----
def test_billing_join_and_abandon():
    z = Zone("BILLING_QUEUE", "Queue", "BILLING", True,
             [(0.2, 0.05), (0.7, 0.05), (0.7, 1.0), (0.2, 1.0)])
    s = BillingSessionizer("S1", "CAM_BILLING", [z])
    dets = [det(1, 0.5, T0, feet_x=0.4),                          # join
            det(1, 0.5, T0 + timedelta(seconds=50), feet_x=0.4),  # still in queue
            det(1, 0.9, T0 + timedelta(seconds=51), feet_x=0.9)]  # leaves after 51s -> abandon
    evs = _drive(s, dets)
    types = [e["event_type"] for e in evs]
    assert schema.BILLING_QUEUE_JOIN in types
    assert schema.BILLING_QUEUE_ABANDON in types
    assert evs[0]["metadata"]["queue_depth"] == 1


def test_billing_short_wait_not_abandoned():
    z = Zone("BILLING_QUEUE", "Queue", "BILLING", True,
             [(0.2, 0.05), (0.7, 0.05), (0.7, 1.0), (0.2, 1.0)])
    s = BillingSessionizer("S1", "CAM_BILLING", [z])
    dets = [det(1, 0.5, T0, feet_x=0.4),
            det(1, 0.9, T0 + timedelta(seconds=10), feet_x=0.9)]  # quick service
    evs = _drive(s, dets)
    types = [e["event_type"] for e in evs]
    assert schema.BILLING_QUEUE_ABANDON not in types


# ----- relink -----
def test_relink_attributes_zone_to_entry():
    entry = schema.make_event(store_id="S1", camera_id="CAM_ENTRY", visitor_id="VIS_aaa",
                              event_type=schema.ENTRY, timestamp=T0, confidence=0.9)
    exit_ = schema.make_event(store_id="S1", camera_id="CAM_ENTRY", visitor_id="VIS_aaa",
                              event_type=schema.EXIT, timestamp=T0 + timedelta(seconds=120), confidence=0.9)
    zone = schema.make_event(store_id="S1", camera_id="CAM_FLOOR",
                             visitor_id="VISZ_S1_CAM_FLOOR_7", event_type=schema.ZONE_ENTER,
                             timestamp=T0 + timedelta(seconds=40), confidence=0.8, zone_id="Z1")
    relink([entry, exit_, zone])
    assert zone["visitor_id"] == "VIS_aaa"
