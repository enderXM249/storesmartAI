# Apex Retail — Store Intelligence

End-to-end pipeline that turns raw in-store CCTV into live offline-store
analytics: **clips → detection events → REST intelligence API → live dashboard**.

The North-Star metric is **offline-store conversion rate** = unique visitors who
purchased ÷ unique visitors in a session window. Every stage either makes that
number more *accurate* (detection) or more *actionable* (API + dashboard).

> Docker is intentionally **not** included in this build (per request). The
> "5 commands" below run everything locally.

---

## Quick start (5 commands)

```bash
python -m venv .venv && .venv\Scripts\activate      # 1. env  (Windows)
pip install -r requirements.txt                      # 2. deps
uvicorn app.main:app                                  # 3. start API + dashboard
#    -> dashboard:  http://localhost:8000/
#    -> API docs:   http://localhost:8000/docs
#    (no step 4 needed for the live view — see below)
python -m pytest -q --cov=app --cov=pipeline          # 5. tests (>70% coverage)
```

### See live CCTV detection (the dashboard is dynamic)

1. Run `uvicorn app.main:app` and open **http://localhost:8000/**.
2. Pick a camera in the **Live CCTV Detection** panel and press **▶ Start feed**
   (or switch to the **Grid** tab and **▶ Start all cameras** to run every camera
   of a store concurrently). The server runs YOLO + ByteTrack on the clip and
   streams the **annotated video** (boxes coloured by customer/staff, calibrated
   zone polygons, the entry tripwire) into the page — while the *same loop
   ingests events into the API*, so the conversion donut, funnel, heatmap,
   activity timeline, anomalies and live event ticker update in real time. That
   is the proof the detection pipeline and API are genuinely connected.

   **Recommended demo store: `STORE_BLR_003`** — its entry, floor and billing
   cameras all detect well. Stream `CAM_ENTRY_02`, then `CAM_FLOOR_01`, then
   `CAM_BILLING_01` (or use Grid) to light up the whole funnel.

   Each camera **seeks** to where activity begins (`config/stores.json` →
   `seek`), so you don't wait through empty-store intro footage on CPU.

> The video stream is served by `GET /live/{store}/{camera}` as MJPEG and is the
> recommended way to demo the system. On a **CPU** expect ~2–3 fps (still fully
> live); add `--device 0` / a CUDA box for real-time fps. Pick the
> `CAM_ENTRY_01` camera to drive entry/exit counts, or a `zone`/`billing` camera
> to drive the heatmap and queue metrics.

You can also feed events the classic way (batch file or headless replay):

```bash
python -m pipeline.run --store STORE_BLR_002 --mode stream --api http://localhost:8000 --speed 20
```

---

## Running the detection pipeline against the clips

The pipeline reads `config/stores.json` (store/camera topology + clip wall-clock
start + per-camera `seek`) and `config/zones.json` (tripwire + zone polygons in
normalised coords). It detects + tracks people with a **pretrained detector**
(default `yolo11s.pt`, auto-downloaded on first run) and classifies each person
as **staff vs customer** with `model/best.pt`, then emits schema events. Swap the
detector with the `DETECTOR_MODEL` env var (e.g. `yolo11x.pt` or `rtdetr-x.pt` on
a GPU for higher accuracy).

```bash
# Batch -> write events to a JSONL file
python -m pipeline.run --store STORE_BLR_002 --mode batch --out events.jsonl

# Then feed that file into the API (idempotent ingest)
#   (or just use --mode stream which POSTs directly)

# Live -> simulated real-time replay into the running API
python -m pipeline.run --store STORE_BLR_002 --mode stream --api http://localhost:8000 --speed 20

# Fast smoke test (caps detector frames per camera)
python -m pipeline.run --store STORE_BLR_002 --mode batch --max-frames 40 --vid-stride 3
```

Useful flags: `--model`, `--conf`, `--vid-stride` (frame skip for speed),
`--device cpu|0|cuda:0`, `--max-frames`.

---

## API endpoints

| Method | Path | Returns |
|---|---|---|
| `POST` | `/events/ingest` | Validate, dedup, store (≤500 events, idempotent by `event_id`) |
| `GET` | `/stores/{id}/metrics` | Unique visitors, conversion rate, avg dwell/zone, queue depth, abandonment |
| `GET` | `/stores/{id}/funnel` | Entry → Zone → Billing → Purchase, counts + drop-off % (session-deduped) |
| `GET` | `/stores/{id}/heatmap` | Per-zone visits + avg dwell, normalised 0–100, `data_confidence` flag |
| `GET` | `/stores/{id}/anomalies` | Queue spike / conversion drop / dead zone, severity + suggested action |
| `GET` | `/health` | Service status + per-store feed freshness (`STALE_FEED` if >10 min lag) |
| `GET` | `/stores` | Stores with ingested events (used by the dashboard) |
| `GET` | `/live/cameras` | Configured cameras available to stream |
| `GET` | `/live/{store}/{camera}` | **Annotated MJPEG** stream; runs detection + ingests events live |

All endpoints accept an optional `?date=YYYY-MM-DD`; default is the latest day
with data for that store. Metrics are recomputed per request (never cached).

---

## Project layout

```
config/        stores.json (topology), zones.json (geometry)
pipeline/      detect, sessionizer, relink, emit, run  (clips -> events)
app/           FastAPI: ingestion, metrics, funnel, heatmap, anomalies, health, pos
app/static/    live dashboard (Part E)
tests/         pytest suite (prompt blocks at top of each file)
docs/          DESIGN.md, CHOICES.md
model/best.pt  trained YOLO (customer/person/staff)
data/          CCTV clips, POS csv, sample_events.jsonl
```

See `docs/DESIGN.md` for architecture + AI-assisted decisions and
`docs/CHOICES.md` for the model / schema / API trade-offs.
