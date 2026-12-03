export type AnalysisTargetType = "market" | "event";

export interface MarketRow {
  market_id: string;
  title: string;
  yes_price: number;
  no_price: number;
  volume: number;
  expiration_ts: number;
  category: string;
  status: string;
  last_updated: string;
  has_position: number;
}

export interface PositionRow {
  id: number;
  market_id: string;
  side: string;
  entry_price: number;
  quantity: number;
  timestamp: string;
  rationale: string | null;
  confidence: number | null;
  live: number;
  status: string;
  strategy: string | null;
  stop_loss_price: number | null;
  take_profit_price: number | null;
  max_hold_hours?: number | null;
  target_confidence_change?: number | null;
  entry_fee?: number;
  contracts_cost?: number;
  entry_order_id?: string | null;
}

export interface TradeLogRow {
  id: number;
  market_id: string;
  side: string;
  entry_price: number;
  exit_price: number;
  quantity: number;
  pnl: number;
  entry_timestamp: string;
  exit_timestamp: string;
  rationale: string | null;
  strategy: string | null;
  live?: number;
  entry_fee?: number;
  exit_fee?: number;
  fees_paid?: number;
  contracts_cost?: number;
}

export interface QuickFlipOrderRow {
  id: number;
  strategy: string;
  market_id: string;
  side: string;
  action: string;
  price: number;
  quantity: number;
  status: string;
  live?: number;
  order_id: string | null;
  placed_at: string;
  filled_at: string | null;
  filled_price: number | null;
  expected_profit: number | null;
  target_price: number | null;
  position_id: number | null;
}

export interface CryptoSnapshot {
  asset: string;
  symbol: string;
  priceUsd: number;
  change24hPct: number;
  volume24hUsd: number;
  marketCapUsd: number;
  line: Array<{ timestamp: string; priceUsd: number }>;
  candles: Array<[number, number, number, number, number]>;
}

export interface LiveTradeMarketSnapshot {
  ticker: string;
  title: string;
  yes_sub_title: string;
  no_sub_title: string;
  yes_bid: number;
  yes_ask: number;
  no_bid: number;
  no_ask: number;
  yes_midpoint: number;
  last_yes_price: number;
  yes_spread: number | null;
  volume: number;
  volume_24h: number;
  open_interest: number;
  liquidity_dollars: number;
  yes_bid_size: number;
  yes_ask_size: number;
  expiration_ts: number | null;
  hours_to_expiry: number | null;
  rules_primary: string;
}

export interface LiveTradeEventSnapshot {
  event_ticker: string;
  series_ticker: string;
  title: string;
  sub_title: string;
  category: string;
  focus_type: string;
  markets: LiveTradeMarketSnapshot[];
  market_count: number;
  hours_to_expiry: number | null;
  earliest_expiration_ts: number | null;
  volume_24h: number;
  volume_total: number;
  avg_yes_spread: number | null;
  live_score: number;
  is_live_candidate: boolean;
  latestAnalysis: AnalysisRecord | null;
}

export interface SportsContext {
  league: string;
  sport: string;
  eventId: string | null;
  status: string | null;
  headline: string;
  matchedTeams: Array<{
    id: string;
    displayName: string;
    abbreviation: string;
    recordSummary?: string;
    standingSummary?: string;
    recentResults: Array<{
      date: string;
      opponent: string;
      result: string;
      score: string;
    }>;
  }>;
  scoreboard: {
    summary: string | null;
    clock: string | null;
    period: string | null;
    homeScore: string | null;
    awayScore: string | null;
  } | null;
  playByPlay: Array<{
    text: string;
    clock: string | null;
    period: string | null;
    scoringPlay: boolean;
  }>;
  leaders: Array<{
    team: string;
    label: string;
    leaders: string[];
  }>;
  injuries: Array<{
    team: string;
    athlete: string;
    status: string;
  }>;
  boxscore: Array<{
    team: string;
    lines: Array<{ label: string; value: string }>;
  }>;
}

