"""Combined performance analysis (section 8).

Compares the historical backtest, today's live simulation and all completed
live sessions, and answers the six questions directly:

  1. Did USD/JPY rise between 09:30 and 09:55?
  2. Did USD/JPY fall between 09:55 and 10:30?
  3. How often did both expectations occur?
  4. How often did only one occur?
  5. How often did neither occur?
  6. Was the strategy still profitable after estimated costs?

Directional correctness is reported separately from profitability on purpose:
being right about direction and making money after costs are different things.
"""
from __future__ import annotations

from typing import Any

from . import calendar_utils as cal
from . import stats as stats_mod


def _trade_prices(trade: dict[str, Any]) -> tuple[float | None, float | None]:
    entry = trade.get("entry_mid")
    exit_ = trade.get("exit_mid")
    return (float(entry) if entry is not None else None,
            float(exit_) if exit_ is not None else None)


def session_stats(sessions: list[dict[str, Any]]) -> dict[str, Any]:
    completed = [s for s in sessions if s.get("state") == "SESSION_COMPLETED"]
    skipped = [s for s in sessions if s.get("state") == "SESSION_SKIPPED"]
    t1_measured = t1_rose = t2_measured = t2_fell = 0
    both = only_first = only_second = neither = 0
    gross = costs = net = 0.0
    profitable = losing = 0
    stopped = 0
    trades_taken = 0

    for s in completed:
        trades = s.get("trades") or []
        up1 = down2 = None
        for trade in trades:
            entry, exit_ = _trade_prices(trade)
            if entry is None or exit_ is None:
                continue
            trades_taken += 1
            if trade.get("status") == "stopped":
                stopped += 1
            if trade.get("label") == "T1":
                t1_measured += 1
                up1 = exit_ > entry
                if up1:
                    t1_rose += 1
            elif trade.get("label") == "T2":
                t2_measured += 1
                down2 = exit_ < entry
                if down2:
                    t2_fell += 1
        if up1 is not None and down2 is not None:
            if up1 and down2:
                both += 1
            elif up1 or down2:
                only_first += 1 if up1 else 0
                only_second += 1 if down2 and not up1 else 0
            else:
                neither += 1
        gross += float(s.get("gross_pl") or 0.0)
        costs += float(s.get("costs") or 0.0)
        session_net = float(s.get("net_pl") or 0.0)
        net += session_net
        if session_net > 0:
            profitable += 1
        elif session_net < 0:
            losing += 1

    measured_sessions = both + only_first + only_second + neither
    return {
        "sessions_completed": len(completed),
        "sessions_skipped": len(skipped),
        "trades_taken": trades_taken,
        "stopped_out": stopped,
        "t1_measured": t1_measured,
        "t1_rose": t1_rose,
        "t1_rose_pct": (t1_rose / t1_measured * 100.0) if t1_measured else None,
        "t2_measured": t2_measured,
        "t2_fell": t2_fell,
        "t2_fell_pct": (t2_fell / t2_measured * 100.0) if t2_measured else None,
        "both": both,
        "only_first": only_first,
        "only_second": only_second,
        "neither": neither,
        "measured_sessions": measured_sessions,
        "both_pct": (both / measured_sessions * 100.0) if measured_sessions else None,
        "neither_pct": (neither / measured_sessions * 100.0) if measured_sessions else None,
        "gross_pl": gross,
        "costs": costs,
        "net_pl": net,
        "profitable_sessions": profitable,
        "losing_sessions": losing,
        "avg_cost_per_session": (costs / len(completed)) if completed else None,
        "profitable_after_costs": net > 0 if completed else None,
        "directionally_correct_but_unprofitable": (
            (both > 0) and net <= 0 and len(completed) > 0
        ),
        "day_word": "sessions",
        "trade_word": "sessions",
        "count_word": "session(s)",
    }


