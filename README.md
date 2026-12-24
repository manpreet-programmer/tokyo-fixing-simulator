# Tokyo Fixing Strategy Simulator

A local, educational **monitoring and virtual-trading sandbox** for the Tokyo Fixing
strategy (Claude's entry from the Revelio Trading Tournament), plus a historical
backtester that applies exactly the same rules.

* **Live simulation** — watches real USD/JPY quotes and records *virtual* trades at the
  scheduled Tokyo times. It never invents a price: if no usable quote exists at a
  decision point, the trade is recorded as missed with a data-quality warning.
* **Historical backtesting** — the same rules on your own 5-minute (or finer) CSV of
  real USD/JPY candles.

There is **no brokerage connection, no order execution, no leverage and no real money**
anywhere in this project. It is a research tool, not a trading system, and it is not
investment advice.

---

## 1. Quick start

```bash
cd tokyo-fixing-sim
./run.sh                     # creates .venv, installs 4 deps, starts the app
# or, if you already have the dependencies:
pip install -r requirements.txt
cp .env.example .env         # then edit .env
python run.py
```

Open <http://127.0.0.1:8770>. The app stores everything in `data/tokyo_fixing.sqlite3`
and keeps results across restarts.

Requirements: Python 3.10+ (tested on 3.12), and the four packages in
`requirements.txt` (fastapi, uvicorn, httpx, websockets).

Check the install without touching your own data:

```bash
python scripts/selftest.py    # 152 assertions: calendar, costs, backtester, state machine, and the nine v1.1 features
```

---

## 2. Market data: Twelve Data

The live mode is wired to **[Twelve Data](https://twelvedata.com)** because it offers
USD/JPY quotes on a free tier with a simple REST API and an optional WebSocket.

### Get a key

1. Sign up at <https://twelvedata.com/pricing> (the free "Basic" plan is enough to start).
2. Open your dashboard and copy the **API key**.
3. Put it in `.env`:

   ```ini
   DATA_SOURCE=twelvedata
   TWELVEDATA_API_KEY=your_key_here
   TWELVEDATA_SYMBOL=USD/JPY
   TWELVEDATA_TRANSPORT=poll
   ```

4. Restart the app (`python run.py`). The header pill changes from
   `unavailable` to `live` as soon as a quote arrives.

### Real-time vs delayed — read this

* The app **always shows the provider's own quote timestamp and the age of that quote**.
  It never labels a price "live" without that evidence.
* Whether your plan delivers **real-time or delayed** forex quotes is decided by Twelve
  Data and your plan, not by this app. Check their pricing page for the symbol you use.
  If your feed is delayed, the quote age on the dashboard will show it.
* If a quote is older than `STALE_AFTER_SECONDS` (default 180 s), the app marks it
  **STALE** and refuses to open or close a virtual trade on it.
* Twelve Data's **WebSocket quote stream is a paid-plan feature**. If your plan does not
  include it, keep `TWELVEDATA_TRANSPORT=poll`. The app tells you when a subscription is
  rejected instead of silently going quiet.
* The provider does not send bid/ask for this symbol on the basic plan, so the app uses
  the **midpoint** and an explicit, adjustable **spread assumption** (default 1.0 pip).
  The dashboard states this limitation on the market card.

### Credit budget

Free plans are credit-limited. This app polls quickly only when it matters:

| When | Interval | Env var |
|------|----------|---------|
| 09:20–10:40 Tokyo on a settlement date | 15 s | `POLL_FAST_SECONDS` |
| Any other time | 300 s | `POLL_IDLE_SECONDS` |

That keeps a normal day well inside a small free-tier allowance. If you hit the limit the
app shows the provider's own message (`Twelve Data error 429: …`) and backs off
exponentially — it does not fall back to invented prices.

### No key? No prices — by design

With no key (or `DATA_SOURCE=none`) the dashboard shows **Market data unavailable** and
explains why. Nothing is faked. You can still use the backtester and replay mode.

---

## 3. The strategy, exactly as implemented

USD/JPY only.

| | Trade 1 | Trade 2 |
|---|---|---|
| Direction | BUY | SHORT |
| Entry | 09:30 Tokyo | 09:55 Tokyo |
| Exit | 09:55 Tokyo | 10:30 Tokyo |
| Stop loss | 0.5% | 0.5% |
| Target | none | none |

**Settlement calendar** — only the 5th, 10th, 15th, 20th, 25th and 30th of each month. A
Saturday or Sunday rolls back to the **preceding Friday**. A date that does not exist
(e.g. 30 February) is skipped. All scheduling uses `Asia/Tokyo`; timestamps are stored as
UTC and displayed in Tokyo time.

**Holidays** — a session is skipped when the data has no candles for that date, and you
can list known closures in `data/holidays.txt` (one `YYYY-MM-DD` per line).

**Missed entries are never back-filled.** If the app starts at 09:40, trade 1 is marked
*missed* rather than filled at the 09:30 price. A late entry inside the grace window
(`ENTRY_GRACE_SECONDS`, default 120 s) is allowed but recorded with the actual timestamp
and a note.

**Position sizing (USD notional, no leverage)**

```
notional_usd = min(balance × notional_fraction, balance)      notional_fraction ≤ 1.0
```

**Costs and P/L** (see `app/accounting.py`)

```
long  : entry fill = mid + spread/2 + slippage,  exit fill = mid − spread/2 − slippage
short : entry fill = mid − spread/2 − slippage,  exit fill = mid + spread/2 − slippage

gross_pl − spread_cost − slippage_cost − commission == net_pl
```

The cost lines are converted at the exit *fill* price, so the numbers you see reconcile
exactly with the quoted fills.

**Stop loss** — 0.5% from the entry fill. Live mode closes at the **first observed price
beyond the stop** and says so; it never claims the fill happened exactly at the stop
level. Backtest mode checks every candle between entry and exit, and a candle that *opens*
beyond the stop fills at its open (the conservative assumption).

**Restart safety** — the current session is persisted continuously. If the app is closed
mid-session and restarted, the session resumes; if the Tokyo date rolled over while it was
off, the session is closed as *interrupted* with a warning instead of being valued with
made-up prices.

---

## 4. Historical backtesting

Import a CSV in the **Backtest** tab (or run the bundled sample). Format:

```csv
# label: real USD/JPY 5-minute bars from <source>, UTC
datetime,open,high,low,close
2024-01-02 00:00:00,141.020,141.045,141.010,141.038
```

* Column names are matched case-insensitively; `date` + `time` columns also work, and
  optional `bid,ask` columns are used when present.
* Timestamps without an offset are read in the timezone you select (default **UTC**) and
  converted to Asia/Tokyo.
* A `# label: …` comment line is shown as the dataset label, so imported data can be
  marked as synthetic or real.
* 5-minute or finer data is required to place entries and exits at 09:30 / 09:55 / 10:30.
  Coarser files are accepted but the app warns that the timing will not be meaningful.

**Method.** Entry is the open of the candle covering the entry instant; exit is the open
of the candle covering the exit instant; the 0.5% stop is checked on every candle in
between. Only data up to the candle in use is ever read, so there is no look-ahead. The
same settlement calendar and the same cost model as live mode are applied, and positions
compound from the running balance.

**Reported metrics** — ending balance, net P/L, total return, win rate, average
net return per trade, profit factor, maximum drawdown, total costs, stopped-out count,
monthly and yearly breakdowns, plus directional statistics (see below).

Get real data with the included helper (needs your key):

```bash
export TWELVEDATA_API_KEY=your_key
python scripts/fetch_history.py --start 2024-01-01 --end 2024-03-31
# writes data/history/usdjpy_5min_...csv with only real rows
```

What history depth your plan allows is Twelve Data's decision; the script prints exactly
what came back and stops on any provider error rather than filling gaps.

---

## 5. The bundled sample is synthetic — deliberately

`sample_data/SYNTHETIC_usdjpy_5m_sample.csv` is a **seeded random walk**, not real market
data, and it contains **no Tokyo-fixing effect**. It exists so the backtester and replay
feed can be exercised offline. Any result from it is meaningless as evidence about the
strategy — the app labels it as synthetic everywhere it appears.

---

## 6. Combined analysis (the six questions)

The **Analysis** tab compares the historical backtest, today's live session and all
completed live sessions, and answers:

1. Did USD/JPY rise between 09:30 and 09:55?
2. Did USD/JPY fall between 09:55 and 10:30?
3. How often did both expectations occur?
4. How often did only one occur?
5. How often did neither occur?
6. Was the strategy still profitable **after estimated costs**?

Directional correctness and profitability are kept separate on purpose: being right about
direction and making money after costs are different things, and the analysis says so
whenever they disagree.

Every completed session also gets a written report: what happened in each trade, whether
each expected movement occurred, the virtual money gained or lost, the costs paid, and
whether the hypothesis was supported **for that session** — with the explicit reminder
that one session proves nothing.

---

## 7. Session history and persistence

Every completed session is stored in SQLite (`data/tokyo_fixing.sqlite3`) with the date,
settlement status, both trades' entry and exit prices and timestamps, gross P/L, each cost
line, net P/L, the balance, and every data-quality warning. Results survive restarts.

* **Export** — the Session history tab exports live / replay / all sessions as CSV.
* **Separate books** — live sessions, replay sessions and backtests are stored and shown
  separately. Backtests are never merged into the live account.
* **Clearing** — `Clear replay sessions` (Settings tab) deletes replay data only, and asks
  for confirmation. Live sessions are not touched.

---

## 8. Replay mode (for testing the live path)

Set in `.env`:

```ini
DATA_SOURCE=replay
REPLAY_FILE=sample_data/SYNTHETIC_usdjpy_5m_sample.csv
REPLAY_SPEED=300          # virtual seconds per real second (300 = one 5-min bar per second)
```

The state machine runs against replayed candles, so you can watch entries, exits, stops and
reports happen in seconds. It is **not** live market data: a permanent amber banner says
so, sessions are stored in their own `replay` bucket, and every trade carries a note.
Replay defaults to 09:20–10:40 Tokyo on settlement dates only; set `REPLAY_FULL_DAY=true`
to replay every bar.

---

## 9. Files

```
run.py                  entry point (loads .env, starts uvicorn)
run.sh                  convenience launcher with a virtualenv
app/config.py           env config + editable runtime settings
app/calendar_utils.py   settlement calendar, Tokyo time helpers
app/market.py           Twelve Data REST/WebSocket feed, replay feed, no-feed state
app/engine.py           live state machine, virtual account, persistence
app/accounting.py       cost and P/L model (shared by live and backtest)
app/backtest.py         historical backtester and metrics
app/analysis.py         the six questions and comparison
app/report.py           per-session written report
app/csvdata.py          CSV candle loader
app/storage.py          SQLite persistence (sessions, settings, backtests, tick tape)
app/server.py           FastAPI routes + WebSocket
app/audit.py            feature 1: blindfold audit payload
app/variants.py         feature 2: variant toggles + look-ahead-safe entry filter
app/stats.py            feature 3: Wilson / bootstrap intervals, sample-size maths
app/costs.py            feature 4: cost sweep and breakeven
app/quality.py          feature 7: per-day data-quality score
app/history_download.py feature 7: Twelve Data downloader (shared with the CLI)
app/seasonality.py      feature 8: heatmap + average path
app/rewind.py           feature 9: tick-tape timeline
app/reportcard.py       feature 10: printable one-page report card
static/                 dashboard (plain HTML/CSS/JS, no CDNs)
scripts/selftest.py     verification suite
scripts/fetch_history.py    real historical data downloader (CLI)
scripts/make_synthetic_sample.py  regenerates the synthetic sample
data/holidays.txt       optional market holiday list
data/backtests/         copy of the CSV each backtest ran on (git-ignored)
data/history/           CSVs downloaded by "Get real history" (git-ignored)
```

API: `GET /api/state`, `GET /api/analysis`, `GET /api/sessions`, `GET /api/sessions.csv`,
`POST /api/backtest`, `POST /api/backtest/sample`, `POST /api/settings`,
`POST /api/feed/restart`, `POST /api/sessions/clear`, `GET /api/health`, `WS /ws`.

Added in v1.1: `GET /api/audit/days`, `GET /api/audit/{source}/{date}?reveal=0|1`,
`GET /api/variant/options`, `POST /api/variant`, `POST /api/costs`,
`POST /api/history/download`, `GET /api/history/download/{job_id}`, `GET /api/history/files`,
`GET /api/history/quality?file=`, `GET /api/quality/backtest`, `GET /api/seasonality`,
`GET /api/rewind/days`, `GET /api/rewind/{mode}/{date}`,
`GET /report-card/session/{mode}/{date}`, `GET /report-card/analysis`.

---

## 10. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `market data unavailable` with no key | Expected. Add `TWELVEDATA_API_KEY` to `.env` and restart. |
| `Twelve Data error 401: …` | Wrong or expired key. Copy it again from your Twelve Data dashboard. |
| `Twelve Data error 429: …` | Credit limit reached. Raise `POLL_FAST_SECONDS` / `POLL_IDLE_SECONDS`, or wait for the daily reset. |
| Quote shows as **STALE** | The provider is not sending fresh quotes (delay, closed market, or a lost connection). The app will not trade on a stale price. |
| WebSocket subscription rejected | Your plan may not include the stream. Set `TWELVEDATA_TRANSPORT=poll`. |
| `Port 8770 already in use` | `python run.py --port 8771`. |
| Session marked *missed* | The app was not running at the entry time, or no quote arrived within the grace window. This is intentional. |
| Backtest says no candle covering 09:30 | Your file is too coarse or has gaps; use 5-minute or finer data. The date is listed under skipped dates. |

---

## 11. Honest limitations

* Midpoint prices plus an assumed spread are not real bid/ask. Real fills, real depth and
  real slippage can differ substantially — which is why every cost line is labelled as an
  estimate.
* A stop cannot be proven to have filled at its level; the simulator uses the observed
  price and says so.
* Twelve Data's basic plan may serve delayed forex quotes. The app shows the quote age so
  you can see the delay instead of being told a price is live when it is not.
* Results from one or a handful of sessions say nothing about whether the pattern repeats.
  The analysis page says this every time until enough sessions exist.
* Educational use only. Not investment advice. No orders are ever placed anywhere.

---

## 12. What v1.1 adds: nine features

Every one of these reads observed data only. None of them asks you to type a price, pick a
direction or predict anything; the engine still does the whole trade by itself. None of
them changes the default strategy, the cost model or the "never invent a price" rule.

| # | Feature | Tab | What it does |
|---|---|---|---|
| 1 | **Blindfold audit** | Audit | Pick a settlement day (backtest run, live or replay session) and see exactly what the engine had at 09:30:00. Rows after the decision are hidden until you press **Reveal the future**. Every row carries the timestamp of the quote used. |
| 2 | **Variant lab** | Variant lab | Tick small rule changes (entry filter 09:00→09:30, skip trade 2 if trade 1 stopped, exit at 10:00 or 10:15, stop 0.3%) and re-run the same backtest on the same candles with the same costs, side by side with the original rule. Result is labelled *variant, not a discovery*. |
| 3 | **Does it really work?** | Analysis | 95% range for the hit rate (Wilson) and for the mean net per trade (seeded bootstrap), one plain sentence each, and how many settlement days would be needed before the range is narrow enough to judge. A range is not a forecast. |
| 4 | **Cost slider and breakeven** | Backtest, Analysis | "What if costs were…": sliders for spread and slippage re-run the same backtest server-side, show net P/L and the **breakeven spread** (the spread at which net = 0), with a net-vs-spread chart from 0 to 5 pips. |
| 5 | **War room** | header button | Full-screen live view for the 05:50–07:10 IST window: giant Tokyo clock, countdown, the four session events as a checklist, live price, open position with unrealised P/L. WebAudio beep and optional browser notification on session start, missed entry, stale feed and session completion; mute button. Reads the same snapshot as the dashboard. |
| 7 | **Get real history** | Backtest | Downloads real 5-minute USD/JPY candles from Twelve Data for a date range into `data/history/`, then scores every day (bars present vs expected in 09:20–10:40, missing bars, gaps, decision candles) with a good / ok / poor badge. Without an API key it stops and says so. |
| 8 | **Seasonality heatmap** | Seasonality | Average move 09:30→09:55 and 09:55→10:30 in pips, by month, weekday, year and across all days (not just settlement dates), plus the average path 09:00→11:00 in 5-minute steps with a ±1 sd band. Labelled *description, not proof*. |
| 9 | **Tick-tape rewind** | Rewind | The engine records every tick it receives between 09:20 and 10:40 Tokyo into the `ticks` table. Pick a recorded day, press Play and watch the day again with the tick tape scrolling and the decisions appearing as they happened. Labelled *recorded, not live*. |
| 10 | **One-page report card** | session detail, Analysis | A print-ready single HTML page (inline CSS, no external assets) with the date, settlement status, the four prices, both trades, costs, balance before/after, the two expected movements, the verdict and the "one session proves nothing" line. Save as PDF through the browser's print dialog. |

### Where the new code lives

| Feature | Module | Routes | Storage |
|---|---|---|---|
| 1 | `app/audit.py` | `GET /api/audit/days`, `GET /api/audit/{source}/{date}?reveal=0|1` | reads backtest sessions, stored sessions, tick tape |
| 2 | `app/variants.py` + `run_backtest(..., variant=)` | `GET /api/variant/options`, `POST /api/variant` | re-reads `data/backtests/<run_id>.csv` |
| 3 | `app/stats.py` + `app/analysis.py` | inside `GET /api/analysis` (`confidence`) | none |
| 4 | `app/costs.py` | `POST /api/costs` | re-reads the run's CSV |
| 5 | `static/index.html`, `static/app.js`, `static/style.css` | none (same snapshot) | none |
| 7 | `app/quality.py`, `app/history_download.py` | `POST /api/history/download`, `GET /api/history/download/{job_id}`, `GET /api/history/files`, `GET /api/history/quality?file=`, `GET /api/quality/backtest` | `data/history/*.csv`; `data_quality` block on every backtest result |
| 8 | `app/seasonality.py` | `GET /api/seasonality` | re-reads the run's CSV |
| 9 | `app/rewind.py` + `app/engine.py` (`_record_tape`) | `GET /api/rewind/days`, `GET /api/rewind/{mode}/{date}` | new table `ticks(mode, tokyo_date, ts, price, source)`, unique on (mode, date, ts) |
| 10 | `app/reportcard.py` | `GET /report-card/session/{mode}/{date}`, `GET /report-card/analysis` | none |

New table:

```sql
CREATE TABLE ticks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  mode TEXT NOT NULL, tokyo_date TEXT NOT NULL, ts TEXT NOT NULL, price REAL NOT NULL, source TEXT
);
CREATE UNIQUE INDEX idx_ticks_unique ON ticks(mode, tokyo_date, ts);
```

### What is checked and what is not

* The selftest grows from 69 to **152 assertions**. The new ones include: the audit payload
  contains no row after the decision time unless revealed; the variant filter's answer is
  unchanged when every later candle is mutated; the default variant equals the original run
  exactly; with zero spread and zero slippage net equals gross exactly; a holed settlement day
  is scored poor and the backtest warns; replaying a recorded tape reproduces the stored
  session's entries and exits; the report card contains no external links.
* Not tested: the Twelve Data download itself (no network or key in the build sandbox), the
  war-room notification permission prompt, and the WebAudio beep on a real speaker.

---
