# CHOICES — Three decisions, with reasoning

For each: options considered, what the AI suggested, what I chose, and why.

---

## 1. Detection model

**Options considered:** YOLOv8/YOLOv9 (fast, mature ByteTrack integration),
RT-DETR (better on occlusion, heavier), MediaPipe (pose-only, weak for retail),
a VLM per-frame (far too slow/expensive at 15 fps × 4 cameras).

**What the AI suggested:** Start from stock YOLOv8 `person` class and infer staff
from clothing colour heuristics.

**What I chose (final): a two-model split — pretrained detector + custom
classifier.** I first ran detection *and* staff/customer classification on the
single custom-trained `best.pt` (classes customer/person/staff). Measuring it
exposed the problem: `best.pt` is YOLOv8-nano (5.3 MB) trained on a narrow set of
angles, so on the entry cameras it returned **0 detections** on frames with
people clearly present — entries simply weren't counted. Detection recall is the
foundation; everything downstream depends on it.

So I **decoupled the two jobs**:
- **People detection + tracking:** a pretrained COCO detector (`person` class)
  with ByteTrack. It has far higher recall across the hard top-down / glass /
  backlit entry angles.
- **Staff vs customer:** `best.pt`, demoted to a classifier — it runs on the
  same frame and each detected person is labelled by IoU-matching to `best.pt`'s
  staff/customer boxes (unmatched → customer). This is the one thing `best.pt`
  was actually trained for.

**Detector size choice — benchmarked, not assumed.** On the held-out entry frame
`best.pt` scored 0: YOLO11x found 4 people but at **6.8 s/frame on CPU**
(unusable live); **YOLO11s also found 4 at ~0.6 s/frame** — same recall win, 10×
faster. So the default is **YOLO11s**, with `DETECTOR_MODEL=yolo11x.pt` /
`rtdetr-x.pt` available for a GPU. ByteTrack bridges the short gaps from partial
occlusion (the billing-clip failure mode). Net result: entry cameras that emitted
zero events now produce ENTRY/EXIT, while staff are still correctly excluded.

**Did the VLM idea work?** I evaluated a VLM only for *zone labelling* during
config authoring (describing a frame to name shelves) — useful offline, but I did
**not** put it in the runtime path: it's non-deterministic and too slow for a
live feed. Zones are therefore declared as polygons in `config/zones.json`.

---

## 2. Event schema design

**Options considered:** (a) one flat schema for all event types (the spec's
shape), (b) per-type schemas (entry vs zone vs queue), (c) a thin
`{type, payload}` envelope.

**What the AI suggested:** Per-type Pydantic models for maximum type-safety.

**What I chose:** **One flat schema** matching the spec, with type-specific fields
nullable and the variable bits inside `metadata` (`queue_depth`, `sku_zone`,
`session_seq`). I overrode the per-type suggestion because a single schema makes
ingestion, storage (one `events` table), and querying uniform — the analytics
layer filters by `event_type` instead of unioning tables. The cost (some nullable
columns) is trivial next to the simplicity it buys. Crucially, **`visitor_id` is
the unit of analysis everywhere**: re-entries reuse it, so counting distinct
`visitor_id` per stage gives correct session-deduped funnels for free. The
producer builds events via `pipeline/schema.py`; the API independently
re-validates via `app/models.py`, so producer and consumer can never silently
drift.

---

## 3. API architecture — compute on read vs compute on write

**Options considered:** (a) precompute/materialise metrics on ingest, (b)
compute per request from raw events, (c) Redis-cached hybrid.

**What the AI suggested:** Materialise rolling metrics on ingest for low read
latency, or cache in Redis.

**What I chose:** **Compute per request** from the raw `events` table. The spec is
explicit — metrics must be "real-time, not cached from yesterday." Materialising
on write makes correctness fragile (every metric needs a correct incremental
update, and back-dated/duplicate events break it), whereas idempotent raw storage
+ read-time SQL is trivially correct and re-derivable. At this scale (indexed
SQLite) read-time aggregation is sub-millisecond. **What would make me change
this:** the spec's own scaling question — 40 live stores all streaming events. At
that point I'd add a materialised per-store rolling-window table updated on
ingest (keeping raw events as the source of truth for rebuilds), and only then
introduce a cache. I chose the correct-and-simple option now and documented the
exact trigger for the more complex one.
