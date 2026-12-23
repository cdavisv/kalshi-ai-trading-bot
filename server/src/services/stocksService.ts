import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import type { DatabaseSync as DatabaseSyncType } from "node:sqlite";
import { serverConfig } from "../config.js";

// Loaded through require so bundlers (vitest/vite) do not try to resolve the
// built-in "node:sqlite" module as a file.
const { DatabaseSync } = createRequire(import.meta.url)("node:sqlite") as typeof import("node:sqlite");
type DatabaseSync = DatabaseSyncType;

/**
 * Read-only views over the stock paper agent's and the follow agent's SQLite
 * files (written by `python -m src.stocks run` / `python -m src.follow run`).
 * Each request opens the file read-only and closes it again, so the dashboard
 * can never block or corrupt the agents' writes.
 */

type Row = Record<string, unknown>;

function resolvePath(envName: string, fallback: string): string {
  const raw = process.env[envName] || fallback;
  return path.isAbsolute(raw) ? raw : path.join(serverConfig.rootDir, raw);
}

export function stocksDatabasePath(): string {
  return resolvePath("STOCKS_DB_PATH", "stock_trading.db");
}

export function followDatabasePath(): string {
  return resolvePath("FOLLOW_DB_PATH", "follow_trading.db");
}

function withDb<T>(file: string, fallback: T, read: (db: DatabaseSync) => T): T {
  if (!fs.existsSync(file)) {
    return fallback;
  }
  const db = new DatabaseSync(file, { readOnly: true, timeout: 3000 });
  try {
    return read(db);
  } finally {
    db.close();
  }
}

function all(db: DatabaseSync, sql: string, ...params: Array<string | number>): Row[] {
  try {
    return db.prepare(sql).all(...params) as Row[];
  } catch {
    return [];
  }
}

