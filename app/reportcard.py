"""One-page report card (feature 10): a print-ready HTML page.

No external assets, no fonts, no scripts except the print button. Works
offline; Save as PDF through the browser's print dialog.
"""
from __future__ import annotations

from datetime import datetime, timezone
from html import escape
from typing import Any

from .config import APP_NAME, APP_VERSION, BUILD_STAMP

_CSS = """
@page { size: A4; margin: 14mm 14mm 12mm 14mm; }
* { box-sizing: border-box; }
html, body { margin: 0; background: #f3f1ec; color: #14171c;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; }
.sheet { width: 190mm; min-height: 267mm; margin: 18px auto; background: #fff; padding: 16mm 14mm;
  box-shadow: 0 2px 18px rgba(0,0,0,.12); position: relative; }
.kicker { font-size: 10.5px; letter-spacing: .12em; text-transform: uppercase; color: #6b6f78; }
h1 { font-size: 26px; margin: 4px 0 2px; letter-spacing: -.02em; }
.sub { color: #5b616b; font-size: 12.5px; margin: 0 0 14px; }
.rule { height: 3px; background: #c8322c; width: 64px; margin: 10px 0 16px; }
.row { display: flex; gap: 10px; flex-wrap: wrap; }
.cell { flex: 1 1 0; min-width: 90px; border: 1px solid #d9d5cc; padding: 8px 10px; }
.cell .k { font-size: 10px; text-transform: uppercase; letter-spacing: .08em; color: #6b6f78; }
.cell .v { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 19px; margin-top: 2px; }
table { width: 100%; border-collapse: collapse; margin-top: 12px; font-size: 12px; }
th { text-align: left; font-size: 10px; text-transform: uppercase; letter-spacing: .08em; color: #6b6f78;
  border-bottom: 1.5px solid #14171c; padding: 5px 6px; }
td { padding: 6px 6px; border-bottom: 1px solid #e2ded6; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
td:first-child, th:first-child { font-family: inherit; }
.up { color: #157347; } .down { color: #b3261e; }
.verdict { border-left: 4px solid #c8322c; padding: 10px 12px; background: #faf7f2; margin-top: 14px; font-size: 13px; }
.verdict strong { display: block; font-size: 11px; text-transform: uppercase; letter-spacing: .08em; color: #6b6f78; margin-bottom: 3px; }
.one { margin-top: 14px; font-size: 11.5px; color: #5b616b; }
.foot { position: absolute; left: 14mm; right: 14mm; bottom: 9mm; display: flex; justify-content: space-between;
  font-size: 9.5px; color: #8a8f98; border-top: 1px solid #e2ded6; padding-top: 6px; }
.bar { position: sticky; top: 0; background: #14171c; color: #fff; padding: 9px 14px; display: flex; gap: 12px;
  align-items: center; font-size: 12.5px; }
.bar button { font: inherit; padding: 7px 14px; border-radius: 6px; border: 0; background: #c8322c; color: #fff; cursor: pointer; }
.bar a { color: #c9d2e0; }
@media print { html, body { background: #fff; } .sheet { box-shadow: none; margin: 0; width: auto; min-height: 0;
  padding: 0; } .bar { display: none; } .foot { position: static; margin-top: 18px; } }
"""


def _n(v: Any, digits: int = 3) -> str:
    try:
        return f"{float(v):,.{digits}f}"
    except (TypeError, ValueError):
        return "n/a"


def _money(v: Any, digits: int = 4) -> str:
    try:
        x = float(v)
        return f"{x:+,.{digits}f}"
    except (TypeError, ValueError):
        return "n/a"


def _cls(v: Any) -> str:
    try:
        return "up" if float(v) > 0 else ("down" if float(v) < 0 else "")
    except (TypeError, ValueError):
        return ""


