"""Hypothesis analysis: the six plain-English questions, Wilson & bootstrap CIs."""

from __future__ import annotations

import math
import random

Z_95 = 1.959963984540054


def wilson_ci_95(successes: int, total: int) -> dict:
    """95% Wilson score confidence interval for a binomial proportion (in %)."""
    if total <= 0:
        return {
            "point_pct": None,
            "low_pct": None,
            "high_pct": None,
            "n": 0,
            "k": 0,
            "needed_for_10pp": 97,
        }
    p = successes / total
    z2 = Z_95 * Z_95
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    half = (Z_95 * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)) / denom
    lo = max(0.0, center - half)
    hi = min(1.0, center + half)

    # Approximate sample size needed for ±10 percentage points at 95% confidence (worst-case p=0.5)
    needed = math.ceil(z2 * 0.25 / (0.10 * 0.10))
    return {
        "point_pct": round(p * 100.0, 2),
        "low_pct": round(lo * 100.0, 2),
        "high_pct": round(hi * 100.0, 2),
        "n": total,
        "k": successes,
        "needed_for_10pp": needed,
    }


def bootstrap_mean_ci_95(
    values: list[float], n_resamples: int = 2000, seed: int = 42
) -> dict:
    """Deterministic percentile bootstrap 95% CI for the mean of values.

    Ensures the returned [low, high] always contains the point estimate.
    """
    n = len(values)
    if n == 0:
        return {"point": None, "low": None, "high": None, "n": 0}
    mean_val = sum(values) / n
    if n == 1 or all(abs(v - values[0]) < 1e-12 for v in values):
        return {
            "point": mean_val,
            "low": mean_val,
            "high": mean_val,
            "n": n,
        }
    rng = random.Random(seed)
    means: list[float] = []
    for _ in range(n_resamples):
        sample_sum = 0.0
        for _ in range(n):
            sample_sum += values[rng.randrange(n)]
        means.append(sample_sum / n)
    means.sort()
    lo_idx = int(0.025 * (n_resamples - 1))
    hi_idx = int(0.975 * (n_resamples - 1))
    lo = min(means[lo_idx], mean_val)
    hi = max(means[hi_idx], mean_val)
    return {
        "point": mean_val,
        "low": lo,
        "high": hi,
        "n": n,
    }


