import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { createRequire } from "node:module";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { disclosedRange, getPoliticiansPayload, getStocksPayload, getWeatherPayload } from "../src/services/stocksService.js";

const { DatabaseSync } = createRequire(import.meta.url)("node:sqlite") as typeof import("node:sqlite");

let dir: string;

function stockDb() {
  const db = new DatabaseSync(path.join(dir, "stocks.db"));
  db.exec(`
    CREATE TABLE account (book TEXT PRIMARY KEY, cash REAL, starting_cash REAL, created_ts REAL);
    CREATE TABLE positions (id INTEGER PRIMARY KEY, book TEXT, sleeve TEXT, symbol TEXT, qty REAL, avg_price REAL,
      opened_ts REAL, stop_price REAL, high_water REAL, last_price REAL, entry_reason TEXT, meta_json TEXT);
    CREATE TABLE closed_trades (id INTEGER PRIMARY KEY, book TEXT, sleeve TEXT, symbol TEXT, qty REAL, entry_price REAL,
      exit_price REAL, entry_ts REAL, exit_ts REAL, pnl REAL, pnl_pct REAL, fees REAL, entry_reason TEXT, exit_reason TEXT);
    CREATE TABLE equity_curve (ts REAL, book TEXT, equity REAL, cash REAL, positions_value REAL);
    CREATE TABLE benchmark_curve (ts REAL PRIMARY KEY, symbol TEXT, price REAL);
    CREATE TABLE decisions (id INTEGER PRIMARY KEY, ts REAL, sleeve TEXT, symbol TEXT, action TEXT, detail TEXT, data_json TEXT);
    CREATE TABLE news (id INTEGER PRIMARY KEY, symbol TEXT, title TEXT, link TEXT, source TEXT, published_ts REAL, fetched_ts REAL, sentiment REAL, scorer TEXT);
    CREATE TABLE quotes (symbol TEXT PRIMARY KEY, price REAL, prev_close REAL, ts REAL, name TEXT, signals_json TEXT);
    CREATE TABLE kv (key TEXT PRIMARY KEY, value_json TEXT, updated_ts REAL);
    CREATE TABLE congress_trades (tx_id INTEGER PRIMARY KEY, politician_id TEXT, politician TEXT, party TEXT, chamber TEXT, state TEXT,
      symbol TEXT, issuer TEXT, asset_type TEXT, side TEXT, tx_date TEXT, filed_date TEXT, published_ts REAL, value REAL, price REAL,
      owner TEXT, filing_url TEXT, reporting_gap INTEGER, first_seen_ts REAL, excess_return REAL, scored_ts REAL);
  `);
  return db;
}

beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "politicians-service-"));
  process.env.STOCKS_DB_PATH = path.join(dir, "stocks.db");
  process.env.WEATHER_ML_REPORT_PATH = path.join(dir, "weather_ml_report.json");
});

afterEach(() => {
  delete process.env.STOCKS_DB_PATH;
  delete process.env.WEATHER_ML_REPORT_PATH;
  fs.rmSync(dir, { recursive: true, force: true });
});