export interface AnalysisRecord {
  requestId: string;
  targetType: AnalysisTargetType;
  targetId: string;
  status: "pending" | "completed" | "failed";
  requestedAt: string;
  completedAt: string | null;
  provider?: string | null;
  model?: string | null;
  costUsd?: number | null;
  sources?: string[];
  context?: Record<string, unknown> | null;
  response?: Record<string, unknown> | null;
  error?: string | null;
}

export interface OverviewPayload {
  metrics: {
    activePositions: number;
    realizedPnl: number;
    todayAiCost: number;
    totalTrades: number;
    openExposure: number;
  };
  runtime?: RuntimeModeVisibility | null;
  positions: PositionRow[];
  trades: TradeLogRow[];
  rankedMarkets: MarketRow[];
  liveBtc: CryptoSnapshot | null;
  liveScores: SportsContext[];
  recentAnalysis: AnalysisRecord[];
}

export interface RuntimeModeVisibility {
  mode?: "paper" | "shadow" | "live" | string | null;
  paper?: boolean | number | string | null;
  shadow?: boolean | number | string | null;
  live?: boolean | number | string | null;
  exchange?: string | null;
  source?: string | null;
  worker?: string | null;
  workerStatus?: string | null;
  heartbeatAt?: string | null;
  runId?: string | null;
  lastStartedAt?: string | null;
  lastCompletedAt?: string | null;
  lastStep?: string | null;
  lastStepAt?: string | null;
  lastStepStatus?: string | null;
  latestExecutionAt?: string | null;
  latestExecutionStatus?: string | null;
  error?: string | null;
  paperEnabled?: boolean | number | string | null;
  shadowEnabled?: boolean | number | string | null;
  liveEnabled?: boolean | number | string | null;
  paperTradingMode?: boolean | number | string | null;
  shadowModeEnabled?: boolean | number | string | null;
  liveTradingEnabled?: boolean | number | string | null;
  exchangeEnv?: string | null;
  kalshiEnv?: string | null;
  environment?: string | null;
  [key: string]: unknown;
}

export interface PortfolioModeSplit {
  paper: number;
  live: number;
  liveMinusPaper: number;
}

export interface PortfolioDivergenceRollup {
  label: "24h" | "7d";
  paperTrades: number;
  liveTrades: number;
  liveMinusPaperTrades: number;
  paperPnl: number;
  livePnl: number;
  liveMinusPaperPnl: number;
}

export interface PortfolioOrderDriftMetrics {
  available: boolean;
  sourceTable: string | null;
  trailingHours: number;
  paperResting: number;
  liveResting: number;
  liveMinusPaperResting: number;
  paperPlacedRecent: number;
  livePlacedRecent: number;
  liveMinusPaperPlacedRecent: number;
  paperFilledRecent: number;
  liveFilledRecent: number;
  liveMinusPaperFilledRecent: number;
  paperStaleResting: number;
  liveStaleResting: number;
  liveMinusPaperStaleResting: number;
}

export interface PortfolioFeeDivergenceEntry {
  id?: number | null;
  marketId?: string | null;
  market_id?: string | null;
  side?: string | null;
  leg?: string | null;
  estimatedFee?: number | null;
  estimated_fee?: number | null;
  actualFee?: number | null;
  actual_fee?: number | null;
  divergence?: number | null;
  quantity?: number | null;
  price?: number | null;
  recordedAt?: string | null;
  recorded_at?: string | null;
  orderId?: string | null;
  order_id?: string | null;
  [key: string]: unknown;
}

