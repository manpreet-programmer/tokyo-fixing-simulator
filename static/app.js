/* Tokyo Fixing Sim v2 — vanilla JS, zero frameworks, zero CDNs */
(function () {
  "use strict";

  const STATE = {
    tab: localStorage.getItem("tfs_tab") || "today",
    tz: localStorage.getItem("tfs_tz") || "IST",
    labTab: localStorage.getItem("tfs_lab_tab") || "audit",
    appState: null,
    backtest: null,
    settings: { usd_inr_rate: 84, spread_pips: 1.0, slippage_pips: 0.2, commission: 0 },
    lastEventSeq: null,
    soundEnabled: false,
    muted: false,
    notificationsEnabled: false,
    tourStep: 0,
    auditRevealed: false,
    rewindData: null,
    rewindTimer: null,
    rewindIdx: 0,
    ws: null,
  };

  const TZ_MAP = {
    TOKYO: "Asia/Tokyo",
    IST: "Asia/Kolkata",
    UTC: "UTC",
  };
  const TZ_LABEL = {
    TOKYO: "JST",
    IST: "IST",
    UTC: "UTC",
  };

  const TOUR_CARDS = [
    {
      title: "What Tokyo Fixing Sim tests",
      body: "It watches USD/JPY on the 5th, 10th, 15th, 20th, 25th, and 30th of each month (weekends roll back to Friday). Trade 1 buys 09:30→09:55 Tokyo; Trade 2 shorts 09:55→10:30 Tokyo. Simulation only — never real money or leverage.",
    },
    {
      title: "Live simulation vs historical backtest",
      body: "Today follows live quotes (or offline Replay). Backtest runs the identical no-look-ahead rules on a CSV of 5-minute USD/JPY candles. Live, replay, and backtest stay in separate books.",
    },
    {
      title: "How money and trust badges work",
      body: "Every money figure shows its currency ($100.00 USD) and an approximate rupee value (≈ ₹8,400). Every change uses sign, arrow, and colour together. Trust badges tell you if a number is validated (real data), provisional (synthetic or replay), or blocked (no data).",
    },
    {
      title: "Where to start",
      body: "If you have not added a Twelve Data API key yet, open the Backtest tab and click 'Run sample backtest' to see the whole flow on bundled synthetic data. Use Analysis and Lab to question the pattern.",
    },
  ];

  // ── Formatting helpers (§3 rules) ──────────────────────────────────────────

  function esc(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function inrRate() {
    return Number((STATE.appState?.settings?.usd_inr_rate ?? STATE.settings.usd_inr_rate) || 84);
  }

  function fmtUsd(val, opts = {}) {
    const n = Number(val || 0);
    const abs = Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    let sign = "";
    if (opts.signed) {
      if (n > 0.0005) sign = "+";
      else if (n < -0.0005) sign = "−";
    } else if (n < -0.0005) {
      sign = "−";
    }
    const base = `${sign}$${abs} USD`;
    if (opts.withInr) {
      const inr = Math.abs(n) * inrRate();
      const isign = n < -0.0005 ? "−" : "";
      return `${base} (≈ ${isign}₹${Math.round(inr).toLocaleString("en-IN")})`;
    }
    return base;
  }

  function fmtInrOnly(usdVal) {
    const n = Number(usdVal || 0);
    const inr = Math.abs(n) * inrRate();
    const isign = n < -0.0005 ? "−" : "";
    return `≈ ${isign}₹${Math.round(inr).toLocaleString("en-IN")}`;
  }

  function changeInfo(amount, pct) {
    const n = Number(amount || 0);
    let arrow = "—", sign = "", cls = "flat";
    if (n > 0.0005) { arrow = "▲"; sign = "+"; cls = "gain"; }
    else if (n < -0.0005) { arrow = "▼"; sign = "−"; cls = "loss"; }
    const abs = Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    let pctStr = "";
    if (pct !== undefined && pct !== null && Number.isFinite(Number(pct))) {
      const p = Number(pct);
      const ps = p > 0.005 ? "+" : (p < -0.005 ? "−" : "");
      pctStr = ` (${ps}${Math.abs(p).toFixed(2)}%)`;
    }
    return { text: `${arrow} ${sign}$${abs}${pctStr}`, cls };
  }

  function fmtPrice(p) {
    if (p === null || p === undefined || Number.isNaN(Number(p))) return "USD/JPY —";
    return `USD/JPY ${Number(p).toFixed(3)}`;
  }

  function fmtPips(p) {
    if (p === null || p === undefined || Number.isNaN(Number(p))) return "—";
    const n = Number(p);
    const s = n > 0.05 ? "+" : (n < -0.05 ? "−" : "");
    return `${s}${Math.abs(n).toFixed(1)} pips`;
  }

  function fmtClock(dateObj, iana) {
    return new Intl.DateTimeFormat("en-GB", {
      timeZone: iana,
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    }).format(dateObj);
  }

  function fmtHM(isoUtc, iana) {
    if (!isoUtc) return "—";
    const d = new Date(isoUtc);
    return new Intl.DateTimeFormat("en-GB", {
      timeZone: iana,
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).format(d);
  }

  function fmtRelTime(isoUtc, refNowMs) {
    if (!isoUtc) return "—";
    const t = new Date(isoUtc).getTime();
    const diffS = Math.round((t - refNowMs) / 1000);
    const future = diffS >= 0;
    const abs = Math.abs(diffS);
    if (abs < 45) return future ? `in ${abs}s` : `${abs}s ago`;
    const mins = Math.floor(abs / 60);
    if (mins < 60) return future ? `in ${mins}m` : `${mins} min ago`;
    const hrs = Math.floor(mins / 60);
    const remM = mins % 60;
    if (hrs < 48) return future ? `in ${hrs}h ${remM}m` : `${hrs}h ${remM}m ago`;
    const days = Math.floor(hrs / 24);
    return future ? `in ${days}d ${hrs % 24}h` : `${days}d ago`;
  }

  function toast(msg) {
    const el = document.getElementById("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.add("hidden"), 2600);
  }

  async function copyText(val) {
    try {
      await navigator.clipboard.writeText(val);
      toast(`Copied: ${val}`);
    } catch {
      toast("Copy failed — select text manually.");
    }
  }

  function playBeep(kind) {
    if (!STATE.soundEnabled || STATE.muted) return;
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      const ctx = new Ctx();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = kind === "alert" ? "triangle" : "sine";
      osc.frequency.value = kind === "alert" ? 440 : 660;
      gain.gain.value = 0.08;
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start();
      setTimeout(() => { osc.stop(); ctx.close(); }, kind === "alert" ? 280 : 160);
    } catch {
      // AudioContext blocked until user gesture
    }
  }

  function maybeNotify(title, body) {
    if (!STATE.notificationsEnabled) return;
    if ("Notification" in window && Notification.permission === "granted") {
      try { new Notification(title, { body }); } catch {}
    }
  }

  // ── Navigation ────────────────────────────────────────────────────────────

  function setTab(tabName) {
    STATE.tab = tabName;
    localStorage.setItem("tfs_tab", tabName);
    document.querySelectorAll(".tab-btn").forEach((b) => {
      const on = b.dataset.tab === tabName;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", String(on));
    });
    document.querySelectorAll(".tab-panel").forEach((p) => {
      p.classList.toggle("active", p.id === `tab-${tabName}`);
    });
    if (tabName === "backtest") loadLatestBacktest();
    if (tabName === "analysis") loadAnalysis();
    if (tabName === "lab") activateLabTab(STATE.labTab);
    if (tabName === "history") loadHistory();
  }

  function formatSubClocks(dateObj) {
    const localIana = TZ_MAP[STATE.tz] || "Asia/Kolkata";
    const localLabel = TZ_LABEL[STATE.tz] || "IST";
    if (STATE.tz === "TOKYO") {
      return { left: `IST: ${fmtClock(dateObj, "Asia/Kolkata")}`, right: `UTC: ${fmtClock(dateObj, "UTC")}` };
    }
    if (STATE.tz === "UTC") {
      return { left: `UTC: ${fmtClock(dateObj, "UTC")}`, right: `IST: ${fmtClock(dateObj, "Asia/Kolkata")}` };
    }
    return { left: `${localLabel}: ${fmtClock(dateObj, localIana)}`, right: `UTC: ${fmtClock(dateObj, "UTC")}` };
  }

  function setTz(tzKey) {
    STATE.tz = tzKey;
    localStorage.setItem("tfs_tz", tzKey);
    document.querySelectorAll(".tz-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tz === tzKey);
    });
    if (STATE.ws && STATE.ws.readyState === WebSocket.OPEN) {
      STATE.ws.send(JSON.stringify({ tz: tzKey }));
    }
    if (STATE.appState) renderToday(STATE.appState);
    refreshState();
  }

  function activateLabTab(labKey) {
    STATE.labTab = labKey;
    localStorage.setItem("tfs_lab_tab", labKey);
    document.querySelectorAll(".subtab-btn").forEach((b) => {
      const on = b.dataset.lab === labKey;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", String(on));
    });
    document.querySelectorAll(".lab-panel").forEach((p) => {
      p.classList.toggle("active", p.id === `lab-${labKey}`);
    });
    if (labKey === "audit") loadAuditDates();
    if (labKey === "variants") loadVariantOptions();
    if (labKey === "seasonality") loadSeasonality();
    if (labKey === "rewind") loadRewindDates();
  }

  // ── Live state & WebSocket ────────────────────────────────────────────────

  async function refreshState() {
    try {
      const res = await fetch(`/api/state?tz=${encodeURIComponent(STATE.tz)}`);
      if (!res.ok) return;
      const data = await res.json();
      handleStateUpdate(data);
    } catch {
      // ignore transient network blip
    }
  }

  function connectWs() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/ws?tz=${encodeURIComponent(STATE.tz)}`);
    STATE.ws = ws;
    ws.onmessage = (evt) => {
      try {
        const data = JSON.parse(evt.data);
        handleStateUpdate(data);
      } catch {}
    };
    ws.onclose = () => {
      setTimeout(connectWs, 3000);
    };
  }

  function handleStateUpdate(data) {
    STATE.appState = data;
    if (data.settings) STATE.settings = data.settings;

    // Replay badge
    document.getElementById("replay-banner-pill").classList.toggle("hidden", data.mode !== "replay");

    // Process new events for War room beep / notifications
    const evts = data.events || [];
    if (STATE.lastEventSeq === null) {
      STATE.lastEventSeq = evts.length ? evts[evts.length - 1].seq : 0;
    } else {
      for (const e of evts) {
        if (e.seq > STATE.lastEventSeq) {
          STATE.lastEventSeq = e.seq;
          if (["session_started", "entry_missed", "feed_stale", "session_completed"].includes(e.type)) {
            const kind = (e.type === "entry_missed" || e.type === "feed_stale") ? "alert" : "info";
            playBeep(kind);
            maybeNotify("Tokyo Fixing Sim", e.message);
            toast(e.message);
          }
        }
      }
    }

    // "Since you last looked" strip
    checkSinceLastLooked(data);

    renderToday(data);
    renderWarRoom(data);
  }

  function checkSinceLastLooked(data) {
    const lastSeen = localStorage.getItem("tfs_last_seen");
    const banner = document.getElementById("since-banner");
    if (!lastSeen) {
      localStorage.setItem("tfs_last_seen", new Date().toISOString());
      return;
    }
    if (data.latest_session_update && data.latest_session_update > lastSeen && !banner.dataset.dismissed) {
      const doneCount = data.account?.completed_sessions ?? 0;
      const skippedCount = data.account?.skipped_sessions ?? 0;
      document.getElementById("since-text").textContent =
        `Since you last looked: sessions were updated (${doneCount} completed, ${skippedCount} skipped in the ${data.mode} book).`;
      banner.classList.remove("hidden");
    }
  }

  // ── Render Today ──────────────────────────────────────────────────────────

  function renderToday(data) {
    const nowMs = data.now_utc ? new Date(data.now_utc).getTime() : Date.now();
    const nowD = new Date(nowMs);
    const localIana = TZ_MAP[STATE.tz] || "Asia/Kolkata";
    const localLabel = TZ_LABEL[STATE.tz] || "IST";

    const subClocks = formatSubClocks(nowD);
    document.getElementById("today-tokyo-clock").textContent = fmtClock(nowD, "Asia/Tokyo");
    document.getElementById("today-local-clock").textContent = subClocks.left;
    document.getElementById("today-utc-clock").textContent = subClocks.right;

    // Engine state pill
    const pill = document.getElementById("today-engine-state");
    const st = data.engine_state || "NOT_SETTLEMENT";
    pill.textContent = st;
    pill.className = "state-pill";
    if (["T1_ACTIVE", "T2_ACTIVE", "SESSION_COMPLETED"].includes(st)) pill.classList.add("active-state");
    else if (["WAITING_ENTRY", "T1_CLOSED"].includes(st)) pill.classList.add("waiting-state");
    else if (["MARKET_DATA_UNAVAILABLE", "SESSION_SKIPPED"].includes(st)) pill.classList.add("blocked-state");

    // Now strip
    const ns = data.now_strip || {};
    document.getElementById("today-now-sentence").textContent = ns.headline || "—";
    const cdEl = document.getElementById("today-countdown");
    if (ns.next_event_utc) {
      const rel = fmtRelTime(ns.next_event_utc, nowMs);
      const exact = `${fmtHM(ns.next_event_utc, localIana)} ${localLabel} / ${fmtHM(ns.next_event_utc, "Asia/Tokyo")} JST`;
      cdEl.textContent = `Next: ${ns.next_event_label || "event"} ${rel}`;
      cdEl.title = exact;
    } else {
      cdEl.textContent = "";
    }

    // Quote band
    const q = data.quote || {};
    const priceStr = fmtPrice(q.price);
    document.getElementById("today-price").textContent = priceStr;
    const copyP = document.getElementById("copy-today-price");
    copyP.dataset.copy = priceStr;

    const badge = document.getElementById("today-quote-badge");
    badge.textContent = q.badge || "UNAVAILABLE";
    badge.className = "badge " + (q.badge === "LIVE" ? "badge-live" : (q.badge === "STALE" ? "badge-stale" : "badge-blocked"));

    const qTrust = document.getElementById("today-quote-trust");
    qTrust.textContent = q.trust || "blocked";
    qTrust.className = `trust trust-${q.trust || "blocked"}`;

    let meta = `Provider: ${q.provider_label || "None"}`;
    if (q.ts_utc) {
      meta += ` · Quote ${fmtRelTime(q.ts_utc, nowMs)} (${fmtClock(new Date(q.ts_utc), "Asia/Tokyo")} JST / ${fmtClock(new Date(q.ts_utc), localIana)} ${localLabel})`;
      if (q.age_s !== null && q.age_s !== undefined) meta += ` · Age ${q.age_s.toFixed(0)}s`;
    }
    document.getElementById("today-quote-meta").textContent = meta;

    const errBox = document.getElementById("today-quote-error");
    if (q.error) {
      errBox.textContent = q.error;
      errBox.classList.remove("hidden");
    } else {
      errBox.classList.add("hidden");
    }

    // Four-step timeline
    document.getElementById("today-timeline-tz").textContent = `Shown in Asia/Tokyo and ${localLabel}`;
    const sched = (data.today_session?.schedule) || ns.schedule || {};
    const t1 = data.today_session?.trades?.[0] || {};
    const t2 = data.today_session?.trades?.[1] || {};
    const stopPct = Number(data.settings?.stop_loss_pct ?? 0.5).toFixed(2).replace(/\.00$/, ".0");
    const steps = [
      {
        num: "1", title: "Buy USD/JPY",
        utc: sched.t1_entry_utc,
        cls: t1.status === "OPEN" ? "current" : (t1.status === "CLOSED" ? "done" : (t1.status === "MISSED" ? "missed" : "")),
        detail: t1.entry_fill ? `Filled ${fmtPrice(t1.entry_fill)}` : (t1.status === "MISSED" ? "Missed (not back-filled)" : `Stop ${stopPct}% below entry`),
      },
      {
        num: "2", title: "Sell USD/JPY",
        utc: sched.t1_exit_utc,
        cls: t1.status === "CLOSED" ? "done" : (t1.status === "OPEN" ? "current" : (t1.status === "MISSED" ? "missed" : "")),
        detail: t1.exit_fill ? `Filled ${fmtPrice(t1.exit_fill)} (${changeInfo(t1.net_pl).text})` : "Closes Trade 1",
      },
      {
        num: "3", title: "Short USD/JPY",
        utc: sched.t2_entry_utc,
        cls: t2.status === "OPEN" ? "current" : (t2.status === "CLOSED" ? "done" : (t2.status === "MISSED" ? "missed" : "")),
        detail: t2.entry_fill ? `Filled ${fmtPrice(t2.entry_fill)}` : (t2.status === "MISSED" ? "Missed (not back-filled)" : `Stop ${stopPct}% above entry`),
      },
      {
        num: "4", title: "Cover USD/JPY",
        utc: sched.t2_exit_utc,
        cls: t2.status === "CLOSED" ? "done" : (t2.status === "OPEN" ? "current" : (t2.status === "MISSED" ? "missed" : "")),
        detail: t2.exit_fill ? `Filled ${fmtPrice(t2.exit_fill)} (${changeInfo(t2.net_pl).text})` : "Closes Trade 2",
      },
    ];
    document.getElementById("today-timeline").innerHTML = steps.map((s) => `
      <li class="timeline-step ${s.cls}">
        <div class="step-num">Step ${s.num}</div>
        <div class="step-title">${esc(s.title)}</div>
        <div class="step-time" title="UTC: ${esc(fmtHM(s.utc, 'UTC'))}">${esc(fmtHM(s.utc, "Asia/Tokyo"))} JST · ${esc(fmtHM(s.utc, localIana))} ${esc(localLabel)}</div>
        <div class="step-detail">${esc(s.detail)}</div>
      </li>
    `).join("");

    // Virtual account
    const acc = data.account || {};
    document.getElementById("today-book-label").textContent = `(${data.mode} book)`;
    const accTrust = document.getElementById("today-account-trust");
    const hasCompleted = (acc.completed_sessions || 0) > 0;
    const trustTxt = data.mode === "replay" ? "provisional" : (hasCompleted ? "validated" : "provisional");
    accTrust.textContent = trustTxt;
    accTrust.className = `trust trust-${trustTxt}`;

    document.getElementById("today-balance").textContent = fmtUsd(acc.balance ?? 100);
    document.getElementById("today-balance-inr").textContent = `${fmtInrOnly(acc.balance ?? 100)} · approx — not a live rate`;

    const todayCh = changeInfo(acc.today_net_pl ?? 0, acc.starting_balance ? ((acc.today_net_pl ?? 0) / acc.starting_balance * 100) : 0);
    const tpl = document.getElementById("today-pl");
    tpl.textContent = todayCh.text;
    tpl.className = `metric-val mono ${todayCh.cls}`;
    document.getElementById("today-pl-sub").textContent =
      data.today_session?.state === "SESSION_COMPLETED"
        ? `Gross ${fmtUsd(acc.today_gross_pl, { signed: true })} · Costs ${fmtUsd(acc.today_costs)}`
        : (data.today_session?.state === "SESSION_SKIPPED"
          ? `Skipped: ${data.today_session.skip_reason || "no data"}`
          : "No completed trade today yet.");

    const totCh = changeInfo(acc.total_net_pl ?? 0, acc.total_return_pct ?? 0);
    const ttot = document.getElementById("today-total-pl");
    ttot.textContent = totCh.text;
    ttot.className = `metric-val mono ${totCh.cls}`;
    document.getElementById("today-total-sub").textContent =
      `${acc.completed_sessions || 0} completed session(s) · ${acc.skipped_sessions || 0} skipped`;

    // Why sentences
    const whyBand = document.getElementById("today-why-band");
    const sentences = data.today_session?.report?.trade_sentences || [];
    if (sentences.length && data.today_session?.state && ["SESSION_COMPLETED", "SESSION_SKIPPED"].includes(data.today_session.state)) {
      whyBand.classList.remove("hidden");
      document.getElementById("today-why-list").innerHTML =
        sentences.map((s) => `<p>${esc(s)}</p>`).join("") +
        `<p class="muted"><strong>${esc(data.today_session.report.summary || "")}</strong></p>`;
    } else {
      whyBand.classList.add("hidden");
    }
  }

  function renderWarRoom(data) {
    const wr = document.getElementById("war-room");
    if (wr.classList.contains("hidden")) return;
    const nowMs = data.now_utc ? new Date(data.now_utc).getTime() : Date.now();
    const nowD = new Date(nowMs);
    const localIana = TZ_MAP[STATE.tz] || "Asia/Kolkata";
    const localLabel = TZ_LABEL[STATE.tz] || "IST";
    const subClocks = formatSubClocks(nowD);
    document.getElementById("wr-tokyo-clock").textContent = fmtClock(nowD, "Asia/Tokyo");
    document.getElementById("wr-local-clock").textContent = `${subClocks.left} · ${subClocks.right}`;
    const ns = data.now_strip || {};
    document.getElementById("wr-countdown").textContent = ns.next_event_utc
      ? `Next: ${ns.next_event_label} ${fmtRelTime(ns.next_event_utc, nowMs)}`
      : "";
    const q = data.quote || {};
    document.getElementById("wr-price").textContent = fmtPrice(q.price);
    const b = document.getElementById("wr-quote-badge");
    b.textContent = q.badge || "UNAVAILABLE";
    b.className = "badge " + (q.badge === "LIVE" ? "badge-live" : (q.badge === "STALE" ? "badge-stale" : "badge-blocked"));

    const t1 = data.today_session?.trades?.[0] || {};
    const t2 = data.today_session?.trades?.[1] || {};
    const openT = t2.status === "OPEN" ? t2 : (t1.status === "OPEN" ? t1 : null);
    const posEl = document.getElementById("wr-open-pos");
    if (openT && openT.unrealised) {
      const ch = changeInfo(openT.unrealised.net_pl, openT.unrealised.return_pct);
      posEl.innerHTML = `Open ${esc(openT.side)} · Entry ${esc(fmtPrice(openT.entry_fill))} · Unrealised <strong class="mono">${esc(ch.text)}</strong> (${esc(fmtInrOnly(openT.unrealised.net_pl))}, ${esc(fmtPips(openT.unrealised.pips_mid))})`;
    } else if (openT) {
      posEl.textContent = `Open ${openT.side} · Entry ${fmtPrice(openT.entry_fill)} · awaiting fresh quote for unrealised P/L`;
    } else {
      posEl.textContent = `No open position · State: ${data.engine_state}`;
    }

    const sched = (data.today_session?.schedule) || ns.schedule || {};
    const items = [
      { lbl: "Buy 09:30 JST", sub: `${fmtHM(sched.t1_entry_utc, localIana)} ${localLabel}`, cls: t1.status === "OPEN" ? "wr-active" : (t1.status === "CLOSED" ? "wr-done" : "") },
      { lbl: "Sell 09:55 JST", sub: `${fmtHM(sched.t1_exit_utc, localIana)} ${localLabel}`, cls: t1.status === "CLOSED" ? "wr-done" : (t1.status === "OPEN" ? "wr-active" : "") },
      { lbl: "Short 09:55 JST", sub: `${fmtHM(sched.t2_entry_utc, localIana)} ${localLabel}`, cls: t2.status === "OPEN" ? "wr-active" : (t2.status === "CLOSED" ? "wr-done" : "") },
      { lbl: "Cover 10:30 JST", sub: `${fmtHM(sched.t2_exit_utc, localIana)} ${localLabel}`, cls: t2.status === "CLOSED" ? "wr-done" : (t2.status === "OPEN" ? "wr-active" : "") },
    ];
    document.getElementById("wr-checklist").innerHTML = items.map(
      (i) => `<li class="${i.cls}"><strong>${esc(i.lbl)}</strong><div class="muted">${esc(i.sub)}</div></li>`
    ).join("");
  }

  // ── Backtest ──────────────────────────────────────────────────────────────

  async function loadLatestBacktest() {
    if (STATE.backtest) {
      renderBacktest(STATE.backtest);
      return;
    }
    const res = await fetch("/api/backtest/latest");
    if (!res.ok) return;
    const data = await res.json();
    if (data.backtest) {
      STATE.backtest = data.backtest;
      renderBacktest(data.backtest);
    } else {
      document.getElementById("bt-empty").classList.remove("hidden");
      document.getElementById("bt-results").classList.add("hidden");
    }
  }

  async function runSampleBacktest() {
    const err = document.getElementById("bt-error");
    err.classList.add("hidden");
    toast("Running bundled synthetic sample backtest…");
    const res = await fetch("/api/backtest/sample", { method: "POST" });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      err.textContent = body.detail || "Sample backtest failed.";
      err.classList.remove("hidden");
      return;
    }
    const data = await res.json();
    STATE.backtest = data;
    renderBacktest(data);
    toast("Sample backtest complete (SYNTHETIC data).");
  }

  async function uploadBacktestCsv(file) {
    const err = document.getElementById("bt-error");
    err.classList.add("hidden");
    const fd = new FormData();
    fd.append("file", file);
    fd.append("input_tz", document.getElementById("bt-tz-select").value);
    const res = await fetch("/api/backtest", { method: "POST", body: fd });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      err.textContent = body.detail || "CSV upload failed. Check columns (datetime, open, high, low, close).";
      err.classList.remove("hidden");
      return;
    }
    const data = await res.json();
    STATE.backtest = data;
    renderBacktest(data);
    toast(`Backtest finished: ${data.label}`);
  }

  function renderBacktest(bt) {
    document.getElementById("bt-empty").classList.add("hidden");
    document.getElementById("bt-results").classList.remove("hidden");
    const trust = bt.is_synthetic ? "provisional" : "validated";
    const banner = document.getElementById("bt-dataset-banner");
    banner.className = bt.is_synthetic ? "dataset-banner" : "dataset-banner real";
    banner.innerHTML = bt.is_synthetic
      ? `<strong>SYNTHETIC data — provisional:</strong> ${esc(bt.label)} (${esc(bt.date_range.start)} to ${esc(bt.date_range.end)}, ${bt.date_range.total_candles} candles). Random walk with no fixing effect.`
      : `<strong>Validated CSV history:</strong> ${esc(bt.label)} (${esc(bt.date_range.start)} to ${esc(bt.date_range.end)}, ${bt.date_range.total_candles} candles).`;

    const s = bt.summary;
    const netCh = changeInfo(s.total_net_pl, s.total_return_pct);
    const pfStr = s.profit_factor_infinite ? "∞" : (s.profit_factor === null ? "—" : s.profit_factor.toFixed(2));
    const wrStr = s.win_rate_pct === null ? "—" : `${s.win_rate_pct.toFixed(1)}%`;
    const avgRetStr = s.avg_return_pct === null ? "—" : `${s.avg_return_pct >= 0 ? "+" : "−"}${Math.abs(s.avg_return_pct).toFixed(2)}%`;

    const kpis = [
      { label: "Ending balance", val: fmtUsd(s.ending_balance), sub: `${fmtInrOnly(s.ending_balance)} · started ${fmtUsd(s.starting_balance)}`, explain: "Starting balance plus net P/L of every completed session." },
      { label: "Net P/L", val: netCh.text, cls: netCh.cls, sub: `Gross ${fmtUsd(s.total_gross_pl, { signed: true })} · Costs ${fmtUsd(s.total_costs)}`, explain: "Profit or loss after spread, slippage, and commission." },
      { label: "Win rate", val: wrStr, sub: `${s.winning_trades} wins / ${s.closed_trades} closed trades`, explain: "Share of closed trades that ended with positive net P/L." },
      { label: "Avg return per trade", val: avgRetStr, sub: `${s.completed_sessions} completed · ${s.skipped_sessions} skipped`, explain: "Mean net return % relative to each trade's unleveraged notional." },
      { label: "Profit factor", val: pfStr, sub: `Wins ${fmtUsd(s.gross_wins)} · Losses ${fmtUsd(s.gross_losses)}`, explain: "Gross winning trade P/L divided by absolute losing trade P/L. ∞ means no losses." },
      { label: "Max drawdown", val: s.max_drawdown_usd > 0.005 ? `▼ −${fmtUsd(s.max_drawdown_usd).replace("−", "")} (−${s.max_drawdown_pct.toFixed(1)}%)` : "— $0.00 USD (0.0%)", cls: s.max_drawdown_usd > 0.005 ? "loss" : "flat", sub: "Measured on session-end balance curve", explain: "Largest peak-to-trough drop in account balance across completed sessions." },
    ];
    document.getElementById("bt-kpis").innerHTML = kpis.map((k) => `
      <div class="metric-item">
        <div class="field-label">
          ${esc(k.label)}
          <span class="trust trust-${trust}">${trust}</span>
          <button type="button" class="explain-btn" data-explain="${esc(k.explain)}" aria-label="Explain ${esc(k.label)}">?</button>
        </div>
        <div class="val-line">
          <strong class="metric-val mono ${k.cls || ""}">${esc(k.val)}</strong>
          <button type="button" class="copy-btn" data-copy="${esc(k.val)}" aria-label="Copy ${esc(k.label)}">Copy</button>
        </div>
        <div class="metric-sub">${esc(k.sub)}</div>
      </div>
    `).join("");

    // Chart
    renderEquityChart(s, bt.baselines);

    // Sliders
    const used = bt.settings_used || STATE.settings;
    document.getElementById("slider-spread").value = used.spread_pips;
    document.getElementById("slider-slip").value = used.slippage_pips;
    document.getElementById("slider-spread-val").textContent = `${Number(used.spread_pips).toFixed(1)} pips`;
    document.getElementById("slider-slip-val").textContent = `${Number(used.slippage_pips).toFixed(1)} pips`;
    document.getElementById("bt-breakeven").textContent =
      `Breakeven spread: ${bt.breakeven_spread ? bt.breakeven_spread.label : "—"}`;
    document.getElementById("bt-reprice-out").textContent =
      `At spread ${Number(used.spread_pips).toFixed(1)} pips and slippage ${Number(used.slippage_pips).toFixed(1)} pips/side: net P/L is ${fmtUsd(s.total_net_pl, { signed: true, withInr: true })} (gross ${fmtUsd(s.total_gross_pl, { signed: true })}).`;

    // Baselines table
    const bl = bt.baselines || {};
    const bRows = [
      { name: "Tokyo Fixing strategy", end: s.ending_balance, net: s.total_net_pl, ret: s.total_return_pct },
      { name: bl.do_nothing?.label || "Do nothing", end: bl.do_nothing?.ending_balance ?? s.starting_balance, net: 0, ret: 0 },
      { name: bl.always_buy?.label || "Always buy 09:30→10:30 JST", end: bl.always_buy?.ending_balance ?? s.starting_balance, net: bl.always_buy?.net_pl ?? 0, ret: bl.always_buy?.return_pct ?? 0 },
    ];
    document.querySelector("#bt-baselines-table tbody").innerHTML = bRows.map((r) => {
      const ch = changeInfo(r.net, r.ret);
      return `<tr><td>${esc(r.name)}</td><td class="mono">${esc(fmtUsd(r.end, { withInr: true }))}</td><td class="mono ${ch.cls}">${esc(ch.text)}</td><td class="mono">${r.ret >= 0 ? "+" : "−"}${Math.abs(r.ret).toFixed(1)}%</td></tr>`;
    }).join("");

    // Yearly / monthly
    const fmtPeriodRow = (p) => {
      const ch = changeInfo(p.net_pl, p.return_pct);
      return `<tr><td class="mono">${esc(p.period)}</td><td class="mono">${p.sessions}</td><td class="mono">${p.closed_trades}</td><td class="mono">${p.win_rate_pct === null ? "—" : p.win_rate_pct.toFixed(1) + "%"}</td><td class="mono">${esc(fmtUsd(p.gross_pl, { signed: true }))}</td><td class="mono">${esc(fmtUsd(p.costs))}</td><td class="mono ${ch.cls}">${esc(ch.text)}</td></tr>`;
    };
    document.querySelector("#bt-yearly-table tbody").innerHTML = (bt.yearly || []).map(fmtPeriodRow).join("") || `<tr><td colspan="7" class="muted">No completed sessions.</td></tr>`;
    document.querySelector("#bt-monthly-table tbody").innerHTML = (bt.monthly || []).map(fmtPeriodRow).join("") || `<tr><td colspan="7" class="muted">No completed sessions.</td></tr>`;
    document.querySelector("#bt-skipped-table tbody").innerHTML = (bt.skipped_dates || []).map(
      (sk) => `<tr><td class="mono">${esc(sk.tokyo_date)}</td><td>${esc(sk.reason)}</td></tr>`
    ).join("") || `<tr><td colspan="2" class="muted">No skipped settlement dates.</td></tr>`;

    const warnWrap = document.getElementById("bt-warnings-wrap");
    warnWrap.innerHTML = (bt.warnings || []).length
      ? `<h3>Dataset warnings</h3><ul>${bt.warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>`
      : "";
  }

  function renderEquityChart(summary, baselines) {
    const svg = document.getElementById("bt-equity-svg");
    const tip = document.getElementById("bt-chart-tip");
    const curve = summary.equity_curve || [];
    if (!curve.length) {
      svg.innerHTML = `<text x="20" y="40" fill="#5B6270" font-size="14">No completed sessions to chart.</text>`;
      return;
    }

    const W = 820, H = 300, PAD_L = 62, PAD_R = 16, PAD_T = 18, EQ_H = 190, DD_TOP = 222, DD_H = 54;
    const innerW = W - PAD_L - PAD_R;

    const pts = [{ tokyo_date: "Start", balance_after: summary.starting_balance, drawdown_pct: 0, net_pl: 0 }, ...curve];
    const buyPts = baselines?.always_buy?.equity_curve || [];
    const allVals = pts.map((p) => p.balance_after).concat(buyPts.map((p) => p.balance_after)).concat([summary.starting_balance]);
    let minV = Math.min(...allVals);
    let maxV = Math.max(...allVals);
    if (Math.abs(maxV - minV) < 0.5) { minV -= 0.5; maxV += 0.5; }
    const padV = (maxV - minV) * 0.08;
    minV -= padV; maxV += padV;

    const maxDD = Math.max(1.0, ...pts.map((p) => p.drawdown_pct || 0));
    const xAt = (i) => PAD_L + (i / Math.max(1, pts.length - 1)) * innerW;
    const yEq = (v) => PAD_T + (1 - (v - minV) / (maxV - minV)) * EQ_H;
    const yDD = (dd) => DD_TOP + (dd / maxDD) * DD_H;

    const stratLine = pts.map((p, i) => `${xAt(i).toFixed(1)},${yEq(p.balance_after).toFixed(1)}`).join(" ");
    const ddArea = `M ${xAt(0).toFixed(1)},${DD_TOP} ` +
      pts.map((p, i) => `L ${xAt(i).toFixed(1)},${yDD(p.drawdown_pct || 0).toFixed(1)}`).join(" ") +
      ` L ${xAt(pts.length - 1).toFixed(1)},${DD_TOP} Z`;

    // Align always buy by date
    const buyMap = new Map(buyPts.map((b) => [b.tokyo_date, b.balance_after]));
    let lastBuy = summary.starting_balance;
    const buyCoords = pts.map((p, i) => {
      if (buyMap.has(p.tokyo_date)) lastBuy = buyMap.get(p.tokyo_date);
      return `${xAt(i).toFixed(1)},${yEq(lastBuy).toFixed(1)}`;
    }).join(" ");

    const yZero = yEq(summary.starting_balance);
    svg.innerHTML = `
      <line x1="${PAD_L}" y1="${PAD_T}" x2="${PAD_L}" y2="${PAD_T + EQ_H}" stroke="#D8D6CE"/>
      <line x1="${PAD_L}" y1="${yZero.toFixed(1)}" x2="${W - PAD_R}" y2="${yZero.toFixed(1)}" stroke="#9FA4AE" stroke-dasharray="4 4"/>
      <text x="${PAD_L - 8}" y="${PAD_T + 8}" text-anchor="end" font-size="11" fill="#5B6270" font-family="ui-monospace,monospace">$${maxV.toFixed(2)}</text>
      <text x="${PAD_L - 8}" y="${PAD_T + EQ_H}" text-anchor="end" font-size="11" fill="#5B6270" font-family="ui-monospace,monospace">$${minV.toFixed(2)}</text>
      <polyline points="${buyCoords}" fill="none" stroke="#1F5FA8" stroke-width="1.5" opacity="0.65"/>
      <polyline points="${stratLine}" fill="none" stroke="#14161A" stroke-width="2.2"/>
      <line x1="${PAD_L}" y1="${DD_TOP}" x2="${W - PAD_R}" y2="${DD_TOP}" stroke="#D8D6CE"/>
      <path d="${ddArea}" fill="rgba(192,57,43,0.22)" stroke="#C0392B" stroke-width="1"/>
      <text x="${PAD_L - 8}" y="${DD_TOP + 10}" text-anchor="end" font-size="11" fill="#5B6270">0%</text>
      <text x="${PAD_L - 8}" y="${DD_TOP + DD_H}" text-anchor="end" font-size="11" fill="#C0392B" font-family="ui-monospace,monospace">−${maxDD.toFixed(1)}%</text>
      <line id="eq-hover-line" x1="0" y1="${PAD_T}" x2="0" y2="${DD_TOP + DD_H}" stroke="#1F5FA8" stroke-width="1" stroke-dasharray="3 3" visibility="hidden"/>
      <circle id="eq-hover-dot" cx="0" cy="0" r="4" fill="#14161A" visibility="hidden"/>
      <text x="${PAD_L}" y="${H - 4}" font-size="11" fill="#5B6270" font-family="ui-monospace,monospace">${esc(pts[1]?.tokyo_date || "")}</text>
      <text x="${W - PAD_R}" y="${H - 4}" text-anchor="end" font-size="11" fill="#5B6270" font-family="ui-monospace,monospace">${esc(pts[pts.length - 1]?.tokyo_date || "")}</text>
      <rect id="eq-hit" x="${PAD_L}" y="${PAD_T}" width="${innerW}" height="${DD_TOP + DD_H - PAD_T}" fill="transparent"/>
    `;

    const hit = svg.querySelector("#eq-hit");
    const hLine = svg.querySelector("#eq-hover-line");
    const hDot = svg.querySelector("#eq-hover-dot");
    hit.addEventListener("mousemove", (e) => {
      const rect = svg.getBoundingClientRect();
      const sx = ((e.clientX - rect.left) / rect.width) * W;
      const frac = Math.max(0, Math.min(1, (sx - PAD_L) / innerW));
      const idx = Math.round(frac * (pts.length - 1));
      const p = pts[idx];
      const cx = xAt(idx);
      const cy = yEq(p.balance_after);
      hLine.setAttribute("x1", cx);
      hLine.setAttribute("x2", cx);
      hLine.setAttribute("visibility", "visible");
      hDot.setAttribute("cx", cx);
      hDot.setAttribute("cy", cy);
      hDot.setAttribute("visibility", "visible");
      const ch = changeInfo(p.net_pl);
      tip.innerHTML = `${esc(p.tokyo_date)}<br>Balance: ${esc(fmtUsd(p.balance_after))}<br>Session: ${esc(ch.text)}<br>Drawdown: −${Number(p.drawdown_pct || 0).toFixed(1)}%`;
      tip.classList.remove("hidden");
    });
    hit.addEventListener("mouseleave", () => {
      hLine.setAttribute("visibility", "hidden");
      hDot.setAttribute("visibility", "hidden");
      tip.classList.add("hidden");
    });
  }

  let _repriceTimer = null;
  function scheduleReprice() {
    const spread = Number(document.getElementById("slider-spread").value);
    const slip = Number(document.getElementById("slider-slip").value);
    document.getElementById("slider-spread-val").textContent = `${spread.toFixed(1)} pips`;
    document.getElementById("slider-slip-val").textContent = `${slip.toFixed(1)} pips`;
    clearTimeout(_repriceTimer);
    _repriceTimer = setTimeout(async () => {
      const res = await fetch("/api/backtest/reprice", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ spread_pips: spread, slippage_pips: slip }),
      });
      if (!res.ok) return;
      const d = await res.json();
      const s = d.summary;
      document.getElementById("bt-breakeven").textContent = `Breakeven spread: ${d.breakeven_spread?.label || "—"}`;
      const zeroNote = (spread === 0 && slip === 0 && Number(d.settings_used.commission) === 0)
        ? " — Zero cost check: net equals gross."
        : "";
      document.getElementById("bt-reprice-out").textContent =
        `At spread ${spread.toFixed(1)} pips and slippage ${slip.toFixed(1)} pips/side: net P/L is ${fmtUsd(s.total_net_pl, { signed: true, withInr: true })} (gross ${fmtUsd(s.total_gross_pl, { signed: true })})${zeroNote}`;
    }, 160);
  }

  // ── Analysis ──────────────────────────────────────────────────────────────

  async function loadAnalysis() {
    const mode = document.getElementById("analysis-mode-select").value;
    const res = await fetch(`/api/analysis?mode=${encodeURIComponent(mode)}`);
    if (!res.ok) return;
    const { analysis } = await res.json();
    const empty = document.getElementById("analysis-empty");
    const body = document.getElementById("analysis-body");
    if (!analysis || analysis.counts.completed_sessions === 0) {
      empty.classList.remove("hidden");
      body.classList.add("hidden");
      return;
    }
    empty.classList.add("hidden");
    body.classList.remove("hidden");

    const trustEl = document.getElementById("analysis-trust");
    trustEl.textContent = analysis.trust;
    trustEl.className = `trust trust-${analysis.trust}`;

    document.getElementById("analysis-sample-line").textContent = analysis.confidence.sample_size_sentence;

    // Confidence SVG range bars
    const hit = analysis.confidence.hit_rate_combined;
    const np = analysis.confidence.net_profit_per_trade;
    const hitBar = hit.point_pct !== null ? renderRangeSvg(0, 100, hit.low_pct, hit.point_pct, hit.high_pct, 50, "50% coin flip", "%") : "";
    const minP = np.low !== null ? Math.min(-0.15, np.low * 1.25) : -0.5;
    const maxP = np.high !== null ? Math.max(0.15, np.high * 1.25) : 0.5;
    const profitBar = np.point !== null ? renderRangeSvg(minP, maxP, np.low, np.point, np.high, 0, "$0.00", "$") : "";

    document.getElementById("analysis-ci-charts").innerHTML = `
      <div class="ci-block">
        <div class="ci-block-title"><strong>Combined directional hit rate (95% Wilson range)</strong><span class="mono">${hit.point_pct?.toFixed(1)}% [range ${hit.low_pct?.toFixed(1)}% – ${hit.high_pct?.toFixed(1)}%] · n=${hit.n}</span></div>
        ${hitBar}
      </div>
      <div class="ci-block">
        <div class="ci-block-title"><strong>Mean net profit per trade (95% bootstrap range)</strong><span class="mono">${fmtUsd(np.point, { signed: true })} [range ${fmtUsd(np.low, { signed: true })} – ${fmtUsd(np.high, { signed: true })}] · n=${np.n}</span></div>
        ${profitBar}
      </div>
    `;

    const disEl = document.getElementById("analysis-disagree");
    if (analysis.disagreement_note) {
      disEl.textContent = analysis.disagreement_note;
      disEl.classList.remove("hidden");
    } else {
      disEl.classList.add("hidden");
    }

    const dirQs = analysis.six_questions.filter((q) => q.kind === "direction");
    document.getElementById("analysis-direction-list").innerHTML = dirQs.map((q) => {
      const avgPart = q.avg_pips !== undefined && q.avg_pips !== null ? ` · avg ${fmtPips(q.avg_pips)}` : "";
      return `<div class="qa-row"><div><div class="qa-q">${esc(q.question)}</div><div class="qa-note">${esc(q.note)}</div></div><div class="qa-val">${q.pct === null ? "—" : q.pct.toFixed(1) + "%"} (${q.hits}/${q.total})${esc(avgPart)}</div></div>`;
    }).join("");

    const pq = analysis.six_questions.find((q) => q.kind === "profitability");
    const pfStr = pq.profit_factor_infinite ? "∞" : (pq.profit_factor === null ? "—" : pq.profit_factor.toFixed(2));
    const ch = changeInfo(pq.net_pl, pq.return_pct);
    document.getElementById("analysis-profit-list").innerHTML = `
      <div class="qa-row"><div><div class="qa-q">${esc(pq.question)}</div><div class="qa-note">${esc(pq.note)}</div></div><div class="qa-val ${ch.cls}">${esc(ch.text)}</div></div>
      <div class="qa-row"><div><div class="qa-q">Profitable sessions</div><div class="qa-note">Sessions where net P/L after costs was above $0.00 USD.</div></div><div class="qa-val">${pq.pct_profitable_sessions === null ? "—" : pq.pct_profitable_sessions.toFixed(1) + "%"} (${pq.profitable_sessions}/${pq.total_sessions})</div></div>
      <div class="qa-row"><div><div class="qa-q">Cost drag and profit factor</div><div class="qa-note">Gross ${esc(fmtUsd(pq.gross_pl, { signed: true }))} minus costs ${esc(fmtUsd(pq.costs))}.</div></div><div class="qa-val">PF ${esc(pfStr)}</div></div>
    `;
  }

  function renderRangeSvg(min, max, low, point, high, refVal, refLabel, unit) {
    const W = 760, H = 56, PL = 18, PR = 18;
    const x = (v) => PL + Math.max(0, Math.min(1, (v - min) / (max - min || 1))) * (W - PL - PR);
    const fmtTick = (v) => unit === "%" ? `${v.toFixed(0)}%` : fmtUsd(v, { signed: true }).replace(" USD", "");
    return `<svg viewBox="0 0 ${W} ${H}" aria-label="95% confidence range">
      <line x1="${PL}" y1="26" x2="${W - PR}" y2="26" stroke="#D8D6CE" stroke-width="2"/>
      <line x1="${x(refVal)}" y1="8" x2="${x(refVal)}" y2="42" stroke="#5B6270" stroke-dasharray="3 3"/>
      <text x="${x(refVal)}" y="52" text-anchor="middle" font-size="11" fill="#5B6270">${esc(refLabel)}</text>
      <rect x="${x(low)}" y="19" width="${Math.max(2, x(high) - x(low))}" height="14" fill="#1F5FA8" opacity="0.28"/>
      <line x1="${x(low)}" y1="14" x2="${x(low)}" y2="38" stroke="#1F5FA8" stroke-width="2"/>
      <line x1="${x(high)}" y1="14" x2="${x(high)}" y2="38" stroke="#1F5FA8" stroke-width="2"/>
      <circle cx="${x(point)}" cy="26" r="5" fill="#14161A"/>
      <text x="${PL}" y="52" font-size="11" fill="#5B6270" font-family="ui-monospace,monospace">${esc(fmtTick(min))}</text>
      <text x="${W - PR}" y="52" text-anchor="end" font-size="11" fill="#5B6270" font-family="ui-monospace,monospace">${esc(fmtTick(max))}</text>
    </svg>`;
  }

  // ── Lab: Audit ────────────────────────────────────────────────────────────

  async function loadAuditDates() {
    const sel = document.getElementById("audit-date-select");
    const res = await fetch("/api/lab/audit/dates");
    if (!res.ok) return;
    const data = await res.json();
    const dates = (data.dates || []).filter((d) => d.has_0930);
    if (!dates.length) {
      document.getElementById("audit-content").innerHTML = `<div class="empty-state"><p>No auditable settlement dates loaded. Run the bundled sample backtest first.</p></div>`;
      return;
    }
    const prev = sel.value;
    sel.innerHTML = dates.map((d) => `<option value="${esc(d.tokyo_date)}">${esc(d.tokyo_date)} (${esc(d.quality)})</option>`).join("");
    if (prev && dates.some((d) => d.tokyo_date === prev)) sel.value = prev;
    STATE.auditRevealed = false;
    loadAudit();
  }

  async function loadAudit() {
    const dateVal = document.getElementById("audit-date-select").value;
    if (!dateVal) return;
    const res = await fetch(`/api/lab/audit?date=${encodeURIComponent(dateVal)}&reveal=${STATE.auditRevealed}`);
    if (!res.ok) return;
    const data = await res.json();
    document.getElementById("btn-audit-reveal").classList.toggle("hidden", data.revealed);
    document.getElementById("btn-audit-hide").classList.toggle("hidden", !data.revealed);

    const dq = data.decision_quote;
    const dqHtml = dq
      ? `<div class="band"><h3>Decision instant: 09:30:00 JST (${esc(dq.hm_ist)} IST)</h3>
         <p class="mono">Entry mid (09:30 candle open): <strong>${esc(fmtPrice(dq.entry_mid_open))}</strong> · Long entry fill: <strong>${esc(fmtPrice(dq.entry_fill))}</strong> · Stop: <strong>${esc(fmtPrice(dq.stop_price))}</strong></p>
         <p class="muted">${esc(dq.explanation)}</p></div>`
      : `<p class="muted">No 09:30 JST candle present for this date.</p>`;

    const beforeRows = (data.candles_before_decision || []).map(
      (c) => `<tr><td class="mono">${esc(c.hm_jst)} JST</td><td class="mono">${esc(c.open.toFixed(3))}</td><td class="mono">${esc(c.high.toFixed(3))}</td><td class="mono">${esc(c.low.toFixed(3))}</td><td class="mono">${esc(c.close.toFixed(3))}</td><td>${esc(c.note)}</td></tr>`
    ).join("");

    let futureHtml = `<div class="label-strip">${esc(data.hidden_notice)}</div>`;
    if (data.revealed && data.future_candles) {
      const fRows = data.future_candles.map(
        (c) => `<tr><td class="mono">${esc(c.hm_jst)} JST</td><td class="mono">${esc(c.open.toFixed(3))}</td><td class="mono">${esc(c.high.toFixed(3))}</td><td class="mono">${esc(c.low.toFixed(3))}</td><td class="mono">${esc(c.close.toFixed(3))}</td><td>${esc(c.note)}</td></tr>`
      ).join("");
      const outcome = data.session_outcome;
      const summaryLine = outcome?.report?.summary || "";
      futureHtml = `<div class="band"><h3>Revealed future (09:30–10:30 JST)</h3><p><strong>${esc(summaryLine)}</strong></p>
        <div class="table-wrap"><table><thead><tr><th>Time</th><th>Open</th><th>High</th><th>Low</th><th>Close</th><th>Role</th></tr></thead><tbody>${fRows}</tbody></table></div></div>`;
    }

    document.getElementById("audit-content").innerHTML = `
      <div class="label-strip">Trust: ${esc(data.trust)} · Dataset: ${esc(data.dataset_label)} · Cutoff: ${esc(data.decision_cutoff_jst)} JST</div>
      <div class="band"><h3>Quotes visible before 09:30:00 JST</h3>
        <div class="table-wrap"><table><thead><tr><th>Time</th><th>Open</th><th>High</th><th>Low</th><th>Close</th><th>Note</th></tr></thead><tbody>${beforeRows || '<tr><td colspan="6" class="muted">No pre-09:30 candles.</td></tr>'}</tbody></table></div>
      </div>
      ${dqHtml}
      ${futureHtml}
    `;
  }

  // ── Lab: Variants ─────────────────────────────────────────────────────────

  async function loadVariantOptions() {
    const res = await fetch("/api/lab/variants/options");
    if (!res.ok) return;
    const { options } = await res.json();
    const wrap = document.getElementById("variant-checkboxes");
    if (!wrap.children.length) {
      wrap.innerHTML = options.map((o) => `
        <label class="check-item">
          <input type="checkbox" data-variant="${esc(o.key)}">
          <span><strong>${esc(o.label)}</strong><small>${esc(o.detail)}</small></span>
        </label>
      `).join("");
    }
  }

  async function runVariants() {
    const payload = {};
    document.querySelectorAll("#variant-checkboxes input[data-variant]").forEach((cb) => {
      payload[cb.dataset.variant] = cb.checked;
    });
    const res = await fetch("/api/lab/variants", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!res.ok) return;
    const data = await res.json();
    const o = data.original.summary;
    const v = data.variant.summary;
    const oc = changeInfo(o.total_net_pl, o.total_return_pct);
    const vc = changeInfo(v.total_net_pl, v.total_return_pct);
    const dc = changeInfo(data.delta.net_pl_diff, data.delta.return_pct_diff);
    document.getElementById("variant-results").innerHTML = `
      <div class="table-wrap">
        <table>
          <thead><tr><th>Metric</th><th>Original (unchanged)</th><th>Variant (${data.active_labels.length || 0} rule change(s))</th></tr></thead>
          <tbody>
            <tr><td>Ending balance</td><td class="mono">${esc(fmtUsd(o.ending_balance, { withInr: true }))}</td><td class="mono">${esc(fmtUsd(v.ending_balance, { withInr: true }))}</td></tr>
            <tr><td>Net P/L</td><td class="mono ${oc.cls}">${esc(oc.text)}</td><td class="mono ${vc.cls}">${esc(vc.text)}</td></tr>
            <tr><td>Closed trades</td><td class="mono">${o.closed_trades}</td><td class="mono">${v.closed_trades}</td></tr>
            <tr><td>Win rate</td><td class="mono">${o.win_rate_pct === null ? "—" : o.win_rate_pct.toFixed(1) + "%"}</td><td class="mono">${v.win_rate_pct === null ? "—" : v.win_rate_pct.toFixed(1) + "%"}</td></tr>
            <tr><td>Max drawdown</td><td class="mono">−${o.max_drawdown_pct.toFixed(1)}%</td><td class="mono">−${v.max_drawdown_pct.toFixed(1)}%</td></tr>
            <tr><td>Difference vs original</td><td>—</td><td class="mono ${dc.cls}">${esc(dc.text)}</td></tr>
          </tbody>
        </table>
      </div>
    `;
  }

  // ── Lab: Seasonality ──────────────────────────────────────────────────────

  function heatBg(val) {
    if (val === null || val === undefined) return "background:#EFECE5;";
    const mag = Math.min(1, Math.abs(val) / 8.0);
    if (val > 0) return `background:rgba(14,124,90,${(0.08 + mag * 0.28).toFixed(2)});`;
    if (val < 0) return `background:rgba(192,57,43,${(0.08 + mag * 0.28).toFixed(2)});`;
    return "background:#F7F6F2;";
  }

  async function loadSeasonality() {
    const res = await fetch("/api/lab/seasonality");
    if (!res.ok) return;
    const d = await res.json();
    if (!d.total_days) {
      document.getElementById("seasonality-content").innerHTML = `<div class="empty-state"><p>No dataset loaded yet.</p></div>`;
      return;
    }

    const renderHeat = (rows) => `<div class="heat-grid">${rows.map((r) => `
      <div class="heat-cell" style="${heatBg(r.pre_pips)}">
        <div class="hc-lbl">${esc(r.label)}</div>
        <div>Pre: ${esc(fmtPips(r.pre_pips))}</div>
        <div>Post: ${esc(fmtPips(r.post_pips))}</div>
        <div class="hc-n">n=${r.pre_n}</div>
      </div>`).join("")}</div>`;

    const path = d.intraday_path || [];
    const W = 800, H = 220, PL = 50, PR = 18, PT = 16, PB = 34;
    const vals = path.flatMap((p) => [p.all_days_pips, p.settlement_days_pips]).filter((v) => v !== null);
    let minV = Math.min(-1, ...vals), maxV = Math.max(1, ...vals);
    const xAt = (i) => PL + (i / Math.max(1, path.length - 1)) * (W - PL - PR);
    const yAt = (v) => PT + (1 - (v - minV) / (maxV - minV || 1)) * (H - PT - PB);
    const allPts = path.map((p, i) => p.all_days_pips !== null ? `${xAt(i).toFixed(1)},${yAt(p.all_days_pips).toFixed(1)}` : "").filter(Boolean).join(" ");
    const setPts = path.map((p, i) => p.settlement_days_pips !== null ? `${xAt(i).toFixed(1)},${yAt(p.settlement_days_pips).toFixed(1)}` : "").filter(Boolean).join(" ");
    const fixX = xAt(path.findIndex((p) => p.hm_jst === "09:55"));

    document.getElementById("seasonality-content").innerHTML = `
      <p class="muted">${esc(d.note)} (${d.days_with_fixing_window} days in CSV, ${d.settlement_days_used} settlement days).</p>
      <h3>By month (Pre: 09:30→09:55 JST · Post: 09:55→10:30 JST)</h3>
      ${renderHeat(d.by_month)}
      <h3>By weekday</h3>
      ${renderHeat(d.by_weekday)}
      <h3>By year</h3>
      ${renderHeat(d.by_year)}
      <h3>Average intraday path (09:00–11:00 JST, pips from 09:00 open)</h3>
      <div class="chart-wrap">
        <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Average 5-minute intraday path around Tokyo fixing">
          <line x1="${PL}" y1="${yAt(0)}" x2="${W - PR}" y2="${yAt(0)}" stroke="#9FA4AE" stroke-dasharray="4 4"/>
          ${fixX >= PL ? `<line x1="${fixX}" y1="${PT}" x2="${fixX}" y2="${H - PB}" stroke="#8F5B0C" stroke-dasharray="3 3"/><text x="${fixX + 4}" y="${PT + 12}" font-size="11" fill="#8F5B0C">09:55 fix</text>` : ""}
          <polyline points="${allPts}" fill="none" stroke="#14161A" stroke-width="2"/>
          <polyline points="${setPts}" fill="none" stroke="#1F5FA8" stroke-width="1.6" opacity="0.8"/>
          <text x="${PL - 6}" y="${PT + 10}" text-anchor="end" font-size="11" fill="#5B6270">${maxV.toFixed(1)}p</text>
          <text x="${PL - 6}" y="${H - PB}" text-anchor="end" font-size="11" fill="#5B6270">${minV.toFixed(1)}p</text>
          <text x="${PL}" y="${H - 10}" font-size="11" fill="#5B6270">09:00</text>
          <text x="${W - PR}" y="${H - 10}" text-anchor="end" font-size="11" fill="#5B6270">11:00 JST</text>
        </svg>
        <div class="legend-row">
          <span><i class="swatch sw-strategy"></i>All days in CSV</span>
          <span><i class="swatch sw-buy"></i>Settlement dates only</span>
        </div>
      </div>
    `;
  }

  // ── Lab: Rewind ───────────────────────────────────────────────────────────

  async function loadRewindDates() {
    const sel = document.getElementById("rewind-date-select");
    const res = await fetch("/api/lab/rewind/dates");
    if (!res.ok) return;
    const { dates } = await res.json();
    if (!dates || !dates.length) {
      sel.innerHTML = `<option value="">None recorded</option>`;
      document.getElementById("rewind-content").innerHTML =
        `<div class="empty-state"><p>No recorded tick tape yet. Ticks are captured during 09:20–10:40 JST when running live or replay mode (<code>DATA_SOURCE=replay</code>).</p></div>`;
      return;
    }
    sel.innerHTML = dates.map((d) => `<option value="${esc(d.session_date)}">${esc(d.session_date)} (${d.count} ticks, ${esc(d.source)})</option>`).join("");
  }

  async function playRewind() {
    stopRewind();
    const dateStr = document.getElementById("rewind-date-select").value;
    if (!dateStr) return;
    const res = await fetch(`/api/lab/rewind/${encodeURIComponent(dateStr)}`);
    if (!res.ok) {
      const b = await res.json().catch(() => ({}));
      document.getElementById("rewind-content").innerHTML = `<div class="inline-error">${esc(b.detail || "Could not load tick tape.")}</div>`;
      return;
    }
    const data = await res.json();
    STATE.rewindData = data;
    STATE.rewindIdx = 0;
    const speedVal = document.getElementById("rewind-speed-select").value;
    document.getElementById("rewind-content").innerHTML = `
      <div id="rewind-summary" class="muted" style="margin-bottom:8px;">Playing ${data.tick_count} recorded tick(s)…</div>
      <div id="rewind-tape" class="tick-tape"></div>
    `;
    const tape = document.getElementById("rewind-tape");
    const stepOnce = () => {
      if (STATE.rewindIdx >= data.timeline.length) {
        stopRewind();
        const sess = data.session;
        const ch = sess ? changeInfo(sess.net_pl) : { text: "—" };
        document.getElementById("rewind-summary").textContent =
          `Finished ${data.session_date} · Final state: ${data.final_state} · Net P/L: ${ch.text}`;
        return;
      }
      const item = data.timeline[STATE.rewindIdx++];
      const row = document.createElement("div");
      row.className = "tick-row" + (item.events?.length ? " event-row" : "");
      const evtText = (item.events || []).map((e) => e.message).join(" · ") || "";
      row.innerHTML = `<span>${esc(item.hm_jst)}</span><span>${esc(fmtPrice(item.price))}</span><span>${esc(item.state)}</span><span>${esc(evtText)}</span>`;
      tape.appendChild(row);
      tape.scrollTop = tape.scrollHeight;
    };
    if (speedVal === "instant") {
      while (STATE.rewindIdx < data.timeline.length) stepOnce();
    } else {
      const ms = Math.max(40, Math.round(800 / Number(speedVal)));
      stepOnce();
      STATE.rewindTimer = setInterval(stepOnce, ms);
    }
  }

  function stopRewind() {
    if (STATE.rewindTimer) {
      clearInterval(STATE.rewindTimer);
      STATE.rewindTimer = null;
    }
  }

  // ── History ───────────────────────────────────────────────────────────────

  async function loadHistory() {
    const mode = document.getElementById("history-mode-select").value;
    document.getElementById("btn-export-csv").href = `/api/sessions.csv?mode=${encodeURIComponent(mode)}`;
    const res = await fetch(`/api/sessions?mode=${encodeURIComponent(mode)}`);
    if (!res.ok) return;
    const { sessions } = await res.json();
    const empty = document.getElementById("history-empty");
    const wrap = document.getElementById("history-table-wrap");
    if (!sessions.length) {
      empty.classList.remove("hidden");
      wrap.classList.add("hidden");
      return;
    }
    empty.classList.add("hidden");
    wrap.classList.remove("hidden");
    const tbody = document.querySelector("#history-table tbody");
    tbody.innerHTML = sessions.slice().reverse().map((s) => {
      const trust = s.state === "SESSION_SKIPPED" ? "blocked" : ((s.is_synthetic || s.mode === "replay") ? "provisional" : "validated");
      const ch = changeInfo(s.net_pl);
      const qBadge = s.quality?.badge ? ` <span class="badge badge-${esc(s.quality.badge)}">${esc(s.quality.badge)}</span>` : "";
      return `
        <tr>
          <td class="mono">${esc(s.tokyo_date)}${qBadge}</td>
          <td>${esc(s.mode)}</td>
          <td class="mono">${esc(s.state)}</td>
          <td><span class="trust trust-${trust}">${trust}</span></td>
          <td class="mono nowrap ${ch.cls}">${s.state === "SESSION_SKIPPED" ? "— skipped" : esc(ch.text)}</td>
          <td class="mono nowrap">${esc(fmtUsd(s.balance_after, { withInr: true }))}</td>
          <td>
            <div class="row-actions">
              <a class="btn-secondary" href="/api/sessions/${s.id}/report" target="_blank" rel="noopener">Report card</a>
              <button type="button" class="btn-secondary btn-note-toggle" data-date="${esc(s.tokyo_date)}">${s.note ? "Edit note" : "Add note"}</button>
            </div>
          </td>
        </tr>
        <tr class="journal-row hidden" id="journal-${esc(s.tokyo_date)}-${s.id}">
          <td colspan="7">
            <div class="journal-box">
              <textarea data-note-date="${esc(s.tokyo_date)}" placeholder="Write a short observation about this session…">${esc(s.note || "")}</textarea>
              <button type="button" class="btn-primary btn-save-note" data-note-date="${esc(s.tokyo_date)}">Save note</button>
            </div>
          </td>
        </tr>
      `;
    }).join("");

    tbody.querySelectorAll(".btn-note-toggle").forEach((btn) => {
      btn.addEventListener("click", () => {
        const row = btn.closest("tr").nextElementSibling;
        row.classList.toggle("hidden");
      });
    });
    tbody.querySelectorAll(".btn-save-note").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const d = btn.dataset.noteDate;
        const txt = btn.previousElementSibling.value;
        const r = await fetch(`/api/notes/${encodeURIComponent(d)}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text: txt }),
        });
        if (r.ok) { toast(`Saved note for ${d}.`); loadHistory(); }
      });
    });
  }

  async function fetchRealHistory() {
    const out = document.getElementById("fetch-status");
    const days = Number(document.getElementById("fetch-days").value || 30);
    out.className = "inline-note";
    out.textContent = `Requesting ${days} days of USD/JPY 5-minute data from Twelve Data…`;
    out.classList.remove("hidden");
    const res = await fetch("/api/history/fetch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ days, load_into_backtest: true }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      out.className = "inline-error";
      out.textContent = data.detail || "History download failed.";
      return;
    }
    const qs = data.quality_summary || {};
    STATE.backtest = null;
    out.className = "dataset-banner real";
    out.innerHTML = `Downloaded <strong>${data.total_bars}</strong> bars (${esc(data.date_range.start)} → ${esc(data.date_range.end)}). Quality badges: <span class="badge badge-good">good: ${qs.good || 0}</span> <span class="badge badge-ok">ok: ${qs.ok || 0}</span> <span class="badge badge-poor">poor: ${qs.poor || 0}</span>. Loaded into Backtest.`;
    loadHistory();
  }

  // ── Settings & Backup ─────────────────────────────────────────────────────

  async function openSettings() {
    const res = await fetch("/api/settings");
    if (res.ok) {
      const { settings } = await res.json();
      const form = document.getElementById("settings-form");
      for (const [k, v] of Object.entries(settings)) {
        if (form.elements[k]) form.elements[k].value = v;
      }
    }
    document.getElementById("settings-error").classList.add("hidden");
    document.getElementById("settings-backdrop").classList.remove("hidden");
    document.getElementById("settings-panel").classList.remove("hidden");
  }

  function closeSettings() {
    document.getElementById("settings-backdrop").classList.add("hidden");
    document.getElementById("settings-panel").classList.add("hidden");
  }

  async function saveSettings(e) {
    e.preventDefault();
    const err = document.getElementById("settings-error");
    err.classList.add("hidden");
    const form = e.target;
    const payload = {};
    for (const el of form.elements) {
      if (el.name) payload[el.name] = Number(el.value);
    }
    const res = await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) {
      err.textContent = body.detail || "Invalid setting value.";
      err.classList.remove("hidden");
      return;
    }
    STATE.settings = body.settings;
    closeSettings();
    toast("Settings saved.");
    refreshState();
  }

  async function restoreBackup(file) {
    const out = document.getElementById("restore-status");
    const fd = new FormData();
    fd.append("file", file);
    const res = await fetch("/api/restore", { method: "POST", body: fd });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) {
      out.className = "inline-error";
      out.textContent = body.detail || "Restore failed.";
      out.classList.remove("hidden");
      return;
    }
    out.className = "dataset-banner real";
    out.textContent = `Restored ${body.restored.sessions_restored} session(s), ${body.restored.backtest_runs_restored} run(s), ${body.restored.ticks_restored} tick(s), and ${body.restored.notes_restored} note(s).`;
    out.classList.remove("hidden");
    STATE.backtest = null;
    refreshState();
  }

  // ── Tour ──────────────────────────────────────────────────────────────────

  function showTour(step = 0) {
    STATE.tourStep = Math.max(0, Math.min(TOUR_CARDS.length - 1, step));
    const card = TOUR_CARDS[STATE.tourStep];
    document.getElementById("tour-progress").textContent = `Card ${STATE.tourStep + 1} of ${TOUR_CARDS.length}`;
    document.getElementById("tour-title").textContent = card.title;
    document.getElementById("tour-body").textContent = card.body;
    document.getElementById("btn-tour-prev").disabled = STATE.tourStep === 0;
    document.getElementById("btn-tour-next").textContent = STATE.tourStep === TOUR_CARDS.length - 1 ? "Done" : "Next";
    document.getElementById("tour-backdrop").classList.remove("hidden");
    document.getElementById("tour-modal").classList.remove("hidden");
  }

  function closeTour() {
    localStorage.setItem("tfs_tour_done", "1");
    document.getElementById("tour-backdrop").classList.add("hidden");
    document.getElementById("tour-modal").classList.add("hidden");
  }

  // ── Event wiring ──────────────────────────────────────────────────────────

  function init() {
    document.querySelectorAll(".tab-btn").forEach((b) => {
      b.addEventListener("click", () => setTab(b.dataset.tab));
    });
    document.querySelectorAll(".tz-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tz === STATE.tz);
      b.addEventListener("click", () => setTz(b.dataset.tz));
    });
    document.querySelectorAll(".subtab-btn").forEach((b) => {
      b.addEventListener("click", () => activateLabTab(b.dataset.lab));
    });

    // Global click delegation for copy & explain
    document.body.addEventListener("click", (e) => {
      const copyBtn = e.target.closest(".copy-btn");
      if (copyBtn) {
        const val = copyBtn.dataset.copyTarget
          ? document.getElementById(copyBtn.dataset.copyTarget)?.textContent
          : copyBtn.dataset.copy;
        if (val) copyText(val.trim());
        return;
      }
      const expBtn = e.target.closest(".explain-btn");
      if (expBtn) {
        document.getElementById("explain-text").textContent = expBtn.dataset.explain;
        document.getElementById("explain-box").classList.remove("hidden");
      }
    });
    document.getElementById("btn-close-explain").addEventListener("click", () => {
      document.getElementById("explain-box").classList.add("hidden");
    });

    // Dismiss since banner
    document.getElementById("btn-dismiss-since").addEventListener("click", () => {
      const b = document.getElementById("since-banner");
      b.classList.add("hidden");
      b.dataset.dismissed = "1";
      localStorage.setItem("tfs_last_seen", new Date().toISOString());
    });

    // Settings
    document.getElementById("btn-settings").addEventListener("click", openSettings);
    document.getElementById("btn-close-settings").addEventListener("click", closeSettings);
    document.getElementById("settings-backdrop").addEventListener("click", closeSettings);
    document.getElementById("settings-form").addEventListener("submit", saveSettings);
    document.getElementById("btn-restore-backup").addEventListener("click", () => {
      document.getElementById("restore-file-input").click();
    });
    document.getElementById("restore-file-input").addEventListener("change", (e) => {
      if (e.target.files?.[0]) restoreBackup(e.target.files[0]);
      e.target.value = "";
    });

    // War room
    document.getElementById("btn-war-room").addEventListener("click", () => {
      document.getElementById("war-room").classList.remove("hidden");
      if (STATE.appState) renderWarRoom(STATE.appState);
    });
    document.getElementById("wr-close-btn").addEventListener("click", () => {
      document.getElementById("war-room").classList.add("hidden");
    });
    document.getElementById("wr-sound-toggle").addEventListener("change", (e) => {
      STATE.soundEnabled = e.target.checked;
      if (STATE.soundEnabled) playBeep("info");
    });
    document.getElementById("wr-mute-btn").addEventListener("click", (e) => {
      STATE.muted = !STATE.muted;
      e.target.textContent = STATE.muted ? "Unmute" : "Mute";
    });
    document.getElementById("wr-notify-btn").addEventListener("click", async (e) => {
      if (!("Notification" in window)) {
        toast("Browser notifications are not supported here.");
        return;
      }
      const perm = await Notification.requestPermission();
      STATE.notificationsEnabled = perm === "granted";
      e.target.textContent = STATE.notificationsEnabled ? "Notifications on" : "Notifications blocked";
    });

    // Backtest
    document.getElementById("btn-run-sample").addEventListener("click", runSampleBacktest);
    document.getElementById("btn-run-sample-empty").addEventListener("click", runSampleBacktest);
    document.getElementById("btn-pick-csv").addEventListener("click", () => {
      document.getElementById("bt-file-input").click();
    });
    document.getElementById("bt-file-input").addEventListener("change", (e) => {
      if (e.target.files?.[0]) uploadBacktestCsv(e.target.files[0]);
      e.target.value = "";
    });
    const dz = document.getElementById("csv-dropzone");
    dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("drag-over"); });
    dz.addEventListener("dragleave", () => dz.classList.remove("drag-over"));
    dz.addEventListener("drop", (e) => {
      e.preventDefault();
      dz.classList.remove("drag-over");
      const f = e.dataTransfer?.files?.[0];
      if (f) uploadBacktestCsv(f);
    });
    document.getElementById("slider-spread").addEventListener("input", scheduleReprice);
    document.getElementById("slider-slip").addEventListener("input", scheduleReprice);

    // Analysis
    document.getElementById("analysis-mode-select").addEventListener("change", loadAnalysis);

    // Lab
    document.getElementById("audit-date-select").addEventListener("change", () => {
      STATE.auditRevealed = false;
      loadAudit();
    });
    document.getElementById("btn-audit-reveal").addEventListener("click", () => {
      STATE.auditRevealed = true;
      loadAudit();
    });
    document.getElementById("btn-audit-hide").addEventListener("click", () => {
      STATE.auditRevealed = false;
      loadAudit();
    });
    document.getElementById("btn-run-variants").addEventListener("click", runVariants);
    document.getElementById("btn-rewind-play").addEventListener("click", playRewind);
    document.getElementById("btn-rewind-reset").addEventListener("click", () => {
      stopRewind();
      document.getElementById("rewind-content").innerHTML = "";
    });

    // History
    document.getElementById("history-mode-select").addEventListener("change", loadHistory);
    document.getElementById("btn-fetch-history").addEventListener("click", fetchRealHistory);
    document.getElementById("btn-clear-book").addEventListener("click", () => {
      const m = document.getElementById("history-mode-select").value;
      document.getElementById("clear-confirm-text").textContent = `Clear sessions in the '${m}' book? This cannot be undone.`;
      document.getElementById("clear-confirm").classList.remove("hidden");
    });
    document.getElementById("btn-clear-no").addEventListener("click", () => {
      document.getElementById("clear-confirm").classList.add("hidden");
    });
    document.getElementById("btn-clear-yes").addEventListener("click", async () => {
      const m = document.getElementById("history-mode-select").value;
      await fetch("/api/sessions/clear", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode: m }),
      });
      document.getElementById("clear-confirm").classList.add("hidden");
      if (m === "all" || m === "backtest") STATE.backtest = null;
      toast(`Cleared '${m}' book.`);
      loadHistory();
      refreshState();
    });

    // Tour
    document.getElementById("btn-tour").addEventListener("click", () => showTour(0));
    document.getElementById("btn-tour-skip").addEventListener("click", closeTour);
    document.getElementById("tour-backdrop").addEventListener("click", closeTour);
    document.getElementById("btn-tour-prev").addEventListener("click", () => showTour(STATE.tourStep - 1));
    document.getElementById("btn-tour-next").addEventListener("click", () => {
      if (STATE.tourStep >= TOUR_CARDS.length - 1) closeTour();
      else showTour(STATE.tourStep + 1);
    });

    // Esc closes overlays
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        closeSettings();
        closeTour();
        document.getElementById("war-room").classList.add("hidden");
        document.getElementById("explain-box").classList.add("hidden");
      }
    });

    // Clock tick every second (uses real wall clock for live mode, server simulated clock for replay)
    setInterval(() => {
      if (!STATE.appState || STATE.appState.mode === "replay") return;
      const now = new Date();
      const subClocks = formatSubClocks(now);
      document.getElementById("today-tokyo-clock").textContent = fmtClock(now, "Asia/Tokyo");
      document.getElementById("today-local-clock").textContent = subClocks.left;
      document.getElementById("today-utc-clock").textContent = subClocks.right;
      if (!document.getElementById("war-room").classList.contains("hidden")) {
        document.getElementById("wr-tokyo-clock").textContent = fmtClock(now, "Asia/Tokyo");
        document.getElementById("wr-local-clock").textContent = `${subClocks.left} · ${subClocks.right}`;
      }
    }, 1000);

    setTab(STATE.tab);
    refreshState();
    connectWs();

    if (!localStorage.getItem("tfs_tour_done")) {
      showTour(0);
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
