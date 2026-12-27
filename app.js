const state = {
  snapshots: [],
  selectedDateIso: null,
  portfolioTickers: [],
};

function byId(id) {
  return document.getElementById(id);
}

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

async function fetchJson(url) {
  const response = await fetch(url, { cache: "no-store" });
  if (!response.ok) {
    throw new Error(`${url} returned ${response.status}`);
  }
  return response.json();
}

function dedupeSnapshots(items) {
  const map = new Map();
  for (const item of items) {
    const dateIso = snapshotDateIso(item);
    if (!item || !item.reportDate || !dateIso) {
      continue;
    }
    if (Number(item.requestedCount || 0) > 0 && Number(item.includedCount || 0) === 0) {
      continue;
    }
    const key = `${dateIso}::${item.expiration || ""}`;
    if (!map.has(key)) {
      map.set(key, item);
    }
  }
  return Array.from(map.values()).sort((a, b) => {
    const aKey = snapshotDateIso(a) || "";
    const bKey = snapshotDateIso(b) || "";
    return bKey.localeCompare(aKey, undefined, { numeric: true });
  });
}

function snapshotDateIso(snapshot) {
  if (!snapshot) {
    return null;
  }
  return snapshot.reportDateIso || snapshot.generatedAt?.slice(0, 10) || null;
}

function statCard(label, value, detail = "") {
  return `
    <article class="stat-card">
      <div class="stat-label">${escapeHtml(label)}</div>
      <div class="stat-value">${escapeHtml(value)}</div>
      <div class="stat-detail">${escapeHtml(detail)}</div>
    </article>
  `;
}

