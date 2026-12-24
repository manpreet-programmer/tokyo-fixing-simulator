"""Variant lab: compare small rule toggles side-by-side against the untouched default."""

from __future__ import annotations

from pathlib import Path

from app.backtest import run_backtest
from app.config import HOLIDAYS_PATH, T1_EXIT_HM, T2_ENTRY_HM
from app.csvdata import Dataset

AVAILABLE_VARIANTS = [
    {
        "key": "filter_prior_up",
        "label": "Only buy if 09:00→09:30 JST rose",
        "detail": "Uses strictly the 09:00 open and 09:30 open — no data after 09:30:00 JST.",
    },
    {
        "key": "skip_t2_if_t1_stopped",
        "label": "Skip trade 2 if trade 1 was stopped out",
        "detail": "Known before 09:55 JST when trade 1 stops out.",
    },
    {
        "key": "t1_exit_1000",
        "label": "Exit trade 1 at 10:00 instead of 09:55 JST",
        "detail": "Shifts trade 2 entry to 10:00 JST to avoid overlapping unleveraged positions.",
    },
    {
        "key": "stop_03",
        "label": "Tighter stop loss at 0.3%",
        "detail": "Replaces the default stop loss % for this comparison only.",
    },
]


def run_variant_comparison(
    dataset: Dataset,
    settings: dict[str, float],
    options: dict[str, bool],
    holidays_path: Path | None = None,
) -> dict:
    """Run default strategy and selected variant side-by-side without changing defaults."""
    hpath = holidays_path or HOLIDAYS_PATH

    baseline = run_backtest(
        dataset=dataset,
        settings=settings,
        holidays_path=hpath,
        include_analysis=False,
        include_breakeven=False,
        include_baselines=False,
    )

    filter_prior_up = bool(options.get("filter_prior_up", False))
    skip_t2_if_t1_stopped = bool(options.get("skip_t2_if_t1_stopped", False))
    t1_exit_1000 = bool(options.get("t1_exit_1000", False))
    stop_03 = bool(options.get("stop_03", False))

    t1_exit_hm = (10, 0) if t1_exit_1000 else T1_EXIT_HM
    t2_entry_hm = (10, 0) if t1_exit_1000 else T2_ENTRY_HM
    stop_pct = 0.3 if stop_03 else None

    variant = run_backtest(
        dataset=dataset,
        settings=settings,
        holidays_path=hpath,
        t1_exit_hm=t1_exit_hm,
        t2_entry_hm=t2_entry_hm,
        stop_loss_pct=stop_pct,
        filter_prior_up=filter_prior_up,
        skip_t2_if_t1_stopped=skip_t2_if_t1_stopped,
        include_analysis=False,
        include_breakeven=False,
        include_baselines=False,
    )

    active_labels = [
        v["label"] for v in AVAILABLE_VARIANTS if options.get(v["key"], False)
    ]

    return {
        "banner": "Variant, not a discovery — default strategy rules remain unchanged.",
        "is_synthetic": dataset.is_synthetic,
        "trust": "provisional" if dataset.is_synthetic else "validated",
        "dataset_label": dataset.label,
        "available_variants": AVAILABLE_VARIANTS,
        "active_options": {
            "filter_prior_up": filter_prior_up,
            "skip_t2_if_t1_stopped": skip_t2_if_t1_stopped,
            "t1_exit_1000": t1_exit_1000,
            "stop_03": stop_03,
        },
        "active_labels": active_labels,
        "original": {
            "summary": baseline["summary"],
            "equity_curve": baseline["summary"]["equity_curve"],
        },
        "variant": {
            "summary": variant["summary"],
            "equity_curve": variant["summary"]["equity_curve"],
        },
        "delta": {
            "net_pl_diff": variant["summary"]["total_net_pl"] - baseline["summary"]["total_net_pl"],
            "return_pct_diff": variant["summary"]["total_return_pct"] - baseline["summary"]["total_return_pct"],
            "closed_trades_diff": variant["summary"]["closed_trades"] - baseline["summary"]["closed_trades"],
            "max_dd_pct_diff": variant["summary"]["max_drawdown_pct"] - baseline["summary"]["max_drawdown_pct"],
        },
    }