def _verdict(stats: dict[str, Any], source: str) -> list[str]:
    lines: list[str] = []
    if not stats["sessions_completed"]:
        return [f"{source}: no completed sessions yet, so nothing can be concluded."]
    if stats["t1_measured"]:
        lines.append(
            f"{source}: USD/JPY rose between 09:30 and 09:55 in {stats['t1_rose']} of "
            f"{stats['t1_measured']} measured first trades ({stats['t1_rose_pct']:.0f}%)."
        )
    if stats["t2_measured"]:
        lines.append(
            f"{source}: USD/JPY fell between 09:55 and 10:30 in {stats['t2_fell']} of "
            f"{stats['t2_measured']} measured second trades ({stats['t2_fell_pct']:.0f}%)."
        )
    day_word = stats.get("day_word", "sessions")
    trade_word = stats.get("trade_word", "sessions")
    lines.append(
        f"{source}: both movements in {stats['both']} {day_word}, only one in "
        f"{stats['only_first'] + stats['only_second']}, neither in {stats['neither']}."
    )
    lines.append(
        f"{source}: net after estimated costs {stats['net_pl']:+.4f} USD "
        f"(gross {stats['gross_pl']:+.4f}, costs {stats['costs']:.4f}); "
        f"{stats['profitable_sessions']} profitable vs {stats['losing_sessions']} losing {trade_word}."
    )
    if stats["directionally_correct_but_unprofitable"]:
        lines.append(
            f"{source}: direction was sometimes right while the account still lost money - costs matter."
        )
    if stats["sessions_completed"] < 20:
        lines.append(
            f"{source}: only {stats['sessions_completed']} {stats.get('count_word', 'session(s)')}"
            " - far too few to judge repeatability."
        )
    return lines


