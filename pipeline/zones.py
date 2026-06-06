"""Load zone / tripwire config and resolve a point to a zone."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .geometry import Point, point_in_polygon


@dataclass
class Zone:
    zone_id: str
    zone_name: str
    zone_type: str
    is_revenue_zone: bool
    polygon: list[Point]


@dataclass
class Tripwire:
    a: Point
    b: Point
    inside_side: str  # "above" | "below" -- which sign of crossing is an ENTRY


class ZoneConfig:
    def __init__(self, path: str | Path):
        with open(path, "r", encoding="utf-8") as fh:
            self._raw = json.load(fh)

    def _resolve(self, store_id: str, camera_id: str, role: str) -> dict:
        key = f"{store_id}/{camera_id}"
        overrides = self._raw.get("overrides", {})
        if key in overrides:
            return overrides[key]
        return self._raw["defaults"].get(role, {})

    def zones_for(self, store_id: str, camera_id: str, role: str) -> list[Zone]:
        cfg = self._resolve(store_id, camera_id, role)
        out = []
        for z in cfg.get("zones", []):
            out.append(
                Zone(
                    zone_id=z["zone_id"],
                    zone_name=z["zone_name"],
                    zone_type=z["zone_type"],
                    is_revenue_zone=bool(z.get("is_revenue_zone", False)),
                    polygon=[tuple(p) for p in z["polygon"]],
                )
            )
        return out

    def tripwire_for(self, store_id: str, camera_id: str, role: str) -> Optional[Tripwire]:
        cfg = self._resolve(store_id, camera_id, role)
        tw = cfg.get("tripwire")
        if not tw:
            return None
        a, b = tuple(tw["line"][0]), tuple(tw["line"][1])
        return Tripwire(a=a, b=b, inside_side=tw.get("inside_side", "above"))


def zone_at(pt: Point, zones: list[Zone]) -> Optional[Zone]:
    """Return the first zone whose polygon contains the point, else None."""
    for z in zones:
        if point_in_polygon(pt, z.polygon):
            return z
    return None
