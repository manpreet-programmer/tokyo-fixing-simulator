"""Plain-English session summaries, 'why' sentences, and print-ready report card HTML."""

from __future__ import annotations

import html
from datetime import datetime

from app.config import IST, JST, UTC


def _fmt_usd(amount: float, signed: bool = False) -> str:
    sign = ""
    val = abs(amount)
    if signed:
        if amount > 0.0005:
            sign = "+"
        elif amount < -0.0005:
            sign = "−"
    elif amount < -0.0005:
        sign = "−"
    return f"{sign}${val:,.2f} USD"


def _fmt_inr(amount_usd: float, rate: float) -> str:
    inr = abs(amount_usd) * rate
    sign = "−" if amount_usd < -0.0005 else ""
    return f"≈ {sign}₹{inr:,.0f}"


def _fmt_change_short(amount: float, pct: float | None = None) -> str:
    if amount > 0.0005:
        arrow = "▲ "
        sign = "+"
    elif amount < -0.0005:
        arrow = "▼ "
        sign = "−"
    else:
        arrow = "— "
        sign = ""
    pct_str = ""
    if pct is not None:
        ps = "+" if pct > 0.005 else ("−" if pct < -0.005 else "")
        pct_str = f" ({ps}{abs(pct):.2f}%)"
    return f"{arrow}{sign}${abs(amount):,.2f}{pct_str}"


def build_trade_why(trade: dict) -> str:
    """One plain sentence explaining a single trade outcome."""
    label = trade.get("label") or ("Trade 1" if trade.get("id") == 1 else "Trade 2")
    side_word = "long" if trade.get("side") == "LONG" else "short"
    t_entry = trade.get("scheduled_entry_jst", "09:30" if trade.get("id") == 1 else "09:55")
    t_exit = trade.get("scheduled_exit_jst", "09:55" if trade.get("id") == 1 else "10:30")
    status = trade.get("status", "PENDING")

    if status == "PENDING":
        return f"{label}: waiting for {t_entry} JST to enter {side_word}."
    if status == "OPEN":
        up = trade.get("unrealised")
        if up and up.get("pips_mid") is not None:
            pips = float(up["pips_mid"])
            move = "rose" if (pips if trade["side"] == "LONG" else -pips) >= 0 else "fell"
            return (
                f"{label} (open): unrealised {_fmt_usd(float(up['net_pl']), signed=True)}. "
                f"USD/JPY {move} {abs(pips):.1f} pips since entry while you are {side_word}."
            )
        return f"{label} (open): entered {side_word} at USD/JPY {float(trade['entry_fill']):.3f}; awaiting fresh quote."
    if status == "MISSED":
        reason = trade.get("reason") or "no usable quote arrived within 120 s"
        return f"{label}: missed — not back-filled. Reason: {reason}"
    if status == "INTERRUPTED":
        reason = trade.get("reason") or "app was offline when the Tokyo date rolled over"
        return f"{label}: interrupted with no fabricated exit price. Reason: {reason}"

    net = float(trade.get("net_pl", 0.0))
    entry_mid = float(trade.get("entry_mid", 0.0))
    exit_mid = float(trade.get("exit_mid", 0.0))
    raw_pips = (exit_mid - entry_mid) / 0.01
    if raw_pips > 0.05:
        verb = "rose"
    elif raw_pips < -0.05:
        verb = "fell"
    else:
        verb = "was flat"

    move_text = (
        f"USD/JPY {verb} {abs(raw_pips):.1f} pips"
        if verb != "was flat"
        else "USD/JPY stayed nearly flat (0.0 pips)"
    )
    exit_reason = trade.get("exit_reason", "TIME_EXIT")
    if exit_reason in ("STOP_LOSS", "STOP_GAP"):
        extra = (
            " Stop loss triggered on a gap candle open."
            if exit_reason == "STOP_GAP"
            else " Stop loss triggered before the scheduled exit."
        )
        if trade.get("stop_fill_note"):
            extra += f" {trade['stop_fill_note']}"
    elif exit_reason == "LATE_EXIT":
        extra = " Closed late at the first observed fresh price after the scheduled exit."
    else:
        extra = ""

    return (
        f"{label}: {_fmt_usd(net, signed=True)}. "
        f"{move_text} between {t_entry} and {t_exit} JST while you were {side_word}.{extra}"
    )