export interface PortfolioFeeDivergenceSummary {
  totalEntries?: number | null;
  total_entries?: number | null;
  entryCount?: number | null;
  entry_count?: number | null;
  exitCount?: number | null;
  exit_count?: number | null;
  totalDivergenceUsd?: number | null;
  total_divergence_usd?: number | null;
  totalAbsoluteDivergenceUsd?: number | null;
  total_absolute_divergence_usd?: number | null;
  averageAbsoluteDivergenceUsd?: number | null;
  average_absolute_divergence_usd?: number | null;
  lastRecordedAt?: string | null;
  last_recorded_at?: string | null;
  [key: string]: unknown;
}

export interface PortfolioFeeDivergenceMetrics {
  available?: boolean;
  sourceTable?: string | null;
  source_table?: string | null;
  trailingHours?: number | null;
  trailing_hours?: number | null;
  driftEvents?: number | null;
  marketsImpacted?: number | null;
  entryDriftEvents?: number | null;
  exitDriftEvents?: number | null;
  estimatedFeesUsd?: number | null;
  actualFeesUsd?: number | null;
  actualMinusEstimatedFeesUsd?: number | null;
  absoluteDriftUsd?: number | null;
  avgDriftUsd?: number | null;
  avgAbsDriftUsd?: number | null;
  maxAbsDriftUsd?: number | null;
  lastRecordedAt?: string | null;
  last_recorded_at?: string | null;
  summary?: PortfolioFeeDivergenceSummary | null;
  entries?: PortfolioFeeDivergenceEntry[] | null;
  [key: string]: unknown;
}

export interface PortfolioDivergenceMetrics {
  summary: {
    openPositions: PortfolioModeSplit;
    openExposure: PortfolioModeSplit;
  };
  rollups: {
    last24h: PortfolioDivergenceRollup;
    last7d: PortfolioDivergenceRollup;
  };
  recentOrderDrift: PortfolioOrderDriftMetrics;
  feeDivergence?: PortfolioFeeDivergenceMetrics | null;
}

export interface PortfolioStrategyPnlRow {
  strategy: string;
  openPositions: number;
  openExposure: number;
  realizedPnl: number;
  totalTrades: number;
  paperTrades: number;
  liveTrades: number;
  paperPnl: number;
  livePnl: number;
}

export interface PortfolioStrategyPnlBreakdown {
  available: boolean;
  sourceTables: string[];
  items: PortfolioStrategyPnlRow[];
}

export interface PortfolioAiSpendBucket {
  key: string;
  label: string;
  costUsd: number;
  count: number;
  tokensUsed: number | null;
  shareOfKnownCostPct: number;
}

export interface PortfolioAiSpendBreakdown {
  available: boolean;
  sourceTable: string | null;
  sourceField: "provider" | "strategy" | "query_type" | "role" | null;
  totalCostUsd: number;
  attributedCostUsd: number;
  unattributedCostUsd: number;
  items: PortfolioAiSpendBucket[];
}

export interface PortfolioQuotaWindowSummary {
  queryCount: number;
  tokensUsed: number;
  latestAt: string | null;
  limit: number | null;
  remaining: number | null;
  resetAt: string | null;
  tokensLimit?: number | null;
  tokensRemaining?: number | null;
  tokensResetAt?: string | null;
}

export interface PortfolioCodexQuotaSummary {
  available: boolean;
  sourceTable: string | null;
  provider: "codex";
  planTier: string | null;
  quotaUnit: string;
  windowLabel: string | null;
  source: string | null;
  last24h: PortfolioQuotaWindowSummary;
  last7d: PortfolioQuotaWindowSummary;
  lifetime: PortfolioQuotaWindowSummary;
}

export interface PortfolioAiSpendSummary {
  reportedTodayUsd: number;
  knownCostLast24hUsd: number;
  knownCostLast7dUsd: number;
  knownCostLifetimeUsd: number;
  llmQueryCount: number;
  analysisRequestCount: number;
  tokensUsed: number;
  latestLlmQueryAt: string | null;
  latestAnalysisRequestAt: string | null;
  codexQuota: PortfolioCodexQuotaSummary;
}