describe("politicians payload", () => {
  it("is unavailable before any disclosures are stored", () => {
    expect(getPoliticiansPayload().available).toBe(false);
  });

  it("lists followed members first with their record and labels amounts as ranges", () => {
    const db = stockDb();
    const now = Date.now() / 1000;
    db.exec(`
      INSERT INTO congress_trades VALUES
        (1, 'P000197', 'Nancy Pelosi', 'democrat', 'house', 'CA', 'NVDA', 'NVIDIA Corp', 'stock', 'buy', '2026-10-20', '2026-11-12', ${now - 86400}, 750000, 100, 'spouse', 'https://disclosures-clerk.house.gov/x.pdf', 23, ${now}, 0.08, ${now}),
        (2, 'P000197', 'Nancy Pelosi', 'democrat', 'house', 'CA', 'AAPL', 'Apple Inc', 'stock', 'sell', '2026-10-21', '2026-11-12', ${now - 86000}, 32500, 100, 'spouse', 'javascript:alert(1)', 22, ${now}, NULL, NULL),
        (3, 'X000001', 'Big Trader', 'republican', 'senate', 'TX', 'NVDA', 'NVIDIA Corp', 'stock', 'buy', '2026-10-22', '2026-11-13', ${now - 3600}, 15000000, 100, 'self', '', 21, ${now}, -0.02, ${now});
      INSERT INTO kv VALUES ('congress_status', '{"last_sync_ts": ${now}, "last_success_ts": ${now}, "error": null, "followed": {"P000197": "you follow them"}}', ${now});
      INSERT INTO positions (book, sleeve, symbol, qty, avg_price, opened_ts, last_price, entry_reason)
        VALUES ('shadow', 'congress', 'NVDA', 10, 100, ${now}, 110, 'Nancy Pelosi disclosed buying about $750K');
    `);
    db.close();

    const payload = getPoliticiansPayload();
    expect(payload.available).toBe(true);
    expect(payload.totalTrades).toBe(3);
    expect(payload.members[0]).toMatchObject({ name: "Nancy Pelosi", followed: true, trades: 2, scoredBuys: 1 });
    expect(payload.members[0].avgExcessReturnPct).toBeCloseTo(8);
    expect(payload.members[1]).toMatchObject({ name: "Big Trader", followed: false });
    expect(payload.trades[0]).toMatchObject({ politician: "Big Trader", amountRange: "$5M-$25M", followed: false });
    expect(payload.followedTrades.map((t) => t.symbol)).toEqual(["AAPL", "NVDA"]); // newest filing first
    expect(payload.followedTrades[1].amountRange).toBe("$500K-$1M");
    // Only https links to filings are passed through to the page.
    expect(payload.followedTrades[1].filingUrl).toBe("https://disclosures-clerk.house.gov/x.pdf");
    expect(payload.followedTrades[0].filingUrl).toBeNull();
    expect(payload.popular[0]).toMatchObject({ symbol: "NVDA", buyers: 2, sellers: 0 });
    expect(payload.positions).toHaveLength(1);
    expect(payload.sleeve?.book).toBe("shadow");
  });

  it("maps disclosed midpoints back to their legal ranges", () => {
    expect(disclosedRange(8000)).toBe("$1K-$15K");
    expect(disclosedRange(3_000_000)).toBe("$1M-$5M");
    expect(disclosedRange(null)).toBe("Not disclosed");
  });
});

describe("stocks benchmark comparison", () => {
  it("compares the account with the index from the first recorded index price", () => {
    const db = stockDb();
    const t0 = Date.now() / 1000 - 3000;
    db.exec(`
      INSERT INTO account VALUES ('main', 110000, 100000, ${t0});
      INSERT INTO equity_curve VALUES (${t0}, 'main', 100000, 100000, 0), (${t0 + 60}, 'main', 90000, 90000, 0), (${t0 + 120}, 'main', 110000, 110000, 0);
      INSERT INTO benchmark_curve VALUES (${t0}, 'SPY', 500), (${t0 + 60}, 'SPY', 510), (${t0 + 120}, 'SPY', 525);
    `);
    db.close();

    const payload = getStocksPayload();
    expect(payload.benchmark).toMatchObject({ symbol: "SPY" });
    expect(payload.benchmark?.returnPct).toBeCloseTo(5);
    expect(payload.benchmark?.accountReturnPct).toBeCloseTo(10);
    expect(payload.equityCurve.map((p) => Math.round(p.benchmark ?? 0))).toEqual([100000, 102000, 105000]);
    expect(payload.maxDrawdownPct).toBeCloseTo(-10);
  });
});

describe("weather payload", () => {
  it("summarizes the saved model report", () => {
    const score = (mae: number) => ({ mae, crps: mae * 0.7, bin_log_loss: 2.5, coverage_1sigma: 0.66 });
    fs.writeFileSync(
      process.env.WEATHER_ML_REPORT_PATH as string,
      JSON.stringify({
        trained_ts: Date.now() / 1000 - 86400,
        history_start: "2025-01-04",
        history_end: "2026-12-05",
        stations: ["NY", "CHI"],
        kinds: {
          high: {
            validated: true, rows: 1000, holdout_rows: 150, holdout_from: "2026-08-22", holdout_to: "2026-12-05",
            baseline: score(2.7), model: score(2.5), crps_improvement_pct: 8.3,
            by_lead: { "1": { rows: 30, baseline: score(2.6), model: score(1.7) } },
            by_station: { NY: { rows: 75, baseline_mae: 3.1, model_mae: 2.4 } }
          },
          low: { validated: false, rows: 12, reason: "not enough history" }
        }
      })
    );
    const payload = getWeatherPayload();
    expect(payload.available).toBe(true);
    expect(payload.model?.ageDays).toBeCloseTo(1, 1);
    const [high, low] = payload.model?.kinds ?? [];
    expect(high).toMatchObject({ kind: "high", inUse: true, baselineMiss: 2.7, modelMiss: 2.5, scoreImprovementPct: 8.3 });
    expect(high.byLead[0]).toMatchObject({ leadDays: 1, baselineMiss: 2.6, modelMiss: 1.7 });
    expect(high.byStation[0]).toMatchObject({ station: "NY", modelMiss: 2.4 });
    expect(low).toMatchObject({ inUse: false, reason: "not enough history", modelMiss: null });
  });
});
