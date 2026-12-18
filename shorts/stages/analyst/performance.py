"""Turn raw numbers into one 0-1 performance score per Short.

score = 0.5 * reach + 0.5 * retention, where
- reach compares views with the channel's median Short on a log scale: half the median or less -> 0.25 or less,
  the median -> 0.5, 4x the median or more -> 1.0;
- retention is the average percentage viewed, capped at 100% (Shorts loop, so YouTube can report more).
"""
from __future__ import annotations

import math
from statistics import median
from typing import Any


def channel_median_views(rows: list[Any]) -> float:
    views = [r["views"] for r in rows if r["views"] is not None]
    return float(median(views)) if views else 0.0


def reach_score(views: float | None, median_views: float) -> float:
    if not views or views <= 0:
        return 0.0
    if median_views <= 0:
        return 1.0
    return max(0.0, min(1.0, 0.5 + math.log2(views / median_views) / 4))


def retention_score(avg_view_pct: float | None) -> float:
    if avg_view_pct is None:
        return 0.0
    return max(0.0, min(1.0, avg_view_pct / 100))


def performance_score(views: float | None, avg_view_pct: float | None, median_views: float) -> float:
    return round(0.5 * reach_score(views, median_views) + 0.5 * retention_score(avg_view_pct), 3)


def report_rows(rows: list[Any]) -> list[dict[str, Any]]:
    """One dict per Short with its numbers and performance score, best first."""
    med = channel_median_views(rows)
    out = []
    for r in rows:
        d = {k: r[k] for k in r.keys()}
        d["performance"] = performance_score(r["views"], r["avg_view_pct"], med)
        d["vs_median"] = round(r["views"] / med, 2) if med and r["views"] is not None else None
        out.append(d)
    out.sort(key=lambda d: d["performance"], reverse=True)
    return out