def analyze_sessions(
    sessions: list[dict],
    starting_balance: float = 100.0,
    source_label: str = "",
    is_synthetic: bool = False,
) -> dict:
    """Answer the six questions in plain English and separate direction from profit."""
    completed = [s for s in sessions if s.get("state") == "SESSION_COMPLETED"]
    skipped = [s for s in sessions if s.get("state") == "SESSION_SKIPPED"]

    h1_total = 0
    h1_hits = 0
    h1_pips: list[float] = []

    h2_total = 0
    h2_hits = 0
    h2_pips: list[float] = []

    both_total = 0
    both_hits = 0
    only_h1 = 0
    only_h2 = 0
    neither = 0

    profitable_sessions = 0
    trade_nets: list[float] = []
    total_gross = 0.0
    total_costs = 0.0
    total_net = 0.0
    gross_wins = 0.0
    gross_losses = 0.0

    for s in completed:
        trades = s.get("trades", [])
        t1 = trades[0] if len(trades) > 0 else None
        t2 = trades[1] if len(trades) > 1 else None

        h1_ok = None
        if t1 and t1.get("status") == "CLOSED":
            move_pips = (float(t1["exit_mid"]) - float(t1["entry_mid"])) / 0.01
            h1_pips.append(move_pips)
            h1_total += 1
            h1_ok = move_pips > 0
            if h1_ok:
                h1_hits += 1
            net1 = float(t1["net_pl"])
            trade_nets.append(net1)
            if net1 > 0:
                gross_wins += net1
            elif net1 < 0:
                gross_losses += net1

        h2_ok = None
        if t2 and t2.get("status") == "CLOSED":
            # Raw price change 09:55 → 10:30 (negative = fell = hypothesis 2 supported)
            move_pips = (float(t2["exit_mid"]) - float(t2["entry_mid"])) / 0.01
            h2_pips.append(move_pips)
            h2_total += 1
            h2_ok = move_pips < 0
            if h2_ok:
                h2_hits += 1
            net2 = float(t2["net_pl"])
            trade_nets.append(net2)
            if net2 > 0:
                gross_wins += net2
            elif net2 < 0:
                gross_losses += net2

        if h1_ok is not None and h2_ok is not None:
            both_total += 1
            if h1_ok and h2_ok:
                both_hits += 1
            elif h1_ok and not h2_ok:
                only_h1 += 1
            elif not h1_ok and h2_ok:
                only_h2 += 1
            else:
                neither += 1

        sn = float(s.get("net_pl", 0.0))
        total_gross += float(s.get("gross_pl", 0.0))
        total_costs += float(s.get("costs", 0.0))
        total_net += sn
        if sn > 0:
            profitable_sessions += 1

    def pct(k: int, n: int) -> float | None:
        return round(k / n * 100.0, 1) if n > 0 else None

    avg_h1_pips = (sum(h1_pips) / len(h1_pips)) if h1_pips else None
    avg_h2_pips = (sum(h2_pips) / len(h2_pips)) if h2_pips else None

    pf = (
        gross_wins / abs(gross_losses)
        if gross_losses < 0
        else (None if gross_wins > 0 else 0.0)
    )
    pf_inf = gross_losses == 0 and gross_wins > 0

    h1_ci = wilson_ci_95(h1_hits, h1_total)
    h2_ci = wilson_ci_95(h2_hits, h2_total)
    both_ci = wilson_ci_95(both_hits, both_total)
    combined_hits = h1_hits + h2_hits
    combined_total = h1_total + h2_total
    hit_ci = wilson_ci_95(combined_hits, combined_total)
    net_trade_ci = bootstrap_mean_ci_95(trade_nets)

    # Disagreement check: directional accuracy vs profitability
    disagreement = None
    if combined_total > 0:
        dir_rate = combined_hits / combined_total
        if dir_rate > 0.5 and total_net < 0:
            disagreement = (
                f"Direction and profit disagree: the expected move happened "
                f"{dir_rate * 100:.1f}% of the time, yet net P/L was negative after costs and stops. "
                "Directional correctness is not profitability."
            )
        elif dir_rate < 0.5 and total_net > 0:
            disagreement = (
                f"Direction and profit disagree: the expected move happened only "
                f"{dir_rate * 100:.1f}% of the time, yet net P/L was positive because winning moves "
                "outweighed losing moves. Directional correctness is not profitability."
            )
        elif dir_rate >= 0.5 and total_net >= 0:
            disagreement = (
                "Direction and profit currently point the same way — still separate them when "
                "judging results, because hit rate alone ignores move size, stops, and costs."
            )

    n_sessions = len(completed)
    needed = hit_ci["needed_for_10pp"]
    if n_sessions == 0:
        sample_size_sentence = (
            "No completed sessions yet. Run the bundled sample backtest or wait for a settlement session."
        )
    elif both_total > 0:
        sample_size_sentence = (
            f"With {both_total} full session(s), the true combined hit rate could be anywhere from "
            f"{hit_ci['low_pct']:.1f}% to {hit_ci['high_pct']:.1f}%; "
            f"you would need about {needed} sessions to narrow a 95% range to ±10 percentage points."
        )
    else:
        sample_size_sentence = (
            f"With {combined_total} trade(s), the true directional hit rate could be anywhere from "
            f"{hit_ci['low_pct']:.1f}% to {hit_ci['high_pct']:.1f}%; "
            f"you would need about {needed} trades to narrow a 95% range to ±10 percentage points."
        )

    return {
        "hypotheses": [
            {
                "id": "H1",
                "title": "Pre-fixing rise (09:30→09:55 JST)",
                "statement": "Hypothesis 1 (not a fact): dollar demand around the Tokyo fixing pushes USD/JPY up from 09:30 to 09:55 JST.",
            },
            {
                "id": "H2",
                "title": "Post-fixing fade (09:55→10:30 JST)",
                "statement": "Hypothesis 2 (not a fact): some of that move fades from 09:55 to 10:30 JST.",
            },
        ],
        "source_label": source_label,
        "is_synthetic": is_synthetic,
        "trust": "blocked" if n_sessions == 0 else ("provisional" if is_synthetic else "validated"),
        "counts": {
            "completed_sessions": n_sessions,
            "skipped_sessions": len(skipped),
            "closed_trades": len(trade_nets),
        },
        "six_questions": [
            {
                "id": "q1_rise_0930_0955",
                "question": "Did USD/JPY rise from 09:30 to 09:55 JST?",
                "hits": h1_hits,
                "total": h1_total,
                "pct": pct(h1_hits, h1_total),
                "avg_pips": round(avg_h1_pips, 2) if avg_h1_pips is not None else None,
                "kind": "direction",
                "note": "Directional only — ignores spread, slippage, and stops.",
            },
            {
                "id": "q2_fall_0955_1030",
                "question": "Did USD/JPY fall from 09:55 to 10:30 JST?",
                "hits": h2_hits,
                "total": h2_total,
                "pct": pct(h2_hits, h2_total),
                "avg_pips": round(avg_h2_pips, 2) if avg_h2_pips is not None else None,
                "kind": "direction",
                "note": "Directional only — negative average pips means USD/JPY tended to fall.",
            },
            {
                "id": "q3_both",
                "question": "How often did BOTH happen?",
                "hits": both_hits,
                "total": both_total,
                "pct": pct(both_hits, both_total),
                "kind": "direction",
                "note": "Both up 09:30→09:55 AND down 09:55→10:30 on the same day.",
            },
            {
                "id": "q4_only_one",
                "question": "How often did ONLY ONE happen?",
                "hits": only_h1 + only_h2,
                "total": both_total,
                "pct": pct(only_h1 + only_h2, both_total),
                "only_h1": only_h1,
                "only_h2": only_h2,
                "kind": "direction",
                "note": f"H1 only: {only_h1} · H2 only: {only_h2}.",
            },
            {
                "id": "q5_neither",
                "question": "How often did NEITHER happen?",
                "hits": neither,
                "total": both_total,
                "pct": pct(neither, both_total),
                "kind": "direction",
                "note": "USD/JPY did not rise before 09:55 and did not fall after 09:55.",
            },
            {
                "id": "q6_profitable",
                "question": "Was it profitable after costs?",
                "profitable_sessions": profitable_sessions,
                "total_sessions": n_sessions,
                "pct_profitable_sessions": pct(profitable_sessions, n_sessions),
                "gross_pl": total_gross,
                "costs": total_costs,
                "net_pl": total_net,
                "return_pct": (total_net / starting_balance * 100.0) if starting_balance > 0 else 0.0,
                "profit_factor": pf,
                "profit_factor_infinite": pf_inf,
                "kind": "profitability",
                "note": "Includes spread, slippage, commission, and stop losses.",
            },
        ],
        "confidence": {
            "hit_rate_combined": hit_ci,
            "hit_rate_h1": h1_ci,
            "hit_rate_h2": h2_ci,
            "hit_rate_both": both_ci,
            "net_profit_per_trade": net_trade_ci,
            "sample_size_sentence": sample_size_sentence,
            "range_disclaimer": "A range is not a forecast.",
        },
        "disagreement_note": disagreement,
    }
