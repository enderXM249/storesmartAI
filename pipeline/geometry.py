"""Pure-geometry helpers shared by the zone and tripwire logic.

All coordinates are NORMALISED (0..1) so they are resolution independent.
No OpenCV / numpy dependency here on purpose -> trivially unit-testable.
"""
from __future__ import annotations

from typing import Sequence

Point = tuple[float, float]


def point_in_polygon(pt: Point, polygon: Sequence[Point]) -> bool:
    """Ray-casting point-in-polygon test. Works for convex and concave polygons."""
    x, y = pt
    inside = False
    n = len(polygon)
    j = n - 1
    for i in range(n):
        xi, yi = polygon[i]
        xj, yj = polygon[j]
        intersects = ((yi > y) != (yj > y)) and (
            x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi
        )
        if intersects:
            inside = not inside
        j = i
    return inside


def side_of_line(pt: Point, a: Point, b: Point) -> float:
    """Signed area of triangle (a, b, pt).

    > 0  -> pt is to the left of the directed line a->b
    < 0  -> pt is to the right
    == 0 -> pt is on the line
    """
    return (b[0] - a[0]) * (pt[1] - a[1]) - (b[1] - a[1]) * (pt[0] - a[0])


def crossed_line(prev: Point, curr: Point, a: Point, b: Point) -> int:
    """Detect a tripwire crossing between two consecutive centroid positions.

    Returns +1 if the point moved from the right side to the left side of a->b,
    -1 for the opposite direction, and 0 if it did not cross.
    """
    s_prev = side_of_line(prev, a, b)
    s_curr = side_of_line(curr, a, b)
    if s_prev == 0 or s_curr == 0:
        return 0
    if (s_prev > 0) == (s_curr > 0):
        return 0  # same side -> no crossing
    return 1 if s_curr > 0 else -1


def feet_point(bbox: Sequence[float]) -> Point:
    """Bottom-centre of an (x1, y1, x2, y2) bbox -> where the person stands."""
    x1, y1, x2, y2 = bbox
    return ((x1 + x2) / 2.0, y2)


def centroid(bbox: Sequence[float]) -> Point:
    x1, y1, x2, y2 = bbox
    return ((x1 + x2) / 2.0, (y1 + y2) / 2.0)