def build_session_report(session: dict) -> dict:
    """Build plain-English session verdict that never overclaims one session."""
    state = session.get("state", "")
    trades = session.get("trades", [])
    t1 = trades[0] if len(trades) > 0 else None
    t2 = trades[1] if len(trades) > 1 else None

    trade_sentences = [build_trade_why(t) for t in trades]

    if state == "SESSION_SKIPPED":
        reason = session.get("skip_reason") or "No usable USD/JPY prices for this session."
        return {
            "verdict_code": "skipped",
            "verdict_label": "Skipped — not scored",
            "summary": f"Session {session.get('tokyo_date')} was skipped: {reason} It is excluded from win rate and return averages.",
            "trade_sentences": trade_sentences,
            "disclaimer": "One session is not evidence.",
        }

    net_pl = float(session.get("net_pl", 0.0))
    closed = [t for t in trades if t.get("status") == "CLOSED"]
    if not closed:
        return {
            "verdict_code": "incomplete",
            "verdict_label": "No closed trades",
            "summary": "No trades completed in this session yet.",
            "trade_sentences": trade_sentences,
            "disclaimer": "One session is not evidence.",
        }

    # Check directional hypothesis support separately from profitability
    h1_ok = None
    h2_ok = None
    if t1 and t1.get("status") == "CLOSED":
        h1_ok = float(t1["exit_mid"]) > float(t1["entry_mid"])
    if t2 and t2.get("status") == "CLOSED":
        h2_ok = float(t2["exit_mid"]) < float(t2["entry_mid"])

    if h1_ok is True and h2_ok is True:
        dir_phrase = "Both hypotheses (up 09:30→09:55 and fade 09:55→10:30) were supported for this session"
    elif h1_ok is True and h2_ok is False:
        dir_phrase = "Only hypothesis 1 (up 09:30→09:55) was supported for this session"
    elif h1_ok is False and h2_ok is True:
        dir_phrase = "Only hypothesis 2 (fade 09:55→10:30) was supported for this session"
    elif h1_ok is True and h2_ok is None:
        dir_phrase = "Hypothesis 1 (up 09:30→09:55) was supported for this session; trade 2 did not run"
    elif h1_ok is None and h2_ok is True:
        dir_phrase = "Hypothesis 2 (fade 09:55→10:30) was supported for this session; trade 1 did not run"
    else:
        dir_phrase = "The Tokyo fixing pattern was not supported for this session"

    if net_pl > 0.0005:
        pl_phrase = f"and the session made {_fmt_usd(net_pl, signed=True)} after costs"
        verdict_code = "positive"
        verdict_label = "Supported for this session" if (h1_ok or h2_ok) else "Profitable despite mixed move"
    elif net_pl < -0.0005:
        pl_phrase = f"and the session lost {_fmt_usd(net_pl, signed=True)} after costs"
        verdict_code = "negative"
        verdict_label = "Not supported for this session" if not (h1_ok and h2_ok) else "Direction right, still lost after costs"
    else:
        pl_phrase = "and the session finished flat ($0.00 USD) after costs"
        verdict_code = "flat"
        verdict_label = "Flat for this session"

    return {
        "verdict_code": verdict_code,
        "verdict_label": verdict_label,
        "summary": f"{dir_phrase} {pl_phrase}. One session is not evidence.",
        "h1_supported": h1_ok,
        "h2_supported": h2_ok,
        "trade_sentences": trade_sentences,
        "disclaimer": "One session is not evidence.",
    }


def _fmt_ts_pair(iso_ts: str | None) -> str:
    if not iso_ts:
        return "—"
    try:
        dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).astimezone(UTC)
        return (
            f"{dt.astimezone(JST).strftime('%H:%M:%S')} JST / "
            f"{dt.astimezone(IST).strftime('%H:%M:%S')} IST / "
            f"{dt.astimezone(UTC).strftime('%H:%M:%S')} UTC"
        )
    except ValueError:
        return html.escape(iso_ts)