export interface PortfolioAiSpendMetrics {
  summary: PortfolioAiSpendSummary;
  byProvider: PortfolioAiSpendBreakdown;
  byStrategy: PortfolioAiSpendBreakdown;
  byRole: PortfolioAiSpendBreakdown;
}

export interface PortfolioPayload {
  generatedAt?: string;
  generated_at?: string;
  positions: PositionRow[];
  trades: TradeLogRow[];
  metrics: {
    activePositions: number;
    exposure: number;
    realizedPnl: number;
    todayAiCost: number;
  };
  divergence: PortfolioDivergenceMetrics;
  strategyPnl: PortfolioStrategyPnlBreakdown;
  aiSpend: PortfolioAiSpendMetrics;
  runtime?: RuntimeModeVisibility | null;
  feeDivergence?: PortfolioFeeDivergenceMetrics | null;
}

export interface PaperTradingResetCounts {
  positions: number;
  tradeLogs: number;
  simulatedOrders: number;
  affectedMarkets: number;
}

export interface PaperTradingResetPayload {
  ok: boolean;
  generatedAt: string;
  runtime: RuntimeModeVisibility;
  message: string;
  cleared: PaperTradingResetCounts;
}

export interface AllDataResetTableCount {
  table: string;
  rowsDeleted: number;
}

export interface AllDataResetPayload {
  ok: boolean;
  generatedAt: string;
  runtime: RuntimeModeVisibility;
  message: string;
  blockedReason?: string;
  cleared: {
    totalRowsDeleted: number;
    tables: AllDataResetTableCount[];
  };
}

export interface QuickFlipConfigVisibility {
  enabled: boolean | null;
  liveEnabled: boolean | null;
  disableAi: boolean | null;
  allocation: number;
  minEntryPrice: number;
  maxEntryPrice: number;
  minProfitMargin: number;
  maxPositionSize: number;
  maxConcurrentPositions: number;
  capitalPerTrade: number;
  dailyLossBudgetPct: number;
  maxOpenPositions: number;
  maxTradesPerHour: number;
  confidenceThreshold: number;
  maxHoldMinutes: number;
  minMarketVolume: number;
  maxHoursToExpiry: number;
  maxBidAskSpread: number;
  minTopOfBookSize: number;
  minNetProfit: number;
  minNetRoi: number;
  recentTradeWindowSeconds: number;
  minRecentTradeCount: number;
  makerEntryTimeoutSeconds: number;
  makerEntryRepriceSeconds: number;
  dynamicExitRepriceSeconds: number;
  stopLossPct: number;
  maxMarketChecks: number;
  targetOpportunityBuffer: number;
  maxTargetVsRecentTradeGap: number;
  minRecentRangeTicks: number;
  minRecentPricePosition: number;
  maxEntryVsRecentLastGap: number;
  makerEntryPollSeconds: number;
}

export interface QuickFlipConfigUpdatePayload {
  enabled?: boolean;
  liveEnabled?: boolean;
  confirmLive?: boolean;
  disableAi?: boolean;
  allocation?: number;
  minEntryPrice?: number;
  maxEntryPrice?: number;
  minProfitMargin?: number;
  maxPositionSize?: number;
  maxConcurrentPositions?: number;
  capitalPerTrade?: number;
  dailyLossBudgetPct?: number;
  maxOpenPositions?: number;
  maxTradesPerHour?: number;
  confidenceThreshold?: number;
  maxHoldMinutes?: number;
  minMarketVolume?: number;
  maxHoursToExpiry?: number;
  maxBidAskSpread?: number;
  minTopOfBookSize?: number;
  minNetProfit?: number;
  minNetRoi?: number;
  recentTradeWindowSeconds?: number;
  minRecentTradeCount?: number;
  makerEntryTimeoutSeconds?: number;
  makerEntryRepriceSeconds?: number;
  dynamicExitRepriceSeconds?: number;
  stopLossPct?: number;
  maxMarketChecks?: number;
  targetOpportunityBuffer?: number;
  maxTargetVsRecentTradeGap?: number;
  minRecentRangeTicks?: number;
  minRecentPricePosition?: number;
  maxEntryVsRecentLastGap?: number;
  makerEntryPollSeconds?: number;
}

