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
    renderKpis(s);
    renderWarRoom(s);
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
    if (typeof renderBtQuality === "function") renderBtQuality(r.data_quality);
    if (typeof runBtCosts === "function" && runBtCosts) runBtCosts();
    if (typeof refreshAnalysis === "function") {
      refreshAnalysis(true).then(() => { if (state) renderKpis(state); });
    }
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

    if (typeof renderConfidence === "function") {
      renderConfidence(data.confidence, data.live, data.backtest);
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
    if (typeof enableSort === "function") enableSort($("historyTable"));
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
    const cardLink = document.createElement("a");
    cardLink.className = "btn small";
    cardLink.href = `/report-card/session/${s.mode}/${s.tokyo_date}`;
    cardLink.target = "_blank";
    cardLink.rel = "noopener";
    cardLink.textContent = "Open the one-page report card";
    box.appendChild(cardLink);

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
    if (typeof refreshV11 === "function") refreshV11(tab);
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

  /* =====================================================================
     v1.1 additions
     KPI row, war room, audit, variant lab, seasonality, rewind, cost
     slider, confidence block, report-card links.
     ===================================================================== */
  let analysisCache = null;
  let analysisAt = 0;

  async function refreshAnalysis(force) {
    if (!force && analysisCache && Date.now() - analysisAt < 15000) return analysisCache;
    try {
      analysisCache = await api("/api/analysis");
      analysisAt = Date.now();
    } catch (e) { /* keep the previous cache */ }
    return analysisCache;
  }

  function renderKpis(s) {
    const a = (s && s.account) || {};
    $("kpiBalance").textContent = money(a.current_balance);
    $("kpiBalanceFoot").textContent = `${signed(a.total_pl)} since start`;

    const an = analysisCache;
    const liveReal = s && s.mode === "live" && (a.sessions || 0) > 0;
    const hasProvisional = an && (an.backtest || (an.replay && an.replay.sessions_completed > 0));
    const trust = $("kpiTrust");
    if (liveReal) { trust.textContent = "validated · live data"; trust.className = "trust trust-validated"; }
    else if (hasProvisional) { trust.textContent = "provisional · replay/synthetic"; trust.className = "trust trust-provisional"; }
    else { trust.textContent = "blocked · no data"; trust.className = "trust trust-blocked"; }

    $("kpiSessions").textContent = String(a.sessions || 0);
    $("kpiSessionsFoot").textContent = `${a.winning_sessions || 0} winning · ${a.losing_sessions || 0} losing`;

    let hit = null, range = null, foot = "";
    if (an && an.live && an.live.measured_sessions > 0) {
      hit = an.live; range = an.confidence.live.hit_rate;
      foot = `${hit.both} of ${hit.measured_sessions} live sessions`;
    } else if (an && an.backtest) {
      hit = an.backtest; range = an.confidence.backtest.hit_rate;
      foot = `${hit.both} of ${hit.measured_sessions} backtest days (provisional)`;
    }
    if (hit) {
      $("kpiHitRate").textContent = Math.round(hit.both_pct) + "%";
      $("kpiHitFoot").textContent = foot;
      $("kpiNet").textContent = signed(hit.net_pl) + " USD";
      $("kpiNetFoot").textContent = `costs ${money(hit.costs, 4)} USD`;
      $("kpiRange").textContent = `${Math.round(range.ci_low * 100)}–${Math.round(range.ci_high * 100)}%`;
      $("kpiRangeFoot").textContent = `with ${range.n} measured · a range, not a forecast`;
    } else {
      $("kpiHitRate").textContent = "—";
      $("kpiHitFoot").textContent = "no measured sessions yet";
      $("kpiNet").textContent = "—";
      $("kpiNetFoot").textContent = "run a backtest or wait for a session";
      $("kpiRange").textContent = "—";
      $("kpiRangeFoot").textContent = "a range, not a forecast";
    }
  }

  /* ---------------------------------------------------------------- war room */
  const war = { open: false, alerts: false, muted: false, prev: null, audio: null };
  const WAR_EVENTS = [
    { key: "t1_entry", label: "09:30 buy USD/JPY", trade: "T1", kind: "entry" },
    { key: "t1_exit", label: "09:55 sell (close trade 1)", trade: "T1", kind: "exit" },
    { key: "t2_entry", label: "09:55 sell short (open trade 2)", trade: "T2", kind: "entry" },
    { key: "t2_exit", label: "10:30 cover (close trade 2)", trade: "T2", kind: "exit" },
  ];

  function openWarRoom() {
    war.open = true;
    $("warRoom").classList.remove("hidden");
    document.body.style.overflow = "hidden";
    if (document.documentElement.requestFullscreen) {
      document.documentElement.requestFullscreen().catch(() => {});
    }
    if (state) renderWarRoom(state);
  }

  function closeWarRoom() {
    war.open = false;
    $("warRoom").classList.add("hidden");
    document.body.style.overflow = "";
    if (document.fullscreenElement && document.exitFullscreen) document.exitFullscreen().catch(() => {});
  }

  function beep() {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      if (!war.audio) war.audio = new Ctx();
      const ctx = war.audio;
      if (ctx.state === "suspended") ctx.resume();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.value = 880;
      gain.gain.setValueAtTime(0.0001, ctx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.25, ctx.currentTime + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + 0.45);
      osc.connect(gain).connect(ctx.destination);
      osc.start();
      osc.stop(ctx.currentTime + 0.5);
    } catch (e) { /* audio is optional */ }
  }

  function warNotify(text) {
    const foot = $("warFoot");
    if (foot) foot.textContent = `alert: ${text}`;
    if (war.alerts && "Notification" in window && Notification.permission === "granted") {
      try { new Notification("Tokyo fixing simulator", { body: text }); } catch (e) { /* ignore */ }
    }
    if (!war.muted) beep();
  }

  function warAlertCheck(s) {
    const prev = war.prev;
    war.prev = s;
    if (!prev) return;
    if (prev.state !== s.state) {
      if (s.state === "T1_ACTIVE") warNotify("Session started: trade 1 is open.");
      if (s.state === "SESSION_COMPLETED") warNotify("Session completed.");
    }
    const missedNow = (s.trades || []).filter((t) => t.status === "missed").length;
    const missedPrev = (prev.trades || []).filter((t) => t.status === "missed").length;
    if (missedNow > missedPrev) warNotify("An entry was missed.");
    if (prev.market && s.market && prev.market.status !== "STALE" && s.market.status === "STALE") {
      warNotify("The market feed went stale.");
    }
  }

  function renderWarRoom(s) {
    if (!war.open || !s) return;
    $("warClock").textContent = tok(s.tokyo_time);
    $("warDate").textContent = `${s.tokyo_date} · ${(s.settlement && s.settlement.description) || ""}`;
    $("warMode").textContent = s.mode === "replay" ? "replay (not live)" : s.mode;
    if (s.countdown && isNum(s.countdown.seconds)) {
      $("warCountdown").textContent = dur(s.countdown.seconds);
      $("warCountdownLabel").textContent = s.countdown.label;
    } else {
      $("warCountdown").textContent = "—";
      $("warCountdownLabel").textContent = "no scheduled event";
    }
    const m = s.market || {};
    $("warPrice").textContent = isNum(m.price) ? m.price.toFixed(3) : "no price";
    $("warMarket").textContent = m.status === "UNAVAILABLE"
      ? "market data unavailable - nothing is invented, so nothing can be traded"
      : `${m.status || "—"} · quote age ${isNum(m.age_seconds) ? Math.round(m.age_seconds) + "s" : "—"}`;

    const trades = s.trades || [];
    const open = trades.find((t) => t.status === "open");
    if (open) {
      $("warPosition").textContent = `${open.label} ${open.direction} at ${price(open.entry_mid)}`;
      $("warUnreal").textContent = `unrealized ${signed(s.unrealized_pl)} USD · stop ${price(open.stop_price)} · exit ${tok(open.scheduled_exit)}`;
    } else {
      $("warPosition").textContent = "flat";
      $("warUnreal").textContent = trades.length ? "no position open" : "no session today";
    }

    const list = $("warEvents");
    list.textContent = "";
    const sched = (s.session && s.session.schedule) || (s.settlement && s.settlement.schedule) || null;
    const now = new Date(s.tokyo_time).getTime();
    let markedNow = false;
    WAR_EVENTS.forEach((ev) => {
      const li = el("li");
      const iso = sched ? sched[ev.key] : null;
      const trade = trades.find((t) => t.label === ev.trade);
      const missed = trade && (trade.status === "missed" || trade.status === "no_data");
      const when = iso ? new Date(iso).getTime() : null;
      const done = when !== null && when <= now && !missed;
      if (missed) li.classList.add("missed");
      else if (done) li.classList.add("done");
      else if (!markedNow && when !== null) { li.classList.add("now"); markedNow = true; }
      const tick = el("span", "tick", missed ? "!" : (done ? "✓" : ""));
      li.appendChild(tick);
      li.appendChild(el("span", "", ev.label));
      li.appendChild(el("span", "wt", iso ? tok(iso) : "—"));
      list.appendChild(li);
    });

    $("warFoot").textContent = `${s.state_label || s.state}${s.state_detail ? " · " + s.state_detail : ""}`;
    warAlertCheck(s);
  }

  /* ---------------------------------------------------------------- audit */
  let auditSources = [];
  let auditPayload = null;

  async function loadAuditDays() {
    let d;
    try { d = await api("/api/audit/days"); } catch (e) { $("auditNote").textContent = e.message; return; }
    auditSources = [];
    if (d.backtest && d.backtest.dates && d.backtest.dates.length) {
      auditSources.push({ value: "backtest", label: `Backtest: ${d.backtest.label || "latest run"}`, dates: d.backtest.dates, hasCsv: d.backtest.has_csv });
    }
    ["live", "replay"].forEach((mode) => {
      const rows = (d.sessions || []).filter((x) => x.mode === mode);
      if (rows.length) {
        auditSources.push({ value: mode, label: mode === "live" ? "Live sessions" : "Replay sessions", dates: rows.map((x) => x.tokyo_date), ticks: rows });
      }
    });
    const src = $("auditSource");
    src.textContent = "";
    if (!auditSources.length) {
      src.appendChild(el("option", "", "no stored data yet"));
      $("auditDate").textContent = "";
      return;
    }
    auditSources.forEach((s) => {
      const opt = el("option", "", s.label);
      opt.value = s.value;
      src.appendChild(opt);
    });
    fillAuditDates();
  }

  function fillAuditDates() {
    const src = auditSources.find((s) => s.value === $("auditSource").value) || auditSources[0];
    const sel = $("auditDate");
    sel.textContent = "";
    if (!src) return;
    src.dates.slice().reverse().forEach((d) => {
      const opt = el("option", "", d);
      opt.value = d;
      sel.appendChild(opt);
    });
  }

  async function loadAudit(reveal) {
    const source = $("auditSource").value;
    const date = $("auditDate").value;
    if (!source || !date) return;
    try {
      const p = await api(`/api/audit/${encodeURIComponent(source)}/${encodeURIComponent(date)}?reveal=${reveal ? 1 : 0}`);
      auditPayload = p;
      renderAudit(p);
    } catch (e) {
      $("auditNote").textContent = "Audit failed: " + e.message;
    }
  }

  function renderAudit(p) {
    $("auditResult").classList.remove("hidden");
    $("auditTitle").textContent = `Decision at ${tok(p.decision_time)} Tokyo · ${p.date}`;
    $("auditChip").textContent = p.revealed ? "future revealed" : "future hidden";
    $("auditChip").className = "chip " + (p.revealed ? "warn" : "ok");

    const d = p.decision || {};
    const box = $("auditDecision");
    box.textContent = "";
    const items = [
      ["Price used", isNum(d.price) ? d.price.toFixed(3) : "—"],
      ["Direction", d.direction || "—"],
      ["Stop price", isNum(d.stop_price) ? d.stop_price.toFixed(3) : "—"],
      ["Notional", isNum(d.notional_usd) ? money(d.notional_usd) + " USD" : "—"],
    ];
    items.forEach(([k, v]) => {
      const wrap = el("div", "a");
      wrap.appendChild(el("span", "k", k));
      wrap.appendChild(el("span", "v", v));
      box.appendChild(wrap);
    });
    $("auditBasis").textContent = `Basis: ${p.basis}. ${(p.notes || []).join(" ")}`;

    const isBacktest = p.source === "backtest";
    const beforeTable = $("auditBefore");
    beforeTable.textContent = "";
    const thead = el("thead");
    const htr = el("tr");
    (isBacktest ? ["Timestamp (Tokyo)", "Open", "High", "Low", "Close"]
                : ["Timestamp (Tokyo)", "Price", "Source"]).forEach((h) => htr.appendChild(el("th", "", h)));
    thead.appendChild(htr);
    beforeTable.appendChild(thead);
    const tbody = el("tbody");
    (p.before || []).forEach((r) => {
      const tr = el("tr");
      if (isBacktest) {
        [tok(r.ts), r.open.toFixed(3), r.high.toFixed(3), r.low.toFixed(3), r.close.toFixed(3)]
          .forEach((v) => tr.appendChild(el("td", "", String(v))));
      } else {
        [tok(r.ts), r.price.toFixed(3), r.source || "tape"].forEach((v) => tr.appendChild(el("td", "", String(v))));
      }
      tbody.appendChild(tr);
    });
    beforeTable.appendChild(tbody);
    $("auditBeforeChip").textContent = `${(p.before || []).length} row(s) · all at or before the decision`;

    const afterTable = $("auditAfter");
    afterTable.textContent = "";
    const aHead = el("thead");
    const aTr = el("tr");
    (isBacktest ? ["Timestamp (Tokyo)", "Open", "High", "Low", "Close"]
                : ["Timestamp (Tokyo)", "Price", "Source"]).forEach((h) => aTr.appendChild(el("th", "", h)));
    aHead.appendChild(aTr);
    afterTable.appendChild(aHead);
    const aBody = el("tbody");
    if (!p.revealed || !(p.after || []).length) {
      const tr = el("tr");
      const td = el("td", "empty", `${p.after_count} row(s) after the decision are hidden. Press "Reveal the future" to show them.`);
      td.colSpan = isBacktest ? 5 : 3;
      tr.appendChild(td);
      aBody.appendChild(tr);
      $("auditAfterChip").textContent = `${p.after_count} hidden`;
      $("auditAfterChip").className = "chip warn";
    } else {
      p.after.forEach((r) => {
        const tr = el("tr", "audit-future");
        if (isBacktest) {
          [tok(r.ts), r.open.toFixed(3), r.high.toFixed(3), r.low.toFixed(3), r.close.toFixed(3)]
            .forEach((v) => tr.appendChild(el("td", "", String(v))));
        } else {
          [tok(r.ts), r.price.toFixed(3), r.source || "tape"].forEach((v) => tr.appendChild(el("td", "", String(v))));
        }
        aBody.appendChild(tr);
      });
      $("auditAfterChip").textContent = `${p.after.length} row(s) revealed`;
      $("auditAfterChip").className = "chip bad";
    }
    afterTable.appendChild(aBody);
  }

  /* ---------------------------------------------------------------- variant lab */
  let variantOptions = null;

  async function loadVariantOptions() {
    try { variantOptions = await api("/api/variant/options"); } catch (e) { return; }
    const box = $("variantToggles");
    box.textContent = "";
    const o = variantOptions.options;
    const L = variantOptions.labels;

    const addSelect = (key, label) => {
      const wrap = el("div", "variant-toggle");
      wrap.appendChild(el("span", "vt-label", label));
      const sel = el("select");
      sel.id = "vt_" + key;
      o[key].forEach((v) => {
        const opt = el("option", "", L[key][String(v)] || String(v));
        opt.value = String(v);
        if (v === variantOptions.defaults[key]) opt.selected = true;
        sel.appendChild(opt);
      });
      wrap.appendChild(sel);
      box.appendChild(wrap);
    };
    addSelect("entry_filter", "Entry filter for trade 1 (uses data up to 09:30 only)");
    addSelect("t1_exit_time", "Trade 1 exit time (trade 2 enters at the same time)");
    addSelect("stop_loss_pct", "Stop loss");

    const wrap = el("div", "variant-toggle");
    wrap.appendChild(el("span", "vt-label", "Trade 2 rule"));
    const lab = el("label");
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.id = "vt_skip_t2_if_t1_stopped";
    lab.appendChild(cb);
    lab.appendChild(el("span", "", "skip trade 2 if trade 1 was stopped out"));
    wrap.appendChild(lab);
    box.appendChild(wrap);
  }

  function readVariantToggles() {
    return {
      entry_filter: $("vt_entry_filter") ? $("vt_entry_filter").value : "none",
      t1_exit_time: $("vt_t1_exit_time") ? $("vt_t1_exit_time").value : "09:55",
      stop_loss_pct: $("vt_stop_loss_pct") ? Number($("vt_stop_loss_pct").value) : 0.5,
      skip_t2_if_t1_stopped: $("vt_skip_t2_if_t1_stopped") ? $("vt_skip_t2_if_t1_stopped").checked : false,
    };
  }

  async function runVariant() {
    const status = $("variantStatus");
    status.className = "status-line";
    status.textContent = "Running the variant on the same candles and the same costs…";
    try {
      const r = await api("/api/variant", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ toggles: readVariantToggles() }),
      });
      renderVariant(r);
      status.className = "status-line ok";
      status.textContent = r.is_default ? "That is the original rule - nothing to compare." : "Variant run finished.";
    } catch (e) {
      status.className = "status-line error";
      status.textContent = e.message;
    }
  }

  function renderVariant(r) {
    $("variantResult").classList.remove("hidden");
    const cards = $("variantCards");
    cards.textContent = "";
    const mk = (title, cls, s, delta) => {
      const side = el("div", "side " + cls);
      side.appendChild(el("h3", "", title));
      const dl = el("dl");
      const rows = [
        ["Net P/L (USD)", signed(s.total_net_pl), toneClass(s.total_net_pl)],
        ["Trades", String(s.trades), ""],
        ["Win rate", (s.win_rate_pct || 0).toFixed(1) + "%", ""],
        ["Profit factor", isNum(s.profit_factor) ? (isFinite(s.profit_factor) ? s.profit_factor.toFixed(2) : "∞") : "—", ""],
        ["Max drawdown", money(s.max_drawdown) + " USD", ""],
        ["Stopped out", String(s.stopped_out || 0), ""],
      ];
      rows.forEach(([k, v, c]) => {
        const row = el("div");
        row.appendChild(el("dt", "", k));
        row.appendChild(el("dd", c || "", v));
        dl.appendChild(row);
      });
      side.appendChild(dl);
      if (delta) {
        const d = el("div", "fine", `vs original: net ${signed(delta.net_pl)} USD, trades ${delta.trades >= 0 ? "+" : ""}${delta.trades}`);
        side.appendChild(d);
      }
      return side;
    };
    cards.appendChild(mk("Original rule", "base", r.base, null));
    cards.appendChild(mk("Variant · not a discovery", "variant", r.variant, r.delta));
    const desc = $("variantCards").appendChild(el("div", "fine wide"));
    desc.textContent = r.described && r.described.length
      ? "Ticked: " + r.described.join(" · ")
      : "No change ticked - this is the original rule.";

    const la = $("variantLookAhead");
    la.textContent = "";
    const rows = [
      ["Entry filter", r.look_ahead.entry_filter],
      ["Condition", r.look_ahead.condition || "(none)"],
      ["Uses data until", r.look_ahead.uses_data_until || "(not applicable)"],
      ["Reads anything after the decision", String(r.look_ahead.reads_after_decision)],
      ["Days skipped by the variant", String((r.skipped_by_variant || []).length)],
    ];
    rows.forEach(([k, v]) => {
      const row = el("div", "row");
      row.appendChild(el("span", "", k));
      row.appendChild(el("span", "", String(v)));
      la.appendChild(row);
    });
    (r.skipped_by_variant || []).slice(0, 8).forEach((s) => {
      la.appendChild(el("div", "warn", `${s.date} · ${s.trade}: ${s.detail}`));
    });
    la.appendChild(el("div", "fine", r.note));
  }

  /* ---------------------------------------------------------------- seasonality */
  async function loadSeasonality() {
    const status = $("seaStatus");
    status.className = "status-line";
    status.textContent = "Building from the latest backtest dataset…";
    try {
      const d = await api("/api/seasonality");
      renderSeasonality(d);
      status.className = "status-line ok";
      status.textContent = `${d.days} days used (${d.settlement_days} settlement, ${d.non_settlement_days} other).`;
    } catch (e) {
      status.className = "status-line error";
      status.textContent = e.message;
    }
  }

  function heatInto(host, rows, field) {
    host.textContent = "";
    rows.forEach((r) => {
      const v = r[field];
      const cls = v > 0 ? "heat-pos" : (v < 0 ? "heat-neg" : "heat-flat");
      const cell = el("div", "heat-cell " + cls);
      cell.appendChild(el("div", "hc-k", r.key));
      cell.appendChild(el("div", "hc-v", (v > 0 ? "+" : "") + v.toFixed(2) + " p"));
      cell.appendChild(el("div", "hc-n", `n=${r.n} · ${Math.round(field === "mean1" ? r.up1_pct : r.down2_pct)}% ${field === "mean1" ? "up" : "down"}`));
      host.appendChild(cell);
    });
  }

  function heatGroup(host, rows) {
    host.textContent = "";
    host.appendChild(el("div", "fine", "09:30 to 09:55 — the buy leg"));
    const h1 = el("div", "heat");
    heatInto(h1, rows, "mean1");
    host.appendChild(h1);
    host.appendChild(el("div", "fine", "09:55 to 10:30 — the short leg"));
    const h2 = el("div", "heat");
    heatInto(h2, rows, "mean2");
    host.appendChild(h2);
  }

  function renderSeasonality(d) {
    $("seaResult").classList.remove("hidden");
    $("seaPathChip").textContent = `${d.days} days · ${d.path.band}`;
    heatGroup($("seaMonth"), d.groups.month);
    heatGroup($("seaWeekday"), d.groups.weekday);
    heatGroup($("seaYear"), d.groups.year);
    heatGroup($("seaAll"), d.groups.all);
    drawPathChart($("seaPath"), d.path);
  }

  function drawPathChart(host, path) {
    host.textContent = "";
    const W = 900, H = 260, padL = 52, padR = 14, padT = 14, padB = 28;
    const vals = [];
    (path.mean || []).forEach((m, i) => {
      if (m === null) return;
      vals.push(m, path.lo[i], path.hi[i]);
    });
    if (!vals.length) { host.appendChild(el("p", "empty", "No path data.")); return; }
    let min = Math.min(...vals), max = Math.max(...vals);
    if (max === min) { max += 1; min -= 1; }
    const pad = (max - min) * 0.1;
    min -= pad; max += pad;
    const n = path.times.length;
    const x = (i) => padL + (i / (n - 1)) * (W - padL - padR);
    const y = (v) => padT + (1 - (v - min) / (max - min)) * (H - padT - padB);
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    svg.setAttribute("preserveAspectRatio", "none");

    [0, 0.5, 1].forEach((f) => {
      const v = max - f * (max - min);
      const line = document.createElementNS(ns, "line");
      line.setAttribute("x1", padL); line.setAttribute("x2", W - padR);
      line.setAttribute("y1", y(v)); line.setAttribute("y2", y(v));
      line.setAttribute("class", "grid-line");
      svg.appendChild(line);
      const t = document.createElementNS(ns, "text");
      t.setAttribute("x", padL - 8); t.setAttribute("y", y(v) + 3); t.setAttribute("text-anchor", "end");
      t.textContent = v.toFixed(2);
      svg.appendChild(t);
    });
    const zero = document.createElementNS(ns, "line");
    zero.setAttribute("x1", padL); zero.setAttribute("x2", W - padR);
    zero.setAttribute("y1", y(0)); zero.setAttribute("y2", y(0));
    zero.setAttribute("stroke", "#3b4a63"); zero.setAttribute("stroke-dasharray", "4 4");
    svg.appendChild(zero);

    const hi = [], lo = [];
    path.mean.forEach((m, i) => {
      if (m === null) return;
      hi.push(`${x(i).toFixed(1)},${y(path.hi[i]).toFixed(1)}`);
      lo.push(`${x(i).toFixed(1)},${y(path.lo[i]).toFixed(1)}`);
    });
    const band = document.createElementNS(ns, "polygon");
    band.setAttribute("points", hi.concat(lo.reverse()).join(" "));
    band.setAttribute("fill", "rgba(91,141,239,0.16)");
    svg.appendChild(band);

    const line = document.createElementNS(ns, "path");
    line.setAttribute("d", path.mean.map((m, i) => `${i === 0 ? "M" : "L"}${x(i).toFixed(1)},${y(m).toFixed(1)}`).join(" "));
    line.setAttribute("fill", "none");
    line.setAttribute("stroke", "#5b8def");
    line.setAttribute("stroke-width", "1.8");
    svg.appendChild(line);

    [0, Math.floor(n / 2), n - 1].forEach((i) => {
      const t = document.createElementNS(ns, "text");
      t.setAttribute("x", x(i)); t.setAttribute("y", H - 8);
      t.setAttribute("text-anchor", i === 0 ? "start" : (i === n - 1 ? "end" : "middle"));
      t.textContent = path.times[i];
      svg.appendChild(t);
    });
    host.appendChild(svg);
  }

  /* ---------------------------------------------------------------- rewind */
  let rewindData = null;
  let rewindTimer = null;
  let rewindIdx = 0;

  async function loadRewindDays() {
    let d;
    try { d = await api("/api/rewind/days"); } catch (e) { return; }
    const sel = $("rewindDay");
    sel.textContent = "";
    if (!d.days.length) {
      const opt = el("option", "", "no recorded tape yet");
      opt.value = "";
      sel.appendChild(opt);
      return;
    }
    d.days.forEach((day) => {
      const opt = el("option", "", `${day.tokyo_date} · ${day.mode} · ${day.ticks} ticks`);
      opt.value = `${day.mode}|${day.tokyo_date}`;
      sel.appendChild(opt);
    });
  }

  async function loadRewind() {
    const value = $("rewindDay").value;
    if (!value) return;
    const [mode, date] = value.split("|");
    try {
      rewindData = await api(`/api/rewind/${mode}/${date}`);
      rewindIdx = 0;
      $("rewindStage").classList.remove("hidden");
      $("rewindPlay").disabled = false;
      $("rewindReset").disabled = false;
      $("rewindChip").textContent = rewindData.label;
      $("rewindChip").className = "chip warn";
      renderRewind();
    } catch (e) {
      alert("Could not load the tape: " + e.message);
    }
  }

  function renderRewind() {
    if (!rewindData) return;
    const ticks = rewindData.ticks || [];
    const upto = ticks.slice(0, rewindIdx + 1);
    const now = upto[upto.length - 1];
    $("rewindClock").textContent = now ? tok(now.ts) : "—";
    $("rewindNow").textContent = now ? now.price.toFixed(3) : "—";
    $("rewindProgress").textContent = `${Math.min(rewindIdx + 1, ticks.length)} / ${ticks.length} ticks`;

    const shown = rewindData.decisions.filter((d) => !now || new Date(d.ts).getTime() <= new Date(now.ts).getTime());
    const list = $("rewindDecisions");
    list.textContent = "";
    if (!shown.length) list.appendChild(el("li", "", "no decision yet at this point of the tape"));
    shown.forEach((d) => {
      const li = el("li", d.tone || "");
      li.appendChild(el("span", "rd-t", tok(d.ts)));
      li.appendChild(el("span", "", d.label + (isNum(d.price) ? ` @ ${d.price.toFixed(3)}` : "") + (d.detail ? " — " + d.detail : "")));
      list.appendChild(li);
    });

    const tape = $("rewindTape");
    tape.textContent = "";
    const recent = upto.slice(-40).reverse();
    recent.forEach((t, i) => {
      const row = el("div", "tape-row" + (i === 0 ? " newest" : ""));
      row.appendChild(el("span", "", tok(t.ts)));
      row.appendChild(el("span", "tr-p", t.price.toFixed(3)));
      row.appendChild(el("span", "", ""));
      tape.appendChild(row);
    });

    const session = rewindData.session || {};
    $("rewindPnl").textContent = session.state
      ? `session state: ${session.state} · net ${signed(session.net_pl)} USD · balance ${money(session.balance_after)} USD`
      : "no stored session for this day";
  }

  function playRewind() {
    if (!rewindData) return;
    if (rewindTimer) { clearInterval(rewindTimer); rewindTimer = null; $("rewindPlay").textContent = "Play"; return; }
    const perSecond = Number($("rewindSpeed").value) || 10;
    $("rewindPlay").textContent = "Pause";
    rewindTimer = setInterval(() => {
      if (!rewindData || rewindIdx >= rewindData.ticks.length - 1) {
        clearInterval(rewindTimer); rewindTimer = null; $("rewindPlay").textContent = "Play";
        return;
      }
      rewindIdx += Math.max(1, Math.round(perSecond / 10));
      if (rewindIdx > rewindData.ticks.length - 1) rewindIdx = rewindData.ticks.length - 1;
      renderRewind();
    }, 100);
  }

  /* ---------------------------------------------------------------- cost slider */
  function drawCostChart(host, points, currentSpread) {
    host.textContent = "";
    if (!points || !points.length) { host.appendChild(el("p", "empty", "No sweep data.")); return; }
    const W = 900, H = 200, padL = 56, padR = 14, padT = 12, padB = 24;
    const nets = points.map((p) => p.net_pl);
    let min = Math.min(...nets, 0), max = Math.max(...nets, 0);
    if (max === min) { max += 1; min -= 1; }
    const pad = (max - min) * 0.12; min -= pad; max += pad;
    const maxX = points[points.length - 1].spread_pips;
    const x = (s) => padL + (s / maxX) * (W - padL - padR);
    const y = (v) => padT + (1 - (v - min) / (max - min)) * (H - padT - padB);
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    svg.setAttribute("preserveAspectRatio", "none");

    const zero = document.createElementNS(ns, "line");
    zero.setAttribute("x1", padL); zero.setAttribute("x2", W - padR);
    zero.setAttribute("y1", y(0)); zero.setAttribute("y2", y(0));
    zero.setAttribute("stroke", "#3b4a63"); zero.setAttribute("stroke-dasharray", "4 4");
    svg.appendChild(zero);
    const zt = document.createElementNS(ns, "text");
    zt.setAttribute("x", padL - 8); zt.setAttribute("y", y(0) + 3); zt.setAttribute("text-anchor", "end");
    zt.textContent = "0";
    svg.appendChild(zt);

    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", points.map((p, i) => `${i === 0 ? "M" : "L"}${x(p.spread_pips).toFixed(1)},${y(p.net_pl).toFixed(1)}`).join(" "));
    path.setAttribute("fill", "none");
    path.setAttribute("stroke", "#e0443f");
    path.setAttribute("stroke-width", "1.8");
    svg.appendChild(path);

    const dot = document.createElementNS(ns, "circle");
    dot.setAttribute("cx", x(currentSpread)); dot.setAttribute("cy", y(points.reduce((a, p) => Math.abs(p.spread_pips - currentSpread) < Math.abs(a.spread_pips - currentSpread) ? p : a, points[0]).net_pl));
    dot.setAttribute("r", 4); dot.setAttribute("fill", "#e0443f");
    svg.appendChild(dot);

    [0, maxX / 2, maxX].forEach((s) => {
      const t = document.createElementNS(ns, "text");
      t.setAttribute("x", x(s)); t.setAttribute("y", H - 6);
      t.setAttribute("text-anchor", s === 0 ? "start" : (s === maxX ? "end" : "middle"));
      t.textContent = s.toFixed(1) + " pips";
      svg.appendChild(t);
    });
    host.appendChild(svg);
  }

  function wireCostPanel(prefix) {
    const spread = $(prefix + "Spread");
    const slip = $(prefix + "Slip");
    if (!spread || !slip) return null;
    let timer = null;
    const run = async () => {
      $(prefix + "SpreadVal").textContent = Number(spread.value).toFixed(1);
      $(prefix + "SlipVal").textContent = Number(slip.value).toFixed(1);
      try {
        const r = await api("/api/costs", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ spread_pips: Number(spread.value), slippage_pips: Number(slip.value) }),
        });
        $(prefix + "CostNet").textContent = signed(r.current.total_net_pl) + " USD";
        $(prefix + "CostNet").className = toneClass(r.current.total_net_pl);
        $(prefix + "CostBe").textContent = r.breakeven_spread_pips !== null
          ? r.breakeven_spread_pips.toFixed(2) + " pips"
          : r.breakeven_note;
        $(prefix + "CostChip").textContent = `net ${signed(r.current.total_net_pl)} USD at ${r.applied.spread_pips.toFixed(1)} pips`;
        drawCostChart($(prefix + "CostChart"), r.points, Number(spread.value));
      } catch (e) {
        $(prefix + "CostChip").textContent = e.message;
      }
    };
    const kick = () => { clearTimeout(timer); timer = setTimeout(run, 250); };
    spread.addEventListener("input", kick);
    slip.addEventListener("input", kick);
    return run;
  }
  let runBtCosts = null;
  let runAnCosts = null;

  /* ---------------------------------------------------------------- confidence block */
  function renderConfidence(conf, live, backtest) {
    const host = $("confidenceBody");
    if (!host) return;
    host.textContent = "";
    if (!conf) return;
    const grid = el("div", "conf-grid");
    const sources = [
      ["Live sessions", conf.live, live],
      ["Backtest (latest run)", conf.backtest, backtest],
    ].filter(([, c]) => c);
    sources.forEach(([name, c, st]) => {
      const card = el("div", "conf-card");
      card.appendChild(el("div", "who", `${name} · ${c.hit_rate.n} measured`));
      card.appendChild(el("div", "conf-big", c.hit_rate.ci_low === null ? "—"
        : `${Math.round(c.hit_rate.ci_low * 100)}–${Math.round(c.hit_rate.ci_high * 100)}%`));
      card.appendChild(el("div", "conf-range", c.hit_rate.rate === null ? "" : `point estimate ${(c.hit_rate.rate * 100).toFixed(0)}%`));
      card.appendChild(el("div", "conf-sentence", c.hit_rate.sentence));
      card.appendChild(el("div", "conf-sentence", c.net_per_trade.sentence));
      card.appendChild(el("div", "conf-need", c.sample_size.sentence));
      grid.appendChild(card);
    });
    host.appendChild(grid);
    host.appendChild(el("p", "fine", conf.note || ""));
  }

  /* ---------------------------------------------------------------- backtest extras */
  function renderBtQuality(q) {
    const host = $("btQuality");
    if (!host) return;
    host.textContent = "";
    if (!q) { host.appendChild(el("div", "fine", "No quality summary in this run.")); return; }
    const c = q.counts || {};
    $("btQualityChip").textContent = `${q.days_used} days used · ${c.good || 0} good · ${c.ok || 0} ok · ${c.poor || 0} poor`;
    $("btQualityChip").className = "chip " + ((c.poor || 0) > 0 ? "bad" : "ok");
    const rows = [
      ["Settlement days used", String(q.days_used || 0)],
      ["Good", String(c.good || 0)],
      ["OK", String(c.ok || 0)],
      ["Poor", String(c.poor || 0)],
    ];
    rows.forEach(([k, v]) => {
      const row = el("div", "row");
      row.appendChild(el("span", "", k));
      row.appendChild(el("span", "", v));
      host.appendChild(row);
    });
    if (q.warning) host.appendChild(el("div", "warn", q.warning));
    (q.poor_days || []).slice(0, 10).forEach((d) => host.appendChild(el("div", "warn", `${d}: poor data in the 09:20–10:40 window`)));
  }

  /* ---------------------------------------------------------------- bind + init for v1.1 */
  function bindV11() {
    $("warOpen").addEventListener("click", openWarRoom);
    $("warClose").addEventListener("click", closeWarRoom);
    $("warMuteBtn").addEventListener("click", () => {
      war.muted = !war.muted;
      $("warMuteBtn").textContent = war.muted ? "Sound muted" : "Sound on";
    });
    $("warAlertsBtn").addEventListener("click", async () => {
      if (!("Notification" in window)) { $("warAlertsBtn").textContent = "No notifications here"; return; }
      if (Notification.permission === "granted") { war.alerts = true; $("warAlertsBtn").textContent = "Alerts on"; return; }
      try {
        const p = await Notification.requestPermission();
        war.alerts = p === "granted";
        $("warAlertsBtn").textContent = war.alerts ? "Alerts on" : "Alerts blocked";
      } catch (e) { $("warAlertsBtn").textContent = "Alerts blocked"; }
    });

    $("auditSource").addEventListener("change", fillAuditDates);
    $("auditLoad").addEventListener("click", () => loadAudit(false));
    $("auditReveal").addEventListener("click", () => loadAudit(true));

    $("variantRun").addEventListener("click", runVariant);
    $("variantReset").addEventListener("click", () => {
      if (!variantOptions) return;
      $("vt_entry_filter").value = "none";
      $("vt_t1_exit_time").value = "09:55";
      $("vt_stop_loss_pct").value = "0.5";
      $("vt_skip_t2_if_t1_stopped").checked = false;
      $("variantStatus").textContent = "Reset to the original rule. Press Run variant to confirm it matches.";
    });

    $("seaLoad").addEventListener("click", loadSeasonality);
    $("rewindLoad").addEventListener("click", loadRewind);
    $("rewindPlay").addEventListener("click", playRewind);
    $("rewindReset").addEventListener("click", () => {
      if (rewindTimer) { clearInterval(rewindTimer); rewindTimer = null; $("rewindPlay").textContent = "Play"; }
      rewindIdx = 0;
      renderRewind();
    });

    runBtCosts = wireCostPanel("bt");
    runAnCosts = wireCostPanel("an");

    $("histDownload").addEventListener("click", downloadHistory);
    $("histScore").addEventListener("click", () => scoreHistory());
    loadHistoryFiles();
  }

  /* ---------------------------------------------------------------- real history (feature 7) */
  let histPoll = null;

  async function loadHistoryFiles(selectName) {
    let d;
    try { d = await api("/api/history/files"); } catch (e) { return; }
    const sel = $("histFiles");
    sel.textContent = "";
    if (!d.files.length) {
      const opt = el("option", "", "no downloaded files yet");
      opt.value = "";
      sel.appendChild(opt);
      return;
    }
    d.files.forEach((f) => {
      const opt = el("option", "", f.name);
      opt.value = f.name;
      if (selectName && f.name === selectName) opt.selected = true;
      sel.appendChild(opt);
    });
  }

  async function downloadHistory() {
    const status = $("histStatus");
    const start = $("histStart").value, end = $("histEnd").value;
    if (!start || !end) { status.textContent = "Pick a date range first."; return; }
    status.className = "status-line";
    status.textContent = "Starting the download…";
    $("histDownload").disabled = true;
    try {
      const r = await api("/api/history/download", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ start, end }),
      });
      pollDownload(r.job_id);
    } catch (e) {
      status.className = "status-line error";
      status.textContent = e.message;
      $("histDownload").disabled = false;
    }
  }

  function pollDownload(jobId) {
    if (histPoll) clearInterval(histPoll);
    histPoll = setInterval(async () => {
      let job;
      try { job = await api(`/api/history/download/${jobId}`); } catch (e) { return; }
      const status = $("histStatus");
      status.className = "status-line";
      status.textContent = job.state === "running"
        ? `${job.message || "working"} · ${job.bars || 0} bars so far`
        : (job.message || "");
      if (job.state === "done") {
        clearInterval(histPoll); histPoll = null;
        $("histDownload").disabled = false;
        status.className = "status-line ok";
        await loadHistoryFiles(job.file);
        await scoreHistory(job.file);
      } else if (job.state === "error") {
        clearInterval(histPoll); histPoll = null;
        $("histDownload").disabled = false;
        status.className = "status-line error";
        status.textContent = job.error || "Download failed.";
      }
    }, 2000);
  }

  async function scoreHistory(fileName) {
    const file = fileName || $("histFiles").value;
    const host = $("histQuality");
    host.textContent = "";
    if (!file) return;
    try {
      const q = await api(`/api/history/quality?file=${encodeURIComponent(file)}`);
      const c = q.counts || {};
      host.appendChild(el("div", "fine", `${file}: ${q.days.length} days scored · ${c.good} good · ${c.ok} ok · ${c.poor} poor · ${c.closed} closed (weekend). Expected ${q.expected_window_bars} bars per 09:20–10:40 window.`));
      if (q.warning) host.appendChild(el("div", "warn", q.warning));
      const table = el("table", "trades");
      const thead = el("thead");
      const htr = el("tr");
      ["Date", "Bars present / expected", "Missing", "Gaps", "Decision candles", "Badge"].forEach((x) => htr.appendChild(el("th", "", x)));
      thead.appendChild(htr);
      table.appendChild(thead);
      const tbody = el("tbody");
      (q.days || []).forEach((d) => {
        const tr = el("tr");
        tr.appendChild(el("td", "", d.date));
        tr.appendChild(el("td", "", `${d.bars_present} / ${d.bars_expected}`));
        tr.appendChild(el("td", "", String(d.missing)));
        tr.appendChild(el("td", "", d.gaps ? `${d.gaps} (max ${d.max_gap_bars} bars)` : "0"));
        tr.appendChild(el("td", "", d.has_decision_candles ? "all three present" : "missing"));
        const badge = el("td", "", d.badge === "closed" ? "closed (weekend)" : d.badge);
        badge.className = d.badge === "good" ? "delta up" : (d.badge === "ok" ? "" : (d.badge === "poor" ? "delta down" : "muted"));
        tr.appendChild(badge);
        tbody.appendChild(tr);
      });
      table.appendChild(tbody);
      const wrap = el("div", "table-wrap");
      wrap.style.maxHeight = "360px";
      wrap.style.overflow = "auto";
      wrap.appendChild(table);
      host.appendChild(wrap);
      enableSort(table);
    } catch (e) {
      host.appendChild(el("div", "warn", e.message));
    }
  }

  /* ---------------------------------------------------------------- sortable tables */
  function enableSort(table) {
    if (!table) return;
    const ths = table.querySelectorAll("thead th");
    ths.forEach((th, i) => {
      if (th.dataset.sortBound) return;
      th.dataset.sortBound = "1";
      th.classList.add("sortable");
      th.addEventListener("click", () => {
        const tbody = table.querySelector("tbody");
        const rows = Array.from(tbody.querySelectorAll("tr"));
        const asc = th.dataset.dir !== "asc";
        ths.forEach((o) => { if (o !== th) { o.classList.remove("sort-asc", "sort-desc"); delete o.dataset.dir; } });
        th.classList.toggle("sort-asc", asc);
        th.classList.toggle("sort-desc", !asc);
        th.dataset.dir = asc ? "asc" : "desc";
        const val = (tr) => {
          const td = tr.children[i];
          if (!td) return "";
          const txt = td.textContent.trim().replace(/[$,+%]/g, "");
          const numeric = /^[+-]?\d+(\.\d+)?$/.test(txt);
          return numeric ? parseFloat(txt) : txt.toLowerCase();
        };
        rows.sort((a2, b2) => {
          const x = val(a2), y = val(b2);
          if (typeof x === "number" && typeof y === "number") return asc ? x - y : y - x;
          return asc ? String(x).localeCompare(String(y)) : String(y).localeCompare(String(x));
        });
        rows.forEach((r) => tbody.appendChild(r));
      });
    });
  }

  function refreshV11(tab) {
    if (tab === "audit") loadAuditDays();
    if (tab === "variant") { if (!variantOptions) loadVariantOptions(); }
    if (tab === "rewind") loadRewindDays();
    if (tab === "dashboard") { refreshAnalysis().then(() => { if (state) renderKpis(state); }); }
    if (tab === "backtest" && lastBacktest && runBtCosts) runBtCosts();
    if (tab === "backtest") loadHistoryFiles();
    if (tab === "analysis" && runAnCosts) runAnCosts();
  }

  bind();
  connect();
  api("/api/version").then((v) => { $("buildStamp").textContent = v.build; }).catch(() => {});
  loadLatestBacktest().then(() => {
    if (typeof refreshAnalysis === "function") {
      refreshAnalysis(true).then(() => { if (state) renderKpis(state); });
    }
  });
  if (typeof bindV11 === "function") bindV11();
})();