def _page(title: str, body: str) -> str:
    return (
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>{escape(title)}</title><style>{_CSS}</style></head><body>"
        "<div class='bar'><button onclick='window.print()'>Save as PDF (print)</button>"
        "<a href='/'>Back to the dashboard</a></div>"
        f"<div class='sheet'>{body}"
        f"<div class='foot'><span>{escape(APP_NAME)} {escape(APP_VERSION)} - {escape(BUILD_STAMP)}</span>"
        f"<span>Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} - educational simulation, not advice</span></div>"
        "</div></body></html>"
    )


def build_session_card(session: dict[str, Any]) -> str:
    trades = session.get("trades") or []
    t1 = trades[0] if len(trades) > 0 else {}
    t2 = trades[1] if len(trades) > 1 else {}
    report = session.get("report") or {}
    date = session.get("tokyo_date", "")
    state = session.get("state", "")
    settlement = "settlement date" if session.get("settlement") else "not a settlement date"

    def price_cell(label: str, t: dict[str, Any], which: str) -> str:
        return (f"<div class='cell'><div class='k'>{escape(label)}</div>"
                f"<div class='v'>{_n(t.get(which))}</div></div>")

    def trade_row(t: dict[str, Any]) -> str:
        if not t:
            return ""
        return (
            "<tr>"
            f"<td>{escape(str(t.get('label', '')))} {escape(str(t.get('direction', '')))}</td>"
            f"<td>{escape(str(t.get('status', '')))}</td>"
            f"<td>{_n(t.get('entry_mid'))}</td>"
            f"<td>{_n(t.get('exit_mid'))}</td>"
            f"<td class='{_cls(t.get('gross_pl'))}'>{_money(t.get('gross_pl'))}</td>"
            f"<td>{_money(t.get('spread_cost'))}</td>"
            f"<td>{_money(t.get('slippage_cost'))}</td>"
            f"<td>{_money(t.get('commission'))}</td>"
            f"<td class='{_cls(t.get('net_pl'))}'>{_money(t.get('net_pl'))}</td>"
            "</tr>"
        )

    m1 = report.get("movement_1_occurred")
    m2 = report.get("movement_2_occurred")

    def yn(v: Any) -> str:
        if v is None:
            return "could not be measured"
        return "yes" if v else "no"

    body = (
        f"<div class='kicker'>Session report card</div>"
        f"<h1>{escape(date)} &middot; Tokyo fixing session</h1>"
        f"<p class='sub'>{escape(str(session.get('mode', 'live')))} book &middot; {escape(settlement)} &middot; "
        f"state: {escape(str(state))}</p>"
        "<div class='rule'></div>"
        "<div class='row'>"
        + price_cell("T1 entry 09:30 (buy)", t1, "entry_mid")
        + price_cell("T1 exit 09:55 (sell)", t1, "exit_mid")
        + price_cell("T2 entry 09:55 (short)", t2, "entry_mid")
        + price_cell("T2 exit 10:30 (cover)", t2, "exit_mid")
        + "</div>"
        "<table><thead><tr><th>Trade</th><th>Status</th><th>Entry</th><th>Exit</th><th>Gross</th>"
        "<th>Spread</th><th>Slippage</th><th>Commission</th><th>Net</th></tr></thead><tbody>"
        + trade_row(t1) + trade_row(t2)
        + "</tbody></table>"
        "<div class='row' style='margin-top:12px'>"
        f"<div class='cell'><div class='k'>Balance before</div><div class='v'>{_n(session.get('balance_before'), 2)}</div></div>"
        f"<div class='cell'><div class='k'>Total costs</div><div class='v'>{_n(session.get('costs'), 4)}</div></div>"
        f"<div class='cell'><div class='k'>Net P/L (USD)</div><div class='v {_cls(session.get('net_pl'))}'>{_money(session.get('net_pl'))}</div></div>"
        f"<div class='cell'><div class='k'>Balance after</div><div class='v'>{_n(session.get('balance_after'), 2)}</div></div>"
        "</div>"
        "<table><thead><tr><th>Expected movement</th><th>Observed</th></tr></thead><tbody>"
        f"<tr><td>USD/JPY rose 09:30 to 09:55</td><td>{yn(m1)}</td></tr>"
        f"<tr><td>USD/JPY fell 09:55 to 10:30</td><td>{yn(m2)}</td></tr>"
        "</tbody></table>"
        f"<div class='verdict'><strong>Verdict for this session</strong>"
        f"{escape(str(report.get('hypothesis', 'no verdict recorded')))}</div>"
        "<p class='one'>One session proves nothing: a single outcome, good or bad, says nothing about "
        "whether the pattern repeats. This is an educational simulation with no brokerage connection "
        "and no real money.</p>"
    )
    if session.get("warnings"):
        body += ("<p class='one'><strong>Data-quality notes:</strong> "
                 + escape(" ".join(session["warnings"])) + "</p>")
    return _page(f"Report card - {date}", body)