export interface QuickFlipConfigUpdateResult {
  ok: boolean;
  message: string;
  config: QuickFlipConfigVisibility;
}

export interface QuickFlipMetrics {
  openPositions: number;
  paperOpenPositions: number;
  liveOpenPositions: number;
  openExposure: number;
  paperOpenExposure: number;
  liveOpenExposure: number;
  restingOrders: number;
  filledOrders24h: number;
  cancelledOrders24h: number;
  closedTrades24h: number;
  closedTrades7d: number;
  realizedPnl24h: number;
  realizedPnl7d: number;
  lifetimeTrades: number;
  lifetimeRealizedPnl: number;
  avgPnlPerTrade: number;
  winRatePct: number;
  latestTradeAt: string | null;
  latestOrderAt: string | null;
}

export interface QuickFlipPayload {
  generatedAt: string;
  runtime: RuntimeModeVisibility;
  config: QuickFlipConfigVisibility;
  metrics: QuickFlipMetrics;
  positions: PositionRow[];
  trades: TradeLogRow[];
  orders: QuickFlipOrderRow[];
  decisions: {
    available: boolean;
    items: LiveTradeDecisionRecord[];
  };
}

export interface LiveTradeDecisionMetrics {
  limitPrice: number | null;
  yesPrice: number | null;
  noPrice: number | null;
  edge: number | null;
  quantity: number | null;
  contractsCost: number | null;
  costUsd: number | null;
}

export interface LiveTradeDecisionGateSnapshot {
  fairYesProbability: number | null;
  metaAdjustedFairYesProbability: number | null;
  marketYesMidpoint: number | null;
  marketYesPrior: number | null;
  marketPriorSegment: string | null;
  shrunkYesProbability: number | null;
  blendedYesProbability: number | null;
  winProbability: number | null;
  netEdge: number | null;
  grossEdge: number | null;
  feesPerContract: number | null;
  expectsMakerEntry: boolean | null;
  spreadCents: number | null;
  topDepthContracts: number | null;
  disagreement: number | null;
  disagreementEdgePadding: number | null;
  minNetEdgeMultiplier: number | null;
  effectiveMinNetEdge: number | null;
  weatherModel: Record<string, unknown> | null;
  sportsModel: Record<string, unknown> | null;
  crossMarketModel: Record<string, unknown> | null;
}

export type LiveTradeDecisionFeedbackValue = "up" | "down";

export interface LiveTradeDecisionFeedbackRecord {
  decisionId: string;
  runId: string | null;
  eventTicker: string | null;
  marketId: string | null;
  feedback: LiveTradeDecisionFeedbackValue;
  notes: string | null;
  source: string | null;
  createdAt: string | null;
  updatedAt: string | null;
}

export interface LiveTradeDecisionRecord {
  id: string;
  sequence: number | null;
  recordedAt: string | null;
  runId: string | null;
  step: string | null;
  runtimeMode: string | null;
  marketId: string | null;
  eventTicker: string | null;
  title: string | null;
  focusType: string | null;
  strategy: string | null;
  provider: string | null;
  model: string | null;
  source: string | null;
  status: string | null;
  decision: string | null;
  side: string | null;
  confidence: number | null;
  holdMinutes: number | null;
  paperTrade: boolean | null;
  liveTrade: boolean | null;
  summary: string | null;
  rationale: string | null;
  error: string | null;
  payload: Record<string, unknown> | null;
  gateSnapshot: LiveTradeDecisionGateSnapshot | null;
  metrics: LiveTradeDecisionMetrics;
  feedback?: LiveTradeDecisionFeedbackRecord | null;
}