function formatMoney(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) {
    return "$0.00";
  }
  return number.toLocaleString("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

function portfolioPositionValueText(portfolio) {
  if (portfolio?.totalPositionValueText) {
    return portfolio.totalPositionValueText;
  }
  const total = (portfolio?.rows || []).reduce((sum, row) => sum + (Number(row.price) || 0) * 100, 0);
  return formatMoney(total);
}

function skippedTickersDetail(snapshot) {
  const skipped = Array.isArray(snapshot?.skippedTickers) ? snapshot.skippedTickers : [];
  const tickers = skipped
    .map((item) => {
      if (typeof item === "string") {
        return item.split(":")[0].trim();
      }
      return item?.ticker || String(item?.reason || "").split(":")[0].trim();
    })
    .filter(Boolean);

  if (tickers.length) {
    return `Skipped: ${tickers.join(", ")}`;
  }
  if ((snapshot?.requestedCount ?? 0) > (snapshot?.includedCount ?? 0)) {
    return "Skipped tickers saved after next run";
  }
  return "Skipped: none";
}

function earningsTickerSet(snapshot) {
  const rows = Array.isArray(snapshot?.earningsThisWeek?.rows) ? snapshot.earningsThisWeek.rows : [];
  return new Set(
    rows
      .map((row) => String(row?.ticker || "").trim().toUpperCase())
      .filter(Boolean),
  );
}

function renderPortfolioTicker(row, earningsTickers) {
  const ticker = String(row.ticker || "");
  const isEarningsTicker = earningsTickers.has(ticker.toUpperCase());
  const className = isEarningsTicker ? "ticker ticker-earnings" : "ticker";
  const title = isEarningsTicker ? ' title="Earnings this week"' : "";
  return `<span class="${className}"${title}>${escapeHtml(ticker)}</span>`;
}

function renderTable(targetId, columns, rows, emptyMessage = "None") {
  const table = byId(targetId);
  const headerHtml = `
    <thead>
      <tr>
        ${columns.map((column) => {
          const classes = [column.numeric ? "num" : "", column.align === "center" ? "center" : ""].filter(Boolean).join(" ");
          return `<th class="${classes}">${escapeHtml(column.label)}</th>`;
        }).join("")}
      </tr>
    </thead>
  `;

  const bodyRows = rows.length
    ? rows.map((row) => `
      <tr>
        ${columns.map((column) => {
          const value = typeof column.render === "function" ? column.render(row) : escapeHtml(row[column.key] ?? "");
          const classes = [column.numeric ? "num" : "", column.align === "center" ? "center" : ""].filter(Boolean).join(" ");
          return `<td class="${classes}">${value}</td>`;
        }).join("")}
      </tr>
    `).join("")
    : `<tr><td colspan="${columns.length}">${escapeHtml(emptyMessage)}</td></tr>`;

  table.innerHTML = `${headerHtml}<tbody>${bodyRows}</tbody>`;
}

function renderPortfolioTable(targetId, portfolio, strikeLabel, earningsTickers = new Set(), unavailableRows = []) {
  const sortedRows = [...(portfolio?.rows || [])].sort(
    (left, right) => (right.premium || 0) - (left.premium || 0),
  );
  renderTable(
    targetId,
    [
      { key: "ticker", label: "Ticker", render: (row) => renderPortfolioTicker(row, earningsTickers) },
      { key: "priceText", label: "Price", numeric: true },
      { key: "avgWeeklyMovePctText", label: "Avg Weekly Move %", numeric: true },
      { key: "strikeText", label: strikeLabel, numeric: true, render: (row) => `<span class="metric-strong mono">${escapeHtml(row.strikeText)}</span>` },
      { key: "premiumText", label: "Premium", numeric: true },
    ],
    [
      ...sortedRows,
      ...unavailableRows,
      {
        ticker: "Total",
        priceText: portfolioPositionValueText(portfolio),
        avgWeeklyMovePctText: "",
        strikeText: "",
        premiumText: portfolio?.totalPremiumText || "$0.00",
      },
    ],
  );
}

function unavailablePortfolioRows(snapshot, portfolio) {
  if (snapshot !== state.snapshots[0] || isArchivePlaceholder(snapshot)) {
    return [];
  }
  const shown = new Set((portfolio?.rows || []).map((row) => row.ticker));
  const reasons = new Map((snapshot.skippedTickers || []).map(({ ticker, reason }) => [ticker, reason]));
  return state.portfolioTickers.filter((ticker) => !shown.has(ticker)).map((ticker) => {
    const reason = String(reasons.get(ticker) || "");
    const detail = reason.startsWith(`${ticker}:`) ? reason.slice(ticker.length + 1).trim() : reason;
    return {
      ticker,
      priceText: "N/A",
      avgWeeklyMovePctText: "N/A",
      strikeText: detail || "Unavailable in this report",
      premiumText: "N/A",
    };
  });
}

function renderTradeLeg(value) {
  const parts = String(value || "N/A").split("|").map((part) => part.trim()).filter(Boolean);
  if (!parts.length) {
    return "N/A";
  }
  const [contract, ...details] = parts;
  return `
    <span class="trade-leg-contract">${escapeHtml(contract)}</span>
    ${details.length ? `<span class="trade-leg-detail">${escapeHtml(details.join("  "))}</span>` : ""}
  `;
}

function pmccLeapsLegText(row) {
  return row.leapsLegText
    || `${row.leapsExpirationText || "N/A"} ${row.leapsStrikeText || "N/A"}C | Delta ${row.leapsDeltaText || "N/A"} | Cost ${row.leapsCostText || "N/A"}`;
}

function pmccShortCallLegText(row) {
  return row.shortCallLegText
    || `${row.weeklyCallExpirationText || "N/A"} ${row.weeklyCallStrikeText || "N/A"}C | Delta ${row.weeklyCallDeltaText || "N/A"} | Prem ${row.weeklyCallPremiumText || "N/A"}`;
}

function renderStatus(value) {
  const text = String(value || "N/A");
  const qualified = text.toLowerCase() === "qualified";
  return `<span class="status-pill ${qualified ? "status-qualified" : "status-muted"}">${escapeHtml(text)}</span>`;
}

function validCreditSpreadRow(row) {
  if (row.credit == null || row.shortStrike == null || row.longStrike == null) return true;
  const width = Math.abs(Number(row.shortStrike) - Number(row.longStrike));
  const creditRatio = Number(row.credit) / 100 / width;
  return Number.isFinite(creditRatio) && creditRatio >= 0.15 && creditRatio <= 0.25;
}

function renderReviewList(targetId, rows) {
  const target = byId(targetId);
  if (!rows.length) {
    target.innerHTML = `<div class="review-item"><div class="review-item-title">None today</div></div>`;
    return;
  }
  target.innerHTML = rows.map((item) => `
    <article class="review-item">
      <div class="review-item-title">${escapeHtml(item.label)}: ${escapeHtml(item.ticker)}</div>
      <div class="review-item-meta">
        price <span class="mono">${escapeHtml(item.priceText)}</span> |
        avg weekly move <span class="mono">${escapeHtml(item.avgWeeklyMovePctText)}</span> |
        strike <span class="mono metric-strong">${escapeHtml(item.strikeText)}</span> |
        premium <span class="mono">${escapeHtml(item.premiumText)}</span> |
        ROI <span class="mono">${escapeHtml(item.roiPctText)}</span>
      </div>
    </article>
  `).join("");
}

function renderDateControls(snapshots) {
  const datePicker = byId("report-date-picker");

  const availableDates = snapshots
    .map((snapshot) => snapshotDateIso(snapshot))
    .filter(Boolean);
  if (availableDates.length) {
    datePicker.min = availableDates[availableDates.length - 1];
    datePicker.max = availableDates[0];
  }
  datePicker.value = state.selectedDateIso || "";

  datePicker.onchange = (event) => {
    state.selectedDateIso = event.target.value;
    renderDashboard();
  };
}

function currentSnapshot() {
  return state.snapshots.find((item) => snapshotDateIso(item) === state.selectedDateIso) || null;
}

function isArchivePlaceholder(snapshot) {
  return Boolean(
    snapshot &&
    (snapshot.includedCount ?? 0) === 0 &&
    (snapshot.coveredCalls?.rows?.length || 0) === 0 &&
    (snapshot.cashSecuredPuts?.rows?.length || 0) === 0 &&
    (snapshot.myPortfolio?.rows?.length || 0) === 0
  );
}

function renderDashboard() {
  renderDateControls(state.snapshots);
  const snapshot = currentSnapshot();
  if (!snapshot) {
    byId("dashboard").classList.add("hidden");
    byId("loading-state").classList.add("hidden");
    byId("error-state").classList.remove("hidden");
    byId("error-message").textContent = state.selectedDateIso
      ? `No report snapshot is available for ${state.selectedDateIso}.`
      : "No report snapshots are available yet.";
    return;
  }

  byId("hero-title").textContent = `${snapshot.reportTitle} - ${snapshot.reportDate}`;
  byId("hero-subtitle").textContent = `Expiration ${snapshot.expiration || "N/A"} - ${snapshot.includedCount ?? 0} included out of ${snapshot.requestedCount ?? 0} tracked symbols.`;

  const archiveNotice = byId("archive-notice");
  const archiveNoticeText = byId("archive-notice-text");
  if (isArchivePlaceholder(snapshot)) {
    archiveNoticeText.textContent = snapshot.teamReview?.bestBalanceWhy || "This archived date does not have a preserved full snapshot.";
    archiveNotice.classList.remove("hidden");
  } else {
    archiveNoticeText.textContent = "";
    archiveNotice.classList.add("hidden");
  }

  const statsHtml = [
    statCard("Report Date", snapshot.reportDate, `Expiration ${snapshot.expiration || "N/A"}`),
    statCard("Universe Included", String(snapshot.includedCount ?? 0), skippedTickersDetail(snapshot)),
    statCard("Covered Call Premium", snapshot.myPortfolio?.totalPremiumText || "$0.00", `${snapshot.myPortfolio?.rows?.length || 0} priced positions`),
    statCard("Cash Puts Premium", snapshot.myPortfolioPuts?.totalPremiumText || "$0.00", `${snapshot.myPortfolioPuts?.rows?.length || 0} priced positions`),
  ].join("");
  byId("stats-grid").innerHTML = statsHtml;

  byId("portfolio-expiration").textContent = `Expiration ${snapshot.myPortfolio?.expiration || "N/A"}`;
  byId("portfolio-put-expiration").textContent = `Expiration ${snapshot.myPortfolioPuts?.expiration || snapshot.myPortfolio?.expiration || "N/A"}`;
  byId("covered-expiration").textContent = `Expiration ${snapshot.coveredCalls?.expiration || "N/A"}`;
  byId("puts-expiration").textContent = `Expiration ${snapshot.cashSecuredPuts?.expiration || "N/A"}`;
  byId("credit-spreads-expiration").textContent = `Target expiration ${snapshot.creditSpreadCandidates?.expiration || "N/A"}`;
  const earningsTickers = earningsTickerSet(snapshot);
  renderPortfolioTable("portfolio-table", snapshot.myPortfolio, "Covered Call Strike", earningsTickers,
    unavailablePortfolioRows(snapshot, snapshot.myPortfolio));
  renderPortfolioTable("portfolio-put-table", snapshot.myPortfolioPuts, "Cash Put Strike", earningsTickers,
    unavailablePortfolioRows(snapshot, snapshot.myPortfolioPuts));

  const optionColumns = [
    { key: "ticker", label: "Ticker", render: (row) => `<span class="ticker">${escapeHtml(row.ticker)}</span>` },
    { key: "priceText", label: "Price", numeric: true },
    { key: "trend", label: "Trend" },
    { key: "avgWeeklyMovePctText", label: "Avg Weekly Move %", numeric: true },
    { key: "strikeText", label: "OTM Strike", numeric: true, render: (row) => `<span class="metric-strong mono">${escapeHtml(row.strikeText)}</span>` },
    { key: "premiumText", label: "Premium", numeric: true },
    { key: "roiPctText", label: "ROI %", numeric: true },
  ];

  renderTable(
    "covered-table",
    optionColumns,
    snapshot.coveredCalls?.rows || [],
    "No covered calls met the 1.00% ROI threshold today.",
  );
  renderTable(
    "puts-table",
    optionColumns,
    snapshot.cashSecuredPuts?.rows || [],
    "No cash secured puts met the 0.40% ROI threshold today.",
  );

  renderTable(
    "pmcc-table",
    [
      { key: "ticker", label: "Ticker", render: (row) => `<span class="ticker">${escapeHtml(row.ticker)}</span>` },
      { key: "priceText", label: "Price", numeric: true },
      { key: "below52wHighPctText", label: "Below 52W High", numeric: true },
      { key: "avgWeeklyMovePctText", label: "Avg Weekly Move %", numeric: true },
      { key: "leapsLegText", label: "LEAPS to Buy", render: (row) => renderTradeLeg(pmccLeapsLegText(row)) },
      { key: "shortCallLegText", label: "Short Call to Sell", render: (row) => renderTradeLeg(pmccShortCallLegText(row)) },
      { key: "weeklyPremiumLeapsYieldPctText", label: "ROI %", numeric: true, render: (row) => escapeHtml(row.weeklyPremiumLeapsYieldPctText || "N/A") },
      { key: "earningsDateText", label: "Earnings", align: "center", render: (row) => escapeHtml(row.earningsDateText || "N/A") },
      { key: "scoreText", label: "Score", numeric: true, render: (row) => `<span class="score-pill">${escapeHtml(row.scoreText)}</span>` },
    ],
    [...(snapshot.pmccCandidates?.rows || [])].sort(
      (left, right) =>
        (right.weeklyPremiumLeapsYieldPct || 0) - (left.weeklyPremiumLeapsYieldPct || 0)
        || (right.score || 0) - (left.score || 0)
        || (right.weeklyCallPremium || 0) - (left.weeklyCallPremium || 0)
        || String(left.ticker || "").localeCompare(String(right.ticker || "")),
    ),
  );

  renderTable(
    "credit-spreads-table",
    [
      { key: "ticker", label: "Ticker", render: (row) => `<span class="ticker">${escapeHtml(row.ticker)}</span>` },
      { key: "strategy", label: "Strategy" },
      { key: "expirationText", label: "Expiration", align: "center" },
      { key: "shortStrikeText", label: "Short Strike (Sell)", render: (row) => `<span class="metric-strong mono">${escapeHtml(row.shortStrikeText || "N/A")}</span>` },
      { key: "longStrikeText", label: "Long Strike (Buy)", render: (row) => `<span class="metric-strong mono">${escapeHtml(row.longStrikeText || "N/A")}</span>` },
      { key: "creditText", label: "Credit", numeric: true },
      { key: "maxLossText", label: "Max Loss", numeric: true },
      { key: "maxRoiPctText", label: "Max ROI", numeric: true },
      { key: "status", label: "Status", render: (row) => renderStatus(row.status) },
    ],
    [...(snapshot.creditSpreadCandidates?.rows || [])].filter(validCreditSpreadRow).sort(
      (left, right) =>
        (right.maxRoiPct || -1) - (left.maxRoiPct || -1)
        || (right.credit || 0) - (left.credit || 0)
        || String(left.ticker || "").localeCompare(String(right.ticker || "")),
    ),
  );

  renderTable(
    "earnings-table",
    [
      { key: "ticker", label: "Ticker", render: (row) => `<span class="ticker">${escapeHtml(row.ticker)}</span>` },
      { key: "earningsDateText", label: "Earnings Date", align: "center" },
      { key: "expectedMovePctText", label: "Expected % Move", numeric: true, render: (row) => escapeHtml(row.expectedMovePctText || "N/A") },
    ],
    snapshot.earningsThisWeek?.rows || [],
  );

  renderReviewList("best-balance-list", snapshot.teamReview?.bestBalance || []);
  renderReviewList("aggressive-list", snapshot.teamReview?.aggressivePremium || []);
  byId("best-balance-why").textContent = snapshot.teamReview?.bestBalanceWhy || "";

  byId("loading-state").classList.add("hidden");
  byId("error-state").classList.add("hidden");
  byId("dashboard").classList.remove("hidden");
}

async function loadDashboard() {
  try {
    const roster = fetch("/my_portfolio_report.txt", { cache: "no-store" })
      .then((response) => response.ok ? response.text() : "")
      .then((body) => [...new Set(body.split(/\s+/).filter((ticker) => /^[A-Z][A-Z0-9.-]*$/.test(ticker)))])
      .catch(() => []);
    let latest;
    let history;
    try {
      [latest, history] = await Promise.all([
        fetchJson("/api/report"),
        fetchJson("/api/history"),
      ]);
    } catch (_apiError) {
      [latest, history] = await Promise.all([
        fetchJson("/latest_report.json"),
        fetchJson("/report_history.json").then((rows) => ({ snapshots: rows })),
      ]);
    }
    state.portfolioTickers = await roster;
    state.snapshots = dedupeSnapshots([latest, ...(history.snapshots || [])]);
    state.selectedDateIso = snapshotDateIso(state.snapshots[0]);
    renderDashboard();
  } catch (error) {
    byId("loading-state").classList.add("hidden");
    byId("dashboard").classList.add("hidden");
    byId("error-state").classList.remove("hidden");
    byId("error-message").textContent = error.message || "The report feed could not be loaded.";
  }
}

loadDashboard();
