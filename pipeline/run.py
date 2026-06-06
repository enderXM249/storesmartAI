"""Pipeline entrypoint: CCTV clips -> events -> JSONL file or live API stream.

Examples
--------
# Batch: process a store's clips and write events to a file
python -m pipeline.run --store STORE_BLR_002 --mode batch --out events.jsonl

# Quick smoke test (only first 150 detector frames per camera)
python -m pipeline.run --store STORE_BLR_002 --mode batch --max-frames 150

# Live: replay events into the running API at 10x wall-clock speed
python -m pipeline.run --store STORE_BLR_002 --mode stream --api http://localhost:8000 --speed 10
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime
from pathlib import Path

from . import emit
from .detect import detect_track
from .relink import relink
from .schema import iso_utc
from .sessionizer import build_sessionizer
from .zones import ZoneConfig

ROOT = Path(__file__).resolve().parent.parent


def _load_json(p: Path) -> dict:
    with open(p, "r", encoding="utf-8") as fh:
        return json.load(fh)


def process_store(
    store_id: str,
    *,
    model_path: str,
    stores_cfg: dict,
    zone_cfg: ZoneConfig,
    conf: float,
    vid_stride: int,
    device: str | None,
    max_frames: int | None,
    imgsz: int = 768,
    detector_path: str | None = None,
) -> list[dict]:
    """Run detection over every camera of a store and return relinked events."""
    store = stores_cfg["stores"][store_id]
    events: list[dict] = []

    for camera_id, cam in store["cameras"].items():
        role = cam["role"]
        video = str(ROOT / cam["file"])
        clip_start = datetime.fromisoformat(cam["clip_start"])
        print(f"  [{store_id}/{camera_id}] role={role} -> {Path(video).name}")
        sess = build_sessionizer(role, store_id, camera_id, zone_cfg)

        n_before = len(events)
        for det in detect_track(
            video, model_path, clip_start, imgsz=imgsz, detector_path=detector_path,
            conf=conf, vid_stride=vid_stride, device=device, max_frames=max_frames,
        ):
            events.extend(sess.feed(det))
        events.extend(sess.flush())
        print(f"      emitted {len(events) - n_before} events")

    relink(events)
    events.sort(key=lambda e: e["timestamp"])
    return events


def stream_to_api(events: list[dict], api: str, speed: float) -> None:
    """Replay events to the API honouring inter-event gaps (simulated real time)."""
    sink = emit.ApiSink(api, batch_size=1)
    prev: datetime | None = None
    print(f"Streaming {len(events)} events to {api} at {speed}x ...")
    for i, e in enumerate(events):
        t = datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00"))
        if prev is not None:
            gap = (t - prev).total_seconds() / max(speed, 0.001)
            if gap > 0:
                time.sleep(min(gap, 5.0))
        prev = t
        sink.write(e)
        sink.flush()
        if (i + 1) % 25 == 0:
            print(f"  sent {i + 1}/{len(events)}")
    sink.close()
    print(f"Done. {sink.count} events ingested.")


def main() -> None:
    ap = argparse.ArgumentParser(description="Apex Retail detection pipeline")
    ap.add_argument("--store", default="STORE_BLR_002", help="store id from config/stores.json")
    ap.add_argument("--mode", choices=["batch", "stream"], default="batch")
    ap.add_argument("--out", default="events.jsonl", help="output file for batch mode")
    ap.add_argument("--api", default="http://localhost:8000", help="API base url for stream mode")
    ap.add_argument("--speed", type=float, default=20.0, help="replay speed multiplier (stream)")
    ap.add_argument("--model", default=str(ROOT / "model" / "best.pt"), help="staff/customer classifier")
    ap.add_argument("--detector", default=None, help="person detector (default: $DETECTOR_MODEL or yolo11x.pt)")
    ap.add_argument("--conf", type=float, default=0.25)
    ap.add_argument("--imgsz", type=int, default=768)
    ap.add_argument("--vid-stride", type=int, default=2)
    ap.add_argument("--device", default=None, help="cpu | 0 | cuda:0 (default: auto)")
    ap.add_argument("--max-frames", type=int, default=None, help="cap detector frames/camera (debug)")
    args = ap.parse_args()

    stores_cfg = _load_json(ROOT / "config" / "stores.json")
    zone_cfg = ZoneConfig(ROOT / "config" / "zones.json")

    if args.store not in stores_cfg["stores"]:
        raise SystemExit(f"unknown store {args.store}; choices: {list(stores_cfg['stores'])}")

    print(f"Processing {args.store} with model {args.model}")
    events = process_store(
        args.store, model_path=args.model, stores_cfg=stores_cfg, zone_cfg=zone_cfg,
        conf=args.conf, vid_stride=args.vid_stride, device=args.device, max_frames=args.max_frames,
        imgsz=args.imgsz, detector_path=args.detector,
    )
    print(f"Total events: {len(events)}")

    if args.mode == "batch":
        emit.drain(iter(events), emit.JsonlSink(args.out))
        print(f"Wrote {len(events)} events -> {args.out}")
    else:
        stream_to_api(events, args.api, args.speed)


if __name__ == "__main__":
    main()
