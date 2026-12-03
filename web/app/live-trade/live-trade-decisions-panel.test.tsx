import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { LiveTradeDecisionGateSnapshot } from "../../lib/types";
import { LiveTradeGateSnapshotSummary } from "./live-trade-decisions-panel";

(globalThis as typeof globalThis & { React: typeof React }).React = React;

function makeGateSnapshot(
  overrides: Partial<LiveTradeDecisionGateSnapshot> = {},
): LiveTradeDecisionGateSnapshot {
  return {
    fairYesProbability: 0.62,
    metaAdjustedFairYesProbability: 0.6,
    marketYesMidpoint: 0.48,
    marketYesPrior: 0.51,
    marketPriorSegment: "intraday",
    shrunkYesProbability: 0.58,
    blendedYesProbability: 0.56,
    winProbability: 0.56,
    netEdge: 0.041,
    grossEdge: 0.056,
    feesPerContract: 0.009,
    expectsMakerEntry: true,
    spreadCents: 3,
    topDepthContracts: 18,
    disagreement: 0.14,
    disagreementEdgePadding: 0.006,
    minNetEdgeMultiplier: 1.5,
    effectiveMinNetEdge: 0.03,
    weatherModel: {
      weather_model_yes_probability: 0.68,
      weather_model_method: "physics",
      pool_weight: 0.45,
    },
    sportsModel: {
      sportsbook_yes_probability: 0.57,
      matched_side: "home",
      pool_weight: 0.32,
    },
    crossMarketModel: {
      polymarket_yes_probability: 0.61,
      mapping_confidence: 0.78,
      pool_weight: 0.12,
    },
    ...overrides,
  };
}

describe("LiveTradeGateSnapshotSummary", () => {
  it("renders gate priors and edge clearance", () => {
    const html = renderToStaticMarkup(
      <LiveTradeGateSnapshotSummary snapshot={makeGateSnapshot()} />,
    );

    expect(html).toContain("Edge cleared");
    expect(html).toContain("Net 4.1c / required 3.0c");
    expect(html).toContain("+1.1c over required edge");
    expect(html).toContain("Market prior 51.0%");
    expect(html).toContain("Segment intraday");
    expect(html).toContain("Weather 68.0% / w 45.0% / physics");
    expect(html).toContain("Sports 57.0% / w 32.0% / home");
    expect(html).toContain("Cross-market 61.0% / w 12.0% / 0.78");
    expect(html).toContain("Padding 0.6c");
  });

  it("renders threshold misses and absent external priors", () => {
    const html = renderToStaticMarkup(
      <LiveTradeGateSnapshotSummary
        snapshot={makeGateSnapshot({
          netEdge: 0.012,
          effectiveMinNetEdge: 0.03,
          weatherModel: null,
          sportsModel: null,
          crossMarketModel: null,
        })}
      />,
    );

    expect(html).toContain("Edge short");
    expect(html).toContain("-1.8c below required edge");
    expect(html).toContain("No pooled external prior");
  });
});
