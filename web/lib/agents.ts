import { fetchApi } from "./api";

/** Shapes of /api/stocks and /api/follow (see server/src/services/stocksService.ts). */

export type AgentStatus = {
  status: string;
  reportedStatus: string;
  lastTickAt: string | null;
  ageSeconds: number | null;
  error: string | null;
};

export type AccountSummary = {
  equity: number;
  cash: number;
  startingCash: number;
  positionsValue: number;
  totalReturn: number;
  totalReturnPct: number;
  dayChange?: number;
  dayChangePct?: number;
  realizedPnl: number;
  closedTrades: number;
  winRate: number;
};

export type StockPosition = {
  symbol: string;
  sleeve: string;
  book: string;
  quantity: number;
  avgPrice: number;
  lastPrice: number;
  marketValue: number;
  unrealizedPnl: number;
  unrealizedPct: number;
  stopPrice: number | null;
  openedAt: string | null;
  reason: string;
};

export type StocksPayload = {
  available: boolean;
  generatedAt: string;
  agent: AgentStatus;
  lastReviewAt: string | null;
  symbolsReviewed: number;
  regime: string | null;
  account: AccountSummary | null;
  sleeves: Array<{
    name: string;
    book: string;
    targetWeight: number | null;
    value: number;
    closedTrades: number;
    winRate: number | null;
    realizedPnl: number;
    note: string;
  }>;
  positions: StockPosition[];
  shadowPositions: StockPosition[];
  equityCurve: Array<{ timestamp: string; value: number; benchmark?: number | null }>;
  /** Account vs the market index over the same window (null until the agent has recorded index prices). */
  benchmark?: { symbol: string; returnPct: number; accountReturnPct: number; since: string | null } | null;
  maxDrawdownPct?: number;
  decisions: Array<{ id: number; at: string | null; sleeve: string; symbol: string | null; action: string; detail: string }>;
  watchlist: Array<{
    symbol: string;
    name: string | null;
    price: number;
    changePct: number | null;
    verdict: string;
    reviewedAt: string | null;
    rsi2: number | null;
    momentumPct: number | null;
    momentumRank: number | null;
    aboveTrend: boolean;
    newsScore: number | null;
    mlScore?: number | null;
  }>;
  mlModel?: null | {
    trainedAt: string | null;
    hasSkill: boolean;
    horizonDays: number;
    auc: number | null;
    baseRatePct: number | null;
    topHitRatePct: number | null;
    topExcessPct: number | null;
    testRows: number;
    symbols: number;
  };
  closedTrades: Array<{
    id: number;
    symbol: string;
    sleeve: string;
    book: string;
    quantity: number;
    entryPrice: number;
    exitPrice: number;
    pnl: number;
    pnlPct: number;
    openedAt: string | null;
    closedAt: string | null;
    reason: string;
  }>;
  news: Array<{ symbol: string; title: string; link: string | null; sentiment: number | null; publishedAt: string | null }>;
};

export type FollowPayload = {
  available: boolean;
  generatedAt: string;
  agent: AgentStatus;
  lastAccountReviewAt: string | null;
  lastTradeCheckAt: string | null;
  reviewSummary: { reviewed: number; bots: number; following: number } | null;
  account: AccountSummary | null;
  accounts: Array<{
    wallet: string;
    name: string;
    profileUrl: string;
    pnlMonth: number;
    volumeMonth: number;
    pnlAllTime: number | null;
    edgePct: number | null;
    botScore: number;
    botLabel: string;
    style: string;
    evidence: string[];
    tradesPerDay: number | null;
    followed: boolean;
    followReason: string;
    reviewedAt: string | null;
    lastTradeAt: string | null;
    copiedTrades: number;
    copiedPnl: number;
  }>;
  positions: Array<{
    tokenId: string;
    title: string;
    outcome: string;
    followedAccount: string;
    quantity: number;
    avgPrice: number;
    theirPrice: number | null;
    lastPrice: number;
    marketValue: number;
    unrealizedPnl: number;
    openedAt: string | null;
    markedAt: string | null;
  }>;
  signals: Array<{
    id: number;
    account: string;
    seenAt: string | null;
    tradedAt: string | null;
    side: string;
    title: string;
    outcome: string;
    price: number;
    usd: number;
    decision: string;
    reason: string;
  }>;
  reviews: Array<{ id: number; at: string | null; kind: string; detail: string }>;
  closedTrades: Array<{
    id: number;
    title: string;
    outcome: string;
    followedAccount: string;
    entryPrice: number;
    exitPrice: number;
    pnl: number;
    pnlPct: number;
    closedAt: string | null;
    reason: string;
  }>;
  equityCurve: Array<{ timestamp: string; value: number }>;
};

export type CongressTrade = {
  id: number;
  politicianId: string;
  politician: string;
  party: string;
  chamber: string;
  state: string;
  symbol: string | null;
  issuer: string;
  assetType: string;
  side: string;
  tradedOn: string | null;
  filedOn: string | null;
  publishedAt: string | null;
  value: number | null;
  amountRange: string;
  owner: string;
  filingUrl: string | null;
  reportingGapDays: number | null;
  excessReturnPct: number | null;
  followed: boolean;
};

