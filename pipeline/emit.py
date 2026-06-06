"""Event sinks: write to JSONL (batch) or POST to the Intelligence API (stream)."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Iterable

import urllib.error
import urllib.request


class JsonlSink:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._fh = self.path.open("w", encoding="utf-8")
        self.count = 0

    def write(self, event: dict) -> None:
        self._fh.write(json.dumps(event) + "\n")
        self.count += 1

    def close(self) -> None:
        self._fh.close()


class ApiSink:
    """POST events to /events/ingest in small batches (idempotent by event_id)."""

    def __init__(self, base_url: str, batch_size: int = 50, timeout: float = 10.0):
        self.url = base_url.rstrip("/") + "/events/ingest"
        self.batch_size = batch_size
        self.timeout = timeout
        self._buf: list[dict] = []
        self.count = 0

    def write(self, event: dict) -> None:
        self._buf.append(event)
        if len(self._buf) >= self.batch_size:
            self.flush()

    def flush(self) -> None:
        if not self._buf:
            return
        payload = json.dumps({"events": self._buf}).encode("utf-8")
        req = urllib.request.Request(
            self.url, data=payload, headers={"Content-Type": "application/json"}, method="POST"
        )
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    resp.read()
                self.count += len(self._buf)
                self._buf.clear()
                return
            except urllib.error.URLError:
                if attempt == 2:
                    raise
                time.sleep(0.5 * (attempt + 1))

    def close(self) -> None:
        self.flush()


def drain(events: Iterable[dict], sink) -> int:
    for e in events:
        sink.write(e)
    sink.close()
    return sink.count