def build_analysis_card(analysis: dict[str, Any], sessions: list[dict[str, Any]],
                        backtest: dict[str, Any] | None) -> str:
    live = analysis.get("live", {})
    bt = analysis.get("backtest") or {}
    rows = ""
    for s in sessions[:30]:
        rows += (
            "<tr>"
            f"<td>{escape(str(s.get('tokyo_date', '')))}</td>"
            f"<td>{escape(str(s.get('mode', '')))}</td>"
            f"<td>{_n(s.get('balance_before'), 2)}</td>"
            f"<td class='{_cls(s.get('net_pl'))}'>{_money(s.get('net_pl'))}</td>"
            f"<td>{_n(s.get('balance_after'), 2)}</td>"
            "</tr>"
        )
    if not rows:
        rows = "<tr><td colspan='5'>No completed sessions stored.</td></tr>"

    body = (
        "<div class='kicker'>Analysis report card</div>"
        f"<h1>Did the Tokyo fixing strategy work?</h1>"
        f"<p class='sub'>As of {escape(str(analysis.get('today_date', '')))} &middot; "
        f"{live.get('sessions_completed', 0)} completed live session(s) &middot; "
        f"{live.get('trades_taken', 0)} trades</p>"
        "<div class='rule'></div>"
        "<div class='row'>"
        f"<div class='cell'><div class='k'>Net after costs (live)</div><div class='v {_cls(live.get('net_pl'))}'>{_money(live.get('net_pl'))}</div></div>"
        f"<div class='cell'><div class='k'>Sessions</div><div class='v'>{live.get('sessions_completed', 0)}</div></div>"
        f"<div class='cell'><div class='k'>Both movements</div><div class='v'>{live.get('both', 0)} of {live.get('measured_sessions', 0)}</div></div>"
        f"<div class='cell'><div class='k'>Costs paid</div><div class='v'>{_n(live.get('costs'), 4)}</div></div>"
        "</div>"
        "<table><thead><tr><th>Question</th><th>Live simulation</th><th>Backtest</th></tr></thead><tbody>"
        + "".join(
            f"<tr><td>{escape(str(q.get('q', '')))}</td><td>{escape(str(q.get('live', '')))}</td>"
            f"<td>{escape(str(q.get('backtest', '')))}</td></tr>"
            for q in analysis.get("questions", [])
        )
        + "</tbody></table>"
        + ("<div class='verdict'><strong>Verdict</strong>"
           + "".join(escape(v) + "<br>" for v in analysis.get("verdicts", []))
           + "</div>")
        + (f"<p class='one'>Backtest label: {escape(str(bt.get('label', '')))}"
           f" &middot; net {_money(bt.get('net_pl'))} USD &middot; period "
           f"{escape(str((bt.get('period') or {}).get('from', '')))} to "
           f"{escape(str((bt.get('period') or {}).get('to', '')))}.</p>" if bt else "")
        + "<table><thead><tr><th>Date</th><th>Book</th><th>Balance before</th><th>Net</th><th>Balance after</th></tr></thead>"
          "<tbody>" + rows + "</tbody></table>"
        + "<p class='one'>One session proves nothing. A range of uncertainty is not a forecast. "
          "This is an educational simulation with no brokerage connection and no real money.</p>"
    )
    return _page("Report card - analysis", body)
