# SPDX-License-Identifier: AGPL-3.0-or-later

"""Series downsampling for the dashboard.

The browser should never receive a million points. Largest-Triangle-Three-
Buckets keeps the shape (peaks, plateaus) within a bounded point count, which
a plain stride does not. Gaps survive: a series that stores `None` for a
missing measurement is split there, so the chart still shows the break.
"""
from __future__ import annotations


def _lttb_indices(points: list[list], threshold: int) -> list[int]:
    """Indices of `points` chosen by LTTB, always including both endpoints."""
    n = len(points)
    if threshold >= n or threshold < 3:
        return list(range(n))
    keep = [0]
    every = (n - 2) / (threshold - 2)
    a = 0
    for i in range(threshold - 2):
        start = int(i * every) + 1
        end = min(int((i + 1) * every) + 1, n - 1)
        if end <= start:
            end = min(start + 1, n - 1)
        avg_end = min(int((i + 2) * every) + 1, n)
        avg_start = min(end, avg_end - 1)
        span = max(1, avg_end - avg_start)
        avg_x = sum(points[j][0] for j in range(avg_start, avg_end)) / span
        avg_y = sum(points[j][1] for j in range(avg_start, avg_end)) / span
        ax, ay = points[a]
        best, best_area = start, -1.0
        for j in range(start, end):
            area = abs((ax - avg_x) * (points[j][1] - ay)
                       - (ax - points[j][0]) * (avg_y - ay))
            if area > best_area:
                best, best_area = j, area
        keep.append(best)
        a = best
    keep.append(n - 1)
    return keep


def downsample(points: list[list], threshold: int = 1500) -> list[list]:
    """Downsample `[[x, y], ...]` where y may be None, keeping gaps intact."""
    n = len(points)
    if threshold < 3 or n <= threshold:
        return points

    segments: list[list[int]] = []
    current: list[int] = []
    for i, pt in enumerate(points):
        if pt[1] is None:
            if current:
                segments.append(current)
                current = []
        else:
            current.append(i)
    if current:
        segments.append(current)
    if not segments:
        return points

    keep = {i for i, pt in enumerate(points) if pt[1] is None}
    total = sum(len(s) for s in segments)
    budget = max(2 * len(segments), threshold - len(keep))
    for seg in segments:
        share = max(2, round(budget * len(seg) / total))
        if len(seg) <= share:
            keep.update(seg)
            continue
        sub = [[points[i][0], points[i][1]] for i in seg]
        keep.update(seg[k] for k in _lttb_indices(sub, share))
    return [points[i] for i in sorted(keep)]