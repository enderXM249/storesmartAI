"""FastAPI entrypoint for the Store Intelligence API."""
from __future__ import annotations

import logging
import time
import uuid
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from . import anomalies, funnel, health, heatmap, ingestion, insights, metrics, pos
from .db import Base, engine, get_db
from .models import IngestRequest, IngestResponse

ROOT = Path(__file__).resolve().parent.parent

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("store_intel")


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(engine)
    from .db import SessionLocal
    db = SessionLocal()
    try:
        csv = next(iter(sorted(ROOT.glob("data/POS - sample transactions*.csv"))), None)
        if csv:
            n = pos.load_pos_csv(db, csv)
            logger.info('{"event":"startup","pos_loaded":%d}', n)
    finally:
        db.close()

    # Warm the detection model in the background so the first live frame is fast.
    import threading

    from . import live
    threading.Thread(target=live.warmup, daemon=True).start()
    yield


app = FastAPI(title="Apex Retail Store Intelligence API", version="1.0.0", lifespan=lifespan)


@app.middleware("http")
async def structured_logging(request: Request, call_next):
    """Every request logs trace_id, store_id, endpoint, latency_ms, status_code."""
    trace_id = request.headers.get("x-trace-id", uuid.uuid4().hex[:12])
    request.state.trace_id = trace_id
    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:  # pragma: no cover - safety net
        latency = (time.perf_counter() - start) * 1000
        logger.exception('{"trace_id":"%s","endpoint":"%s","status_code":500,"latency_ms":%.1f}',
                         trace_id, request.url.path, latency)
        raise
    latency = (time.perf_counter() - start) * 1000
    store_id = request.path_params.get("store_id") if hasattr(request, "path_params") else None
    logger.info(
        '{"trace_id":"%s","store_id":"%s","endpoint":"%s","status_code":%d,"latency_ms":%.1f}',
        trace_id, store_id, request.url.path, response.status_code, latency,
    )
    response.headers["x-trace-id"] = trace_id
    return response


@app.exception_handler(SQLAlchemyError)
async def _db_error(request: Request, exc: SQLAlchemyError):
    """Database unavailable -> 503 with a structured body, no raw stack trace."""
    trace_id = getattr(request.state, "trace_id", "unknown")
    logger.error('{"trace_id":"%s","error":"database_unavailable"}', trace_id)
    return JSONResponse(
        status_code=503,
        content={"error": "database_unavailable", "detail": "storage temporarily unavailable",
                 "trace_id": trace_id},
    )


def _parse_day(d: str | None) -> date | None:
    return date.fromisoformat(d) if d else None


# --------------------------------------------------------------------------- #
# Endpoints
# --------------------------------------------------------------------------- #
@app.post("/events/ingest", response_model=IngestResponse)
def ingest_events(req: IngestRequest, request: Request, db: Session = Depends(get_db)):
    resp = ingestion.ingest(db, req)
    logger.info('{"trace_id":"%s","endpoint":"/events/ingest","event_count":%d,"inserted":%d,"duplicates":%d}',
                getattr(request.state, "trace_id", "?"), resp.received, resp.inserted, resp.duplicates)
    return resp


@app.get("/stores/{store_id}/metrics")
def get_metrics(store_id: str, date: str | None = None, db: Session = Depends(get_db)):
    return metrics.compute_metrics(db, store_id, _parse_day(date))


@app.get("/stores/{store_id}/funnel")
def get_funnel(store_id: str, date: str | None = None, db: Session = Depends(get_db)):
    return funnel.compute_funnel(db, store_id, _parse_day(date))


@app.get("/stores/{store_id}/heatmap")
def get_heatmap(store_id: str, date: str | None = None, db: Session = Depends(get_db)):
    return heatmap.compute_heatmap(db, store_id, _parse_day(date))


@app.get("/stores/{store_id}/anomalies")
def get_anomalies(store_id: str, date: str | None = None, db: Session = Depends(get_db)):
    return anomalies.compute_anomalies(db, store_id, _parse_day(date))


@app.get("/stores/{store_id}/events/recent")
def get_recent(store_id: str, limit: int = 25, db: Session = Depends(get_db)):
    return insights.recent_events(db, store_id, limit)


@app.get("/stores/{store_id}/timeline")
def get_timeline(store_id: str, date: str | None = None, db: Session = Depends(get_db)):
    return insights.timeline(db, store_id, _parse_day(date))


@app.get("/health")
def get_health(db: Session = Depends(get_db)):
    return health.compute_health(db)


# --------------------------------------------------------------------------- #
# Live CCTV detection (Part E)
# --------------------------------------------------------------------------- #
@app.get("/live/cameras")
def live_cameras():
    from . import live
    return {"cameras": live.list_cameras()}


@app.get("/live/{store_id}/{camera_id}")
def live_feed(store_id: str, camera_id: str, speed: float = 40.0, seek: float | None = None):
    """Annotated MJPEG stream. Runs YOLO+ByteTrack and ingests events live."""
    from . import live
    try:
        gen = live.mjpeg_stream(store_id, camera_id, speed=speed, seek=seek)
    except KeyError:
        return JSONResponse(status_code=404, content={"error": "unknown camera"})
    except RuntimeError as e:
        return JSONResponse(status_code=409, content={"error": str(e)})
    return StreamingResponse(gen, media_type="multipart/x-mixed-replace; boundary=frame")


@app.get("/stores")
def list_stores(db: Session = Depends(get_db)):
    from sqlalchemy import select
    from .models import EventRow
    rows = db.scalars(select(EventRow.store_id).distinct()).all()
    return {"stores": sorted(rows)}


# Live dashboard (Part E). Mounted last so API routes take precedence.
app.mount("/", StaticFiles(directory=str(Path(__file__).parent / "static"), html=True), name="dashboard")