function num(value: unknown, fallback = 0): number {
  const parsed = typeof value === "number" ? value : Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function numOrNull(value: unknown): number | null {
  if (value === null || value === undefined) {
    return null;
  }
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function str(value: unknown): string {
  return typeof value === "string" ? value : value === null || value === undefined ? "" : String(value);
}

function json<T>(value: unknown, fallback: T): T {
  if (typeof value !== "string" || !value) {
    return fallback;
  }
  try {
    return JSON.parse(value) as T;
  } catch {
    return fallback;
  }
}

function iso(seconds: unknown): string | null {
  const value = numOrNull(seconds);
  return value && value > 0 ? new Date(value * 1000).toISOString() : null;
}

function kv(db: DatabaseSync, key: string): Row | null {
  const row = all(db, "SELECT value_json FROM kv WHERE key = ?", key)[0];
  return row ? json<Row | null>(row.value_json, null) : null;
}

/** Thin an ascending series to at most `max` points, always keeping the last. */
function downsample<T>(rows: T[], max: number): T[] {
  if (rows.length <= max) {
    return rows;
  }
  const step = rows.length / max;
  const out: T[] = [];
  for (let i = 0; i < max; i += 1) {
    out.push(rows[Math.floor(i * step)]);
  }
  out[out.length - 1] = rows[rows.length - 1];
  return out;
}

function agentStatus(heartbeat: Row | null, staleAfterSeconds: number) {
  const ts = numOrNull(heartbeat?.ts);
  const ageSeconds = ts ? Math.max(0, Date.now() / 1000 - ts) : null;
  const reported = str(heartbeat?.status) || "never_started";
  const running = ageSeconds !== null && ageSeconds <= staleAfterSeconds;
  return {
    status: !heartbeat ? "never_started" : running ? reported : "stopped",
    reportedStatus: reported,
    lastTickAt: iso(ts),
    ageSeconds,
    error: str(heartbeat?.error) || str(heartbeat?.last_data_error) || null
  };
}

// ---------------------------------------------------------------- stocks

function mapStockPosition(row: Row) {
  const qty = num(row.qty);
  const avg = num(row.avg_price);
  const last = numOrNull(row.last_price) ?? avg;
  return {
    symbol: str(row.symbol),
    sleeve: str(row.sleeve),
    book: str(row.book),
    quantity: qty,
    avgPrice: avg,
    lastPrice: last,
    marketValue: qty * last,
    unrealizedPnl: qty * (last - avg),
    unrealizedPct: avg > 0 ? (last / avg - 1) * 100 : 0,
    stopPrice: numOrNull(row.stop_price),
    openedAt: iso(row.opened_ts),
    reason: str(row.entry_reason)
  };
}

export function getStocksPayload() {
  const file = stocksDatabasePath();
  const empty = {
    available: false as boolean,
    generatedAt: new Date().toISOString(),
    databasePath: file,
    agent: agentStatus(null, 0),
    lastReviewAt: null as string | null,
    symbolsReviewed: 0,
    regime: null as string | null,
    account: null as null | Record<string, number>,
    sleeves: [] as Array<Record<string, unknown>>,
    positions: [] as ReturnType<typeof mapStockPosition>[],
    shadowPositions: [] as ReturnType<typeof mapStockPosition>[],
    equityCurve: [] as Array<{ timestamp: string; value: number; benchmark?: number | null }>,
    benchmark: null as null | { symbol: string; returnPct: number; accountReturnPct: number; since: string | null },
    maxDrawdownPct: 0,
    decisions: [] as Array<Record<string, unknown>>,
    watchlist: [] as Array<Record<string, unknown>>,
    closedTrades: [] as Array<Record<string, unknown>>,
    news: [] as Array<Record<string, unknown>>,
    mlModel: null as null | Record<string, unknown>
  };

  return withDb(file, empty, (db) => {
    const account = all(db, "SELECT cash, starting_cash FROM account WHERE book = 'main'")[0];
    if (!account) {
      return empty;
    }
    const positionRows = all(db, "SELECT * FROM positions ORDER BY book, qty * COALESCE(last_price, avg_price) DESC");
    const positions = positionRows.filter((r) => r.book === "main").map(mapStockPosition);
    const shadowPositions = positionRows.filter((r) => r.book === "shadow").map(mapStockPosition);
    const cash = num(account.cash);
    const startingCash = num(account.starting_cash);
    const positionsValue = positions.reduce((sum, p) => sum + p.marketValue, 0);
    const equity = cash + positionsValue;

    const day = kv(db, "day");
    const dayStart = numOrNull(day?.start_equity);
    const closed = all(db, "SELECT COUNT(*) AS n, COALESCE(SUM(pnl), 0) AS pnl, COALESCE(SUM(pnl > 0), 0) AS wins FROM closed_trades WHERE book = 'main'")[0] ?? {};
    const closedCount = num(closed.n);

    const allocator = kv(db, "allocator");
    const sleeveState = (allocator?.sleeves ?? {}) as Record<string, Row>;
    const valueBySleeve = new Map<string, number>();
    for (const p of [...positions, ...shadowPositions]) {
      valueBySleeve.set(p.sleeve, (valueBySleeve.get(p.sleeve) ?? 0) + p.marketValue);
    }
    const pnlBySleeve = new Map<string, Row>();
    for (const row of all(db, "SELECT sleeve, book, COUNT(*) AS n, SUM(pnl) AS pnl, SUM(pnl > 0) AS wins FROM closed_trades GROUP BY sleeve, book")) {
      pnlBySleeve.set(`${str(row.sleeve)}:${str(row.book)}`, row);
    }
    const sleeveNames = ["core", ...Object.keys(sleeveState)];
    const sleeves = sleeveNames.map((name) => {
      const state = sleeveState[name];
      const book = name === "core" ? "main" : str(state?.book) || "main";
      const stats = pnlBySleeve.get(`${name}:${book}`);
      const trades = num(stats?.n);
      return {
        name,
        book,
        targetWeight: name === "core" ? null : num(state?.weight),
        value: valueBySleeve.get(name) ?? 0,
        closedTrades: trades,
        winRate: trades > 0 ? (num(stats?.wins) / trades) * 100 : null,
        realizedPnl: num(stats?.pnl),
        note:
          name === "core"
            ? "Capital the active strategies are not using rides the market index"
            : str(state?.note)
      };
    });

    // Account value next to "what the same money would be worth in the index",
    // measured from the first tick that recorded an index price.
    let curveRows = all(
      db,
      "SELECT e.ts AS ts, e.equity AS equity, b.price AS price, b.symbol AS symbol FROM equity_curve e LEFT JOIN benchmark_curve b ON b.ts = e.ts WHERE e.book = 'main' ORDER BY e.ts"
    );
    if (!curveRows.length) {
      curveRows = all(db, "SELECT ts, equity FROM equity_curve WHERE book = 'main' ORDER BY ts");
    }
    const firstBench = curveRows.find((row) => numOrNull(row.price) !== null && num(row.price) > 0);
    const lastBench = [...curveRows].reverse().find((row) => numOrNull(row.price) !== null && num(row.price) > 0);
    const benchBase = firstBench ? num(firstBench.equity) / num(firstBench.price) : null;
    const equityCurve = downsample(curveRows, 400).map((row) => ({
      timestamp: iso(row.ts) ?? "",
      value: num(row.equity),
      benchmark: benchBase !== null && numOrNull(row.price) !== null && num(row.ts) >= num(firstBench?.ts) ? num(row.price) * benchBase : null
    }));
    const lastEquity = curveRows.length ? num(curveRows[curveRows.length - 1].equity) : 0;
    const benchmark =
      firstBench && lastBench && firstBench !== lastBench
        ? {
            symbol: str(firstBench.symbol) || "SPY",
            returnPct: (num(lastBench.price) / num(firstBench.price) - 1) * 100,
            accountReturnPct: num(firstBench.equity) > 0 ? (lastEquity / num(firstBench.equity) - 1) * 100 : 0,
            since: iso(firstBench.ts)
          }
        : null;
    let peak = 0;
    let maxDrawdownPct = 0;
    for (const row of curveRows) {
      const value = num(row.equity);
      peak = Math.max(peak, value);
      if (peak > 0) {
        maxDrawdownPct = Math.min(maxDrawdownPct, (value / peak - 1) * 100);
      }
    }

    const decisions = all(db, "SELECT id, ts, sleeve, symbol, action, detail FROM decisions ORDER BY id DESC LIMIT 60").map((row) => ({
      id: num(row.id),
      at: iso(row.ts),
      sleeve: str(row.sleeve),
      symbol: str(row.symbol) || null,
      action: str(row.action),
      detail: str(row.detail)
    }));

    const watchlist = all(db, "SELECT * FROM quotes ORDER BY symbol").map((row) => {
      const signals = json<Row>(row.signals_json, {});
      const price = num(row.price);
      const prev = numOrNull(row.prev_close);
      return {
        symbol: str(row.symbol),
        name: str(row.name) || null,
        price,
        changePct: prev && prev > 0 ? (price / prev - 1) * 100 : null,
        verdict: str(signals.verdict) || "Not reviewed yet",
        reviewedAt: iso(signals.reviewed_ts) ?? iso(row.ts),
        rsi2: numOrNull(signals.rsi2),
        momentumPct: numOrNull(signals.momentum) === null ? null : num(signals.momentum) * 100,
        momentumRank: numOrNull(signals.momentum_rank),
        aboveTrend: Boolean(signals.above_trend),
        newsScore: numOrNull(signals.news),
        mlScore: numOrNull(signals.ml_score)
      };
    });

    const closedTrades = all(db, "SELECT * FROM closed_trades ORDER BY exit_ts DESC LIMIT 40").map((row) => ({
      id: num(row.id),
      symbol: str(row.symbol),
      sleeve: str(row.sleeve),
      book: str(row.book),
      quantity: num(row.qty),
      entryPrice: num(row.entry_price),
      exitPrice: num(row.exit_price),
      pnl: num(row.pnl),
      pnlPct: num(row.pnl_pct) * 100,
      openedAt: iso(row.entry_ts),
      closedAt: iso(row.exit_ts),
      reason: str(row.exit_reason)
    }));

    const news = all(db, "SELECT symbol, title, link, sentiment, published_ts, fetched_ts FROM news ORDER BY COALESCE(published_ts, fetched_ts) DESC LIMIT 25").map((row) => ({
      symbol: str(row.symbol),
      title: str(row.title),
      link: str(row.link) || null,
      sentiment: numOrNull(row.sentiment),
      publishedAt: iso(row.published_ts) ?? iso(row.fetched_ts)
    }));

    const review = kv(db, "last_review");
    const regime = kv(db, "regime");
    const ml = kv(db, "ml_model");
    return {
      available: true,
      generatedAt: new Date().toISOString(),
      databasePath: file,
      agent: agentStatus(kv(db, "heartbeat"), 600),
      lastReviewAt: iso(review?.ts),
      symbolsReviewed: num(review?.symbols),
      regime: regime ? (regime.risk_on ? "risk-on" : "risk-off") : null,
      account: {
        equity,
        cash,
        startingCash,
        positionsValue,
        totalReturn: equity - startingCash,
        totalReturnPct: startingCash > 0 ? (equity / startingCash - 1) * 100 : 0,
        dayChange: dayStart ? equity - dayStart : 0,
        dayChangePct: dayStart ? (equity / dayStart - 1) * 100 : 0,
        realizedPnl: num(closed.pnl),
        closedTrades: closedCount,
        winRate: closedCount > 0 ? (num(closed.wins) / closedCount) * 100 : 0
      },
      sleeves,
      positions,
      shadowPositions,
      equityCurve,
      benchmark,
      maxDrawdownPct,
      decisions,
      watchlist,
      closedTrades,
      news,
      mlModel: ml && ml.trained
        ? {
            trainedAt: iso(ml.trained_ts),
            hasSkill: Boolean(ml.has_skill),
            horizonDays: num(ml.horizon_days, 10),
            auc: numOrNull(ml.auc),
            baseRatePct: numOrNull(ml.base_rate) === null ? null : num(ml.base_rate) * 100,
            topHitRatePct: numOrNull(ml.top_quintile_hit_rate) === null ? null : num(ml.top_quintile_hit_rate) * 100,
            topExcessPct: numOrNull(ml.top_quintile_excess) === null ? null : num(ml.top_quintile_excess) * 100,
            testRows: num(ml.test_rows),
            symbols: num(ml.symbols)
          }
        : null
    };
  });
}

// ------------------------------------------------------------ politicians

const BUCKET_LABELS: Array<[number, string]> = [
  [8_000, "$1K-$15K"],
  [32_500, "$15K-$50K"],
  [75_000, "$50K-$100K"],
  [175_000, "$100K-$250K"],
  [375_000, "$250K-$500K"],
  [750_000, "$500K-$1M"],
  [3_000_000, "$1M-$5M"],
  [15_000_000, "$5M-$25M"],
  [37_500_000, "$25M-$50M"]
];

/** Disclosures report a dollar range; the feed gives its midpoint. */
export function disclosedRange(value: number | null): string {
  if (value === null || value <= 0) {
    return "Not disclosed";
  }
  for (const [midpoint, label] of BUCKET_LABELS) {
    if (value <= midpoint * 1.05) {
      return label;
    }
  }
  return "Over $50M";
}

function mapCongressTrade(row: Row, followed: Record<string, unknown>) {
  const value = numOrNull(row.value);
  return {
    id: num(row.tx_id),
    politicianId: str(row.politician_id),
    politician: str(row.politician),
    party: str(row.party),
    chamber: str(row.chamber),
    state: str(row.state),
    symbol: str(row.symbol) || null,
    issuer: str(row.issuer),
    assetType: str(row.asset_type),
    side: str(row.side),
    tradedOn: str(row.tx_date) || null,
    filedOn: str(row.filed_date) || null,
    publishedAt: iso(row.published_ts),
    value,
    amountRange: disclosedRange(value),
    owner: str(row.owner),
    filingUrl: /^https:\/\//.test(str(row.filing_url)) ? str(row.filing_url) : null,
    reportingGapDays: numOrNull(row.reporting_gap),
    excessReturnPct: numOrNull(row.excess_return) === null ? null : num(row.excess_return) * 100,
    followed: str(row.politician_id) in followed
  };
}

export function getPoliticiansPayload() {
  const file = stocksDatabasePath();
  const empty = {
    available: false as boolean,
    generatedAt: new Date().toISOString(),
    source: "Capitol Trades (House Clerk and Senate eFD filings)",
    lastSyncAt: null as string | null,
    lastSuccessAt: null as string | null,
    lastScoredAt: null as string | null,
    error: null as string | null,
    totalTrades: 0,
    members: [] as Array<Record<string, unknown>>,
    trades: [] as ReturnType<typeof mapCongressTrade>[],
    followedTrades: [] as ReturnType<typeof mapCongressTrade>[],
    popular: [] as Array<Record<string, unknown>>,
    positions: [] as ReturnType<typeof mapStockPosition>[],
    sleeve: null as null | { book: string; closedTrades: number; winRate: number | null; realizedPnl: number; note: string }
  };

  return withDb(file, empty, (db) => {
    const total = num(all(db, "SELECT COUNT(*) AS n FROM congress_trades")[0]?.n);
    const status = kv(db, "congress_status");
    if (!total && !status) {
      return empty;
    }
    const followed = (status?.followed ?? {}) as Record<string, unknown>;

    const scoreRows = all(
      db,
      "SELECT politician_id, COUNT(*) AS n, AVG(excess_return) AS avg, SUM(excess_return > 0) AS wins FROM congress_trades WHERE excess_return IS NOT NULL GROUP BY politician_id"
    );
    const scores = new Map(scoreRows.map((row) => [str(row.politician_id), row]));
    const memberRows = all(
      db,
      "SELECT politician_id, MAX(politician) AS politician, MAX(party) AS party, MAX(chamber) AS chamber, MAX(state) AS state, COUNT(*) AS trades, SUM(side = 'buy') AS buys, SUM(side = 'sell') AS sells, COALESCE(SUM(value), 0) AS volume, MAX(tx_date) AS last_trade, MAX(published_ts) AS last_published FROM congress_trades GROUP BY politician_id"
    );
    const members = memberRows
      .map((row) => {
        const id = str(row.politician_id);
        const score = scores.get(id);
        const scored = num(score?.n);
        return {
          id,
          name: str(row.politician),
          party: str(row.party),
          chamber: str(row.chamber),
          state: str(row.state),
          trades: num(row.trades),
          buys: num(row.buys),
          sells: num(row.sells),
          volume: num(row.volume),
          lastTradedOn: str(row.last_trade) || null,
          lastPublishedAt: iso(row.last_published),
          followed: id in followed,
          followReason: id in followed ? str(followed[id]) : null,
          scoredBuys: scored,
          avgExcessReturnPct: scored ? num(score?.avg) * 100 : null,
          beatMarketPct: scored ? (num(score?.wins) / scored) * 100 : null
        };
      })
      .sort((a, b) => Number(b.followed) - Number(a.followed) || b.volume - a.volume)
      .slice(0, 60);

    const trades = all(db, "SELECT * FROM congress_trades ORDER BY published_ts DESC, tx_id DESC LIMIT 80").map((row) => mapCongressTrade(row, followed));
    const followedIds = Object.keys(followed);
    const followedTrades = followedIds.length
      ? all(
          db,
          `SELECT * FROM congress_trades WHERE politician_id IN (${followedIds.map(() => "?").join(",")}) ORDER BY published_ts DESC, tx_id DESC LIMIT 40`,
          ...followedIds
        ).map((row) => mapCongressTrade(row, followed))
      : [];

    const since = Date.now() / 1000 - 90 * 86400;
    const popular = all(
      db,
      "SELECT symbol, MAX(issuer) AS issuer, COUNT(DISTINCT CASE WHEN side = 'buy' THEN politician_id END) AS buyers, COUNT(DISTINCT CASE WHEN side = 'sell' THEN politician_id END) AS sellers, COALESCE(SUM(CASE WHEN side = 'buy' THEN value END), 0) AS bought, COALESCE(SUM(CASE WHEN side = 'sell' THEN value END), 0) AS sold FROM congress_trades WHERE symbol IS NOT NULL AND published_ts >= ? GROUP BY symbol ORDER BY buyers DESC, bought DESC LIMIT 15",
      since
    ).map((row) => ({
      symbol: str(row.symbol),
      issuer: str(row.issuer),
      buyers: num(row.buyers),
      sellers: num(row.sellers),
      bought: num(row.bought),
      sold: num(row.sold)
    }));

    const positions = all(db, "SELECT * FROM positions WHERE sleeve = 'congress' ORDER BY opened_ts DESC").map(mapStockPosition);
    const allocator = kv(db, "allocator");
    const sleeveState = ((allocator?.sleeves ?? {}) as Record<string, Row>).congress;
    const book = str(sleeveState?.book) || "shadow";
    const stats = all(db, "SELECT COUNT(*) AS n, COALESCE(SUM(pnl), 0) AS pnl, COALESCE(SUM(pnl > 0), 0) AS wins FROM closed_trades WHERE sleeve = 'congress' AND book = ?", book)[0] ?? {};
    const closedCount = num(stats.n);

    return {
      available: true,
      generatedAt: new Date().toISOString(),
      source: str(status?.source) || empty.source,
      lastSyncAt: iso(status?.last_sync_ts),
      lastSuccessAt: iso(status?.last_success_ts),
      lastScoredAt: iso(status?.last_score_ts),
      error: str(status?.error) || null,
      totalTrades: total,
      members,
      trades,
      followedTrades,
      popular,
      positions,
      sleeve: {
        book,
        closedTrades: closedCount,
        winRate: closedCount ? (num(stats.wins) / closedCount) * 100 : null,
        realizedPnl: num(stats.pnl),
        note: str(sleeveState?.note)
      }
    };
  });
}

// ---------------------------------------------------------------- weather

export function weatherReportPath(): string {
  return resolvePath("WEATHER_ML_REPORT_PATH", path.join("logs", "weather_ml_report.json"));
}

type WeatherScore = { mae: number; crps: number; bin_log_loss: number; coverage_1sigma: number };

function mapWeatherKind(kind: string, info: Row) {
  const baseline = (info.baseline ?? null) as WeatherScore | null;
  const model = (info.model ?? null) as WeatherScore | null;
  const byLead = Object.entries((info.by_lead ?? {}) as Record<string, { baseline: WeatherScore; model: WeatherScore; rows: number }>).map(([lead, row]) => ({
    leadDays: Number(lead),
    rows: num(row.rows),
    baselineMiss: num(row.baseline?.mae),
    modelMiss: num(row.model?.mae)
  }));
  const byStation = Object.entries((info.by_station ?? {}) as Record<string, Row>).map(([station, row]) => ({
    station,
    rows: num(row.rows),
    baselineMiss: num(row.baseline_mae),
    modelMiss: num(row.model_mae)
  }));
  return {
    kind,
    inUse: Boolean(info.validated),
    rows: num(info.rows),
    holdoutRows: num(info.holdout_rows),
    holdoutFrom: str(info.holdout_from) || null,
    holdoutTo: str(info.holdout_to) || null,
    reason: str(info.reason) || null,
    baselineMiss: baseline ? num(baseline.mae) : null,
    modelMiss: model ? num(model.mae) : null,
    scoreImprovementPct: numOrNull(info.crps_improvement_pct),
    baselineCoveragePct: baseline ? num(baseline.coverage_1sigma) * 100 : null,
    modelCoveragePct: model ? num(model.coverage_1sigma) * 100 : null,
    byLead,
    byStation
  };
}

export function getWeatherPayload() {
  const reportFile = weatherReportPath();
  let report: Row | null = null;
  if (fs.existsSync(reportFile)) {
    report = json<Row | null>(fs.readFileSync(reportFile, "utf8"), null);
  }
  const trainedTs = numOrNull(report?.trained_ts);
  const model = report
    ? {
        trainedAt: iso(trainedTs),
        ageDays: trainedTs ? (Date.now() / 1000 - trainedTs) / 86400 : null,
        historyStart: str(report.history_start) || null,
        historyEnd: str(report.history_end) || null,
        stations: Array.isArray(report.stations) ? (report.stations as unknown[]).map(str) : [],
        kinds: Object.entries((report.kinds ?? {}) as Record<string, Row>).map(([kind, info]) => mapWeatherKind(kind, info))
      }
    : null;

  const scan = withDb(serverConfig.databasePath, { runId: null as string | null, scannedAt: null as string | null, candidates: [] as Array<Record<string, unknown>> }, (db) => {
    const latest = all(db, "SELECT run_id, created_at FROM live_trade_decisions WHERE strategy = 'weather_scan' ORDER BY id DESC LIMIT 1")[0];
    if (!latest) {
      return { runId: null, scannedAt: null, candidates: [] };
    }
    const rows = all(
      db,
      "SELECT market_ticker, title, side, limit_price, edge_pct, confidence, payload_json FROM live_trade_decisions WHERE strategy = 'weather_scan' AND run_id = ? ORDER BY edge_pct DESC LIMIT 40",
      str(latest.run_id)
    );
    return {
      runId: str(latest.run_id),
      scannedAt: str(latest.created_at) || null,
      candidates: rows.map((row) => {
        const payload = json<Row>(row.payload_json, {});
        const notes = ((payload.diagnostics as Row | undefined)?.notes ?? []) as unknown[];
        return {
          ticker: str(row.market_ticker),
          title: str(row.title),
          side: str(row.side),
          price: numOrNull(row.limit_price),
          modelProbability: numOrNull(payload.side_win_probability) ?? numOrNull(row.confidence),
          netEdge: numOrNull(payload.net_edge) ?? numOrNull(row.edge_pct),
          quality: numOrNull(payload.quality),
          leadDays: numOrNull(payload.lead_days),
          method: str(payload.method),
          usedMl: notes.some((note) => str(note).includes("ML station model"))
        };
      })
    };
  });

  return { available: Boolean(model) || scan.candidates.length > 0, generatedAt: new Date().toISOString(), model, scan };
}

// ---------------------------------------------------------------- follow

export function getFollowPayload() {
  const file = followDatabasePath();
  const empty = {
    available: false as boolean,
    generatedAt: new Date().toISOString(),
    databasePath: file,
    agent: agentStatus(null, 0),
    lastAccountReviewAt: null as string | null,
    lastTradeCheckAt: null as string | null,
    reviewSummary: null as null | { reviewed: number; bots: number; following: number },
    account: null as null | Record<string, number>,
    accounts: [] as Array<Record<string, unknown>>,
    positions: [] as Array<Record<string, unknown>>,
    signals: [] as Array<Record<string, unknown>>,
    reviews: [] as Array<Record<string, unknown>>,
    closedTrades: [] as Array<Record<string, unknown>>,
    equityCurve: [] as Array<{ timestamp: string; value: number }>
  };

  return withDb(file, empty, (db) => {
    const account = all(db, "SELECT cash, starting_cash FROM account")[0];
    if (!account) {
      return empty;
    }
    const positions = all(db, "SELECT p.*, a.name AS account_name FROM positions p LEFT JOIN accounts a ON a.wallet = p.wallet ORDER BY opened_ts DESC").map((row) => {
      const qty = num(row.qty);
      const avg = num(row.avg_price);
      const last = numOrNull(row.last_price) ?? avg;
      return {
        tokenId: str(row.token_id),
        title: str(row.title),
        outcome: str(row.outcome),
        slug: str(row.slug) || null,
        followedAccount: str(row.account_name) || str(row.wallet).slice(0, 10),
        quantity: qty,
        avgPrice: avg,
        theirPrice: numOrNull(row.their_price),
        lastPrice: last,
        marketValue: qty * last,
        unrealizedPnl: qty * (last - avg),
        openedAt: iso(row.opened_ts),
        markedAt: iso(row.marked_ts)
      };
    });
    const cash = num(account.cash);
    const startingCash = num(account.starting_cash);
    const positionsValue = positions.reduce((sum, p) => sum + p.marketValue, 0);
    const equity = cash + positionsValue;
    const closed = all(db, "SELECT COUNT(*) AS n, COALESCE(SUM(pnl), 0) AS pnl, COALESCE(SUM(pnl > 0), 0) AS wins FROM closed_trades")[0] ?? {};
    const closedCount = num(closed.n);

    const copyStats = new Map<string, Row>();
    for (const row of all(db, "SELECT wallet, COUNT(*) AS n, SUM(pnl) AS pnl FROM closed_trades GROUP BY wallet")) {
      copyStats.set(str(row.wallet), row);
    }
    const accounts = all(db, "SELECT * FROM accounts ORDER BY followed DESC, pnl_month DESC").map((row) => {
      const verdict = json<Row>(row.verdict_json, {});
      const pnl = num(row.pnl_month);
      const volume = num(row.volume_month);
      const stats = copyStats.get(str(row.wallet));
      return {
        wallet: str(row.wallet),
        name: str(row.name) || str(row.wallet).slice(0, 10),
        profileUrl: `https://polymarket.com/profile/${str(row.wallet)}`,
        pnlMonth: pnl,
        volumeMonth: volume,
        pnlAllTime: numOrNull(row.pnl_all),
        edgePct: volume > 0 ? (pnl / volume) * 100 : null,
        botScore: num(row.bot_score),
        botLabel: str(row.bot_label),
        style: str(row.style),
        evidence: Array.isArray(verdict.reasons) ? (verdict.reasons as unknown[]).map(str) : [],
        tradesPerDay: numOrNull(verdict.trades_per_day),
        followed: num(row.followed) === 1,
        followReason: str(row.follow_reason),
        reviewedAt: iso(row.reviewed_ts),
        lastTradeAt: iso(row.last_trade_ts),
        copiedTrades: num(stats?.n),
        copiedPnl: num(stats?.pnl)
      };
    });

    const signals = all(db, "SELECT s.*, a.name AS account_name FROM signals s LEFT JOIN accounts a ON a.wallet = s.wallet WHERE s.decision != 'ignored' ORDER BY s.id DESC LIMIT 60").map((row) => ({
      id: num(row.id),
      account: str(row.account_name) || str(row.wallet).slice(0, 10),
      seenAt: iso(row.seen_ts),
      tradedAt: iso(row.trade_ts),
      side: str(row.side),
      title: str(row.title),
      outcome: str(row.outcome),
      price: num(row.price),
      usd: num(row.usd),
      decision: str(row.decision),
      reason: str(row.decision_reason)
    }));

    const reviews = all(db, "SELECT id, ts, kind, detail FROM reviews WHERE kind IN ('summary', 'error') ORDER BY id DESC LIMIT 20").map((row) => ({
      id: num(row.id),
      at: iso(row.ts),
      kind: str(row.kind),
      detail: str(row.detail)
    }));

    const closedTrades = all(db, "SELECT c.*, a.name AS account_name FROM closed_trades c LEFT JOIN accounts a ON a.wallet = c.wallet ORDER BY exit_ts DESC LIMIT 40").map((row) => ({
      id: num(row.id),
      title: str(row.title),
      outcome: str(row.outcome),
      followedAccount: str(row.account_name) || str(row.wallet).slice(0, 10),
      entryPrice: num(row.entry_price),
      exitPrice: num(row.exit_price),
      pnl: num(row.pnl),
      pnlPct: num(row.pnl_pct) * 100,
      closedAt: iso(row.exit_ts),
      reason: str(row.exit_reason)
    }));

    const curve = downsample(all(db, "SELECT ts, equity FROM equity_curve ORDER BY ts"), 400).map((row) => ({
      timestamp: iso(row.ts) ?? "",
      value: num(row.equity)
    }));
    const lastReview = kv(db, "last_review");
    const lastCheck = kv(db, "last_trade_check");
    return {
      available: true,
      generatedAt: new Date().toISOString(),
      databasePath: file,
      agent: agentStatus(kv(db, "heartbeat"), 300),
      lastAccountReviewAt: iso(lastReview?.ts),
      lastTradeCheckAt: iso(lastCheck?.ts),
      reviewSummary: lastReview
        ? { reviewed: num(lastReview.reviewed), bots: num(lastReview.bots), following: num(lastReview.following) }
        : null,
      account: {
        equity,
        cash,
        startingCash,
        positionsValue,
        totalReturn: equity - startingCash,
        totalReturnPct: startingCash > 0 ? (equity / startingCash - 1) * 100 : 0,
        realizedPnl: num(closed.pnl),
        closedTrades: closedCount,
        winRate: closedCount > 0 ? (num(closed.wins) / closedCount) * 100 : 0
      },
      accounts,
      positions,
      signals,
      reviews,
      closedTrades,
      equityCurve: curve
    };
  });
}

export type StocksPayload = ReturnType<typeof getStocksPayload>;
export type FollowPayload = ReturnType<typeof getFollowPayload>;

export function reviewDatabasePath(): string {
  return resolvePath("REVIEW_DB_PATH", "agent_reviews.db");
}

const REVIEWERS = ["claude", "chatgpt"] as const;

function reviewConsensus(verdicts: Array<{ verdict: string | null; error: string | null }>): string {
  const answered = verdicts.filter((v) => !v.error && v.verdict);
  if (!answered.length) {
    return "pending";
  }
  if (answered.some((v) => v.verdict === "disagree")) {
    return "flagged";
  }
  if (answered.some((v) => v.verdict === "uncertain")) {
    return "mixed";
  }
  return answered.length >= 2 && answered.length === verdicts.length ? "verified" : "partial";
}

/** Claude + ChatGPT second opinions on paper trades (written by `python cli.py review run`). */
export function getReviewsPayload() {
  const file = reviewDatabasePath();
  const empty = {
    available: false,
    generatedAt: new Date().toISOString(),
    providers: REVIEWERS.map((reviewer) => ({
      reviewer: reviewer as string,
      label: reviewer === "claude" ? "Claude" : "ChatGPT",
      model: "",
      configured: false,
      setup: null as string | null
    })),
    lastRunAt: null as string | null,
    auto: null as { enabled: boolean; intervalMinutes: number; limit: number } | null,
    counts: { verified: 0, flagged: 0, mixed: 0, partial: 0, pending: 0 },
    kinds: [] as Array<{ kind: string; label: string; model: string; reviewed: number; flagged: number }>,
    reviews: [] as Array<{
      ref: string;
      kind: string;
      kindLabel: string;
      title: string;
      action: string;
      reason: string;
      decidedAt: string | null;
      consensus: string;
      verdicts: Array<{
        reviewer: string;
        model: string;
        verdict: string | null;
        confidence: number | null;
        summary: string;
        concerns: string[];
        error: string | null;
        reviewedAt: string | null;
      }>;
    }>
  };

  return withDb(file, empty, (db) => {
    const providersRow = all(db, "SELECT value_json FROM kv WHERE key = 'providers'")[0];
    const providerList = providersRow ? json<Row[]>(providersRow.value_json, []) : [];
    const providers = providerList.length
      ? providerList.map((row) => ({
          reviewer: str(row.reviewer),
          label: str(row.label) || str(row.reviewer),
          model: str(row.model),
          configured: Boolean(row.configured),
          setup: str(row.setup) || null
        }))
      : empty.providers;
    const kindInfo = kv(db, "kinds") ?? {};
    const lastRun = kv(db, "last_run");
    const autoState = kv(db, "auto");
    const verdictRows = all(db, "SELECT * FROM verdicts ORDER BY reviewer");
    const byRef = new Map<string, Row[]>();
    for (const row of verdictRows) {
      const key = str(row.ref);
      byRef.set(key, [...(byRef.get(key) ?? []), row]);
    }
    const counts = { verified: 0, flagged: 0, mixed: 0, partial: 0, pending: 0 };
    const perKind = new Map<string, { reviewed: number; flagged: number }>();
    const reviews = all(db, "SELECT * FROM subjects ORDER BY decided_ts DESC LIMIT 200").map((row) => {
      const verdicts = (byRef.get(str(row.ref)) ?? []).map((v) => ({
        reviewer: str(v.reviewer),
        model: str(v.model),
        verdict: str(v.verdict) || null,
        confidence: numOrNull(v.confidence),
        summary: str(v.summary),
        concerns: json<string[]>(v.concerns_json, []),
        error: str(v.error) || null,
        reviewedAt: iso(v.created_ts)
      }));
      const consensus = reviewConsensus(verdicts);
      counts[consensus as keyof typeof counts] += 1;
      const kind = str(row.kind);
      const tally = perKind.get(kind) ?? { reviewed: 0, flagged: 0 };
      if (consensus !== "pending") {
        tally.reviewed += 1;
      }
      if (consensus === "flagged") {
        tally.flagged += 1;
      }
      perKind.set(kind, tally);
      const info = (kindInfo as Record<string, Row | undefined>)[kind];
      return {
        ref: str(row.ref),
        kind,
        kindLabel: str(info?.label) || kind,
        title: str(row.title),
        action: str(row.action),
        reason: str(row.reason),
        decidedAt: iso(row.decided_ts),
        consensus,
        verdicts
      };
    });
    const kinds = Object.entries(kindInfo as Record<string, Row>).map(([kind, info]) => ({
      kind,
      label: str(info.label) || kind,
      model: str(info.model),
      reviewed: perKind.get(kind)?.reviewed ?? 0,
      flagged: perKind.get(kind)?.flagged ?? 0
    }));
    return {
      available: true,
      generatedAt: new Date().toISOString(),
      providers,
      lastRunAt: iso(lastRun?.ts),
      auto: autoState
        ? {
            enabled: Boolean(autoState.enabled),
            intervalMinutes: Number(autoState.interval_minutes) || 30,
            limit: Number(autoState.limit) || 5
          }
        : null,
      counts,
      kinds,
      reviews: reviews.slice(0, 60)
    };
  });
}

export type ReviewsPayload = ReturnType<typeof getReviewsPayload>;
