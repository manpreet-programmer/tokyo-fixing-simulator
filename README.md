# Tokyo Fixing Sim

A calm, local web application that watches **USD/JPY** and simulates a fixed, mechanical trade around the Tokyo fixing (`09:55 Asia/Tokyo`) on a virtual account. It never connects to a broker, never places real orders, never uses leverage, and never invents a price.

## Quick start

```bash
bash run.sh
```

`run.sh` creates `.venv`, installs `requirements.txt`, copies `.env.example` to `.env`, generates the bundled synthetic sample CSV if missing, and launches the server at **http://127.0.0.1:8770**.

## Modes

- **Live simulation** (`DATA_SOURCE=twelvedata`): Polls Twelve Data `USD/JPY` (15 s during `09:20–10:40 Asia/Tokyo` on settlement dates, 300 s otherwise). Optional WebSocket transport via `TWELVEDATA_TRANSPORT=ws`. Set `TWELVEDATA_API_KEY` in `.env` and restart.
- **Historical backtest**: Upload any 5-minute USD/JPY CSV (`datetime, open, high, low, close`, optional `bid, ask`; or `date` + `time`) or run the bundled `sample_data/SYNTHETIC_usdjpy_5m_sample.csv`.
- **Replay mode** (`DATA_SOURCE=replay`): Plays a CSV back at speed (`REPLAY_SPEED=300`) into its own separate `replay` book for offline testing of the live state machine and tick-tape Rewind.

Live, replay, and backtest sessions are stored in **separate books** inside `data/tokyo_fixing.sqlite3` (SQLite WAL mode).

## Strategy rules

- **Pair:** USD/JPY only (`PIP = 0.01`)
- **Settlement dates:** 5th, 10th, 15th, 20th, 25th, and 30th of each month. Saturdays and Sundays roll back to the preceding Friday; non-existent dates (e.g. 30 February) are skipped; duplicate Friday dates are counted once; dates in `data/holidays.txt` are skipped with the reason recorded.
- **Trade 1 — BUY (long):** 09:30 → 09:55 Asia/Tokyo (`06:00 → 06:25 IST`), stop loss 0.5% below entry fill.
- **Trade 2 — SHORT:** 09:55 → 10:30 Asia/Tokyo (`06:25 → 07:00 IST`), stop loss 0.5% above entry fill.
- **Missed entry & stale quotes:** Quotes older than `180 s` are marked `STALE` and ignored. Entries more than `120 s` late are marked `MISSED` and never back-filled.
- **Costs & sizing:** Unleveraged (`notional_usd = min(balance × fraction, balance)`). Base position is `notional_usd` USD (equivalent to `notional_jpy / entry_fill`). Every P/L and cost line is converted at `exit_fill` so `gross − spread − slippage − commission == net` reconciles identically.

## Running tests

```bash
python3 scripts/selftest.py
```

(Or `.venv/bin/python scripts/selftest.py`.)

## Downloading real history (CLI)

```bash
.venv/bin/python scripts/fetch_history.py --days 30
```

Writes `data/history/usdjpy_5m_twelvedata.csv` with per-day quality badges (`good`, `ok`, `poor`). You can also trigger this from **History → Get real history**.

## Honest limitations

- **Not investment advice and not a brokerage.** Everything runs on a virtual balance with no real order routing.
- **Single pair & mid-quote modelling.** Uses USD/JPY only. Twelve Data REST `/quote` provides one reference price rather than executable bank bid/ask depth, so spread and slippage are modelled symmetrically.
- **Approximate INR conversion.** The `≈ ₹` display uses a configurable static USD→INR rate (default `84`), labelled *approx — not a live rate*.
- **Small sample uncertainty.** Settlement dates happen roughly 5–6 times a month (~65–70 per year). Even a full year of real data produces wide confidence intervals for hit rate and mean return per trade.
- **Synthetic sample has no fixing edge.** `SYNTHETIC_usdjpy_5m_sample.csv` is a seeded random walk for testing the software pipeline only.
- **No overnight gap guarantee in live mode.** Live stop losses close at the first observed fresh price beyond the stop, which can be worse than the stop level during fast moves or feed gaps.
- **Free API rate limits.** Twelve Data's free tier has per-minute and daily credit limits; if hit, the app displays the provider's error message verbatim and never substitutes invented prices.
