/* Tokyo Fixing Strategy Simulator — dashboard client.
   Vanilla JS, no external dependencies, no CDNs: everything is served locally. */

(function () {
  "use strict";

  const VERSION = "1.0.0";
  let state = null;
  let socket = null;
  let pollTimer = null;
  let retryTimer = null;
  let retryDelay = 1000;
  let countdownTarget = null;
  let countdownLabel = "";
  let lastBacktest = null;
  let historyCache = [];

  /* ---------------------------------------------------------------- utils */
  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  };

  const isNum = (v) => typeof v === "number" && isFinite(v);

  function money(v, digits) {
    if (!isNum(v)) return "—";
    return v.toLocaleString("en-US", { minimumFractionDigits: digits === undefined ? 2 : digits,
                                       maximumFractionDigits: digits === undefined ? 2 : digits });
  }
  function signed(v, digits) {
    if (!isNum(v)) return "—";
    return (v > 0 ? "+" : "") + money(v, digits === undefined ? 4 : digits);
  }
  function price(v) { return isNum(v) ? v.toFixed(3) : "—"; }
  function pct(v, digits) {
    if (!isNum(v)) return "—";
    return (v > 0 ? "+" : "") + v.toFixed(digits === undefined ? 2 : digits) + "%";
  }
  function toneClass(v) { return !isNum(v) || Math.abs(v) < 1e-12 ? "flat" : (v > 0 ? "up" : "down"); }
  function tok(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (isNaN(d.getTime())) return "—";
    return d.toLocaleTimeString("en-GB", { timeZone: "Asia/Tokyo", hour12: false });
  }
  function tokDateTime(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (isNaN(d.getTime())) return "—";
    return d.toLocaleString("en-GB", { timeZone: "Asia/Tokyo", hour12: false,
                                       year: "numeric", month: "2-digit", day: "2-digit",
                                       hour: "2-digit", minute: "2-digit" });
  }
  function dur(seconds) {
    if (!isNum(seconds)) return "—";
    const s = Math.max(0, Math.floor(seconds));
    const d = Math.floor(s / 86400);
    const h = Math.floor((s % 86400) / 3600);
    const m = Math.floor((s % 3600) / 60);
    const sec = s % 60;
    const pad = (n) => String(n).padStart(2, "0");
    if (d > 0) return `${d}d ${pad(h)}:${pad(m)}:${pad(sec)}`;
    return `${pad(h)}:${pad(m)}:${pad(sec)}`;
  }

  async function api(path, opts) {
    const res = await fetch(path, opts);
    const text = await res.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch (e) { data = { raw: text }; }
    if (!res.ok) {
      const detail = (data && (data.detail || data.error)) || res.statusText;
      throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
    }
    return data;
  }

  /* ------------------------------------------------------------- websocket */
  function connect() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    try {
      socket = new WebSocket(`${proto}//${location.host}/ws`);
    } catch (e) {
      startPolling();
      return;
    }
    socket.onopen = () => {
      retryDelay = 1000;
      setPill($("connPill"), "streaming", "ok");
      if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
    };
    socket.onmessage = (evt) => {
      try {
        state = JSON.parse(evt.data);
        render(state);
      } catch (e) { /* ignore a malformed frame */ }
    };
    socket.onclose = () => {
      setPill($("connPill"), "reconnecting", "warn");
      startPolling();
      scheduleRetry();
    };
    socket.onerror = () => {
      if (socket) socket.close();
    };
  }

  function scheduleRetry() {
    if (retryTimer) return;
    retryTimer = setTimeout(() => {
      retryTimer = null;
      retryDelay = Math.min(retryDelay * 2, 15000);
      connect();
    }, retryDelay);
  }

  function startPolling() {
    if (pollTimer) return;
    pollTimer = setInterval(async () => {
      try {
        state = await api("/api/state");
        render(state);
      } catch (e) {
        setPill($("connPill"), "offline", "bad");
      }
    }, 2000);
  }

  function setPill(node, text, tone) {
    node.textContent = text;
    node.className = "pill" + (tone ? " " + tone : "");
  }
  function setChip(node, text, tone) {
    node.textContent = text;
    node.className = "chip" + (tone ? " " + tone : "");
  }

  /* ------------------------------------------------------------ rendering */
  function render(s) {
    renderHeader(s);
    renderBanner(s);
    renderMarket(s);
    renderStrategy(s);
    renderAccount(s);
    renderTrades(s);
    renderReport(s);
  }

  function renderHeader(s) {
    const env = s.env || {};
    const feed = (s.market && s.market.feed) || {};
    const sourceText = env.data_source === "twelvedata"
      ? `twelvedata · ${env.transport || "rest"}`
      : `${env.data_source}`;
    setPill($("sourcePill"), sourceText, env.data_source === "none" ? "bad" : (env.data_source === "replay" ? "warn" : ""));

    if (s.market) {
      const st = s.market.status;
      const tone = st === "LIVE" ? "ok" : (st === "REPLAY" ? "warn" : (st === "UNAVAILABLE" ? "bad" : "warn"));
      setPill($("connPill"), `${st.toLowerCase()}${feed.connected ? " · connected" : ""}`, tone);
    }
    $("tokyoClock").textContent = tok(s.tokyo_time);
    $("buildStamp").textContent = `${s.app ? s.app.build : "build " + VERSION}`;
  }

  function renderBanner(s) {
    const banner = $("globalBanner");
    const m = s.market || {};
    let text = "";
    let tone = "info";
    if (m.status === "UNAVAILABLE") {
      const why = (m.detail || "no price received").replace(/\.+\s*$/, "");
      text = `Market data unavailable: ${why}. No price is invented, so no virtual trade can be opened.`;
      tone = "bad";
    } else if (m.status === "REPLAY") {
      text = "REPLAY MODE — prices are real historical candles played back at speed, not live market prices. Sessions are stored separately from live ones.";
      tone = "warn";
    } else if (m.status === "STALE") {
      text = `Delayed or stale data: ${m.detail || ""}`;
      tone = "warn";
    } else if (m.is_replay === false && m.detail) {
      text = m.detail;
      tone = "info";
    }
    if (!text) { banner.classList.add("hidden"); return; }
    banner.className = "banner " + tone;
    banner.textContent = text;
  }

  function renderMarket(s) {
    const m = s.market || {};
    const feed = m.feed || {};
    $("livePrice").textContent = isNum(m.price) ? m.price.toFixed(3) : "—";
    const changeNode = $("priceChange");
    if (isNum(m.change)) {
      changeNode.textContent = `${signed(m.change, 3)} (${pct(m.change_pct)}) vs previous close`;
      changeNode.className = "delta " + toneClass(m.change);
    } else {
      changeNode.textContent = "previous close not reported";
      changeNode.className = "delta flat";
    }
    $("symbolLabel").textContent = (s.env && s.env.symbol) || "USD/JPY";
    $("quoteTime").textContent = m.price_ts ? tok(m.price_ts) : "—";
    $("quoteAge").textContent = isNum(m.age_seconds) ? `${Math.round(m.age_seconds)}s ago` : "—";
    $("providerName").textContent = feed.provider || "—";
    $("transportName").textContent = feed.transport || "—";
    $("bidAsk").textContent = m.has_bid_ask
      ? `${price(feed.bid)} / ${price(feed.ask)}`
      : "midpoint only (spread assumed)";
    $("tokyoDate").textContent = s.tokyo_date || "—";
    $("marketDetail").textContent = m.detail || "";

    const tone = m.status === "LIVE" ? "ok" : (m.status === "UNAVAILABLE" ? "bad" : "warn");
    setChip($("marketStatusChip"), m.status || "—", tone);
  }

  function renderStrategy(s) {
    const st = s.state || "";
    let tone = "";
    if (st === "SESSION_COMPLETED") tone = "ok";
    else if (st === "SESSION_SKIPPED" || st === "MARKET_DATA_UNAVAILABLE") tone = "bad";
    else if (st === "T1_ACTIVE" || st === "T2_ACTIVE") tone = "warn";
    setChip($("stateChip"), (s.state_label || st).toLowerCase(), tone);
    $("stateLabel").textContent = s.state_label || st;
    $("stateDetail").textContent = s.state_detail || "";

    if (s.countdown && isNum(s.countdown.seconds)) {
      countdownTarget = Date.now() + s.countdown.seconds * 1000;
      countdownLabel = s.countdown.label;
      $("countdownLabel").textContent = countdownLabel;
      $("countdownValue").textContent = dur(s.countdown.seconds);
    } else {
      countdownTarget = null;
      $("countdownValue").textContent = "—";
      $("countdownLabel").textContent = "no scheduled event";
    }

    const list = $("timeline");
    list.textContent = "";
    const sched = (s.session && s.session.schedule) || (s.settlement && s.settlement.schedule) || null;
    const now = new Date(s.tokyo_time).getTime();
    const events = [
      ["t1_entry", "Trade 1 entry · BUY"],
      ["t1_exit", "Trade 1 exit · close BUY"],
      ["t2_entry", "Trade 2 entry · SHORT"],
      ["t2_exit", "Trade 2 exit · close SHORT"],
    ];
    if (sched) {
      let markedNow = false;
      events.forEach(([key, label]) => {
        const iso = sched[key];
        if (!iso) return;
        const li = el("li");
        const when = new Date(iso).getTime();
        const done = when <= now;
        if (done) li.classList.add("done");
        if (!done && !markedNow) { li.classList.add("now"); markedNow = true; }
        li.appendChild(el("span", "dot"));
        li.appendChild(el("span", "", label));
        li.appendChild(el("span", "t", tok(iso)));
        list.appendChild(li);
      });
    } else {
      list.appendChild(el("li", "", "No session scheduled today."));
    }

    const sett = s.settlement || {};
    $("settlementNote").textContent = sett.description
      ? `${sett.description}. Next settlement date: ${sett.next_settlement}.`
      : "";
  }

  function renderAccount(s) {
    const a = s.account || {};
    $("accountBalance").textContent = money(a.current_balance);
    $("acctStart").textContent = money(a.starting_balance);
    $("acctReturn").textContent = pct(a.return_pct);
    $("acctReturn").className = toneClass(a.return_pct);
    $("acctToday").textContent = signed(a.today_pl);
    $("acctToday").className = toneClass(a.today_pl);
    $("acctTotal").textContent = signed(a.total_pl);
    $("acctTotal").className = toneClass(a.total_pl);
    $("acctSessions").textContent = String(a.sessions || 0);
    $("acctWinLoss").textContent = `${a.winning_sessions || 0} / ${a.losing_sessions || 0}`;
    setChip($("accountModeChip"), s.mode === "replay" ? "replay sandbox" : "live virtual", s.mode === "replay" ? "warn" : "");
  }

  function renderTrades(s) {
    const tbody = $("tradeTable").querySelector("tbody");
    tbody.textContent = "";
    const trades = s.trades || [];
    const currentPrice = s.market && isNum(s.market.price) ? s.market.price : null;

    if (!trades.length) {
      const tr = el("tr");
      const td = el("td", "empty", "No session today.");
      td.colSpan = 8;
      tr.appendChild(td);
      tbody.appendChild(tr);
      setChip($("unrealChip"), "unrealized —", "");
      return;
    }

    trades.forEach((t) => {
      const tr = el("tr");
      const isOpen = t.status === "open";
      let unrealized = null;
      if (isOpen && currentPrice !== null && isNum(t.entry_mid) && isNum(t.notional_usd)) {
        unrealized = t.direction === "BUY"
          ? t.notional_usd * (currentPrice - t.entry_mid) / currentPrice
          : t.notional_usd * (t.entry_mid - currentPrice) / currentPrice;
      }
      const pnlValue = isNum(t.net_pl) ? t.net_pl : unrealized;
      const pnlText = isNum(t.net_pl) ? signed(t.net_pl)
        : (isNum(unrealized) ? signed(unrealized) + " (open)" : "—");
      const cells = [
        `${t.label} · ${t.direction}`,
        t.status + (t.exit_reason && t.exit_reason !== "scheduled" ? ` (${t.exit_reason})` : ""),
        t.actual_entry ? tok(t.actual_entry) : "—",
        price(t.entry_mid),
        isOpen ? price(currentPrice) : price(t.exit_mid),
        price(t.stop_price),
        t.scheduled_exit ? tok(t.scheduled_exit) : "—",
        pnlText,
      ];
      cells.forEach((text, i) => {
        const td = el("td", i === 7 ? toneClass(pnlValue) : "", text);
        tr.appendChild(td);
      });
      if (t.notes && t.notes.length) tr.title = t.notes.join(" ");
      tbody.appendChild(tr);
    });

    const u = s.unrealized_pl;
    setChip($("unrealChip"), isNum(u) ? `unrealized ${signed(u)} USD` : "unrealized —",
            isNum(u) ? (u > 0 ? "ok" : (u < 0 ? "bad" : "")) : "");
  }

  function renderReport(s) {
    const box = $("sessionReport");
    box.textContent = "";
    const report = s.session && s.session.report;
    if (report && report.text) {
      report.text.split("\n\n").forEach((para) => box.appendChild(el("p", "", para)));
    } else {
      box.appendChild(el("p", "empty", "A report is written when the session completes."));
    }
    const warnBox = $("warnList");
    warnBox.textContent = "";
    (s.warnings || []).forEach((w) => warnBox.appendChild(el("div", "warn", w)));
  }

  /* ------------------------------------------------------------- backtest */
  async function runBacktestSample() {
    const status = $("btStatus");
    status.className = "status-line";
    status.textContent = "Running the bundled synthetic sample…";
    try {
      const result = await api(`/api/backtest/sample?tz=${encodeURIComponent($("btTz").value)}`, { method: "POST" });
      lastBacktest = result;
      renderBacktest(result);
      status.className = "status-line ok";
      status.textContent = "Backtest finished on the bundled synthetic sample (test data, not real prices).";
    } catch (e) {
      status.className = "status-line error";
      status.textContent = "Backtest failed: " + e.message;
    }
  }

  async function runBacktestUpload() {
    const fileInput = $("btFile");
    const status = $("btStatus");
    if (!fileInput.files || !fileInput.files.length) {
      status.className = "status-line error";
      status.textContent = "Choose a CSV file first, or use the bundled sample.";
      return;
    }
    const file = fileInput.files[0];
    status.className = "status-line";
    status.textContent = `Uploading ${file.name} (${Math.round(file.size / 1024)} KiB)…`;
    try {
      const q = new URLSearchParams({
        filename: file.name,
        tz: $("btTz").value,
        label: $("btLabel").value || "",
      });
      const result = await api(`/api/backtest?${q.toString()}`, {
        method: "POST",
        headers: { "Content-Type": "text/csv" },
        body: file,
      });
      lastBacktest = result;
      renderBacktest(result);
      status.className = "status-line ok";
      status.textContent = `Backtest finished: ${result.summary.sessions_traded} sessions from ${result.dataset.rows} candles.`;
    } catch (e) {
      status.className = "status-line error";
      status.textContent = "Backtest failed: " + e.message;
    }
  }

  function renderBacktest(r) {
    $("btResults").classList.remove("hidden");
    const s = r.summary || {};
    const tiles = [
      ["Ending balance", money(s.ending_balance) + " USD", `start ${money(s.starting_balance)}`],
      ["Net P/L", signed(s.total_net_pl) + " USD", `gross ${signed(s.gross_pl)}`],
      ["Return", pct(s.total_return_pct), `${s.sessions_traded} sessions`],
      ["Win rate", isNum(s.win_rate_pct) ? s.win_rate_pct.toFixed(1) + "%" : "—",
        `${s.winning_trades}W / ${s.losing_trades}L`],
      ["Profit factor", isNum(s.profit_factor) ? (isFinite(s.profit_factor) ? s.profit_factor.toFixed(2) : "∞") : "—",
        `avg ${signed(s.average_net_per_trade)}/trade`],
      ["Max drawdown", money(s.max_drawdown) + " USD", pct(-Math.abs(s.max_drawdown_pct || 0))],
      ["Trading costs", money(s.total_costs) + " USD", "spread + slippage + commission"],
      ["Stopped out", String(s.stopped_out || 0), `${s.trades} trades total`],
    ];
    const wrap = $("btTiles");
    wrap.textContent = "";
    tiles.forEach(([label, value, note]) => {
      const tile = el("div", "tile");
      tile.appendChild(el("div", "t-label", label));
      tile.appendChild(el("div", "t-value", value));
      tile.appendChild(el("div", "t-note", note));
      wrap.appendChild(tile);
    });

    $("btPeriod").textContent = r.period ? `${r.period.from} → ${r.period.to}` : "";
    renderEquityChart(r.equity_curve || [], s.starting_balance);
    renderBucketTable($("btMonthly"), r.monthly || [], "Month");
    renderBucketTable($("btYearly"), r.yearly || [], "Year");
    renderBacktestMeta(r);
  }

  function renderBucketTable(table, rows, label) {
    table.textContent = "";
    const thead = el("thead");
    const htr = el("tr");
    [label, "Trades", "Gross", "Costs", "Net", "Wins", "Losses"].forEach((h) => htr.appendChild(el("th", "", h)));
    thead.appendChild(htr);
    table.appendChild(thead);
    const tbody = el("tbody");
    if (!rows.length) {
      const tr = el("tr");
      const td = el("td", "empty", "No data.");
      td.colSpan = 7;
      tr.appendChild(td);
      tbody.appendChild(tr);
    } else {
      rows.forEach((row) => {
        const tr = el("tr");
        tr.appendChild(el("td", "", row.label));
        tr.appendChild(el("td", "num", String(row.trades)));
        tr.appendChild(el("td", "num " + toneClass(row.gross_pl), signed(row.gross_pl)));
        tr.appendChild(el("td", "num", money(row.costs, 4)));
        tr.appendChild(el("td", "num " + toneClass(row.net_pl), signed(row.net_pl)));
        tr.appendChild(el("td", "num", String(row.wins)));
        tr.appendChild(el("td", "num", String(row.losses)));
        tbody.appendChild(tr);
      });
    }
    table.appendChild(tbody);
  }

  function renderEquityChart(curve, startBalance) {
    const host = $("btChart");
    host.textContent = "";
    if (!curve.length) { host.appendChild(el("p", "empty", "No equity data.")); return; }

    const W = 900, H = 240, padL = 58, padR = 14, padT = 14, padB = 26;
    const values = curve.map((p) => p.balance);
    let min = Math.min(...values, startBalance || values[0]);
    let max = Math.max(...values, startBalance || values[0]);
    if (max === min) { max += 1; min -= 1; }
    const pad = (max - min) * 0.08;
    min -= pad; max += pad;
    const x = (i) => padL + (curve.length === 1 ? 0 : (i / (curve.length - 1)) * (W - padL - padR));
    const y = (v) => padT + (1 - (v - min) / (max - min)) * (H - padT - padB);

    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    svg.setAttribute("preserveAspectRatio", "none");

    [0, 0.25, 0.5, 0.75, 1].forEach((f) => {
      const val = max - f * (max - min);
      const line = document.createElementNS(ns, "line");
      line.setAttribute("x1", padL); line.setAttribute("x2", W - padR);
      line.setAttribute("y1", y(val)); line.setAttribute("y2", y(val));
      line.setAttribute("class", "grid-line");
      svg.appendChild(line);
      const text = document.createElementNS(ns, "text");
      text.setAttribute("x", padL - 8); text.setAttribute("y", y(val) + 3);
      text.setAttribute("text-anchor", "end");
      text.textContent = val.toFixed(2);
      svg.appendChild(text);
    });

    if (isNum(startBalance)) {
      const base = document.createElementNS(ns, "line");
      base.setAttribute("x1", padL); base.setAttribute("x2", W - padR);
      base.setAttribute("y1", y(startBalance)); base.setAttribute("y2", y(startBalance));
      base.setAttribute("stroke", "#3b4a63");
      base.setAttribute("stroke-dasharray", "4 4");
      svg.appendChild(base);
    }

    const path = curve.map((p, i) => `${i === 0 ? "M" : "L"}${x(i).toFixed(2)},${y(p.balance).toFixed(2)}`).join(" ");
    const area = document.createElementNS(ns, "path");
    area.setAttribute("d", `${path} L${x(curve.length - 1).toFixed(2)},${H - padB} L${x(0).toFixed(2)},${H - padB} Z`);
    area.setAttribute("fill", "rgba(224,68,63,0.10)");
    svg.appendChild(area);

    const line = document.createElementNS(ns, "path");
    line.setAttribute("d", path);
    line.setAttribute("fill", "none");
    line.setAttribute("stroke", "#e0443f");
    line.setAttribute("stroke-width", "1.8");
    svg.appendChild(line);

    const first = document.createElementNS(ns, "text");
    first.setAttribute("x", padL); first.setAttribute("y", H - 8);
    first.textContent = curve[0].date;
    svg.appendChild(first);
    const last = document.createElementNS(ns, "text");
    last.setAttribute("x", W - padR); last.setAttribute("y", H - 8);
    last.setAttribute("text-anchor", "end");
    last.textContent = curve[curve.length - 1].date;
    svg.appendChild(last);

    host.appendChild(svg);
  }

  function renderBacktestMeta(r) {
    const box = $("btMeta");
    box.textContent = "";
    const d = r.dataset || {};
    const rows = [
      ["Dataset", r.label || d.file || "—"],
      ["Dataset label", d.label || "(none)"],
      ["Rows used", `${d.rows} (skipped ${d.skipped_rows})`],
      ["Interval", d.interval_label || "unknown"],
      ["Period covered", `${d.first || "—"} → ${d.last || "—"}`],
      ["Timestamps assumed", d.default_tz || "UTC"],
      ["Sessions traded", `${r.summary.sessions_traded} of ${r.summary.settlement_dates} settlement dates`],
      ["Sessions skipped", String(r.summary.sessions_skipped)],
      ["Directional: rose 09:30→09:55",
        `${r.directional.rose_0930_0955} of ${r.directional.settlement_days_measured}`],
      ["Directional: fell 09:55→10:30",
        `${r.directional.fell_0955_1030} of ${r.directional.settlement_days_measured}`],
      ["Both movements / only one / neither",
        `${r.directional.both} / ${r.directional.only_first + r.directional.only_second} / ${r.directional.neither}`],
    ];
    rows.forEach(([k, v]) => {
      const row = el("div", "row");
      row.appendChild(el("span", "", k));
      row.appendChild(el("span", "", String(v)));
      box.appendChild(row);
    });
    (d.warnings || []).forEach((w) => box.appendChild(el("div", "warn", w)));
    (r.notes || []).forEach((n) => box.appendChild(el("div", "fine", n)));
    if (r.skipped_dates && r.skipped_dates.length) {
      const head = el("div", "fine", `Skipped settlement dates (${r.skipped_dates.length}):`);
      box.appendChild(head);
      r.skipped_dates.slice(0, 12).forEach((s) => box.appendChild(el("div", "warn", `${s.date}: ${s.reason}`)));
    }
  }

  /* ------------------------------------------------------------- analysis */
  async function loadAnalysis() {
    let data;
    try {
      data = await api("/api/analysis");
    } catch (e) {
      return;
    }
    $("analysisDate").textContent = data.today_date || "";
    const tbody = $("questionTable").querySelector("tbody");
    tbody.textContent = "";
    (data.questions || []).forEach((q) => {
      const tr = el("tr");
      tr.appendChild(el("td", "", q.q));
      tr.appendChild(el("td", "", q.live));
      tr.appendChild(el("td", "", q.backtest));
      tbody.appendChild(tr);
    });

    const tiles = $("analysisTiles");
    tiles.textContent = "";
    const groups = [
      ["Live simulation", data.live],
      ["Today", data.today],
      ["Replay sandbox", data.replay],
    ];
    groups.forEach(([label, st]) => {
      const tile = el("div", "tile");
      tile.appendChild(el("div", "t-label", label));
      if (!st) { tile.appendChild(el("div", "t-note", "no data")); tiles.appendChild(tile); return; }
      tile.appendChild(el("div", "t-value", signed(st.net_pl) + " USD"));
      const lines = [
        `${st.sessions_completed} completed · ${st.trades_taken} trades`,
        `rose 09:30→09:55: ${st.t1_rose}/${st.t1_measured}`,
        `fell 09:55→10:30: ${st.t2_fell}/${st.t2_measured}`,
        `costs ${money(st.costs, 4)} USD`,
      ];
      lines.forEach((line) => tile.appendChild(el("div", "t-note", line)));
      tiles.appendChild(tile);
    });
    if (data.backtest) {
      const bt = data.backtest;
      const tile = el("div", "tile");
      tile.appendChild(el("div", "t-label", "Backtest: " + (bt.label || "")));
      tile.appendChild(el("div", "t-value", signed(bt.net_pl) + " USD"));
      [
        `${bt.sessions_completed} sessions · ${bt.measured_sessions} measured`,
        `rose 09:30→09:55: ${bt.t1_rose}/${bt.t1_measured}`,
        `fell 09:55→10:30: ${bt.t2_fell}/${bt.t2_measured}`,
        `both ${bt.both} · neither ${bt.neither}`,
      ].forEach((line) => tile.appendChild(el("div", "t-note", line)));
      tiles.appendChild(tile);
    }

    const vlist = $("verdictList");
    vlist.textContent = "";
    (data.verdicts || []).forEach((v) => vlist.appendChild(el("li", "", v)));
    const clist = $("caveatList");
    clist.textContent = "";
    (data.caveats || []).forEach((c) => clist.appendChild(el("li", "", c)));
  }

  /* -------------------------------------------------------------- history */
  async function loadHistory() {
    let data;
    try {
      data = await api("/api/sessions?mode=all&limit=300");
    } catch (e) {
      return;
    }
    historyCache = data.sessions || [];
    const tbody = $("historyTable").querySelector("tbody");
    tbody.textContent = "";
    if (!historyCache.length) {
      const tr = el("tr");
      const td = el("td", "empty", "No stored sessions yet.");
      td.colSpan = 11;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }
    historyCache.forEach((s, idx) => {
      const trades = s.trades || [];
      const t1 = trades[0] || {};
      const t2 = trades[1] || {};
      const tr = el("tr", "clickable");
      tr.appendChild(el("td", "", s.tokyo_date || "—"));
      tr.appendChild(el("td", "", s.mode || "—"));
      tr.appendChild(el("td", "", s.state || "—"));
      tr.appendChild(el("td", "", t1.entry_mid !== null && t1.entry_mid !== undefined ? `${tok(t1.actual_entry)} ${price(t1.entry_mid)}` : t1.status || "—"));
      tr.appendChild(el("td", "", t1.exit_mid !== null && t1.exit_mid !== undefined ? `${tok(t1.actual_exit)} ${price(t1.exit_mid)}` : "—"));
      tr.appendChild(el("td", "", t2.entry_mid !== null && t2.entry_mid !== undefined ? `${tok(t2.actual_entry)} ${price(t2.entry_mid)}` : t2.status || "—"));
      tr.appendChild(el("td", "", t2.exit_mid !== null && t2.exit_mid !== undefined ? `${tok(t2.actual_exit)} ${price(t2.exit_mid)}` : "—"));
      tr.appendChild(el("td", "num " + toneClass(s.gross_pl), isNum(s.gross_pl) ? signed(s.gross_pl) : "—"));
      tr.appendChild(el("td", "num", isNum(s.costs) ? money(s.costs, 4) : "—"));
      tr.appendChild(el("td", "num " + toneClass(s.net_pl), isNum(s.net_pl) ? signed(s.net_pl) : "—"));
      tr.appendChild(el("td", "num", isNum(s.balance_after) ? money(s.balance_after) : "—"));
      tr.addEventListener("click", () => showSessionDetail(idx));
      tbody.appendChild(tr);
    });
  }

  function showSessionDetail(idx) {
    const s = historyCache[idx];
    if (!s) return;
    const card = $("historyDetailCard");
    card.classList.remove("hidden");
    $("historyDetailTitle").textContent = `${s.tokyo_date} · ${s.mode} · ${s.state}`;
    const box = $("historyDetail");
    box.textContent = "";
    if (s.report && s.report.text) {
      s.report.text.split("\n\n").forEach((p) => box.appendChild(el("p", "", p)));
    } else {
      box.appendChild(el("p", "empty", "No report stored for this session."));
    }
    const table = el("table", "trades");
    const thead = el("thead");
    const htr = el("tr");
    ["Trade", "Status", "Entry", "Entry px", "Exit px", "Stop", "Gross", "Spread", "Slip", "Comm", "Net"].forEach((h) => htr.appendChild(el("th", "", h)));
    thead.appendChild(htr);
    table.appendChild(thead);
    const tbody = el("tbody");
    (s.trades || []).forEach((t) => {
      const tr = el("tr");
      [t.label + " · " + t.direction, t.status, tok(t.actual_entry), price(t.entry_mid),
       price(t.exit_mid), price(t.stop_price), signed(t.gross_pl), money(t.spread_cost, 4),
       money(t.slippage_cost, 4), money(t.commission, 4), signed(t.net_pl)].forEach((v, i) => {
        tr.appendChild(el("td", i === 10 ? toneClass(t.net_pl) : "", String(v)));
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    box.appendChild(table);
    (s.warnings || []).forEach((w) => box.appendChild(el("div", "warn", w)));
    card.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  /* ------------------------------------------------------------- settings */
  async function loadSettings() {
    let s;
    try { s = await api("/api/settings"); } catch (e) { return; }
    const form = $("settingsForm");
    Object.keys(s).forEach((key) => {
      const input = form.elements[key];
      if (input) input.value = s[key];
    });
  }

  async function saveSettings(evt) {
    evt.preventDefault();
    const form = $("settingsForm");
    const payload = {};
    ["starting_balance", "notional_fraction", "spread_pips", "slippage_pips",
     "commission_usd", "stop_loss_pct"].forEach((key) => {
      if (form.elements[key]) payload[key] = form.elements[key].value;
    });
    const status = $("settingsStatus");
    try {
      const saved = await api("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      status.className = "status-line ok";
      status.textContent = "Saved. Applies to the next trade.";
      Object.keys(saved).forEach((key) => {
        if (form.elements[key]) form.elements[key].value = saved[key];
      });
    } catch (e) {
      status.className = "status-line error";
      status.textContent = e.message;
    }
  }

  function renderFeedInfo(s) {
    const env = s.env || {};
    const feed = (s.market && s.market.feed) || {};
    const box = $("feedInfo");
    box.textContent = "";
    const rows = [
      ["Configured source", env.data_source || "—"],
      ["Transport", env.transport || "—"],
      ["API key present", env.has_api_key ? "yes" : "no"],
      ["Provider", feed.provider || "—"],
      ["Connected", feed.connected ? "yes" : "no"],
      ["Requests / successes", `${feed.requests || 0} / ${feed.successes || 0}`],
      ["Consecutive failures", String(feed.consecutive_failures || 0)],
      ["Last error", feed.error || "none"],
      ["Poll interval (session window)", `${env.poll_fast_seconds}s`],
      ["Poll interval (idle)", `${env.poll_idle_seconds}s`],
      ["Stale threshold", `${env.stale_after_seconds}s`],
      ["Entry grace window", `${env.entry_grace_seconds}s`],
    ];
    rows.forEach(([k, v]) => {
      const row = el("div");
      row.appendChild(el("dt", "", k));
      row.appendChild(el("dd", "", String(v)));
      box.appendChild(row);
    });
  }

  /* ----------------------------------------------------------------- tabs */
  function activate(tab) {
    document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === "panel-" + tab));
    if (tab === "analysis") loadAnalysis();
    if (tab === "history") loadHistory();
    if (tab === "settings") { loadSettings(); if (state) renderFeedInfo(state); }
    if (tab === "backtest" && !lastBacktest) loadLatestBacktest();
  }

  async function loadLatestBacktest() {
    try {
      const r = await api("/api/backtest/latest");
      if (r && r.available) { lastBacktest = r; renderBacktest(r); }
    } catch (e) { /* nothing stored yet */ }
  }

  /* ----------------------------------------------------------------- init */
  function bind() {
    document.querySelectorAll(".tab").forEach((btn) => {
      btn.addEventListener("click", () => activate(btn.dataset.tab));
    });
    $("btRun").addEventListener("click", runBacktestUpload);
    $("btSample").addEventListener("click", runBacktestSample);
    $("settingsForm").addEventListener("submit", saveSettings);
    $("feedRestart").addEventListener("click", async () => {
      try {
        await api("/api/feed/restart", { method: "POST" });
      } catch (e) { /* surfaced through the connection pill */ }
    });
    $("clearReplay").addEventListener("click", async () => {
      if (!confirm("Delete all stored replay sessions? Live sessions are kept.")) return;
      try {
        const r = await api("/api/sessions/clear", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ mode: "replay", confirm: true }),
        });
        await loadHistory();
        alert(`Deleted ${r.deleted} replay session(s).`);
      } catch (e) {
        alert("Could not clear replay sessions: " + e.message);
      }
    });
    document.querySelectorAll("[data-mode]").forEach((btn) => {
      if (btn.tagName !== "BUTTON") return;
      btn.addEventListener("click", () => {
        window.location.href = `/api/sessions.csv?mode=${btn.dataset.mode}`;
      });
    });

    setInterval(() => {
      if (countdownTarget) {
        const left = (countdownTarget - Date.now()) / 1000;
        $("countdownValue").textContent = dur(left);
        if (left <= 0 && countdownLabel) $("countdownLabel").textContent = countdownLabel + " (now)";
      }
    }, 500);
  }

  bind();
  connect();
  api("/api/version").then((v) => { $("buildStamp").textContent = v.build; }).catch(() => {});
  loadLatestBacktest();
})();
