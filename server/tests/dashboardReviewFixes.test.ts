import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { afterEach, describe, expect, it } from "vitest";

const serverRoot = process.cwd();
const tempDirs: string[] = [];
const outputMarker = "__DASHBOARD_REVIEW_FIXES_JSON__";
const appUrl = pathToFileURL(path.join(serverRoot, "src/app.ts")).href;
const dbUrl = pathToFileURL(path.join(serverRoot, "src/db.ts")).href;
const repositoryUrl = pathToFileURL(
  path.join(serverRoot, "src/repositories/dashboardRepository.ts")
).href;

afterEach(() => {
  while (tempDirs.length > 0) {
    rmSync(tempDirs.pop()!, { recursive: true, force: true });
  }
});

// Runs the scenario in a child process against a throwaway SQLite file. The
// scenarios below never perform a successful quick-flip save, so the real
// .env is never written.
function runScenario(source: string) {
  const tempDir = mkdtempSync(path.join(tmpdir(), "dashboard-review-fixes-"));
  const scriptPath = path.join(tempDir, "scenario.mjs");
  tempDirs.push(tempDir);

  writeFileSync(
    scriptPath,
    `
      import assert from "node:assert/strict";
      const emit = (value) =>
        console.log("${outputMarker}" + JSON.stringify(value) + "${outputMarker}");
      ${source}
    `
  );

  const output = execFileSync(process.execPath, ["--import", "tsx/esm", scriptPath], {
    cwd: serverRoot,
    env: {
      ...process.env,
      DB_PATH: path.join(tempDir, "dashboard.sqlite"),
      DASHBOARD_API_TOKEN: "",
      LIVE_TRADING_ENABLED: "false",
      SHADOW_MODE_ENABLED: "false",
      ENABLE_LIVE_QUICK_FLIP: "false"
    },
    encoding: "utf8"
  });
  const match = output
    .replace(/\u001b\[[0-9;]*m/g, "")
    .match(new RegExp(`${outputMarker}([\\s\\S]*?)${outputMarker}`));
  if (!match) {
    throw new Error(`Scenario produced no result: ${output}`);
  }

  return JSON.parse(match[1]);
}

// Naive local ISO timestamp, the format Python's datetime.now().isoformat() writes.
const naiveLocalIsoSource = `
  const naiveLocalIso = (msAgo) => {
    const d = new Date(Date.now() - msAgo);
    const pad = (value, size = 2) => String(value).padStart(size, "0");
    return (
      d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) +
      "T" + pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds()) +
      "." + pad(d.getMilliseconds(), 3) + "000"
    );
  };
  const HOUR = 60 * 60 * 1000;
`;

describe("loopback mutation trust", () => {
  it("requires a loopback Host and an allowed Origin before skipping the token", () => {
    const result = runScenario(`
      import { buildServer } from ${JSON.stringify(appUrl)};
      const app = await buildServer();
      try {
        const send = (headers) =>
          app.inject({
            method: "PUT",
            url: "/api/quick-flip/config",
            remoteAddress: "127.0.0.1",
            headers,
            payload: {}
          });

        const crossSite = await send({ origin: "https://evil.example" });
        const opaqueOrigin = await send({ origin: "null" });
        const rebound = await send({ host: "evil.example:4000" });
        const dashboard = await send({
          host: "127.0.0.1:4000",
          origin: "http://localhost:3000"
        });
        const ipv6Host = await send({ host: "[::1]:4000" });
        const serverSide = await send({ host: "localhost:4000" });

        emit({
          crossSite: crossSite.statusCode,
          crossSiteError: crossSite.json().error,
          opaqueOrigin: opaqueOrigin.statusCode,
          rebound: rebound.statusCode,
          dashboard: dashboard.statusCode,
          ipv6Host: ipv6Host.statusCode,
          serverSide: serverSide.statusCode
        });
      } finally {
        await app.close();
      }
    `);

    expect(result).toEqual({
      crossSite: 403,
      crossSiteError: "remote_dashboard_mutation_denied",
      opaqueOrigin: 403,
      rebound: 403,
      dashboard: 400,
      ipv6Host: 400,
      serverSide: 400
    });
  });
});

describe("request validation", () => {
  it("maps ZodError to a 400 with the issues", () => {
    const result = runScenario(`
      import { buildServer } from ${JSON.stringify(appUrl)};
      const app = await buildServer();
      try {
        const reset = await app.inject({
          method: "POST",
          url: "/api/dashboard/reset",
          payload: { confirmation: "nope" }
        });
        const query = await app.inject({ method: "GET", url: "/api/live-trade/decisions?limit=0" });
        emit({
          reset: reset.statusCode,
          resetError: reset.json().error,
          resetIssuePath: reset.json().issues[0].path,
          query: query.statusCode
        });
      } finally {
        await app.close();
      }
    `);

    expect(result).toEqual({
      reset: 400,
      resetError: "invalid_request",
      resetIssuePath: ["confirmation"],
      query: 400
    });
  });

  it("bounds quick-flip fractions, requires integers, and gates live enablement", () => {
    const result = runScenario(`
      import { buildServer } from ${JSON.stringify(appUrl)};
      const app = await buildServer();
      try {
        const put = async (payload) => {
          const response = await app.inject({
            method: "PUT",
            url: "/api/quick-flip/config",
            payload
          });
          return { status: response.statusCode, message: response.json().message };
        };
        emit({
          allocation: await put({ allocation: 5 }),
          stopLoss: await put({ stopLossPct: 1.5 }),
          maxEntryPrice: await put({ maxEntryPrice: 20 }),
          fractionalCount: await put({ maxOpenPositions: 2.5 }),
          fractionalSeconds: await put({ makerEntryPollSeconds: 0.5 }),
          hugeCount: await put({ maxTradesPerHour: 1e12 }),
          invertedPrices: await put({ minEntryPrice: 0.5, maxEntryPrice: 0.2 }),
          liveWithoutConfirm: await put({ liveEnabled: true }),
          confirmOnly: await put({ confirmLive: true })
        });
      } finally {
        await app.close();
      }
    `);

    for (const [name, outcome] of Object.entries(result) as Array<
      [string, { status: number; message: string }]
    >) {
      expect(outcome.status, name).toBe(400);
      expect(outcome.message, name).toMatch(/^Invalid quick-flip config payload:/);
    }
    expect(result.allocation.message).toContain("allocation");
    expect(result.fractionalCount.message).toContain("maxOpenPositions");
    expect(result.liveWithoutConfirm.message).toContain("confirmLive");
  });
});

describe("clear all data guard", () => {
  it("refuses while live positions are open and never clears the ML archive", () => {
    const result = runScenario(`
      import { getDb } from ${JSON.stringify(dbUrl)};
      import { buildServer } from ${JSON.stringify(appUrl)};
      const db = getDb();
      db.exec(\`
        CREATE TABLE positions (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          market_id TEXT NOT NULL,
          entry_price REAL NOT NULL,
          quantity REAL NOT NULL,
          live INTEGER,
          status TEXT
        );
        CREATE TABLE market_snapshots (id INTEGER PRIMARY KEY AUTOINCREMENT, market_id TEXT);
        CREATE TABLE market_outcomes (id INTEGER PRIMARY KEY AUTOINCREMENT, market_id TEXT);
        CREATE TABLE settlement_calibration (id INTEGER PRIMARY KEY AUTOINCREMENT, market_id TEXT);
        INSERT INTO positions (market_id, entry_price, quantity, live, status)
          VALUES ('LIVE-1', 0.4, 2, 1, 'open'), ('PAPER-1', 0.3, 1, 0, 'open');
        INSERT INTO market_snapshots (market_id) VALUES ('A'), ('B');
        INSERT INTO market_outcomes (market_id) VALUES ('A');
        INSERT INTO settlement_calibration (market_id) VALUES ('A');
      \`);
      const count = (table) =>
        Number(db.prepare("SELECT COUNT(*) AS count FROM " + table).get().count);
      const app = await buildServer();
      try {
        const reset = () =>
          app.inject({
            method: "POST",
            url: "/api/dashboard/reset",
            payload: { confirmation: "CLEAR ALL" }
          });
        const blocked = await reset();
        const positionsAfterBlocked = count("positions");
        db.exec("UPDATE positions SET status = 'closed' WHERE live = 1");
        const allowed = await reset();
        emit({
          blocked: blocked.statusCode,
          blockedReason: blocked.json().blockedReason,
          positionsAfterBlocked,
          allowed: allowed.statusCode,
          positions: count("positions"),
          marketSnapshots: count("market_snapshots"),
          marketOutcomes: count("market_outcomes"),
          settlementCalibration: count("settlement_calibration")
        });
      } finally {
        await app.close();
      }
    `);

    expect(result).toEqual({
      blocked: 409,
      blockedReason: "open_live_positions",
      positionsAfterBlocked: 2,
      allowed: 200,
      positions: 0,
      marketSnapshots: 2,
      marketOutcomes: 1,
      settlementCalibration: 1
    });
  });
});

describe("time windows over naive local timestamps", () => {
  it("treats Python's naive local timestamps as local time, and Z timestamps as UTC", () => {
    const result = runScenario(`
      import { getDb } from ${JSON.stringify(dbUrl)};
      import {
        getPortfolioTradeDivergenceRollup,
        getSafetyMetricCounts
      } from ${JSON.stringify(repositoryUrl)};
      ${naiveLocalIsoSource}
      const db = getDb();
      db.exec(\`
        CREATE TABLE trade_logs (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          pnl REAL NOT NULL,
          exit_timestamp TEXT NOT NULL,
          live INTEGER
        );
        CREATE TABLE anomaly_rejections (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          rejected_at TEXT NOT NULL
        );
      \`);
      const insertTrade = db.prepare(
        "INSERT INTO trade_logs (pnl, exit_timestamp, live) VALUES (?, ?, ?)"
      );
      // Inside the window in real time, for any local UTC offset.
      insertTrade.run(1, naiveLocalIso(10 * 60 * 1000), 0);
      insertTrade.run(2, naiveLocalIso(23 * HOUR + 50 * 60 * 1000), null);
      insertTrade.run(4, new Date(Date.now() - 23 * HOUR).toISOString(), 1);
      // Outside the window in real time.
      insertTrade.run(8, naiveLocalIso(24 * HOUR + 10 * 60 * 1000), 0);
      insertTrade.run(16, new Date(Date.now() - 25 * HOUR).toISOString(), 1);

      const insertRejection = db.prepare("INSERT INTO anomaly_rejections (rejected_at) VALUES (?)");
      insertRejection.run(naiveLocalIso(10 * 60 * 1000));
      insertRejection.run(naiveLocalIso(23 * HOUR + 50 * 60 * 1000));
      insertRejection.run(naiveLocalIso(24 * HOUR + 10 * 60 * 1000));

      try {
        const rollup = getPortfolioTradeDivergenceRollup("24h");
        emit({
          paperTrades: rollup.paperTrades,
          liveTrades: rollup.liveTrades,
          paperPnl: rollup.paperPnl,
          livePnl: rollup.livePnl,
          rejections24h: getSafetyMetricCounts().rejections24h
        });
      } finally {
        db.close();
      }
    `);

    expect(result).toEqual({
      // The NULL-live row counts as paper instead of falling out of both buckets.
      paperTrades: 2,
      liveTrades: 1,
      paperPnl: 3,
      livePnl: 4,
      rejections24h: 2
    });
  });
});

describe("codex quota window", () => {
  it("ignores a quota snapshot older than 24h and falls back to llm_queries", () => {
    const result = runScenario(`
      import { getDb } from ${JSON.stringify(dbUrl)};
      import { getPortfolioCodexQuotaSummary } from ${JSON.stringify(repositoryUrl)};
      ${naiveLocalIsoSource}
      const db = getDb();
      db.exec(\`
        CREATE TABLE llm_queries (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          provider TEXT,
          cost_usd REAL,
          tokens_used INTEGER,
          timestamp TEXT NOT NULL
        );
        CREATE TABLE codex_quota_tracking (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          recorded_at TEXT NOT NULL,
          provider TEXT,
          plan_tier TEXT,
          quota_unit TEXT,
          window_label TEXT,
          used INTEGER,
          limit_value INTEGER,
          remaining INTEGER,
          reset_at TEXT,
          source TEXT
        );
      \`);
      db.prepare(
        "INSERT INTO codex_quota_tracking (recorded_at, provider, used, limit_value, remaining) VALUES (?, 'codex', 77, 100, 23)"
      ).run(naiveLocalIso(72 * HOUR));
      db.prepare(
        "INSERT INTO llm_queries (provider, cost_usd, tokens_used, timestamp) VALUES ('codex', 0, 40, ?)"
      ).run(naiveLocalIso(HOUR));

      try {
        const stale = getPortfolioCodexQuotaSummary();
        db.prepare(
          "INSERT INTO codex_quota_tracking (recorded_at, provider, used, limit_value, remaining) VALUES (?, 'codex', 5, 100, 95)"
        ).run(naiveLocalIso(HOUR));
        const fresh = getPortfolioCodexQuotaSummary();
        emit({
          staleSource: stale.sourceTable,
          staleQueryCount: stale.last24h.queryCount,
          freshSource: fresh.sourceTable,
          freshQueryCount: fresh.last24h.queryCount
        });
      } finally {
        db.close();
      }
    `);

    expect(result).toEqual({
      staleSource: "llm_queries",
      staleQueryCount: 1,
      freshSource: "codex_quota_tracking",
      freshQueryCount: 5
    });
  });
});

describe("market_context_links upsert", () => {
  it("updates in place when one key is NULL and dedupes legacy rows on open", () => {
    const result = runScenario(`
      import { DatabaseSync } from "node:sqlite";
      // Seed legacy duplicates before the app opens the database.
      const seed = new DatabaseSync(process.env.DB_PATH);
      seed.exec(\`
        CREATE TABLE market_context_links (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          market_id TEXT,
          event_ticker TEXT,
          focus_type TEXT NOT NULL,
          sport TEXT,
          league TEXT,
          team_ids_json TEXT,
          asset_symbol TEXT,
          metadata_json TEXT,
          updated_at TEXT NOT NULL,
          UNIQUE(market_id, event_ticker)
        );
        INSERT INTO market_context_links (market_id, event_ticker, focus_type, updated_at) VALUES
          ('MKT-1', NULL, 'old', '2026-05-01T00:00:00.000Z'),
          ('MKT-1', NULL, 'newest', '2026-05-03T00:00:00.000Z'),
          ('MKT-1', NULL, 'older', '2026-05-02T00:00:00.000Z'),
          (NULL, 'EVT-1', 'event', '2026-05-01T00:00:00.000Z');
      \`);
      seed.close();

      const { getDb } = await import(${JSON.stringify(dbUrl)});
      const { upsertMarketContextLink } = await import(${JSON.stringify(repositoryUrl)});
      const db = getDb();
      try {
        const rows = () =>
          db
            .prepare(
              "SELECT market_id, event_ticker, focus_type FROM market_context_links ORDER BY id"
            )
            .all()
            .map((row) => ({ ...row }));
        const afterOpen = rows();
        for (let attempt = 0; attempt < 3; attempt += 1) {
          upsertMarketContextLink({ marketId: "MKT-1", focusType: "sports" });
          upsertMarketContextLink({ eventTicker: "EVT-2", focusType: "crypto" });
        }
        emit({ afterOpen, afterUpserts: rows() });
      } finally {
        db.close();
      }
    `);

    expect(result.afterOpen).toEqual([
      { market_id: "MKT-1", event_ticker: null, focus_type: "newest" },
      { market_id: null, event_ticker: "EVT-1", focus_type: "event" }
    ]);
    expect(result.afterUpserts).toEqual([
      { market_id: "MKT-1", event_ticker: null, focus_type: "sports" },
      { market_id: null, event_ticker: "EVT-1", focus_type: "event" },
      { market_id: null, event_ticker: "EVT-2", focus_type: "crypto" }
    ]);
  });
});
