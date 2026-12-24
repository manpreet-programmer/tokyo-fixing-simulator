"""Uncertainty around the numbers on the analysis page (feature 3).

Everything here is descriptive statistics of what has already been recorded:
a Wilson score interval for a hit rate and a seeded bootstrap for the mean net
profit per trade. A range is not a forecast - the sentences say so.

No data is invented: if there are no measurements, the functions return None
and a sentence that says there is nothing to put a range on.
"""
from __future__ import annotations

import math
import random
from typing import Any, Iterable

Z_95 = 1.959963984540054


def wilson_interval(k: int, n: int, z: float = Z_95) -> tuple[float, float]:
    """95% Wilson score interval for k successes out of n trials."""
    if n <= 0:
        return (0.0, 1.0)
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def bootstrap_mean_ci(values: Iterable[float], n_boot: int = 2000,
                      seed: int = 20261224, alpha: float = 0.05) -> tuple[float, float] | None:
    """Percentile bootstrap CI for the mean. Deterministic (fixed seed)."""
    data = [float(v) for v in values]
    if not data:
        return None
    rng = random.Random(seed)
    n = len(data)
    means: list[float] = []
    for _ in range(n_boot):
        total = 0.0
        for _ in range(n):
            total += data[rng.randrange(n)]
        means.append(total / n)
    means.sort()
    lo = means[int((alpha / 2) * n_boot)]
    hi = means[min(n_boot - 1, int((1 - alpha / 2) * n_boot))]
    return (lo, hi)


def required_n_hit_rate(half_width: float = 0.10, p: float = 0.5, z: float = Z_95) -> int:
    """Trials needed for a +/- half_width interval on a proportion."""
    if half_width <= 0:
        return 0
    return int(math.ceil(z * z * p * (1 - p) / (half_width * half_width)))


def required_n_mean(sd: float, half_width: float, z: float = Z_95) -> int:
    """Observations needed for a +/- half_width interval on a mean."""
    if half_width <= 0:
        return 0
    return int(math.ceil((z * sd / half_width) ** 2))


def _sd(values: list[float]) -> float:
    n = len(values)
    if n < 2:
        return 0.0
    mean = sum(values) / n
    return math.sqrt(sum((v - mean) ** 2 for v in values) / (n - 1))


def hit_rate_block(k: int, n: int, unit: str = "sessions") -> dict[str, Any]:
    """Wilson interval + one plain sentence + how many more are needed."""
    if n <= 0:
        return {
            "k": 0, "n": 0, "rate": None, "ci_low": None, "ci_high": None,
            "sentence": f"No measured {unit} yet, so there is no hit rate to put a range on.",
            "sessions_needed_for_10_points": required_n_hit_rate(0.10, 0.5),
        }
    lo, hi = wilson_interval(k, n)
    rate = k / n
    sentence = (
        f"With {n} {unit} the true hit rate could be anywhere between "
        f"{lo * 100:.0f}% and {hi * 100:.0f}%."
    )
    return {
        "k": k, "n": n, "rate": rate, "ci_low": lo, "ci_high": hi,
        "sentence": sentence,
        "sessions_needed_for_10_points": required_n_hit_rate(0.10, max(0.05, min(0.95, rate))),
        "points_half_width_now": (hi - lo) * 50.0,
    }


def mean_block(values: list[float], unit: str = "trades") -> dict[str, Any]:
    """Bootstrap interval for the mean + how many more would be needed."""
    vals = [float(v) for v in values]
    if not vals:
        return {
            "n": 0, "mean": None, "ci_low": None, "ci_high": None, "sd": None,
            "sentence": f"No measured {unit} yet, so there is no average to put a range on.",
            "trades_needed_for_25pct": None,
        }
    ci = bootstrap_mean_ci(vals)
    mean = sum(vals) / len(vals)
    sd = _sd(vals)
    lo, hi = ci if ci else (mean, mean)
    if abs(mean) < 1e-12:
        sentence = (
            f"With {len(vals)} {unit} the average net result is {mean:+.4f} USD and the 95% range "
            f"is {lo:+.4f} to {hi:+.4f} USD - centred on zero, so it says nothing about direction."
        )
        needed = None
    else:
        sentence = (
            f"With {len(vals)} {unit} the average net result could be anywhere between "
            f"{lo:+.4f} and {hi:+.4f} USD (point estimate {mean:+.4f})."
        )
        needed = required_n_mean(sd, abs(mean) * 0.25)
    return {
        "n": len(vals), "mean": mean, "ci_low": lo, "ci_high": hi, "sd": sd,
        "sentence": sentence,
        "trades_needed_for_25pct": needed,
    }


def build_confidence(hit_k: int, hit_n: int, per_trade: list[float],
                     hit_unit: str = "sessions", trade_unit: str = "trades") -> dict[str, Any]:
    """The whole feature-3 block for one data source."""
    hr = hit_rate_block(hit_k, hit_n, hit_unit)
    mb = mean_block(per_trade, trade_unit)
    need = hr.get("sessions_needed_for_10_points")
    have = hit_n
    if need:
        line = (
            f"About {need} measured {hit_unit} would be needed before the hit-rate range is "
            f"narrow enough to judge (+/-10 points); there are {have} so far."
        )
    else:
        line = "No sample-size estimate is possible without data."
    return {
        "hit_rate": hr,
        "net_per_trade": mb,
        "sample_size": {"needed_for_10_point_range": need, "have": have, "sentence": line},
        "note": "A range of uncertainty is not a forecast. It only says how little the data pins down.",
    }
