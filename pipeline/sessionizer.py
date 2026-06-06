"""Turn a per-camera Detection stream into schema events.

One sessionizer per camera role:
  * EntrySessionizer   -> ENTRY / EXIT / REENTRY  (tripwire + re-entry gallery)
  * ZoneSessionizer    -> ZONE_ENTER / ZONE_EXIT / ZONE_DWELL
  * BillingSessionizer -> BILLING_QUEUE_JOIN / BILLING_QUEUE_ABANDON (+ queue depth)

Staff vs customer is a per-track majority vote over the trained model's class
predictions, so a single mislabelled frame never flips a visitor to staff.
Cross-camera linkage of visitor_id is handled later in relink.py.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from . import schema
from .detect import Detection
from .geometry import Point, crossed_line, feet_point, side_of_line
from .zones import Tripwire, Zone, ZoneConfig, zone_at

DWELL_INTERVAL_S = 30.0
REENTRY_WINDOW_S = 120.0
REENTRY_DIST = 0.25
TRACK_TIMEOUT_S = 2.0
ABANDON_PATIENCE_S = 45.0


def _new_visitor_id() -> str:
    return f"VIS_{uuid.uuid4().hex[:6]}"


@dataclass
class TrackVote:
    """Accumulates class votes + confidence for one track."""
    staff: int = 0
    customer: int = 0
    person: int = 0
    conf_sum: float = 0.0
    n: int = 0

    def add(self, cls_name: str, conf: float) -> None:
        if cls_name == "staff":
            self.staff += 1
        elif cls_name == "customer":
            self.customer += 1
        else:
            self.person += 1
        self.conf_sum += conf
        self.n += 1

    @property
    def is_staff(self) -> bool:
        return self.staff > self.customer

    @property
    def confidence(self) -> float:
        return self.conf_sum / self.n if self.n else 0.0

    @property
    def is_ambiguous(self) -> bool:
        """Mostly 'person' (model couldn't commit to staff/customer)."""
        return self.person >= max(self.staff, self.customer) and self.n > 0


# --------------------------------------------------------------------------- #
# Entry / Exit
# --------------------------------------------------------------------------- #
@dataclass
class _EntryTrack:
    prev_feet: Point | None = None
    vote: TrackVote = field(default_factory=TrackVote)
    visitor_id: str | None = None
    seq: int = 0


class EntrySessionizer:
    def __init__(self, store_id: str, camera_id: str, tripwire: Tripwire):
        self.store_id = store_id
        self.camera_id = camera_id
        self.tw = tripwire
        self.tracks: dict[int, _EntryTrack] = {}
        # gallery of recently exited visitors for re-entry matching
        self.exited: list[tuple[str, datetime, Point, bool]] = []
        # determine which sign of side_of_line is "inside"
        mid = ((tripwire.a[0] + tripwire.b[0]) / 2, (tripwire.a[1] + tripwire.b[1]) / 2)
        offsets = {"above": (0, -0.2), "below": (0, 0.2), "left": (-0.2, 0), "right": (0.2, 0)}
        ox, oy = offsets.get(tripwire.inside_side, (0, -0.2))
        probe = (mid[0] + ox, mid[1] + oy)
        self._inside_sign = 1 if side_of_line(probe, tripwire.a, tripwire.b) > 0 else -1

    def _match_reentry(self, feet: Point, t: datetime) -> str | None:
        for i, (vid, t_exit, last_feet, _) in enumerate(self.exited):
            if (t - t_exit).total_seconds() > REENTRY_WINDOW_S:
                continue
            dist = ((feet[0] - last_feet[0]) ** 2 + (feet[1] - last_feet[1]) ** 2) ** 0.5
            if dist <= REENTRY_DIST:
                self.exited.pop(i)
                return vid
        return None

    def feed(self, d: Detection):
        st = self.tracks.setdefault(d.track_id, _EntryTrack())
        st.vote.add(d.cls_name, d.conf)
        feet = feet_point(d.bbox)

        if st.prev_feet is not None:
            cross = crossed_line(st.prev_feet, feet, self.tw.a, self.tw.b)
            if cross != 0:
                curr_sign = 1 if side_of_line(feet, self.tw.a, self.tw.b) > 0 else -1
                inbound = curr_sign == self._inside_sign
                if inbound:
                    reused = self._match_reentry(feet, d.t)
                    if reused:
                        st.visitor_id = reused
                        st.seq += 1
                        yield self._ev(st, schema.REENTRY, d.t)
                    else:
                        st.visitor_id = _new_visitor_id()
                        st.seq += 1
                        yield self._ev(st, schema.ENTRY, d.t)
                else:
                    if st.visitor_id is None:
                        st.visitor_id = _new_visitor_id()
                    st.seq += 1
                    yield self._ev(st, schema.EXIT, d.t)
                    self.exited.append((st.visitor_id, d.t, feet, st.vote.is_staff))
        st.prev_feet = feet

    def _ev(self, st: _EntryTrack, etype: str, t: datetime):
        return schema.make_event(
            store_id=self.store_id, camera_id=self.camera_id,
            visitor_id=st.visitor_id, event_type=etype, timestamp=t,
            confidence=st.vote.confidence, is_staff=st.vote.is_staff,
            session_seq=st.seq,
        )

    def flush(self):
        return iter(())  # entry cam has no open state worth flushing


# --------------------------------------------------------------------------- #
# Zones
# --------------------------------------------------------------------------- #
@dataclass
class _ZoneTrack:
    vote: TrackVote = field(default_factory=TrackVote)
    visitor_id: str = ""
    zone: Zone | None = None
    enter_t: datetime | None = None
    last_dwell_t: datetime | None = None
    last_seen: datetime | None = None
    seq: int = 0


class ZoneSessionizer:
    def __init__(self, store_id: str, camera_id: str, zones: list[Zone]):
        self.store_id = store_id
        self.camera_id = camera_id
        self.zones = zones
        self.tracks: dict[int, _ZoneTrack] = {}

    def _vid(self, track_id: int) -> str:
        return f"VISZ_{self.store_id}_{self.camera_id}_{track_id}"

    def feed(self, d: Detection):
        st = self.tracks.setdefault(d.track_id, _ZoneTrack(visitor_id=self._vid(d.track_id)))
        st.vote.add(d.cls_name, d.conf)
        st.last_seen = d.t
        here = zone_at(feet_point(d.bbox), self.zones)

        if st.zone is None and here is not None:
            st.zone, st.enter_t, st.last_dwell_t = here, d.t, d.t
            st.seq += 1
            yield self._ev(st, schema.ZONE_ENTER, d.t, here, 0)
        elif st.zone is not None and here is None:
            yield from self._close_zone(st, d.t)
        elif st.zone is not None and here is not None and here.zone_id != st.zone.zone_id:
            yield from self._close_zone(st, d.t)
            st.zone, st.enter_t, st.last_dwell_t = here, d.t, d.t
            st.seq += 1
            yield self._ev(st, schema.ZONE_ENTER, d.t, here, 0)
        elif st.zone is not None and here is not None:
            if (d.t - st.last_dwell_t).total_seconds() >= DWELL_INTERVAL_S:
                dwell_ms = int((d.t - st.enter_t).total_seconds() * 1000)
                st.last_dwell_t = d.t
                st.seq += 1
                yield self._ev(st, schema.ZONE_DWELL, d.t, st.zone, dwell_ms)

    def _close_zone(self, st: _ZoneTrack, t: datetime):
        dwell_ms = int((t - st.enter_t).total_seconds() * 1000)
        zone = st.zone
        st.zone = st.enter_t = st.last_dwell_t = None
        st.seq += 1
        yield self._ev(st, schema.ZONE_EXIT, t, zone, dwell_ms)

    def _ev(self, st: _ZoneTrack, etype: str, t: datetime, zone: Zone, dwell_ms: int):
        return schema.make_event(
            store_id=self.store_id, camera_id=self.camera_id,
            visitor_id=st.visitor_id, event_type=etype, timestamp=t,
            confidence=st.vote.confidence, is_staff=st.vote.is_staff,
            zone_id=zone.zone_id, dwell_ms=dwell_ms,
            sku_zone=zone.zone_name, session_seq=st.seq,
        )

    def flush(self):
        for st in self.tracks.values():
            if st.zone is not None and st.last_seen is not None:
                yield from self._close_zone(st, st.last_seen)


# --------------------------------------------------------------------------- #
# Billing queue
# --------------------------------------------------------------------------- #
@dataclass
class _BillTrack:
    vote: TrackVote = field(default_factory=TrackVote)
    visitor_id: str = ""
    in_queue: bool = False
    join_t: datetime | None = None
    last_seen: datetime | None = None
    seq: int = 0


class BillingSessionizer:
    def __init__(self, store_id: str, camera_id: str, zones: list[Zone]):
        self.store_id = store_id
        self.camera_id = camera_id
        self.zone = zones[0] if zones else None
        self.tracks: dict[int, _BillTrack] = {}

    def _vid(self, track_id: int) -> str:
        return f"VISB_{self.store_id}_{self.camera_id}_{track_id}"

    def _queue_depth(self) -> int:
        return sum(1 for t in self.tracks.values() if t.in_queue)

    def feed(self, d: Detection):
        if self.zone is None:
            return
        st = self.tracks.setdefault(d.track_id, _BillTrack(visitor_id=self._vid(d.track_id)))
        st.vote.add(d.cls_name, d.conf)
        st.last_seen = d.t
        inside = zone_at(feet_point(d.bbox), [self.zone]) is not None

        if inside and not st.in_queue:
            st.in_queue, st.join_t = True, d.t
            st.seq += 1
            yield self._ev(st, schema.BILLING_QUEUE_JOIN, d.t, queue_depth=self._queue_depth())
        elif not inside and st.in_queue:
            yield from self._leave(st, d.t)

    def _leave(self, st: _BillTrack, t: datetime):
        waited = (t - st.join_t).total_seconds() if st.join_t else 0
        st.in_queue = False
        # Long wait then leaves -> provisional abandonment. The API's POS
        # correlation is the source of truth for actual purchase/conversion.
        if waited >= ABANDON_PATIENCE_S:
            st.seq += 1
            yield self._ev(st, schema.BILLING_QUEUE_ABANDON, t, queue_depth=self._queue_depth())
        else:
            return
            yield  # pragma: no cover

    def _ev(self, st: _BillTrack, etype: str, t: datetime, queue_depth: int):
        return schema.make_event(
            store_id=self.store_id, camera_id=self.camera_id,
            visitor_id=st.visitor_id, event_type=etype, timestamp=t,
            confidence=st.vote.confidence, is_staff=st.vote.is_staff,
            zone_id=self.zone.zone_id, queue_depth=queue_depth,
            sku_zone=self.zone.zone_name, session_seq=st.seq,
        )

    def flush(self):
        for st in self.tracks.values():
            if st.in_queue and st.last_seen is not None:
                yield from self._leave(st, st.last_seen)


def build_sessionizer(role: str, store_id: str, camera_id: str, zcfg: ZoneConfig):
    if role == "entry":
        tw = zcfg.tripwire_for(store_id, camera_id, role)
        if tw is None:
            raise ValueError(f"no tripwire configured for {store_id}/{camera_id}")
        return EntrySessionizer(store_id, camera_id, tw)
    if role == "zone":
        return ZoneSessionizer(store_id, camera_id, zcfg.zones_for(store_id, camera_id, role))
    if role == "billing":
        return BillingSessionizer(store_id, camera_id, zcfg.zones_for(store_id, camera_id, role))
    raise ValueError(f"unknown role: {role}")