def build_analysis(live_sessions: list[dict[str, Any]],
                   replay_sessions: list[dict[str, Any]],
                   backtest: dict[str, Any] | None,
                   today: str | None = None) -> dict[str, Any]:
    today = today or cal.tokyo_now().date().isoformat()
    live_stats = session_stats(live_sessions)
    replay_stats = session_stats(replay_sessions)
    today_sessions = [s for s in live_sessions if s.get("tokyo_date") == today]
    today_stats = session_stats(today_sessions)

    bt_stats = None
    if backtest:
        d = backtest.get("directional", {})
        s = backtest.get("summary", {})
        measured = d.get("settlement_days_measured", 0)
        bt_stats = {
            "sessions_completed": s.get("sessions_traded", 0),
            "t1_measured": measured,
            "t1_rose": d.get("rose_0930_0955", 0),
            "t1_rose_pct": (d.get("rose_0930_0955", 0) / measured * 100.0) if measured else None,
            "t2_measured": measured,
            "t2_fell": d.get("fell_0955_1030", 0),
            "t2_fell_pct": (d.get("fell_0955_1030", 0) / measured * 100.0) if measured else None,
            "both": d.get("both", 0),
            "only_first": d.get("only_first", 0),
            "only_second": d.get("only_second", 0),
            "neither": d.get("neither", 0),
            "measured_sessions": measured,
            "both_pct": d.get("both_pct"),
            "neither_pct": d.get("neither_pct"),
            "gross_pl": s.get("gross_pl", 0.0),
            "costs": s.get("total_costs", 0.0),
            "net_pl": s.get("total_net_pl", 0.0),
            "profitable_sessions": s.get("winning_trades", 0),
            "losing_sessions": s.get("losing_trades", 0),
            "avg_cost_per_session": None,
            "profitable_after_costs": (s.get("total_net_pl", 0) > 0),
            "directionally_correct_but_unprofitable": (
                d.get("both", 0) > 0 and s.get("total_net_pl", 0) <= 0
            ),
            "day_word": "settlement days",
            "trade_word": "trades",
            "count_word": "sessions",
            "label": backtest.get("label"),
            "period": backtest.get("period"),
            "dataset": backtest.get("dataset", {}),
        }

    questions = [
        {
            "q": "1. Did USD/JPY rise between 09:30 and 09:55?",
            "live": f"{live_stats['t1_rose']} of {live_stats['t1_measured']} measured sessions",
            "backtest": (f"{bt_stats['t1_rose']} of {bt_stats['t1_measured']} settlement days"
                         if bt_stats else "run a backtest"),
        },
        {
            "q": "2. Did USD/JPY fall between 09:55 and 10:30?",
            "live": f"{live_stats['t2_fell']} of {live_stats['t2_measured']} measured sessions",
            "backtest": (f"{bt_stats['t2_fell']} of {bt_stats['t2_measured']} settlement days"
                         if bt_stats else "run a backtest"),
        },
        {
            "q": "3. How often did both expectations occur?",
            "live": f"{live_stats['both']} sessions",
            "backtest": f"{bt_stats['both']} settlement days" if bt_stats else "run a backtest",
        },
        {
            "q": "4. How often did only one occur?",
            "live": f"{live_stats['only_first'] + live_stats['only_second']} sessions",
            "backtest": (f"{bt_stats['only_first'] + bt_stats['only_second']} settlement days"
                         if bt_stats else "run a backtest"),
        },
        {
            "q": "5. How often did neither occur?",
            "live": f"{live_stats['neither']} sessions",
            "backtest": f"{bt_stats['neither']} settlement days" if bt_stats else "run a backtest",
        },
        {
            "q": "6. Was the strategy profitable after estimated costs?",
            "live": (f"no - {live_stats['net_pl']:+.4f} USD" if live_stats["sessions_completed"]
                     and live_stats["net_pl"] <= 0 else
                     (f"yes - {live_stats['net_pl']:+.4f} USD" if live_stats["sessions_completed"]
                      else "no completed sessions")),
            "backtest": (("yes - " if bt_stats["net_pl"] > 0 else "no - ")
                         + f"{bt_stats['net_pl']:+.4f} USD") if bt_stats else "run a backtest",
        },
    ]

    live_nets = _trade_nets_from_sessions(live_sessions)
    replay_nets = _trade_nets_from_sessions(replay_sessions)
    bt_nets = _trade_nets_from_backtest(backtest) if backtest else []

    confidence = {
        "live": stats_mod.build_confidence(live_stats["both"], live_stats["measured_sessions"],
                                            live_nets, "sessions", "trades"),
        "replay": stats_mod.build_confidence(replay_stats["both"], replay_stats["measured_sessions"],
                                              replay_nets, "sessions", "trades"),
        "backtest": (stats_mod.build_confidence(bt_stats["both"], bt_stats["measured_sessions"],
                                                 bt_nets, "settlement days", "trades")
                     if bt_stats else None),
        "note": ("Computed only from the stored sessions and the latest backtest run. "
                 "A range of uncertainty is not a forecast."),
    }

    return {
        "today_date": today,
        "live": live_stats,
        "today": today_stats,
        "replay": replay_stats,
        "backtest": bt_stats,
        "confidence": confidence,
        "questions": questions,
        "verdicts": (_verdict(live_stats, "Live simulation")
                     + (_verdict(bt_stats, f"Backtest ({bt_stats['label']})") if bt_stats else [])
                     + (_verdict(replay_stats, "Replay sandbox") if replay_stats["sessions_completed"] else [])),
        "caveats": [
            "Directional hits are counted from observed prices; a stopped-out trade still counts as "
            "whatever direction the price moved before the stop was hit.",
            "Live and backtest results are kept separate. Neither proves the strategy works; "
            "many sessions are needed before any conclusion is reasonable.",
        ],
    }


def _trade_nets_from_sessions(sessions: list[dict[str, Any]]) -> list[float]:
    nets: list[float] = []
    for s in sessions:
        if s.get("state") != "SESSION_COMPLETED":
            continue
        for t in s.get("trades") or []:
            if t.get("net_pl") is not None:
                nets.append(float(t["net_pl"]))
    return nets


def _trade_nets_from_backtest(backtest: dict[str, Any]) -> list[float]:
    nets: list[float] = []
    for s in backtest.get("sessions") or []:
        for t in s.get("trades") or []:
            if t.get("net_pl") is not None:
                nets.append(float(t["net_pl"]))
    return nets
