"""Speed-curve timing helpers for Jianying material resources."""

from __future__ import annotations

import math
from typing import Any


def _points(resource: dict[str, Any]) -> list[tuple[float, float]]:
    curve = resource.get("curve_speed")
    raw = curve.get("speed_points") if isinstance(curve, dict) else None
    if not isinstance(raw, list) or len(raw) < 2:
        raise ValueError("curve-speed resource has no valid speed_points")
    points: list[tuple[float, float]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("curve-speed points must be objects")
        try:
            x, y = float(item["x"]), float(item["y"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("curve-speed points require numeric x and y") from exc
        if not math.isfinite(x) or not math.isfinite(y) or y <= 0:
            raise ValueError("curve-speed points must have finite x and positive y")
        points.append((x, y))
    points.sort(key=lambda item: item[0])
    if points[0][0] > 1e-6 or points[-1][0] < 1 - 1e-6:
        raise ValueError("curve-speed points must cover the normalized interval 0..1")
    return points


def _segment_area(x0: float, y0: float, x1: float, y1: float) -> float:
    dx = x1 - x0
    if dx <= 0:
        return 0.0
    if abs(y1 - y0) < 1e-12:
        return dx / y0
    return dx * math.log(y1 / y0) / (y1 - y0)


def curve_target_fraction(resource: dict[str, Any], source_fraction: float) -> float:
    """Map source progress to target progress using Jianying speed points."""
    source_fraction = min(1.0, max(0.0, float(source_fraction)))
    points = _points(resource)
    total = sum(_segment_area(a, b, c, d) for (a, b), (c, d) in zip(points, points[1:]))
    if total <= 0:
        raise ValueError("curve-speed profile has zero duration")
    area = 0.0
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if source_fraction >= x1:
            area += _segment_area(x0, y0, x1, y1)
            continue
        if source_fraction <= x0:
            break
        y = y0 + (y1 - y0) * (source_fraction - x0) / (x1 - x0)
        area += _segment_area(x0, y0, source_fraction, y)
        break
    return area / total


def curve_source_fraction(resource: dict[str, Any], target_fraction: float) -> float:
    """Invert the curve to map target progress to source progress."""
    target_fraction = min(1.0, max(0.0, float(target_fraction)))
    lo, hi = 0.0, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if curve_target_fraction(resource, mid) < target_fraction:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def source_offset_us(resource: dict[str, Any], source_duration_us: int,
                     target_duration_us: int, target_offset_us: int) -> int:
    """Return the source offset for a local target timestamp."""
    if source_duration_us <= 0 or target_duration_us <= 0:
        raise ValueError("source and target durations must be positive")
    fraction = min(1.0, max(0.0, target_offset_us / target_duration_us))
    return round(curve_source_fraction(resource, fraction) * source_duration_us)


def validate_curve(resource: dict[str, Any]) -> None:
    """Validate a curve resource before copying it to another segment."""
    _points(resource)
    if curve_target_fraction(resource, 1.0) <= 0:
        raise ValueError("curve-speed profile has zero duration")
