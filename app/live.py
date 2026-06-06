"""Live CCTV detection -> annotated MJPEG stream + live event ingestion.

A single loop reads a clip, runs YOLO + ByteTrack, draws boxes / zones /
tripwire over the real footage, AND feeds the sessionizer so events land in the
same DB the dashboard reads. That is the proof the pipeline and API are
genuinely connected: the video and the KPIs move together.

Heavy imports (torch/ultralytics/cv2) are deferred to first use so the API still
boots instantly.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from pathlib import Path

from .db import ROOT, SessionLocal
from .models import EventIn

# Colours (BGR)
COL = {"customer": (80, 200, 80), "staff": (60, 60, 235), "person": (60, 200, 235)}
ZONE_COL = (230, 200, 60)
TRIP_COL = (220, 90, 220)

_STORES = json.loads((ROOT / "config" / "stores.json").read_text(encoding="utf-8"))
_MODEL_PATH = str(ROOT / "model" / "best.pt")

# one detection loop at a time per camera (CPU bound)
_locks: dict[str, threading.Lock] = {}


def _placeholder_jpeg(text: str, sub: str = "") -> bytes:
    """A simple status frame shown instantly while the model warms up."""
    import cv2
    import numpy as np

    img = np.full((480, 854, 3), (30, 22, 18), dtype="uint8")
    cv2.putText(img, text, (40, 230), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (235, 235, 245), 2)
    if sub:
        cv2.putText(img, sub, (40, 270), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (150, 150, 180), 1)
    ok, buf = cv2.imencode(".jpg", img)
    return buf.tobytes()


def _chunk(jpg: bytes) -> bytes:
    return b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpg + b"\r\n"


def warmup(device: str | None = "cpu") -> None:
    """Load + dummy-run the detector and classifier so the first frame is fast."""
    try:
        from pipeline.detect import warmup as _w
        _w(_MODEL_PATH, device=device)
    except Exception:
        pass  # warmup is best-effort; the stream still works without it


def list_cameras() -> list[dict]:
    out = []
    for sid, s in _STORES["stores"].items():
        for cam, c in s["cameras"].items():
            if (ROOT / c["file"]).exists():
                out.append({"store_id": sid, "camera_id": cam, "role": c["role"]})
    return out


def _draw_overlays(frame, dets, zones, tripwire, header, w, h):
    import cv2

    # zones
    for z in zones:
        pts = [(int(x * w), int(y * h)) for x, y in z.polygon]
        import numpy as np
        cv2.polylines(frame, [np.array(pts, dtype="int32")], True, ZONE_COL, 2)
        cv2.putText(frame, z.zone_id, pts[0], cv2.FONT_HERSHEY_SIMPLEX, 0.6, ZONE_COL, 2)
    # tripwire
    if tripwire is not None:
        a = (int(tripwire.a[0] * w), int(tripwire.a[1] * h))
        b = (int(tripwire.b[0] * w), int(tripwire.b[1] * h))
        cv2.line(frame, a, b, TRIP_COL, 3)
        cv2.putText(frame, "ENTRY LINE", a, cv2.FONT_HERSHEY_SIMPLEX, 0.6, TRIP_COL, 2)
    # detections
    for d in dets:
        x1, y1, x2, y2 = d.bbox
        p1, p2 = (int(x1 * w), int(y1 * h)), (int(x2 * w), int(y2 * h))
        col = COL.get(d.cls_name, (200, 200, 200))
        cv2.rectangle(frame, p1, p2, col, 2)
        label = f"{d.cls_name} #{d.track_id} {d.conf:.2f}"
        cv2.rectangle(frame, (p1[0], p1[1] - 18), (p1[0] + 9 * len(label), p1[1]), col, -1)
        cv2.putText(frame, label, (p1[0] + 2, p1[1] - 5), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 0), 1)
    # header band
    cv2.rectangle(frame, (0, 0), (w, 32), (20, 18, 40), -1)
    cv2.putText(frame, header, (10, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (235, 235, 245), 2)
    return frame


def _ingest(events: list[dict]) -> None:
    if not events:
        return
    db = SessionLocal()
    try:
        for ev in events:
            try:
                row = EventIn.model_validate(ev).to_row()
                db.merge(row)  # idempotent by event_id
            except Exception:
                continue
        db.commit()
    finally:
        db.close()


def mjpeg_stream(store_id: str, camera_id: str, *, speed: float = 40.0,
                 imgsz: int | None = None, vid_stride: int | None = None, conf: float = 0.2,
                 device: str | None = "cpu", seek: float | None = None):
    """Validate eagerly, then return a generator of multipart MJPEG chunks.

    Validation (unknown camera -> KeyError, already running -> RuntimeError)
    happens *now* so the route can map it to 404/409; the heavy detection only
    runs once the returned generator is iterated. Events are ingested as a side
    effect, so the dashboard KPIs move with the video.
    """
    import cv2

    from pipeline.detect import track_frames
    from pipeline.sessionizer import build_sessionizer
    from pipeline.zones import ZoneConfig

    store = _STORES["stores"].get(store_id)
    if not store or camera_id not in store["cameras"]:
        raise KeyError(f"{store_id}/{camera_id} not configured")
    cam = store["cameras"][camera_id]
    role = cam["role"]
    video = str(ROOT / cam["file"])
    clip_start = datetime.fromisoformat(cam["clip_start"])
    seek_s = float(cam.get("seek", 0)) if seek is None else float(seek)

    zcfg = ZoneConfig(ROOT / "config" / "zones.json")
    zones = zcfg.zones_for(store_id, camera_id, role) if role != "entry" else []
    tripwire = zcfg.tripwire_for(store_id, camera_id, role) if role == "entry" else None
    sess = build_sessionizer(role, store_id, camera_id, zcfg)

    # Entry views have small/far people -> higher detector resolution. Floor /
    # billing skip more frames so the clip advances faster on CPU.
    if imgsz is None:
        imgsz = 768 if role == "entry" else 640
    if vid_stride is None:
        vid_stride = 4 if role == "entry" else 6

    lock = _locks.setdefault(f"{store_id}/{camera_id}", threading.Lock())
    if not lock.acquire(blocking=False):
        raise RuntimeError("camera stream already running")

    def _gen():
        # Paint something immediately so the browser never shows a blank box
        # while the model loads / the first CPU inference runs.
        yield _chunk(_placeholder_jpeg(
            f"Starting detection - {camera_id}",
            "Loading model and decoding video... first frame in a few seconds.",
        ))
        last_t: datetime | None = None
        try:
            for frame, dets, t in track_frames(
                video, _MODEL_PATH, clip_start, seek_s=seek_s,
                conf=conf, det_imgsz=imgsz, vid_stride=vid_stride, device=device,
            ):
                events: list[dict] = []
                for d in dets:
                    events.extend(sess.feed(d))
                _ingest(events)

                h, w = frame.shape[:2]
                n_cust = sum(1 for d in dets if d.cls_name == "customer")
                n_staff = sum(1 for d in dets if d.cls_name == "staff")
                header = (f"{store_id} | {camera_id} ({role}) | "
                          f"{t.strftime('%H:%M:%S')} | customers:{n_cust} staff:{n_staff}")
                _draw_overlays(frame, dets, zones, tripwire, header, w, h)

                ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
                if ok:
                    yield _chunk(buf.tobytes())

                if last_t is not None:
                    gap = (t - last_t).total_seconds() / max(speed, 0.1)
                    if gap > 0:
                        time.sleep(min(gap, 0.12))  # CPU inference is the real limiter
                last_t = t

            _ingest(list(sess.flush()))
            yield _chunk(_placeholder_jpeg("Clip finished", "Detection complete for this clip."))
        finally:
            lock.release()

    return _gen()
