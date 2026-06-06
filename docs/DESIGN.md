# DESIGN — Apex Retail Store Intelligence

## System overview

```
Raw CCTV clips ─► Detection layer ─► Event stream ─► Intelligence API ─► Live dashboard
  (data/clips)     YOLO+ByteTrack     schema JSONL      FastAPI+SQLite        browser
```

Four cooperating stages, each independently testable:

1. **Detection (`pipeline/`).** `detect.py` uses a **two-model split**: a
   pretrained detector (default YOLO11s, COCO `person`) + ByteTrack finds and
   tracks people (high recall on hard entry angles), and `model/best.pt` is
   demoted to a **staff/customer classifier** — each tracked person is labelled
   by IoU-matching to best.pt's boxes (unmatched → customer). This decouples
   "how many people" from "is this person staff". Detector is swappable via
   `DETECTOR_MODEL` (yolo11x/rtdetr-x on a GPU). `sessionizer.py` converts tracks into behavioural
   events using normalised geometry: a **tripwire** on the entry camera
   (direction of crossing → `ENTRY`/`EXIT`/`REENTRY`), **zone polygons** on the
   floor camera (`ZONE_ENTER`/`ZONE_EXIT`, plus `ZONE_DWELL` every 30 s), and a
   **billing-queue polygon** (`BILLING_QUEUE_JOIN`, depth = live occupancy, and a
   patience-based `BILLING_QUEUE_ABANDON`). `relink.py` performs cross-camera
   attribution. `run.py` orchestrates batch (→ JSONL) or streaming (→ API)
   modes.

2. **Event stream.** One schema for every event type (see `pipeline/schema.py`
   and the spec). The pipeline is the producer; the API re-validates with
   Pydantic so a bad producer can never corrupt analytics.

3. **Intelligence API (`app/`).** FastAPI + SQLAlchemy + SQLite. Ingestion is
   idempotent and deduplicating; analytics modules (`metrics`, `funnel`,
   `heatmap`, `anomalies`, `health`) recompute per request. `pos.py` correlates
   POS rows to visitors by time-window + store.

4. **Live dashboard (`app/static/`).** Polls the API every 2 s; KPIs, funnel,
   heatmap, anomalies and feed health move as events stream in. The **Live CCTV
   Detection** panel hits `GET /live/{store}/{camera}` (`app/live.py`): one loop
   runs YOLO + ByteTrack on the clip, draws boxes/zones/tripwire over the real
   footage as an MJPEG stream, *and* feeds the sessionizer so events land in the
   same DB the dashboard reads — video and KPIs move together, which is the proof
   the pipeline and API are genuinely connected (not batch-replayed). Heavy
   imports are deferred so the API still boots instantly.

## How the seven footage edge cases are handled

| Edge case | Handling |
|---|---|
| **Group entry** | ByteTrack assigns one track per person → one `ENTRY` each (tested in `test_group_entry_counts_individuals`). |
| **Staff movement** | Per-track **majority vote** over the model's `staff/customer` class; `is_staff=true` excluded from every customer metric. |
| **Re-entry** | Short-term exit gallery: an inbound crossing near a recent exit (≤120 s, ≤0.25 norm dist) emits `REENTRY` reusing the same `visitor_id`, so it is never a new visitor. |
| **Partial occlusion** | Low-confidence detections are **kept and flagged** (`confidence` field), not silently dropped; ByteTrack bridges short gaps. |
| **Billing queue buildup** | Live queue depth = occupancy of the billing polygon; surfaced as a metric and a severity-graded anomaly. |
| **Empty store periods** | Zero-traffic returns valid zeros (`zero_traffic:true`), never a crash or null (tested). |
| **Camera angle overlap** | Entry camera is the single authoritative source for the unique-visitor count; floor/billing cameras contribute zone/queue events that are *attributed* to entry sessions, avoiding double counting. |

## Cross-camera Re-ID — the hard part

Appearance Re-ID across non-overlapping angles is unreliable on
full-face-blurred retail footage. We deliberately chose an explainable
**temporal attribution** heuristic (`relink.py`): a floor/billing camera-local
session is mapped to the `ENTRY` session whose `[enter, exit]` interval it
overlaps most. Sessions with no overlap remain unattributed (counted as raw
events, not as a linked visitor). This keeps the funnel honest and the failure
mode obvious. **Known limitation:** when one visitor leaves and another enters
from the same direction within seconds, temporal overlap can mis-attribute — an
appearance/OSNet embedding would be the production upgrade.

## Live multi-camera operation

- **Per-camera calibration.** Tripwires and zone polygons are tuned to each real
  frame in `config/zones.json` (`overrides` keyed by `STORE/CAMERA`), in
  normalised coords. Zone polygons extend to the floor where shoppers actually
  stand (feet point), not just the shelf face. The tripwire `inside_side`
  supports `above/below/left/right` because entry geometry differs per camera.
- **Resolution by role.** Entry cameras stream at `imgsz 960` (people are small
  and far); floor/billing at `640`. Below ~960 the model finds zero people on
  entry views — measured, not guessed.
- **Clip seeking.** Each camera config has a `seek` offset so the live feed
  starts at the first activity instead of empty intro footage — essential on CPU,
  where wall-time only covers a fraction of the clip.
- **Read-time cross-camera linkage** (`app/linkage.py`). Live, each camera emits
  camera-local visitor ids; the funnel/conversion apply the temporal-overlap map
  at query time so stages link up as more cameras stream. The funnel is built
  from the deepest stage outward, so a visitor seen at billing still counts at
  the zone/entry stages even if a camera missed them. Limitation: with
  overlapping entry windows and no appearance Re-ID, floor sessions can collapse
  onto one entry visitor — documented; an OSNet embedding is the upgrade path.
- **Grid view** streams every camera of a store concurrently (one MJPEG
  connection per camera; each runs in the server threadpool). On CPU this is a
  few fps per tile.

## Production-awareness

- **Structured logging** middleware: every request logs `trace_id`, `store_id`,
  `endpoint`, `latency_ms`, `status_code` (and `event_count` for ingest).
- **Graceful degradation**: any `SQLAlchemyError` → HTTP 503 with a structured
  body and `trace_id`, never a raw stack trace.
- **Idempotency**: `event_id` is the primary key; re-POSTing a batch inserts
  nothing new (tested).
- **Health**: staleness is measured against ingestion wall-clock, which is what
  an on-call engineer actually checks.

## AI-Assisted Decisions

Three places where an LLM shaped this design, and whether I agreed:

1. **Re-ID strategy.** The LLM first proposed full OSNet appearance Re-ID across
   cameras. I **overrode** it: on blurred-face, 1080p/15fps footage with
   non-overlapping angles the embedding quality is poor and unverifiable in the
   challenge window. I kept its fallback idea (temporal overlap) and made it the
   primary, documented approach with an explicit failure mode. Lower ceiling,
   far higher trust.

2. **Billing abandonment.** The LLM wanted the *detector* to emit abandonment
   directly. I partly **disagreed**: true abandonment needs POS truth (a person
   can leave the frame and still have paid). Compromise — the detector emits a
   *provisional* patience-based `BILLING_QUEUE_ABANDON`, while the API's POS
   time-window correlation is the source of truth for conversion. This matches
   the sample data (long waits abandon, short waits complete).

3. **Storage + caching.** The LLM suggested Redis-cached metrics. I **agreed
   with its second take**: the spec demands "real-time, not cached from
   yesterday," and at this data scale per-request SQL recomputation is both
   simpler and correct. SQLite keeps the "5 commands" promise honest; the ORM
   makes Postgres a URL change.