export interface LiveTradeDecisionHeartbeat {
  status: "fresh" | "stale" | "idle" | "unavailable";
  staleAfterSeconds: number;
  lastSeenAt: string | null;
  ageSeconds: number | null;
  runtimeMode: string | null;
  exchangeEnv: string | null;
  runtimeSource: string | null;
  worker: string | null;
  workerStatus: string | null;
  latestRunId: string | null;
  latestStep: string | null;
  latestStatus: string | null;
  latestSummary: string | null;
  lastHealthyAt: string | null;
  lastHealthyStep: string | null;
  latestExecutionAt: string | null;
  latestExecutionStatus: string | null;
  recentDecisionCount: number;
  recentRunCount: number;
  errorCount: number;
}

export interface LiveTradeDecisionFeedPayload {
  available: boolean;
  generatedAt: string;
  limit: number;
  latestRecordedAt: string | null;
  heartbeat: LiveTradeDecisionHeartbeat;
  decisions: LiveTradeDecisionRecord[];
}

export interface WeatherContractInterpretation {
  detected: boolean;
  confidence: number;
  bucketLabel: string | null;
  threshold: number | null;
  lowerBound: number | null;
  upperBound: number | null;
  settlementSource: string | null;
  notes: string;
  blockReason: string | null;
  canTrade: boolean;
  metric: string;
  unit: string;
  direction: string;
  inclusiveEndpoints: boolean | null;
}

export interface WeatherEventBucket {
  ticker: string;
  title: string;
  yesPrice: number;
  bucketLabel: string | null;
  lowerBound: number | null;
  upperBound: number | null;
  threshold: number | null;
  unit: string;
  metric: string;
  canTrade: boolean;
  blockReason: string | null;
}

export interface WeatherEventInterpretation {
  eventTicker: string | null;
  eventTitle: string | null;
  buckets: WeatherEventBucket[];
}

export interface MarketDetailPayload {
  market: {
    db: MarketRow | null;
    live: {
      ticker: string;
      eventTicker: string;
      title: string;
      subtitle: string;
      yesSubTitle: string;
      noSubTitle: string;
      yesBid: number;
      yesAsk: number;
      noBid: number;
      noAsk: number;
      lastYes: number;
      yesMidpoint: number;
      volume24h: number;
      volume: number;
      openInterest: number;
      liquidity: number;
      rulesPrimary: string;
      expirationTime: string | null;
    } | null;
    raw: Record<string, unknown> | null;
  };
  contractInterpreter?: {
    weather: WeatherContractInterpretation;
    eventWeather?: WeatherEventInterpretation | null;
  };
  event: {
    event_ticker: string;
    title: string;
    sub_title?: string;
    category: string;
    markets: Array<Record<string, unknown>>;
  } | null;
  siblings: Array<{
    ticker: string;
    title: string;
    yesSubTitle: string;
    yesMidpoint: number;
    volume24h: number;
    volume: number;
  }>;
  orderbook: {
    yesTopLevels: Array<[number, number]>;
    noTopLevels: Array<[number, number]>;
    yesDepth: number;
    noDepth: number;
    imbalance: number;
  } | null;
  trades: {
    tradeCount: number;
    contractCount: number;
    yesVwap: number;
    takerYesVolume: number;
    takerNoVolume: number;
    series: Array<{ timestamp: string; yesPrice: number; count: number }>;
  } | null;
  news: Array<{
    title: string;
    url: string;
    source: string;
    published: string | null;
    summary: string;
  }>;
  focusType: string;
  crypto: CryptoSnapshot | null;
  sports: SportsContext | null;
  latestAnalysis: AnalysisRecord | null;
  latestEventAnalysis: AnalysisRecord | null;
  links: {
    marketPath: string;
    eventPath: string | null;
  };
}