def render_report_card_html(
    session: dict,
    settings: dict[str, float],
    note_text: str = "",
) -> str:
    """Render a standalone, print-ready one-page HTML report card."""
    inr_rate = float(settings.get("usd_inr_rate", 84.0))
    tokyo_date = html.escape(str(session.get("tokyo_date", "")))
    mode = str(session.get("mode", "live"))
    is_synth = bool(session.get("is_synthetic", False)) or mode in ("replay",)
    trust_label = "provisional (synthetic / replay)" if is_synth else (
        "blocked (no data)" if session.get("state") == "SESSION_SKIPPED" else "validated (recorded quote data)"
    )
    if mode == "backtest" and not session.get("is_synthetic", False):
        trust_label = "validated (uploaded CSV history)"
    elif mode == "backtest" and session.get("is_synthetic", False):
        trust_label = "provisional (synthetic sample CSV)"

    report = session.get("report") or build_session_report(session)
    bal_before = float(session.get("balance_before", settings["starting_balance"]))
    bal_after = float(session.get("balance_after", bal_before))
    gross_pl = float(session.get("gross_pl", 0.0))
    costs = float(session.get("costs", 0.0))
    net_pl = float(session.get("net_pl", 0.0))
    ret_pct = (net_pl / bal_before * 100.0) if bal_before > 0 else 0.0

    trades = session.get("trades", [])
    t1 = trades[0] if len(trades) > 0 else {}
    t2 = trades[1] if len(trades) > 1 else {}

    def p_or_dash(val: float | None) -> str:
        return f"USD/JPY {float(val):.3f}" if val is not None else "No quote"

    four_prices = [
        ("09:30 JST (Trade 1 buy mid)", p_or_dash(t1.get("entry_mid")), _fmt_ts_pair(t1.get("entry_quote_ts") or t1.get("entry_ts"))),
        ("09:55 JST (Trade 1 sell mid)", p_or_dash(t1.get("exit_mid")), _fmt_ts_pair(t1.get("exit_quote_ts") or t1.get("exit_ts"))),
        ("09:55 JST (Trade 2 short mid)", p_or_dash(t2.get("entry_mid")), _fmt_ts_pair(t2.get("entry_quote_ts") or t2.get("entry_ts"))),
        ("10:30 JST (Trade 2 cover mid)", p_or_dash(t2.get("exit_mid")), _fmt_ts_pair(t2.get("exit_quote_ts") or t2.get("exit_ts"))),
    ]

    trade_rows_html = ""
    for t in trades:
        status = html.escape(str(t.get("status", "")))
        side_label = "BUY (long)" if t.get("side") == "LONG" else "SHORT"
        why = html.escape(build_trade_why(t))
        if t.get("status") == "CLOSED":
            dc = t.get("display_cents") or {}
            gross_s = dc.get("gross", f"{float(t.get('gross_pl', 0)):.2f}")
            spread_s = dc.get("spread", f"{float(t.get('spread_cost', 0)):.2f}")
            slip_s = dc.get("slippage", f"{float(t.get('slippage_cost', 0)):.2f}")
            comm_s = dc.get("commission", f"{float(t.get('commission', 0)):.2f}")
            net_s = dc.get("net", f"{float(t.get('net_pl', 0)):.2f}")
            def _fmt_c(s: str, signed: bool = False) -> str:
                val = float(s)
                if signed and val > 0.0001:
                    return f"+${val:.2f}"
                if val < -0.0001:
                    return f"−${abs(val):.2f}"
                return f"${abs(val):.2f}"

            cost_line = (
                f"Gross {_fmt_c(gross_s, signed=True)} USD − Spread {_fmt_c(spread_s)} "
                f"− Slippage {_fmt_c(slip_s)} − Commission {_fmt_c(comm_s)} "
                f"= Net {_fmt_c(net_s, signed=True)} USD"
            )
            ef = f"USD/JPY {float(t['entry_fill']):.3f}"
            xf = f"USD/JPY {float(t['exit_fill']):.3f}"
            stop_s = f"USD/JPY {float(t['stop_price']):.3f}" if t.get("stop_price") else "—"
            pips_s = f"{'+' if float(t.get('pips_mid', 0)) >= 0 else '−'}{abs(float(t.get('pips_mid', 0))):.1f} pips"
            net_cell = html.escape(_fmt_change_short(float(t["net_pl"]), float(t.get("return_pct", 0))))
        else:
            cost_line = html.escape(str(t.get("reason") or "Not executed"))
            ef = xf = stop_s = pips_s = "—"
            net_cell = "—"

        trade_rows_html += f"""
        <div class="trade-block">
          <div class="trade-head">
            <strong>{html.escape(str(t.get('label', 'Trade')))} — {side_label}</strong>
            <span class="badge">{status}</span>
          </div>
          <div class="trade-grid">
            <div><span>Entry fill</span><strong class="mono">{ef}</strong></div>
            <div><span>Exit fill</span><strong class="mono">{xf}</strong></div>
            <div><span>Stop level</span><strong class="mono">{stop_s}</strong></div>
            <div><span>Mid move</span><strong class="mono">{pips_s}</strong></div>
            <div><span>Net P/L</span><strong class="mono">{net_cell}</strong></div>
          </div>
          <p class="why">{why}</p>
          <p class="cost-line mono">{cost_line}</p>
        </div>
        """

    price_rows_html = "".join(
        f"<tr><td>{html.escape(lbl)}</td><td class='mono'>{html.escape(val)}</td><td class='muted mono'>{ts}</td></tr>"
        for lbl, val, ts in four_prices
    )

    warnings_html = ""
    if session.get("warnings"):
        items = "".join(f"<li>{html.escape(str(w))}</li>" for w in session["warnings"])
        warnings_html = f"<section class='warn'><h2>Warnings</h2><ul>{items}</ul></section>"

    note_html = ""
    if note_text.strip():
        note_html = f"<section><h2>Journal note</h2><p>{html.escape(note_text.strip())}</p></section>"

    pl_cls = "gain" if net_pl > 0.0005 else ("loss" if net_pl < -0.0005 else "flat")

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Report card — {tokyo_date} — Tokyo Fixing Sim</title>
<style>
  :root {{
    --paper:#F7F6F2; --ink:#14161A; --muted:#5B6270; --line:#D8D6CE;
    --gain:#0E7C5A; --loss:#C0392B; --waiting:#8F5B0C;
  }}
  * {{ box-sizing:border-box; }}
  body {{
    margin:0; padding:32px 24px; background:var(--paper); color:var(--ink);
    font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Arial,sans-serif;
    font-size:14px; line-height:1.5;
  }}
  .page {{
    max-width:780px; margin:0 auto; background:#fff; border:1px solid var(--line);
    padding:32px 36px;
  }}
  header {{
    display:flex; justify-content:space-between; align-items:flex-start;
    border-bottom:2px solid var(--ink); padding-bottom:16px; margin-bottom:24px; gap:16px;
  }}
  h1 {{ margin:0; font-size:24px; font-weight:600; letter-spacing:-0.01em; }}
  h2 {{ margin:24px 0 10px; font-size:15px; font-weight:600; border-bottom:1px solid var(--line); padding-bottom:4px; }}
  .sub {{ color:var(--muted); margin:4px 0 0; font-size:13px; }}
  .mono {{ font-family:ui-monospace,"SF Mono",Menlo,Consolas,monospace; font-variant-numeric:tabular-nums; }}
  .muted {{ color:var(--muted); }}
  .actions {{ display:flex; gap:8px; }}
  button {{
    border:1px solid var(--ink); background:#fff; color:var(--ink); padding:8px 14px;
    font-size:13px; cursor:pointer; min-height:38px;
  }}
  button:hover {{ background:var(--paper); }}
  .kpis {{
    display:grid; grid-template-columns:repeat(3,1fr); gap:16px;
    border-bottom:1px solid var(--line); padding-bottom:20px;
  }}
  .kpi span {{ display:block; font-size:12px; color:var(--muted); }}
  .kpi strong {{ display:block; font-size:18px; margin-top:2px; }}
  .kpi small {{ display:block; font-size:12px; color:var(--muted); }}
  .gain {{ color:var(--gain); }}
  .loss {{ color:var(--loss); }}
  .flat {{ color:var(--muted); }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th, td {{ text-align:left; padding:8px 6px; border-bottom:1px solid var(--line); }}
  .trade-block {{ border-bottom:1px solid var(--line); padding:12px 0; }}
  .trade-head {{ display:flex; justify-content:space-between; align-items:center; margin-bottom:8px; }}
  .badge {{ font-size:12px; border:1px solid var(--line); padding:2px 8px; color:var(--muted); }}
  .trade-grid {{ display:grid; grid-template-columns:repeat(5,1fr); gap:8px; }}
  .trade-grid span {{ display:block; font-size:11px; color:var(--muted); }}
  .trade-grid strong {{ font-size:13px; }}
  .why {{ margin:8px 0 4px; color:var(--ink); }}
  .cost-line {{ margin:0; font-size:12px; color:var(--muted); }}
  .verdict {{
    margin-top:20px; padding:14px 16px; border-left:4px solid var(--ink); background:var(--paper);
  }}
  .verdict strong {{ display:block; font-size:15px; margin-bottom:4px; }}
  .verdict p {{ margin:0; }}
  .caveat {{ margin-top:8px; font-size:12px; color:var(--muted); font-weight:600; }}
  .warn ul {{ margin:6px 0; padding-left:18px; color:var(--waiting); }}
  footer {{ margin-top:24px; padding-top:12px; border-top:1px solid var(--line); font-size:12px; color:var(--muted); display:flex; justify-content:space-between; }}
  @media print {{
    body {{ padding:0; background:#fff; }}
    .page {{ border:none; max-width:none; padding:12px 0; }}
    .actions {{ display:none; }}
  }}
</style>
</head>
<body>
<div class="page">
  <header>
    <div>
      <h1>Tokyo Fixing Sim — Session report card</h1>
      <p class="sub">Settlement date <strong class="mono">{tokyo_date}</strong> (Asia/Tokyo) · Mode: <strong>{html.escape(mode)}</strong> · Trust: <strong>{html.escape(trust_label)}</strong></p>
      <p class="sub">Simulation only — no real money, no broker, no leverage. USD→INR at {inr_rate:g} (approx — not a live rate).</p>
    </div>
    <div class="actions">
      <button onclick="window.print()">Print report card</button>
    </div>
  </header>

  <section class="kpis">
    <div class="kpi">
      <span>Balance before</span>
      <strong class="mono">{html.escape(_fmt_usd(bal_before))}</strong>
      <small class="mono">{html.escape(_fmt_inr(bal_before, inr_rate))}</small>
    </div>
    <div class="kpi">
      <span>Session net P/L</span>
      <strong class="mono {pl_cls}">{html.escape(_fmt_change_short(net_pl, ret_pct))}</strong>
      <small class="mono">Gross {html.escape(_fmt_usd(gross_pl, signed=True))} · Costs {html.escape(_fmt_usd(costs))}</small>
    </div>
    <div class="kpi">
      <span>Balance after</span>
      <strong class="mono">{html.escape(_fmt_usd(bal_after))}</strong>
      <small class="mono">{html.escape(_fmt_inr(bal_after, inr_rate))}</small>
    </div>
  </section>

  <section>
    <h2>Four session prices (USD/JPY mid)</h2>
    <table>
      <thead><tr><th>Window</th><th>Price</th><th>Quote timestamp</th></tr></thead>
      <tbody>{price_rows_html}</tbody>
    </table>
  </section>

  <section>
    <h2>Trades and cost reconciliation</h2>
    {trade_rows_html}
  </section>

  <section class="verdict">
    <strong>{html.escape(str(report.get('verdict_label', 'Session summary')))}</strong>
    <p>{html.escape(str(report.get('summary', '')))}</p>
    <p class="caveat">One session proves nothing. One session is not evidence.</p>
  </section>

  {warnings_html}
  {note_html}

  <footer>
    <span>Tokyo Fixing Sim · USD/JPY virtual simulator</span>
    <span>Generated {html.escape(datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC'))}</span>
  </footer>
</div>
</body>
</html>"""
