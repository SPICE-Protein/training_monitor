# SPDX-License-Identifier: AGPL-3.0-or-later

"""A small built-in Bayesian suggestor.

The sweep store calls this when a `bayes` sweep asks for its next trial.
It fits a Gaussian process with a squared-exponential kernel to the trials
that already have an objective value, then scores candidate points by
expected improvement. No dependency is needed: the matrix work is a plain
Cholesky solve over at most 60 observations.

Parameters are encoded into the unit cube. Numbers are min-max scaled,
booleans become 0 or 1, and a categorical value becomes its index over the
list length. That is enough for the kinds of spaces a training sweep
declares; a study with a strong prior of its own belongs in the external
Optuna or Ray path instead.
"""
from __future__ import annotations

import itertools
import math
import random

LENGTH = 0.3
NOISE = 1e-4
XI = 0.01
HISTORY_CAP = 60
CANDIDATES = 2000


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _encode(params: dict, point: dict) -> list[float] | None:
    vector = []
    for name, values in params.items():
        value = point.get(name, _MISSING)
        if value is _MISSING:
            return None
        if all(isinstance(item, bool) for item in values):
            if not isinstance(value, bool):
                return None
            vector.append(1.0 if value else 0.0)
        elif all(_is_number(item) for item in values):
            if not _is_number(value):
                return None
            lo, hi = min(values), max(values)
            vector.append(0.0 if hi == lo else (value - lo) / (hi - lo))
        else:
            try:
                index = values.index(value)
            except ValueError:
                return None
            vector.append(0.0 if len(values) == 1
                          else index / (len(values) - 1))
    return vector


class _Missing:
    pass


_MISSING = _Missing()


def _key(params: dict, point: dict) -> tuple:
    return tuple((name, _encode_value(point.get(name, _MISSING)))
                 for name in params)


def _encode_value(value):
    if value is _MISSING:
        return ("missing",)
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _distance(a: list[float], b: list[float]) -> float:
    return sum((x - y) ** 2 for x, y in zip(a, b))


def _kernel(a: list[float], b: list[float]) -> float:
    return math.exp(-_distance(a, b) / (2 * LENGTH * LENGTH))


def _cholesky(matrix: list[list[float]]) -> list[list[float]]:
    size = len(matrix)
    lower = [[0.0] * size for _ in range(size)]
    for i in range(size):
        for j in range(i + 1):
            total = matrix[i][j] - sum(
                lower[i][k] * lower[j][k] for k in range(j))
            if i == j:
                lower[i][j] = math.sqrt(max(total, 1e-12))
            else:
                lower[i][j] = total / lower[j][j]
    return lower


def _solve(lower: list[list[float]], rhs: list[float]) -> list[float]:
    size = len(rhs)
    forward = [0.0] * size
    for i in range(size):
        forward[i] = (rhs[i] - sum(lower[i][k] * forward[k]
                                   for k in range(i))) / lower[i][i]
    back = [0.0] * size
    for i in reversed(range(size)):
        back[i] = (forward[i] - sum(lower[k][i] * back[k]
                                    for k in range(i + 1, size))) / lower[i][i]
    return back


def _cdf(value: float) -> float:
    return 0.5 * (1.0 + math.erf(value / math.sqrt(2.0)))


def _pdf(value: float) -> float:
    return math.exp(-0.5 * value * value) / math.sqrt(2.0 * math.pi)


def _candidates(params: dict, limit: int, seed: int) -> list[dict]:
    names = list(params)
    lists = [params[name] for name in names]
    total = math.prod(len(values) for values in lists)
    rng = random.Random(seed)
    if total <= limit:
        return [dict(zip(names, combo)) for combo in itertools.product(*lists)]
    picks = rng.sample(range(total), limit)
    out = []
    for index in picks:
        out.append(dict(zip(names, _decode(index, lists))))
    return out


def _decode(index: int, lists: list[list]) -> list:
    out, rest = [], index
    for values in reversed(lists):
        rest, digit = divmod(rest, len(values))
        out.append(values[digit])
    return list(reversed(out))


def pick(params: dict, history: list[dict], count: int, seed: int,
         goal: str = "max", avoid: list[dict] | tuple = ()) -> list[dict]:
    """Rank untried parameter points by expected improvement.

    `history` is a list of `{"params": {...}, "value": float}`. With no
    history the first `count` candidates are random, which is how a study
    starts. `avoid` holds points that are already queued.
    """
    seen = {_key(params, point) for point in avoid}
    seen.update(_key(params, entry.get("params") or {}) for entry in history)
    candidates = [point for point in _candidates(params, CANDIDATES, seed)
                  if _key(params, point) not in seen]
    unique = {}
    for point in candidates:
        unique.setdefault(_key(params, point), point)
    candidates = list(unique.values())
    if not candidates:
        return []
    rng = random.Random(seed)
    if not history:
        rng.shuffle(candidates)
        return candidates[:max(1, count)]
    pairs = []
    for entry in history[-HISTORY_CAP:]:
        point = entry.get("params") or {}
        value = entry.get("value")
        vector = _encode(params, point)
        if vector is None or not _is_number(value):
            continue
        pairs.append((vector, float(value)))
    if not pairs:
        rng.shuffle(candidates)
        return candidates[:max(1, count)]
    sign = 1.0 if goal != "min" else -1.0
    targets = [sign * value for _, value in pairs]
    mean = sum(targets) / len(targets)
    spread = math.sqrt(sum((value - mean) ** 2 for value in targets)
                       / max(1, len(targets) - 1))
    spread = spread or 1.0
    centred = [(value - mean) / spread for value in targets]
    size = len(pairs)
    matrix = [[0.0] * size for _ in range(size)]
    for i in range(size):
        for j in range(size):
            matrix[i][j] = _kernel(pairs[i][0], pairs[j][0]) + (
                NOISE if i == j else 0.0)
    lower = _cholesky(matrix)
    alpha = _solve(lower, centred)
    best = max(centred)
    scored = []
    for order, point in enumerate(candidates):
        vector = _encode(params, point)
        if vector is None:
            continue
        cross = [_kernel(vector, other) for other, _ in pairs]
        mu = sum(a * b for a, b in zip(alpha, cross))
        solved = _solve(lower, cross)
        variance = 1.0 - sum(a * b for a, b in zip(cross, solved))
        variance = max(0.0, variance)
        if variance <= 1e-12:
            score = 0.0
        else:
            sd = math.sqrt(variance)
            improvement = mu - best - XI
            z = improvement / sd
            score = improvement * _cdf(z) + sd * _pdf(z)
        scored.append((score, order, point))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [point for _, _, point in scored[:max(1, count)]]