export type PoliticiansPayload = {
  available: boolean;
  generatedAt: string;
  source: string;
  lastSyncAt: string | null;
  lastSuccessAt: string | null;
  lastScoredAt: string | null;
  error: string | null;
  totalTrades: number;
  members: Array<{
    id: string;
    name: string;
    party: string;
    chamber: string;
    state: string;
    trades: number;
    buys: number;
    sells: number;
    volume: number;
    lastTradedOn: string | null;
    lastPublishedAt: string | null;
    followed: boolean;
    followReason: string | null;
    scoredBuys: number;
    avgExcessReturnPct: number | null;
    beatMarketPct: number | null;
  }>;
  trades: CongressTrade[];
  followedTrades: CongressTrade[];
  popular: Array<{ symbol: string; issuer: string; buyers: number; sellers: number; bought: number; sold: number }>;
  positions: StockPosition[];
  sleeve: { book: string; closedTrades: number; winRate: number | null; realizedPnl: number; note: string } | null;
};

export type WeatherKindReport = {
  kind: string;
  inUse: boolean;
  rows: number;
  holdoutRows: number;
  holdoutFrom: string | null;
  holdoutTo: string | null;
  reason: string | null;
  baselineMiss: number | null;
  modelMiss: number | null;
  scoreImprovementPct: number | null;
  baselineCoveragePct: number | null;
  modelCoveragePct: number | null;
  byLead: Array<{ leadDays: number; rows: number; baselineMiss: number; modelMiss: number }>;
  byStation: Array<{ station: string; rows: number; baselineMiss: number; modelMiss: number }>;
};

export type WeatherPayload = {
  available: boolean;
  generatedAt: string;
  model: {
    trainedAt: string | null;
    ageDays: number | null;
    historyStart: string | null;
    historyEnd: string | null;
    stations: string[];
    kinds: WeatherKindReport[];
  } | null;
  scan: {
    runId: string | null;
    scannedAt: string | null;
    candidates: Array<{
      ticker: string;
      title: string;
      side: string;
      price: number | null;
      modelProbability: number | null;
      netEdge: number | null;
      quality: number | null;
      leadDays: number | null;
      method: string;
      usedMl: boolean;
    }>;
  };
};

export async function getPoliticians() {
  return fetchApi<PoliticiansPayload>("/api/politicians");
}

export async function getWeather() {
  return fetchApi<WeatherPayload>("/api/weather");
}

export async function getStocks() {
  return fetchApi<StocksPayload>("/api/stocks");
}

export async function getFollow() {
  return fetchApi<FollowPayload>("/api/follow");
}

export function signedMoney(value: number, digits = 0): string {
  const abs = Math.abs(value || 0).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  return `${value < 0 ? "-" : "+"}$${abs}`;
}

export function signedPercent(value: number, digits = 2): string {
  return `${value < 0 ? "" : "+"}${(value || 0).toFixed(digits)}%`;
}

export function shortTime(value: string | null | undefined): string {
  if (!value) {
    return "never";
  }
  return new Date(value).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

/** Plain-language agent state for the status badge. */
export function describeAgent(agent: AgentStatus): { label: string; tone: "positive" | "warning" | "negative" | "neutral" } {
  switch (agent.status) {
    case "trading":
    case "running":
      return { label: "Agent running", tone: "positive" };
    case "market_closed":
      return { label: "Agent running - market closed", tone: "neutral" };
    case "halted":
      return { label: "Agent paused new buys (daily loss limit)", tone: "warning" };
    case "error":
      return { label: "Agent hit an error", tone: "negative" };
    case "never_started":
      return { label: "Agent not started", tone: "warning" };
    default:
      return { label: "Agent stopped", tone: "negative" };
  }
}

export type ReviewsPayload = {
  available: boolean;
  generatedAt: string;
  providers: Array<{ reviewer: string; label: string; model: string; configured: boolean; setup: string | null }>;
  lastRunAt: string | null;
  auto: { enabled: boolean; intervalMinutes: number; limit: number } | null;
  counts: { verified: number; flagged: number; mixed: number; partial: number; pending: number };
  kinds: Array<{ kind: string; label: string; model: string; reviewed: number; flagged: number }>;
  reviews: Array<{
    ref: string;
    kind: string;
    kindLabel: string;
    title: string;
    action: string;
    reason: string;
    decidedAt: string | null;
    consensus: "verified" | "flagged" | "mixed" | "partial" | "pending";
    verdicts: Array<{
      reviewer: string;
      model: string;
      verdict: "agree" | "disagree" | "uncertain" | null;
      confidence: number | null;
      summary: string;
      concerns: string[];
      error: string | null;
      reviewedAt: string | null;
    }>;
  }>;
};

export async function getReviews() {
  return fetchApi<ReviewsPayload>("/api/reviews");
}