export interface EventDetailPayload {
  event: {
    event_ticker: string;
    title: string;
    sub_title?: string;
    category: string;
  };
  focusType: string;
  markets: Array<{
    ticker: string;
    title: string;
    yesSubTitle: string;
    noSubTitle: string;
    yesMidpoint: number;
    yesBid: number;
    yesAsk: number;
    volume24h: number;
    volume: number;
    expirationTime: string | null;
  }>;
  sports: SportsContext | null;
  crypto: CryptoSnapshot | null;
  eventWeather: WeatherEventInterpretation | null;
  news: Array<{
    title: string;
    url: string;
    source: string;
    published: string | null;
    summary: string;
  }>;
  latestAnalysis: AnalysisRecord | null;
}

export interface LiveTradePayload {
  generatedAt: string;
  latestAnalysisUpdatedAt: string | null;
  filters: {
    limit: number;
    maxHoursToExpiry: number;
    categories: string[];
  };
  metrics: {
    eventsLoaded: number;
    marketsVisible: number;
    liveCandidates: number;
    averageHoursToExpiry: number | null;
  };
  liveBtc: CryptoSnapshot | null;
  runtime?: RuntimeModeVisibility | null;
  decisionFeed: LiveTradeDecisionFeedPayload;
  bridgeError?: string | null;
  events: LiveTradeEventSnapshot[];
}

export interface ExecutionSafetyRejectionRow {
  id: number;
  ticker: string;
  side: string;
  reason: string;
  score: number;
  details: Record<string, unknown> | null;
  rejectedAt: string;
}

export interface ArbitrageCandidateRow {
  id: number;
  kalshiTicker: string;
  polymarketId: string;
  side: string;
  kalshiPrice: number;
  polymarketPrice: number;
  estimatedEdge: number;
  netEdge: number;
  feesEstimated: number;
  kalshiSpread: number;
  kalshiTopLiquidity: number;
  polymarketVolumeUsd: number;
  polymarketLiquidityUsd: number;
  notes: string | null;
  mappingConfidence: number;
  freshnessSeconds: number;
  executionMode: string;
  payload: Record<string, unknown> | null;
  scannedAt: string;
}

export interface SourceHealthSnapshotRow {
  id: number;
  category: string;
  source: string;
  status: string;
  freshnessSeconds: number;
  payload: Record<string, unknown> | null;
  capturedAt: string;
}

export interface CalibrationBucket {
  lower: number;
  upper: number;
  count: number;
  averagePredicted: number;
  realizedRate: number;
  absGap: number;
}

export interface CalibrationSummary {
  sampleSize: number;
  averageBrierScore: number | null;
  winRate: number | null;
  realizedEv: number;
  ece: number;
  byStrategy: Array<{
    strategy: string;
    sampleSize: number;
    averageBrierScore: number | null;
    ece: number;
    winRate: number | null;
    realizedEv: number;
  }>;
  byCategory: Array<{
    category: string;
    sampleSize: number;
    averageBrierScore: number | null;
    ece: number;
    winRate: number | null;
    realizedEv: number;
  }>;
  byModel?: Array<{
    model: string;
    sampleSize: number;
    averageBrierScore: number | null;
    ece: number;
    winRate: number | null;
    realizedEv: number;
  }>;
  byMarketType?: Array<{
    marketType: string;
    sampleSize: number;
    averageBrierScore: number | null;
    ece: number;
    winRate: number | null;
    realizedEv: number;
  }>;
  buckets: CalibrationBucket[];
}

export interface SafetyPayload {
  generatedAt: string;
  metrics: {
    rejections24h: number;
    arbitrageCandidates24h: number;
    calibrationSamples: number;
  };
  sourceHealth: SourceHealthSnapshotRow[];
  rejections: ExecutionSafetyRejectionRow[];
  arbitrage: ArbitrageCandidateRow[];
  calibration: CalibrationSummary;
}
