"""Detection + tracking layer (two-model design).

People are *found and tracked* by a strong pretrained detector (default
YOLO11x, COCO 'person'), which has far higher recall across hard angles than a
small custom model. The user-trained best.pt is demoted to a *staff/customer
classifier*: it runs on the same frame and each tracked person is labelled by
IoU-matching to best.pt's staff/customer boxes. Unmatched people default to
'customer'. This decouples "how many people" (recall-critical) from "is this
person staff" (the bit best.pt was actually trained for).

Default detector is YOLO11s: on these clips it matches YOLO11x's recall on the
hard entry views (finds people best.pt scored 0 on) at ~0.6s/frame on CPU vs
~6.8s for x. Override with the DETECTOR_MODEL env var for more accuracy on a GPU,
e.g. DETECTOR_MODEL=yolo11x.pt or DETECTOR_MODEL=rtdetr-x.pt.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterator

import cv2

DETECTOR_DEFAULT = os.environ.get("DETECTOR_MODEL", "yolo11s.pt")
PERSON_CLASS = 0          # COCO 'person' index (YOLO + RT-DETR)
IOU_MATCH = 0.2           # min IoU to accept a staff/customer label for a person

_MODEL_CACHE: dict[str, object] = {}


@dataclass
class Detection:
    frame_idx: int
    t: datetime          # wall-clock time of this frame
    track_id: int
    cls_name: str        # "customer" | "person" | "staff"
    conf: float          # detector's person confidence
    bbox: tuple[float, float, float, float]  # NORMALISED x1,y1,x2,y2


def _load_model(model_path: str):
    if model_path not in _MODEL_CACHE:
        from ultralytics import YOLO  # heavy import, deferred
        _MODEL_CACHE[model_path] = YOLO(model_path)
    return _MODEL_CACHE[model_path]


def video_fps(video_path: str) -> float:
    cap = cv2.VideoCapture(video_path)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    cap.release()
    return fps if fps > 0 else 30.0


def _iou(a, b) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    area_a = (ax2 - ax1) * (ay2 - ay1)
    area_b = (bx2 - bx1) * (by2 - by1)
    return inter / (area_a + area_b - inter + 1e-9)


def _classify(frame, classifier, person_boxes_px, *, imgsz: int, conf: float = 0.25) -> list[str]:
    """Label each person box staff/customer by IoU-matching best.pt's boxes."""
    res = classifier.predict(frame, imgsz=imgsz, conf=conf, verbose=False)[0]
    names = classifier.names
    cls_boxes = [
        (names.get(int(b.cls), ""), [float(v) for v in b.xyxy[0]])
        for b in res.boxes
    ]
    labels = []
    for pb in person_boxes_px:
        best_name, best_iou = None, 0.0
        for name, cb in cls_boxes:
            i = _iou(pb, cb)
            if i > best_iou:
                best_iou, best_name = i, name
        if best_iou >= IOU_MATCH and best_name in ("staff", "customer", "person"):
            labels.append(best_name)
        else:
            labels.append("customer")  # detector found a person best.pt couldn't label
    return labels


def _tracked_frames(
    video_path: str,
    classifier_path: str,
    clip_start: datetime,
    *,
    detector_path: str | None = None,
    conf: float = 0.25,
    det_imgsz: int = 768,
    cls_imgsz: int = 480,
    tracker: str = "bytetrack.yaml",
    vid_stride: int = 3,
    device: str | None = None,
    seek_s: float = 0.0,
    max_frames: int | None = None,
):
    """Core generator: yields (frame_bgr, list[Detection], timestamp)."""
    if not Path(video_path).exists():
        raise FileNotFoundError(video_path)

    detector = _load_model(detector_path or DETECTOR_DEFAULT)
    classifier = _load_model(classifier_path)
    fps = video_fps(video_path)

    try:  # reset tracker state carried over from a previous stream
        if getattr(detector, "predictor", None) and getattr(detector.predictor, "trackers", None):
            for tr in detector.predictor.trackers:
                tr.reset()
    except Exception:
        pass

    cap = cv2.VideoCapture(video_path)
    start_frame = int(max(0.0, seek_s) * fps)
    if start_frame > 0:
        cap.set(cv2.CAP_PROP_POS_FRAMES, start_frame)

    idx = start_frame
    emitted = 0
    try:
        while True:
            if not cap.grab():
                break
            if (idx - start_frame) % vid_stride != 0:
                idx += 1
                continue
            ok, frame = cap.retrieve()
            if not ok:
                break
            t = clip_start + timedelta(seconds=idx / fps)
            h, w = frame.shape[:2]

            res = detector.track(frame, persist=True, tracker=tracker, conf=conf,
                                 imgsz=det_imgsz, device=device, classes=[PERSON_CLASS],
                                 verbose=False)[0]
            dets: list[Detection] = []
            boxes = res.boxes
            if boxes is not None and boxes.id is not None:
                xyxy = boxes.xyxy.tolist()
                ids = boxes.id.int().tolist()
                confs = boxes.conf.tolist()
                labels = _classify(frame, classifier, xyxy, imgsz=cls_imgsz)
                for (x1, y1, x2, y2), tid, cf, lab in zip(xyxy, ids, confs, labels):
                    dets.append(Detection(
                        frame_idx=idx, t=t, track_id=int(tid),
                        cls_name=lab, conf=float(cf),
                        bbox=(x1 / w, y1 / h, x2 / w, y2 / h),
                    ))
            yield frame, dets, t
            idx += 1
            emitted += 1
            if max_frames and emitted >= max_frames:
                break
    finally:
        cap.release()


def detect_track(
    video_path: str,
    model_path: str,
    clip_start: datetime,
    *,
    detector_path: str | None = None,
    conf: float = 0.25,
    imgsz: int = 768,
    tracker: str = "bytetrack.yaml",
    vid_stride: int = 3,
    device: str | None = None,
    max_frames: int | None = None,
) -> Iterator[Detection]:
    """Batch API: yield Detection records (model_path is the staff classifier)."""
    for _frame, dets, _t in _tracked_frames(
        video_path, model_path, clip_start, detector_path=detector_path,
        conf=conf, det_imgsz=imgsz, tracker=tracker, vid_stride=vid_stride,
        device=device, max_frames=max_frames,
    ):
        yield from dets


def track_frames(
    video_path: str,
    classifier_path: str,
    clip_start: datetime,
    *,
    detector_path: str | None = None,
    conf: float = 0.25,
    det_imgsz: int = 768,
    cls_imgsz: int = 480,
    tracker: str = "bytetrack.yaml",
    vid_stride: int = 3,
    device: str | None = None,
    seek_s: float = 0.0,
):
    """Live API: yield (frame_bgr, list[Detection], timestamp) with seeking."""
    yield from _tracked_frames(
        video_path, classifier_path, clip_start, detector_path=detector_path,
        conf=conf, det_imgsz=det_imgsz, cls_imgsz=cls_imgsz, tracker=tracker,
        vid_stride=vid_stride, device=device, seek_s=seek_s,
    )


def warmup(classifier_path: str, detector_path: str | None = None,
           device: str | None = "cpu") -> None:
    """Load + dummy-run both models so the first live frame is fast."""
    import numpy as np
    blank = np.zeros((640, 640, 3), dtype="uint8")
    try:
        _load_model(detector_path or DETECTOR_DEFAULT).predict(
            blank, imgsz=640, device=device, classes=[PERSON_CLASS], verbose=False)
        _load_model(classifier_path).predict(blank, imgsz=480, device=device, verbose=False)
    except Exception:
        pass
